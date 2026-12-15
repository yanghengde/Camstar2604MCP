"""One native multi-container transaction, explicit membership and per-ID evidence."""
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field
from config import CAMSTAR_BASE_URL
from core.modeling_payload import normalize_modeling_payload
from tools import mcp, production_reporting as p, container_lifecycle as lifecycle, quality as q
from tools.component_corrections import native_contract
from tools.component_issue_plans import ensure_no_unresolved_material
from tools.component_issue_receipts import number
from tools.container_changes import check_row, native, text, name_rows
from tools.modeling_details import raw_json
from tools.process_context import ReadContext
from tools.quality_plans import wire_matches
from tools.shopfloor_relocation import prepare, resolve

SERVICES = {'rename':'RenameContainers', 'hold':'Holds', 'release':'Releases', 'close':'Closes', 'reopen':'Opens', 'ship':'Ships', 'nonstandard_move':'MoveNonStds'}
SINGLE = {'DBRenameContainers':'ContainerRename', 'RenameContainers':'ContainerRename', 'Holds':'Hold', 'Releases':'Release', 'Closes':'Close', 'Opens':'Open', 'Ships':'Ship', 'MoveNonStds':'MoveNonStd'}
REASONS = {'hold':('HoldReasons','holdReason'), 'release':('ReleaseReasons','releaseReason'),
           'reopen':('ChangeStatusReasons','changeStatusReason'),
           'close':('ChangeStatusReasons','changeStatusReason')}


