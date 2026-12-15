"""Named starts, full primary/secondary serialization and one-output slitting."""
from typing import Annotated, Literal

from pydantic import Field
from tools import mcp, production_reporting as p, shopfloor_relocation as plans
from tools.component_issue_payload import reference
from tools.component_issue_receipts import number
from tools.container_changes import text
from tools.container_level_rules import check_level_rules
from tools.modeling_details import raw_json

START = {'group':'GroupStart','unit':'UnitStart','material':'MaterialContainerStart'}


async def hierarchy(parent, child):
    def member(level):
        return {'id':level.get('InstanceID') or level.get('InstanceId'),
                'status':{'ContainerLevel':level}}
    rules = await check_level_rules(member(parent),[member(child)])
    if not rules['complete'] or any(rules['checks'][0][k]!='listed'
                                   for k in ('parent_allows_child','child_allows_parent')):
        raise ValueError('父子层级须双向明确允许关联。')


async def numbering(ctx,level):
    if 'ContainerNumberingRule' not in level:
        expanded = await ctx.get('ContainerLevels',level['InstanceID'],{'$expand':'ContainerNumberingRule'})
        if expanded['InstanceID']!=level['InstanceID'] or expanded['Name']!=level['Name']:
            raise ValueError('层级编号规则读取身份不一致。')
        level = dict(level,ContainerNumberingRule=expanded['ContainerNumberingRule'])
    if level.get('IsFrozen') is not False or 'ContainerNumberingRule' not in level:
        raise ValueError('不能核实容器层级的冻结状态或编号配置。')
    return level['ContainerNumberingRule']


async def extend_start(ctx,a,d,level,deps,names):
    deps['numbering'] = await numbering(ctx,level)
    service = a['service']
    if service in ('GroupStart','DBStart','DBStartSimple'):
        children = a['child_names']
        if not isinstance(children,list) or not 1<=len(children)<=20 or number(d['qty'])!=len(children):
            raise ValueError('组开工要求 1 至 20 个显式子容器，每个一单位，合计等于组数量。')
        names.extend(text(n,'子容器名') for n in children)
        await plans.available(names)
        ref, child = await plans.resolve(ctx,'ContainerLevels',a['child_level_name'])
        deps['child_numbering'] = await numbering(ctx,child)
        await hierarchy(level,child)
        units = [dict(d,level=ref,containerName=name,qty=1) for name in names[1:]]
        d.update(childAutoNumber=False,childCount=len(units),childContainers=units,
                 defaultChildLevel=ref,defaultChildQty=1,defaultChildUOM=d['uom'])
    elif a['child_names'] is not None or a['child_level_name'] is not None:
        raise ValueError('仅组开工允许子容器。')
    elif service=='UnitStart' and number(d['qty'])!=1:
        raise ValueError('单元开工限定一个单位。')
    elif service=='MaterialContainerStart':
        d.update(plannedQty=d.pop('qty'),plannedQtyUOM=d['uom'],plannedProduct=d['product'])
        deps['impact'] = dict(planned_qty=d['plannedQty'],actual_qty='MES 生成，未指定实际入库量')


async def serialize_variant(a,body,status,child,deps):
    await hierarchy(status['ContainerLevel'],child)
    if a['service']=='SerializePrimaryQty':
        body.pop('childQty')
        deps['impact'] = dict(child_qty=1)
    else:
        row = deps['row']
        count = len(a['child_names'])
        primary = number(row['Qty']) / count
        if primary!=primary.to_integral_value() or primary*count!=number(row['Qty']):
            raise ValueError('次数量序列化仅支持主数量按子容器整分。')
        body.update(childQty=int(primary),childUOM2=reference(status['UOM2']))
        deps['impact'] = dict(child_qty=int(primary),child_qty2=1)


