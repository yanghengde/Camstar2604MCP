"""Closed-container reopen, rename and typed string edits on the production plan store."""
import json

from config import CAMSTAR_BASE_URL
from core.http_client import request
from core.modeling_payload import normalize_modeling_payload
from tools import production_reporting as p, quality as q
from tools.component_corrections import native_contract
from tools.component_defects import identifier
from tools.container_lifecycle import has_relations, persistent_state
from tools.modeling_details import raw_json, _has_next_link
from tools.process_context import ReadContext
from tools.quality_plans import wire_matches

SERVICES = {'update_comments':'ContainerMaint', 'reopen':'Open', 'rename':'ContainerRename', 'update_attribute':'ContainerAttrMaint'}


def text(value, label):
    if q.text(value, label) != value:
        raise ValueError(label + '不能以空白开头或结尾。')
    return value


def check_row(row, target, status):
    if (row['ContainerId'] != target['instanceId'] or row['ContainerName'] != target['name']
            or p.sql_number(row['CDOTypeId'], '类型', integer=True) != 1040
            or p.sql_number(row['Status'], '状态', integer=True) != status
            or p.sql_number(row['CurrentHoldCount'], '冻结数', integer=True)
            or has_relations(row) or row['IssuedToContainerId'] or row['SamplingLotId']
            or row['ActivityWorkflowStatusId'] or p.sql_boolean(row['InProcess'], '进站状态')
            or p.sql_boolean(row['InRework'], '返工状态')):
        raise ValueError('容器身份、状态或关联范围不符合独立容器操作要求。')
    return p.sql_number(row['ChangeCount'], '变更次数', integer=True)


async def name_rows(name):
    return await p.query_rows('SELECT TOP 2 ContainerId,ContainerName FROM Container WHERE ContainerName='
                              + q.literal(text(name, '名称')))


async def native(path, body, params):
    raw = await request('POST', '/api/'+path, base_url=p.CAMSTAR_SHOPFLOOR_BASE_URL,
                        body=body, params=params, response_formatter=raw_json)
    try:
        outer = json.loads(raw)
        data = outer.get('data', outer)
        if (_has_next_link(outer) or not isinstance(data, dict)
                or any(obj.get(k) for obj in (outer,data) for k in ('error','Error','ErrorCode'))):
            raise ValueError
        return data
    except (ValueError, TypeError, AttributeError):
        raise ValueError('原生属性读取或非执行预览失败，未取得完整回显。') from None


async def read_attribute(target, name):
    data = await native('ContainerAttrMaint/PerformEvent',
                        {'inputData':{'container':target},'event':{'eventName':'GetAttributes'}},
                        {'$select':'Container,ServiceDetails','$expand':'ServiceDetails'})
    rows = data.get('ServiceDetails')
    if not wire_matches({'container':target},data) or not isinstance(rows,list):
        raise ValueError('未确认原容器和属性集合。')
    matches = [r for r in rows if r['Name'].casefold()==name.casefold()]
    if len(matches)!=1:
        raise ValueError('原属性不存在或不唯一。')
    row = matches[0]
    ref = row['Attribute']
    if (row['Name']!=name or ref['Name']!=name or not isinstance(row['AttributeValue'],str)
            or p.sql_number(row['DataType'],'属性类型',integer=True)!=4
            or p.sql_boolean(row['IsExpression'],'表达式标记')
            or q.identifier(ref['Parent'])!=target['instanceId']):
        raise ValueError('仅支持原值匹配、直属容器且非表达式的字符串属性。')
    return {'instanceId':identifier(q.identifier(ref)), 'parent':{'instanceId':target['instanceId']},
            'name':name}, row['AttributeValue']


async def attribute(target, name, expected):
    ref, value = await read_attribute(target, name)
    if value != expected:
        raise ValueError('属性值与预期不符。')
    return ref


