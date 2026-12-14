"""Constrained single-container inventory transactions on the production plan store."""
from typing import Literal

from tools import mcp, production_reporting as p, quality as q, shopfloor_relocation as plans
from tools.component_issue_payload import reference
from tools.component_issue_receipts import number
from tools.container_changes import native, text
from tools.quality_plans import wire_matches
from tools.quantity_loss_complex import carrier_view

SERVICES = {'empty_carrier':'EmptyCarrier', 'empty_material':'EmptyMaterialContainer',
            'hv_issue':'HVComponentIssue', 'hv_remove':'HVComponentRemove'}


async def empty(ctx, a, target, status, row):
    reason, _ = await plans.resolve(ctx, 'LossReasons', a['loss_reason_name'])
    op = await ctx.resolve('Operations', status['Operation'], revisioned=False)
    group = await ctx.resolve('LossReasonGroups', op['LossReasons'], revisioned=False)
    expanded = await ctx.get('LossReasonGroups', group['InstanceID'], {'$expand':'ResolvedEntries'})
    entries = expanded['ResolvedEntries']
    if (expanded['InstanceID'] != group['InstanceID'] or q._has_next_link(expanded)
            or not isinstance(entries,list) or len(entries)>100
            or sum(q.identifier(item) == reason['instanceId'] and item['Name']==reason['name']
                   for item in entries) != 1):
        raise ValueError('损失原因不在当前操作的原因组。')
    body = dict(container=target, lossReason=reason)
    if a['action'] == 'empty_carrier':
        carrier = await carrier_view(p.identifier(row['CarrierId']))
        ref = reference(carrier['configuration'])
        if (ref['name'] != text(a['carrier_name'],'载具名') or ref['instanceId'] != row['CarrierId']
                or [m['ContainerId'] for m in carrier['members']] != [target['instanceId']]
                or carrier['tracking_identity']['isTrackingContainerId']):
            raise ValueError('只接受明确指定、仅绑定当前容器且没有跟踪容器的载具。')
        body['carrier'] = ref
    elif a['carrier_name'] is not None:
        raise ValueError('独立物料容器清空不接受载具参数。')
    return body


async def load(service, seed, expand):
    params = {'execute':'false', '$select':'Container', '$expand':expand}
    if 'resource' in seed:
        params['$select'] += ',Resource,CurrentSetup'
    data = await native(service, seed, params)
    if not wire_matches(seed, data):
        raise ValueError('原生候选目标与请求不符。')
    return data


def subref(value):
    return {'instanceId':p.identifier(q.identifier(value))}


async def candidates(target):
    data = await load('HVComponentRemove', {'container':target}, 'ServiceDetails')
    rows = data['ServiceDetails']
    if not isinstance(rows, list) or len(rows) > 1:
        raise ValueError('仅支持完整的零条或单条 HV 候选。')
    if not rows:
        return []
    item = rows[0]
    if (not p.sql_boolean(item['IsHVIssue'],'HV 标志') or not wire_matches(target,item['IssuedToContainer'])
            or number(item['NetQtyIssued']) <= 0 or number(item['NetQtyIssued']) != number(item['QtyIssued'])
            or item['NetQty2Issued'] is not None and number(item['NetQty2Issued']) != 0):
        raise ValueError('仅支持单单位、未退料、目标匹配的 HV 原投料。')
    refs = {key:subref(item['HV'+key[2:]]) for key in
            ('hvComponentIssueHistory','hvIssueHistoryDetail','hvSetup','hvSetupDetail')}
    return [dict(refs, materialListItemId=p.identifier(item['MaterialListItemId']),
                 product=reference(item['Product'],revisioned=True), qty=str(item['NetQtyIssued']))]