async def slit(ctx,a):
    target,status,row = await plans.source(a)
    name = text(a['to_container_name'],'分切目标名')
    qty = a['expected_qty']
    if (type(qty) not in (float,int) or not 0<number(qty)<number(row['Qty'])
            or p.sql_boolean(row['ProductionComplete'],'完工')):
        raise ValueError('仅支持未完工、分切后源余额仍为正的单目标分切。')
    await plans.available([name])
    product = reference(status['Product'],revisioned=True)
    body = dict(container=target,slitCount=1,slitProduct=product,reduceQty=True,
                autoNumber=False,closeWhenEmpty=False,toContainerName=name)
    return body,dict(row=row,impact=dict(expected_qty=qty,uom_id=row['UOMId'])),[name]


def validate_preview(service,body,data,deps):
    if service=='Slitting':
        details = data['ToContainerDetails']
        if (not isinstance(details,list) or len(details)!=1
                or details[0]['ToContainerName']!=body['toContainerName']
                or number(details[0]['Qty'])!=number(deps['impact']['expected_qty'])
                or details[0].get('Qty2') is not None and number(details[0]['Qty2'])!=0
                or details[0].get('ChildContainers')):
            raise ValueError('服务端分切明细未唯一匹配计划名称及数量。')
    else:
        if number(data['ChildQty'])!=number(deps['impact']['child_qty']):
            raise ValueError('预览主数量不匹配。')
        if service=='SerializeSecondaryQty':
            if number(data['ChildQty2'])!=1:
                raise ValueError('预览次数量不等于一。')
            data['ChildQty'] = body['childQty']  # numeric echo already checked


async def children(cid,names,product,level,unit,qty,unit2=None,order=None):
    rows = await p.query_rows('SELECT TOP 21 ContainerId,ContainerName,Qty,Qty2,UOMId,UOM2Id,ParentContainerId,Status '
                              f"FROM Container WHERE ParentContainerId='{p.identifier(cid)}' ORDER BY ContainerId")
    if (len(rows)!=len(names) or {r['ContainerName'] for r in rows}!=set(names)
            or len({p.identifier(r['ContainerId']).lower() for r in rows})!=len(names)):
        raise ValueError('实际子容器集合不完整或有额外成员，按原名称清单核对。')
    for row in rows:
        current,_ = await p.container_state(row['ContainerName'],row['ContainerId'])
        if (row['ParentContainerId']!=cid or number(row['Status'])!=1 or row['UOMId']!=unit
                or number(row['Qty'])!=number(qty) or (row['UOM2Id'] or None)!=unit2
                or number(row['Qty2'] or 0)!=(1 if unit2 else 0)
                or not plans.matches(current,Product=product,ContainerLevel=level)
                or order and not plans.matches(current,MfgOrder=order)):
            raise ValueError('子容器归属、单位、数量、状态或产品不符：'+row['ContainerName'])
    return rows