async def snapshot(args):
    from tools.component_issue_plans import ensure_no_unresolved_material
    cid = identifier(args['container_instance_id'])
    service = SERVICES[args['action']]
    target = {'name':text(args['container_name'],'原容器名'),'instanceId':cid}
    ensure_no_unresolved_material(cid)
    p.ensure_no_unresolved_throughput(cid)
    p.ensure_no_unresolved_quality(cid)
    p.ensure_no_unresolved_collection(cid)
    row = await persistent_state(cid)
    check_row(row,target,2 if service=='Open' else 1)
    body = {'container':target,'comments':p.receipt_comments(args)}
    deps = {'modeling':CAMSTAR_BASE_URL.rstrip('/')}
    if service=='ContainerMaint':
        old,new = args['expected_value'],text(args['new_value'],'新备注')
        if (not isinstance(old,str) or old==new or len(new)>255 or any(ord(ch)<32 for ch in new)
                or await comments(cid,row['ChangeCount'])!=old):
            raise ValueError('须明确原备注和不同的单行新备注，最长 255 字。')
        deps['original_comments'] = old
        body.update(childProcessingMode=0,recordDetailPreHistory=True,recordDetailPostHistory=True,
                    serviceDetail=dict(containerComments=new))
    elif service=='Open':
        body['includeChildren'] = False
        if args['change_status_reason'] is not None:
            name = text(args['change_status_reason'],'重开原因')
            reason = await ReadContext(2).resolve('ChangeStatusReasons',{'Name':name},revisioned=False)
            if reason.get('IsFrozen') is not False:
                raise ValueError('状态变更原因冻结状态不明确或已冻结。')
            body['changeStatusReason'] = {'name':name,'instanceId':identifier(reason['InstanceID'])}
            deps['reason_version'] = reason.get('ChangeCount')
    elif service=='ContainerRename':
        new = text(args['new_name'],'新容器名')
        if target['name'].casefold()==new.casefold() or await name_rows(new):
            raise ValueError('新名称未变化或已被使用。')
        body['serviceDetail'] = {'container':target,'newName':new}
    else:
        name = text(args['attribute_name'],'属性名')
        old, new = args['expected_value'], args['new_value']
        if not isinstance(old,str) or old==new or not isinstance(new,str) or not new.strip() or len(new)>500 or any(c in new for c in '\r\n\x00'):
            raise ValueError('须明确旧值和不同的非空字符串新值。')
        ref = await attribute(target,name,old)
        body['serviceDetails'] = [dict(attribute=ref,name=name,dataType=4,isExpression=False,
                                       attributeValue=new,attributeValue_Before=old)]
    schema, schemas = await native_contract(service)
    body = normalize_modeling_payload(service,body,schema,schemas,strict=True)
    if set(schema.get('required',()))-body.keys():
        raise ValueError('现场契约需要更多字段。')
    fields = [k[0].upper()+k[1:] for k in body]
    params = {'execute':'false','$select':','.join(fields+['ProcessESignatures','ESigRequirement','AdditionalESigReqs'])}
    if service!='Open':
        params['$expand'] = 'ServiceDetail' if service in ('ContainerRename','ContainerMaint') else 'ServiceDetails'
    if service=='ContainerMaint':
        params['$select']+=',ESigDetails,EmailGroup,DataCollectionDef'
    echo = await native(service,body,params)
    if service=='ContainerMaint' and (any(echo[k] not in (None,[]) for k in ('ESigDetails','EmailGroup','DataCollectionDef'))
            or await comments(cid,row['ChangeCount'])!=old):
        raise ValueError('预览期间备注变化或存在附加动作。')
    if (not wire_matches(body,echo) or not p.sql_boolean(echo['ProcessESignatures'],'签名处理')
            or echo['ESigRequirement'] is not None or echo['AdditionalESigReqs'] not in (None,[])):
        raise ValueError('目标、明细或签名要求未通过预览。')
    if await persistent_state(cid)!=row:
        raise ValueError('预览期间容器状态变化。')
    if service=='ContainerRename' and await name_rows(new):
        raise ValueError('预览期间新名称已被使用。')
    if service=='ContainerAttrMaint' and await attribute(target,name,old)!=ref:
        raise ValueError('预览期间属性身份变化。')
    return dict(service=service,action=args['action'],container_id=cid,body=body,counters=row,dependencies=deps,
                receipt_marker=args['_receipt_marker'],environment=p.CAMSTAR_SHOPFLOOR_BASE_URL.rstrip('/'),
                query_environment=p.CAMSTAR_QUERY_BASE_URL.rstrip('/'))


async def receipt(snap):
    body = snap['body']
    cid = identifier(snap['container_id'])
    target = dict(body['container'])
    if snap['service']=='ContainerRename':
        target['name'] = body['serviceDetail']['newName']
        if await name_rows(target['name']) != [{'ContainerId':cid,'ContainerName':target['name']}]:
            raise ValueError('新名称未唯一定位原容器。')
    row = await persistent_state(cid)
    version = check_row(row,target,1)
    before = snap['counters']
    if version<=p.sql_number(before['ChangeCount'],'原版本',integer=True) or any(
            row[k]!=before[k] for k in ('Qty','Qty2','UOMId','UOM2Id','WorkflowStepId','SpecId')):
        raise ValueError('变更次数、数量、单位或工艺位置未通过复核。')
    if snap['service']=='ContainerMaint' and await comments(cid,version)!=body['serviceDetail']['containerComments']:
        raise ValueError('容器备注未按计划更新。')
    if snap['service']=='ContainerAttrMaint':
        item = body['serviceDetails'][0]
        if await attribute(target,item['name'],item['attributeValue'])!=item['attribute']:
            raise ValueError('属性身份已变化。')
    return {'container':target,'status':1,'change_count':version,'effect':snap['action']}


async def comments(cid,version):
    rows = await p.query_rows("SELECT TOP 2 ContainerComments,ChangeCount FROM Container "
                              f"WHERE ContainerId='{identifier(cid)}'")
    if len(rows)!=1 or p.sql_number(rows[0]['ChangeCount'],'备注版本',integer=True)!=p.sql_number(version,'版本',integer=True):
        raise ValueError('无法定位相同版本容器。')
    value = rows[0]['ContainerComments']
    return '' if value is None else value


async def verify_comments_history(snap,header):
    mid = identifier(header['HistoryMainlineId'])
    txn = identifier(header['TxnId'])
    rows = await p.query_rows("SELECT TOP 3 h.ContainerMaintHistoryId,h.ChildProcessingMode,h.TxnId,"
        "d.IsPreHistory,d.ContainerComments FROM ContainerMaintHistory h JOIN ContainerMaintHistDetail d "
        "ON d.ChgContainerAttrHistoryId=h.ContainerMaintHistoryId AND d.TxnId=h.TxnId "
        f"WHERE h.HistoryMainlineId='{mid}'")
    if (len(rows)!=2 or len({identifier(r['ContainerMaintHistoryId']) for r in rows})!=1
            or any(r['TxnId']!=txn or p.sql_number(r['ChildProcessingMode'],'子容器范围',integer=True)!=0 for r in rows)
            or {p.sql_boolean(r['IsPreHistory'],'变更前'):r['ContainerComments'] or '' for r in rows}
            !={True:snap['dependencies']['original_comments'],False:snap['body']['serviceDetail']['containerComments']}):
        raise ValueError('容器维护历史未唯一匹配原备注、新备注和处理范围。')