class Member(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    name: str
    instance_id: str


def references(items):
    if not isinstance(items,list) or not 2 <= len(items) <= 8:
        raise ValueError('批量操作须明确列出 2 至 8 个容器。')
    refs = []
    for item in items:
        item = Member.model_validate(item)
        refs.append(dict(name=text(item.name,'容器名'),instanceId=p.identifier(item.instance_id)))
    for key in ('name','instanceId'):
        if len({ref[key].casefold() for ref in refs}) != len(refs):
            raise ValueError('容器名和实例 ID 均不得重复。')
    return refs


async def read_member(ref):
    cid = ref['instanceId']
    row = await lifecycle.persistent_state(cid)
    checks = await p.query_rows('SELECT TOP 2 ContainerId,ChangeCount,HoldReasonId,InQualityControl '
                                f"FROM Container WHERE ContainerId='{cid}'")
    if (len(checks)!=1 or checks[0]['ContainerId']!=cid or row['ContainerId']!=cid
            or row['ContainerName']!=ref['name'] or number(checks[0]['ChangeCount'])!=number(row['ChangeCount'])
            or p.sql_boolean(checks[0]['InQualityControl'],'质量控制')):
        raise ValueError('容器身份或变更次数不一致，或处于质量控制中。')
    return dict(row,HoldReasonId=checks[0]['HoldReasonId'])


async def snapshot(a):
    action = a['action']
    if a['service'] == 'DBRenameContainers':
        from tools.shopfloor_hpe import guard, joined
        if action != 'rename':
            raise ValueError('DBRenameContainers 仅限改名。')
        snap = await snapshot(dict(a, service='RenameContainers'))
        body = snap['body']
        body.pop('renameContainersInfo')
        body.update(isDBTxn=True, containerNamesStr=joined([x['name'] for x in snap['impact']]),
                    newContainerNamesStr=joined([x['new_name'] for x in snap['impact']]))
        await guard(a['service'], body)
        return dict(snap, service=a['service'])
    service = SERVICES[action]
    if service != a['service']:
        raise ValueError('批量动作与服务不匹配。')
    refs = references(a['containers'])
    ctx = ReadContext(48)
    body = dict(containers=refs, comments=p.receipt_comments(a), processIndividualESignatures=True)
    route = [a[k] for k in ('workflow_name','workflow_revision','step_name')]
    if action!='ship' and a.get('shipment_destination') is not None:
        raise ValueError('仅批量发运接受发运目的地。')
    expected_status = 2 if action=='reopen' else 1
    destination = None
    if action!='rename' and a.get('new_names') is not None:
        raise ValueError('仅改名可传 new_names。')
    if action=='rename':
        mapping = a.get('new_names')
        if (not isinstance(mapping,dict) or set(mapping)!={ref['name'] for ref in refs}
                or any(x is not None for x in route) or a['reason_name'] is not None):
            raise ValueError('须按全部原名称精确提供新名称，不接受原因或路线。')
        names = [text(mapping[ref['name']],'新名称') for ref in refs]
        if len({n.casefold() for n in names+list(mapping)})!=2*len(refs):
            raise ValueError('新名称重复、未变化或与原名冲突。')
        body = dict(comments=body['comments'],isDBTxn=False,printLabels=False,printLabelsInSubServices=False,
                    renameContainersInfo=[])
        for ref, new in zip(refs,names):
            if await name_rows(new):
                raise ValueError('新名称已占用。')
            body['renameContainersInfo'].append(dict(container=ref,serviceDetail=dict(container=ref,newName=new)))
    elif action in REASONS:
        if any(x is not None for x in route):
            raise ValueError('仅非标准移站接受路线参数。')
        entity, field = REASONS[action]
        body[field], obj = await resolve(ctx,entity,a['reason_name'])
        if obj.get('IsFrozen') is not False:
            raise ValueError('原因冻结状态不明确。')
        if action=='close':
            body['status']=2
        elif action=='reopen':
            body.update(status=1,includeChildren=False)
            destination = obj
    elif action=='ship':
        if a['reason_name'] is not None or any(x is not None for x in route):
            raise ValueError('批量发运不接受原因或移站路线。')
        body['shipmentDestination'], destination = await resolve(ctx,'ShipmentDestinations',a.get('shipment_destination'))
        if destination.get('IsFrozen') is not False:
            raise ValueError('发运目的地冻结状态不明确。')
        body['containerStatus'] = 3
    elif a['reason_name'] is not None:
        raise ValueError('非标准移站不接受状态原因。')
    rows = {}
    source_factory = None
    for ref in refs:
        cid = ref['instanceId']
        ensure_no_unresolved_material(cid)
        p.ensure_no_unresolved_throughput(cid)
        p.ensure_no_unresolved_quality(cid)
        p.ensure_no_unresolved_collection(cid)
        status, _ = await p.container_state(ref['name'],cid)
        row = await read_member(ref)
        if action=='release':
            if number(row['CurrentHoldCount'])!=1:
                raise ValueError('批量解冻仅支持恰有一条冻结记录的容器。')
            p.identifier(row['HoldReasonId'])
            check_row(dict(row,CurrentHoldCount=0),ref,1)
        else:
            check_row(row,ref,expected_status)
        if action=='ship':
            factory = p.identifier(q.identifier(status['Factory']))
            if source_factory and factory!=source_factory or not p.sql_boolean(row['ProductionComplete'],'生产完成'):
                raise ValueError('批量发运要求同厂且全部容器生产完成。')
            source_factory = factory
            row['SourceFactoryId'] = factory
        if (status['Status']!=expected_status or number(row['Qty'])<=0 or number(status['Qty'])!=number(row['Qty'])
                or row['UOM2Id'] or row['Qty2'] not in (None,'') and number(row['Qty2'])!=0
                or p.identifier(q.identifier(status['Step']))!=row['WorkflowStepId']
                or p.identifier(q.identifier(status['UOM']))!=row['UOMId']):
            raise ValueError('容器状态、步骤、单位或数量不符。')
        if action=='nonstandard_move':
            level = await ctx.resolve('ContainerLevels',status['ContainerLevel'],revisioned=False)
            if (level.get('AllowMove') is not True or p.sql_boolean(row['ProductionComplete'],'完工')
                    or rows and row['WorkflowStepId']!=next(iter(rows.values()))['WorkflowStepId']):
                raise ValueError('移站要求同一源步骤、未完工且层级允许移动。')
        rows[cid] = row
    if action=='nonstandard_move':
        destination = await lifecycle.destination(ctx,*(text(v,'固定版本路线和步骤') for v in route),
                                                  rows[refs[0]['instanceId']]['WorkflowStepId'])
        workflow, step = destination['workflow'], destination['step']
        body.update(toWorkflow=workflow,toStep=dict(name=step['WorkflowStepName'],
                    instanceId=step['WorkflowStepId'],parent={'instanceId':workflow['instanceId']}))
    schema, schemas = await native_contract(service)
    if (set(schema.get('required',[]))-body.keys()
            or normalize_modeling_payload(service,body,schema,schemas,strict=True)!=body):
        raise ValueError('批量服务契约变化。')
    fields = [k[0].upper()+k[1:] for k in body]
    fields.extend(['ProcessESignatures','ESigRequirement','AdditionalESigReqs'])
    params = {'execute':'false','$select':','.join(fields)}
    if action=='rename':
        params['$expand']='RenameContainersInfo($expand=ServiceDetail)'
    data = await native(service,body,params)
    if (not wire_matches(body,data) or not p.sql_boolean(data['ProcessESignatures'],'签名校验')
            or data['ESigRequirement'] is not None or data['AdditionalESigReqs'] not in (None,[])):
        raise ValueError('容器清单、参数或签名预检未通过。')
    impact = [dict(ref,qty=rows[ref['instanceId']]['Qty'],uom_id=rows[ref['instanceId']]['UOMId'],
                   prior_hold_reason_id=rows[ref['instanceId']]['HoldReasonId']) for ref in refs]
    if action=='rename':
        for item in impact:
            item['new_name'] = mapping[item['name']]
            if await name_rows(item['new_name']):
                raise ValueError('批量改名预检期间目标名称被占用。')
    return dict(service=service,action=action,body=body,records=rows,destination=destination,
                receipt_marker=a['_receipt_marker'],impact=impact,created_names=names if action=='rename' else [],
                environment=p.CAMSTAR_SHOPFLOOR_BASE_URL.rstrip('/'),modeling_environment=CAMSTAR_BASE_URL.rstrip('/'),
                query_environment=p.CAMSTAR_QUERY_BASE_URL.rstrip('/'))


async def member_receipt(snap, ref):
    service, body = snap['service'], snap['body']
    cid = p.identifier(ref['instanceId'])
    before = snap['records'][cid]
    marker = q.literal(body['comments'])
    history = await p.query_rows('SELECT TOP 2 HistoryMainlineId,HistoryId,TxnId,ContainerId,ContainerName,Comments,'
        'TxnTypeName,TxnServiceName,TxnParentTypeName,ReversalStatus FROM HistoryMainline '
        f"WHERE ContainerId='{cid}' AND Comments={marker}")
    if len(history)!=1:
        raise ValueError('未找到唯一标记历史。')
    h = history[0]
    single = SINGLE[service]
    target = ref
    if service in ('RenameContainers','DBRenameContainers'):
        target = dict(name=ref['new_name'],instanceId=cid)
        if (await name_rows(target['name']) != [dict(ContainerId=cid,ContainerName=target['name'])]
                or await name_rows(ref['name'])):
            raise ValueError('原名未释放或新名称未唯一绑定原 ID。')
    if (h['ContainerId']!=cid or h['ContainerName'] not in (ref['name'],target['name']) or h['Comments']!=body['comments']
            or number(h['ReversalStatus'])!=1 or not (
                h['TxnTypeName']==service and h['TxnServiceName']==service and not h['TxnParentTypeName']
                or h['TxnTypeName']==single and h['TxnParentTypeName']==service
                and h['TxnServiceName'] in (service,single))):
        raise ValueError('事务类型、父事务或冲销状态不匹配。')
    p.identifier(h['HistoryMainlineId'])
    p.identifier(h['TxnId'])
    row = await read_member(target)
    if service in ('RenameContainers','DBRenameContainers'):
        check_row(row,target,1)
        if any(row[k]!=before[k] for k in ('Qty2','UOM2Id','SpecId')):
            raise ValueError('改名后次计量或工艺发生变化。')
    if (number(row['ChangeCount'])<=number(before['ChangeCount'])
            or number(row['Status'])!={'Closes':2,'Ships':3}.get(service,1)
            or number(row['CurrentHoldCount'])!=(1 if service=='Holds' else 0)
            or service=='Holds' and row['HoldReasonId']!=body['holdReason']['instanceId']
            or row['WorkflowStepId']!=body.get('toStep',{}).get('instanceId',before['WorkflowStepId'])
            or row['UOMId']!=before['UOMId'] or number(row['Qty'])!=number(before['Qty'])):
        raise ValueError('状态、冻结、步骤或余额与计划不匹配。')
    evidence = dict(header=h,row=row)
    if service in ('Opens','Ships'):
        check_row(row,ref,3 if service=='Ships' else 1)
        if row['UOM2Id'] or row['Qty2'] not in (None,'') and number(row['Qty2'])!=0:
            raise ValueError('操作后出现次计量余额。')
    if service=='Ships':
        mid = p.identifier(h['HistoryMainlineId'])
        p.identifier(h['HistoryId'])
        details = await p.query_rows('SELECT TOP 2 MoveHistoryId,HistoryMainlineId,HistoryId,TxnId,ShipmentDestinationId,'
            f"MoveAllQty,Qty,Qty2,UOMId,UOM2Id FROM MoveHistory WHERE HistoryMainlineId='{mid}'")
        if len(details)!=1:
            raise ValueError('发运历史明细未唯一匹配。')
        detail = details[0]
        p.identifier(detail['MoveHistoryId'])
        if (any(detail[k]!=h[k] for k in ('HistoryMainlineId','HistoryId','TxnId'))
                or detail['ShipmentDestinationId']!=body['shipmentDestination']['instanceId']
                or not p.sql_boolean(detail['MoveAllQty'],'全量发运')
                or detail['UOMId']!=before['UOMId'] or number(detail['Qty'])!=number(before['Qty'])
                or detail['UOM2Id'] or detail['Qty2'] not in (None,'') and number(detail['Qty2'])!=0):
            raise ValueError('发运明细身份、目的地或数量不匹配。')
        evidence['move_history'] = detail
    return evidence


async def receipt(snap):
    results=[]
    for ref in (snap['impact'] if snap['service'] in ('RenameContainers','DBRenameContainers') else snap['body']['containers']):
        try:
            evidence = await member_receipt(snap,ref)
            results.append(dict(ref,verified=True,evidence=evidence))
        except (ValueError,KeyError,TypeError,AttributeError,TimeoutError) as exc:
            results.append(dict(ref,verified=False,error=str(exc) or '回读超时'))
    ids = [r['evidence']['header']['HistoryMainlineId'] for r in results if r['verified']]
    if snap['service']=='Ships':
        moves = [r['evidence']['move_history']['MoveHistoryId'] for r in results if r['verified']]
        if len(set(moves))!=len(moves):
            return dict(verified=False,members=results,receipt_marker=snap['receipt_marker'],error='批量发运明细重复。')
    return dict(verified=len(set(ids))==len(results),members=results,receipt_marker=snap['receipt_marker'])


@mcp.tool
async def prepare_container_batch(action:Literal['hold','release','close','nonstandard_move','reopen','ship','rename'],
        containers:Annotated[list[Member],Field(min_length=2,max_length=8)],
        reason_name:str|None=None, workflow_name:str|None=None, workflow_revision:str|None=None,
        step_name:str|None=None, comments:str='',shipment_destination:str|None=None, new_names:dict[str,str]|None=None, engine:Literal['standard','hpe_exclusive']='standard')->str:
    """准备 2 至 8 个独立容器的一次批量冻结、解冻、关闭、重开、发运、改名或非标准移站。逐项填 name 和 instance_id。rename 须用 new_names 将每个原名称映射到新名称。 hpe_exclusive 仅限已取得 MES 独占窗口，禁止并发及自动重试。仅 rename 支持。
    前四项须填原因，重开仅限已关闭容器。发运限同厂已完工容器，须填同一 shipment_destination。移站须指定固定版本路线和步骤。部分结果未核实禁止重发。"""
    try:
        if engine != 'standard' and (engine != 'hpe_exclusive' or action != 'rename'):
            raise ValueError('HPE 批量操作仅限改名。')
        refs = references(containers)
        containers = [dict(name=r['name'],instance_id=r['instanceId']) for r in refs]
        return await prepare(dict(action=action,containers=containers,reason_name=reason_name,
            workflow_name=workflow_name,workflow_revision=workflow_revision,step_name=step_name,
            comments=comments,new_names=new_names,shipment_destination=shipment_destination,service='DBRenameContainers' if engine=='hpe_exclusive' else SERVICES[action]))
    except (ValueError,KeyError,TypeError) as exc:
        return raw_json(dict(executable=False,error=str(exc)))