async def receipt(snap,cid,header):
    service,body = snap['service'],snap['body']
    row = await plans.lifecycle.persistent_state(cid)
    names = snap['created_names']
    if number(row['Status'])!=1:
        raise ValueError('源或新建容器状态不是活动。')
    if service in p.START_SERVICES:
        d = body['details']
        current,_ = await p.container_state(d['containerName'],cid)
        if (row['ContainerName']!=d['containerName'] or number(row['ChildCount'])!=len(names)-1
                or row['ParentContainerId'] or row['UOMId']!=d['uom']['instanceId'] or number(row['Qty'])!=number(current['Qty'])
                or not plans.matches(current,Product=d['product'],ContainerLevel=d['level'],
                                     MfgOrder=d['mfgOrder'],Owner=d['owner'],UOM=d['uom'])):
            raise ValueError('新容器身份、工单、产品、层级、所有者、单位或子容器数不符。')
        result = dict(created=[dict(name=d['containerName'],instanceId=cid)],actual_qty=row['Qty'])
        if service=='MaterialContainerStart':
            if (number(current['PlannedQty'])!=number(d['plannedQty'])
                    or not plans.matches(current,PlannedProduct=d['plannedProduct'],PlannedUOM=d['plannedQtyUOM'])):
                raise ValueError('物料容器计划量未匹配。')
            result['planned_qty']=d['plannedQty']
        elif number(row['Qty'])!=number(d['qty']):
            raise ValueError('新容器实际数量不符。')
        if service in ('GroupStart','DBStart','DBStartSimple'):
            result['created'].extend(await children(cid,names[1:],d['product'],d['defaultChildLevel'],
                d['uom']['instanceId'],1,order=d['mfgOrder']))
        return result
    before = snap['dependencies']['row']
    if (row['ContainerName']!=body['container']['name'] or number(row['ChangeCount'])<=number(before['ChangeCount'])
            or row['UOMId']!=before['UOMId'] or row['UOM2Id']!=before['UOM2Id']
            or number(row['Qty2'] or 0)!=number(before['Qty2'] or 0)):
        raise ValueError('源容器身份、变更次数、单位或次数量不符。')
    if service=='Slitting':
        target = await plans.created_id(body['toContainerName'])
        mid = p.identifier(header['HistoryMainlineId'])
        links = await p.query_rows('SELECT TOP 2 h.FromContainerId,d.ToContainerId,d.Qty FROM SplitHistory h '
            f"JOIN SplitHistoryDetails d ON h.SplitHistoryId=d.SplitHistoryId WHERE h.HistoryMainlineId='{mid}'")
        after = await plans.lifecycle.persistent_state(target)
        current,_ = await p.container_state(body['toContainerName'],target)
        qty = number(snap['impact']['expected_qty'])
        if (len(links)!=1 or links[0]['FromContainerId']!=cid or links[0]['ToContainerId']!=target
                or number(links[0]['Qty'])!=qty or number(before['Qty'])!=number(row['Qty'])+qty
                or number(after['Qty'])!=qty or number(after['Status'])!=1 or after['UOMId']!=row['UOMId']
                or after['ContainerName']!=body['toContainerName'] or after['UOM2Id'] or after['ParentContainerId']
                or number(after['ChildCount']) or number(row['ChildCount'])
                or not plans.matches(current,Product=body['slitProduct'])):
            raise ValueError('分切历史、源目标数量或产品未匹配。')
        return dict(created=[after],split=links[0])
    detail = body['serviceDetails'][0]
    if number(row['Qty'])!=number(before['Qty']) or number(row['ChildCount'])!=len(names):
        raise ValueError('序列化父容器数量或子容器数不匹配。')
    return dict(created=await children(cid,names,detail['product'],detail['childContainerLevel'],
                row['UOMId'],snap['impact']['child_qty'],row['UOM2Id'] or None))


@mcp.tool
async def prepare_container_start_extension(action:Literal['unit','group','material'],container_name:str,
        mfgorder_name:str,product_name:str,product_revision:str,level_name:str,uom_name:str,owner_name:str,
        start_reason_name:str,qty:Annotated[float,Field(strict=True,gt=0,allow_inf_nan=False)],
        child_level_name:str|None=None,child_names:list[str]|None=None,comments:str='', engine:Literal['standard','hpe_exclusive','hpe_simple_exclusive']='standard')->str:
    """静态准备显式命名的单元、组或物料容器开工。unit 数量为 1，group 逐一指定子名称与层级，
    material 的 qty 仅表示计划量，实际量由 MES 生成。 hpe_exclusive 仅限已取得 MES 独占窗口，禁止并发及自动重试。 group 可选 DBStart 或 hpe_simple_exclusive 对应 DBStartSimple，2 至 7 个子容器，无法冲销。"""
    if action not in START:
        return raw_json({'error':'未知开工类型。'})
    args = locals().copy()
    args.pop('engine')
    if engine == 'standard':
        return await plans.prepare(dict(args, service=START[action]))
    if action != 'group' or engine not in ('hpe_exclusive','hpe_simple_exclusive'):
        return raw_json(dict(executable=False,error='HPE 仅允许组开工。'))
    return await plans.prepare(dict(args,service='DBStart' if engine=='hpe_exclusive' else 'DBStartSimple'))


@mcp.tool
async def prepare_container_slitting(container_name:str,container_instance_id:str,to_container_name:str,
        expected_qty:Annotated[float,Field(strict=True,gt=0,allow_inf_nan=False)],comments:str='')->str:
    """准备单目标同产品分切。仅在服务端生成的分切量等于期望值且源余额为正时可执行。"""
    return await plans.prepare(dict(locals(),action='slit',service='Slitting'))