async def high_volume(ctx, a, target, deps):
    matches = await candidates(target)
    if a['action'] == 'hv_issue':
        if matches or a['removal_reason_name'] is not None or a['issue_detail_id'] is not None:
            raise ValueError('HV 发料要求无既有候选，且不接受移除参数。')
        resource, _ = await plans.resolve(ctx, 'Resources', a['resource_name'])
        body = dict(container=target, resource=resource)
        data = await load('HVComponentIssue', body, 'CurrentSetupDetail')
        items = data['CurrentSetupDetail']
        if not isinstance(items,list) or len(items)!=1 or items[0]['CompId'] != text(a['component_id'],'组件编号'):
            raise ValueError('须唯一匹配设备当前装料的组件编号。')
        item = items[0]
        setup = subref(data['CurrentSetup'])
        detail = dict(compId=item['CompId'], product=reference(item['Product'], revisioned=True))
        for key in ('slot','subSlot','lotNo'):
            value = item.get(key[0].upper()+key[1:])
            if value is not None:
                detail[key] = value
        body.update(currentSetup=setup, currentSetupDetail=[detail], serviceDetails=[{'container':target}])
        return body
    if a['resource_name'] is not None or a['component_id'] is not None or not matches:
        raise ValueError('移除须有唯一原投料候选，不接受设备或组件参数。')
    candidate = matches[0]
    if candidate['hvIssueHistoryDetail']['instanceId'] != p.identifier(a['issue_detail_id']):
        raise ValueError('原 HV 投料明细 ID 不匹配。')
    deps['candidate'] = candidate
    reason, _ = await plans.resolve(ctx,'RemovalReasons',a['removal_reason_name'])
    refs = {k:v for k,v in candidate.items() if k != 'qty'}
    removal = {k:v for k,v in refs.items() if k != 'hvComponentIssueHistory'}
    removal.update(removeAllQty=True, removalReason=reason)
    return dict(container=target, allowZeroQtys=False, serviceDetails=[
        dict(refs, issuedToContainer=target, isHVIssue=True, removalDetail=removal)])


async def build(ctx, a):
    if SERVICES[a['action']] != a['service']:
        raise ValueError('库存动作与服务不匹配。')
    target, status, row = await plans.source(a)
    deps = {'row':row}
    if a['action'].startswith('empty_'):
        body = await empty(ctx,a,target,status,row)
    else:
        body = await high_volume(ctx,a,target,deps)
    return body, deps, []


async def receipt(snap, cid):
    target = snap['body']['container']
    before = snap['dependencies']['row']
    row = await plans.lifecycle.persistent_state(cid)
    if (row['ContainerName'] != target['name'] or number(row['ChangeCount']) <= number(before['ChangeCount'])
            or row['UOMId'] != before['UOMId']):
        raise ValueError('容器身份、变更次数或单位不匹配。')
    if snap['action'].startswith('empty_'):
        if number(row['Qty']) != 0 or number(row['Status']) != 2 or row['CarrierId']:
            raise ValueError('尚未核实归零、关闭及解除绑定。')
        if before['CarrierId'] and (await carrier_view(before['CarrierId']))['members']:
            raise ValueError('载具仍有绑定成员。')
        return {'closed':True, 'loss_qty':before['Qty']}
    if number(row['Qty']) != number(before['Qty']) or number(row['Status']) != 1:
        raise ValueError('HV 目标数量或状态变化。')
    rows = await candidates(target)
    if snap['action'] == 'hv_issue':
        if (not rows or rows[0]['hvSetup'] != snap['body']['currentSetup']
                or rows[0]['product'] != snap['body']['currentSetupDetail'][0]['product']):
            raise ValueError('尚未核实新 HV 投料的装料配置与产品。')
    elif rows:
        raise ValueError('原 HV 候选仍可见。')
    return {'remaining_candidates':rows}


@mcp.tool
async def prepare_inventory_empty(action:Literal['empty_carrier','empty_material'], container_name:str,
                                  container_instance_id:str, loss_reason_name:str,
                                  carrier_name:str|None=None, comments:str='')->str:
    """准备全量损失并关闭单一容器。清空载具须明确载具名，仅支持唯一绑定成员。"""
    if action not in ('empty_carrier','empty_material'):
        return '{"error":"未知清空方式"}'
    return await plans.prepare(dict(locals(),service=SERVICES[action]))


@mcp.tool
async def prepare_hv_component(action:Literal['hv_issue','hv_remove'], container_name:str,
                               container_instance_id:str, resource_name:str|None=None,
                               component_id:str|None=None, issue_detail_id:str|None=None,
                               removal_reason_name:str|None=None, comments:str='')->str:
    """准备单槽 HV 发料或全量移除。发料指定设备与组件编号，移除指定原投料明细 ID 与原因。"""
    if action not in ('hv_issue','hv_remove'):
        return '{"error":"未知 HV 操作"}'
    return await plans.prepare(dict(locals(),service=SERVICES[action]))
