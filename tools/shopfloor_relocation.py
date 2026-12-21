"""Whole-container relocation, explicit serialization and single native BatchStart."""
import asyncio
import time
import uuid
from typing import Annotated, Literal

from pydantic import Field
from config import CAMSTAR_BASE_URL
from core.modeling_payload import normalize_modeling_payload
from tools import mcp, production_reporting as p, container_lifecycle as lifecycle, quality as q
from tools.component_corrections import native_contract
from tools.component_defects import identifier
from tools.component_issue_payload import reference
from tools.component_issue_receipts import number
from tools.container_changes import check_row, name_rows, native, text
from tools.modeling_details import raw_json
from tools.process_context import ReadContext
from tools.quality_plans import wire_matches

MOVES = {'transfer':'Transfer', 'transfer_rework':'TransferRework', 'inventory_transfer':'InventoryTransfer'}


async def resolve(ctx, entity, name, revision=None):
    lookup = {'Name':text(name, entity)}
    if revision is not None:
        lookup['Revision'] = text(revision, '固定版本')
    obj = await ctx.resolve(entity, lookup, revisioned=revision is not None)
    if (obj.get('IsFrozen') is True or obj.get('InstanceLocked') is True
            or revision is not None and obj.get('Status') != 1):
        raise ValueError(entity+' 冻结、锁定或版本未激活。')
    ref = reference(obj, revisioned=revision is not None)
    identifier(ref['instanceId'])
    return ref, obj


async def available(names):
    if len(set(n.casefold() for n in names)) != len(names):
        raise ValueError('子容器名称重复。')
    for name in names:
        if await name_rows(name):
            raise ValueError('容器名称已存在：'+name)


async def batch(ctx, a):
    qty = a['qty']
    if type(qty) not in (int,float) or number(qty) <= 0:
        raise ValueError('批数量须为有限正数。')
    detail = {'containerName':text(a['container_name'],'批名称'), 'autoNumber':False, 'qty':qty}
    await available([detail['containerName']])
    detail['mfgOrder'], order = await resolve(ctx,'MfgOrders',a['mfgorder_name'])
    fields = [('product','Products','product')]
    if a['service']=='BatchStart':
        fields.append(('masterRecipe','MasterRecipes','master_recipe'))
    for field, entity, arg in fields:
        revision = text(a[arg+'_revision'],'版本')
        detail[field], _ = await resolve(ctx,entity,a[arg+'_name'],revision)
    for field, entity, arg in [('level','ContainerLevels','level_name'), ('uom','UOMs','uom_name'),
                               ('owner','Owners','owner_name'), ('startReason','StartReasons','start_reason_name')]:
        detail[field], obj = await resolve(ctx,entity,a[arg])
        if field=='level':
            level = obj
    if reference(order['Product'], revisioned=True) != detail['product']:
        raise ValueError('批产品与工单固定版本不符。')
    if a['service']=='BatchStart' and order.get('MasterRecipe') and reference(order['MasterRecipe'],revisioned=True)!=detail['masterRecipe']:
        raise ValueError('主配方与工单不符。')
    oid = detail['mfgOrder']['instanceId']
    rows = await p.query_rows("SELECT TOP 2 MfgOrderId,MfgOrderName,Qty,QtyStarted,UOMId,ProductionCompleteDateGMT,"
                              f"OrderStatusId FROM MfgOrder WHERE MfgOrderId='{oid}'")
    if (len(rows)!=1 or rows[0]['MfgOrderId']!=oid or rows[0]['MfgOrderName']!=order['Name']
            or rows[0]['ProductionCompleteDateGMT'] or rows[0]['UOMId']!=detail['uom']['instanceId']
            or number(rows[0]['QtyStarted'] or 0)+number(qty)>number(rows[0]['Qty'])):
        raise ValueError('工单身份、未完工状态、单位或剩余数量未通过核对。')
    deps = {'order':rows[0]}
    names = [detail['containerName']]
    if a['service']!='BatchStart':
        from tools.container_extensions import extend_start
        await extend_start(ctx,a,detail,level,deps,names)
    return {'details':detail}, deps, names


async def source(a):
    from tools.component_issue_plans import ensure_no_unresolved_material
    cid = identifier(a['container_instance_id'])
    name = text(a['container_name'],'容器名')
    ensure_no_unresolved_material(cid)
    p.ensure_no_unresolved_throughput(cid)
    p.ensure_no_unresolved_collection(cid)
    p.ensure_no_unresolved_quality(cid)
    status, _ = await p.container_state(name,cid)
    row = await lifecycle.persistent_state(cid)
    target = {'name':name,'instanceId':cid}
    if a.get('service') == 'EmptyCarrier':
        # The binding is verified separately against the entire carrier membership.
        check_row(dict(row,CarrierId=None),target,1)
    else:
        check_row(row,target,1)
    dual = a.get('service')=='SerializeSecondaryQty'
    if dual and (not row['UOM2Id'] or number(row['Qty2'])<=0 or number(status['Qty2'])!=number(row['Qty2'])
                 or identifier(q.identifier(status['UOM2']))!=identifier(row['UOM2Id'])):
        raise ValueError('次数量序列化要求可核实的双单位正余额。')
    if (status['Status']!=1 or number(row['Qty'])<=0 or number(status['Qty'])!=number(row['Qty'])
            or not dual and (row['UOM2Id'] or row['Qty2'] not in (None,'') and number(row['Qty2'])!=0)
            or identifier(q.identifier(status['UOM']))!=identifier(row['UOMId'])
            or identifier(q.identifier(status['Step']))!=identifier(row['WorkflowStepId'])):
        raise ValueError('容器状态、步骤、余额或事务所需单位不匹配。')
    return target, status, row


async def serialize(ctx, a):
    names = a['child_names']
    if not isinstance(names,list) or not 1<=len(names)<=20:
        raise ValueError('须逐一提供 1 到 20 个子容器名。')
    names = [text(n,'子容器名') for n in names]
    target,status,row = await source(a)
    if number(row['Qty2' if a['service']=='SerializeSecondaryQty' else 'Qty'])!=len(names) or p.sql_boolean(row['ProductionComplete'],'生产完成'):
        raise ValueError('仅支持未完工、每个子容器一单位的全量序列化。')
    await available(names)
    level,child = await resolve(ctx,'ContainerLevels',a['child_level_name'])
    product = reference(status['Product'],revisioned=True)
    body = dict(container=target,childQty=1,childUOM=reference(status['UOM']),validateContainerNames=True,
                serviceDetails=[dict(childContainerLevel=level,containerNames=names,product=product)])
    deps = {'row':row}
    if a['service']!='Serialize':
        from tools.container_extensions import serialize_variant
        await serialize_variant(a,body,status,child,deps)
    return body, deps, names


async def relocate(ctx, a):
    from tools.catalog_modeling import _resolve_shipment_location
    target,status,row = await source(a)
    action = a['action']
    if MOVES[action]!=a['service']:
        raise ValueError('转移服务不匹配。')
    factory,_ = await resolve(ctx,'Factories',a['factory_name'])
    location = await _resolve_shipment_location(ctx, {'name':text(a['location_name'],'目标位置')},factory)
    origin = {'factory':identifier(q.identifier(status['Factory'])), 'location':q.identifier(status.get('Location'))}
    if origin['factory']==factory['instanceId'] and origin['location']==location['instanceId']:
        raise ValueError('目标工厂和位置均未变化。')
    body = dict(container=target, toFactory=factory, toLocation=location, moveAllQty=True, close=False)
    route = [a[k] for k in ('workflow_name','workflow_revision','step_name')]
    if action=='inventory_transfer':
        if any(v is not None for v in route):
            raise ValueError('库存转移不接受路线参数。')
    else:
        if p.sql_boolean(row['ProductionComplete'],'生产完成'):
            raise ValueError('生产完成的容器不能跨工艺转移。')
        level = await ctx.resolve('ContainerLevels',status['ContainerLevel'],revisioned=False)
        if level.get('AllowMove') is not True:
            raise ValueError('容器层级不允许移动。')
        dest = await lifecycle.destination(ctx, *(text(x,'目标路线、版本和步骤') for x in route),row['WorkflowStepId'])
        workflow = dest['workflow']
        body.update(toWorkflow=workflow,toStep={'name':dest['step']['WorkflowStepName'],
                    'instanceId':dest['step']['WorkflowStepId'],'parent':{'instanceId':workflow['instanceId']}})
        origin['destination'] = dest
    if action=='transfer_rework':
        body['reworkReason'],_ = await resolve(ctx,'ReworkReasons',a['rework_reason_name'])
    elif a['rework_reason_name'] is not None:
        raise ValueError('仅返工转移可提供返工原因。')
    return body, {'row':row,'origin':origin}, []


async def snapshot(a):
    service = a['service']
    ctx = ReadContext(24)
    builder = batch if service in p.START_SERVICES else serialize if service in p.SERIAL_SERVICES else relocate
    if service=='Slitting':
        from tools.container_extensions import slit
        builder = slit
    if service in p.INVENTORY_SERVICES:
        from tools.shopfloor_inventory import build
        builder = build
    body, deps, names = await builder(ctx,a)
    body['comments'] = p.receipt_comments(a)
    if service in ('DBStart','DBStartSimple'):
        from tools.shopfloor_hpe import start
        start(service, body, names)
    schema, schemas = await native_contract(service)
    normalized = normalize_modeling_payload(service,body,schema,schemas,strict=True)
    if service in p.EXTENDED_SERVICES and normalized!=body:
        raise ValueError('扩展容器事务字段与当前契约不一致。')
    body = normalized
    if service == 'GroupStart' and isinstance(body.get('details', {}).get('childContainers'), list):
        for child in body['details']['childContainers']:
            if isinstance(child, dict):
                child.setdefault('@odata.type', '#shopfloor.UnitStartDetails')
    required = set(schema.get('required',()))
    empty = service in ('EmptyCarrier','EmptyMaterialContainer')
    if empty and schema['properties']['serviceDetails'].get('readOnly') is True:
        required.discard('serviceDetails')
    if required-body.keys():
        raise ValueError('服务存在未提供的必填字段。')
    if service in ('DBStart','DBStartSimple'):
        from tools.shopfloor_hpe import check_tables
        await check_tables(service)
    if service not in p.START_SERVICES:
        fields = [k[0].upper()+k[1:] for k in body]
        params = {'execute':'false','$select':','.join(fields+['ProcessESignatures','ESigRequirement','AdditionalESigReqs'])}
        if service=='Slitting':
            params['$expand']='ToContainerDetails'
        if service in ('SerializePrimaryQty','SerializeSecondaryQty'):
            params['$select'] += ',ChildQty' if service=='SerializePrimaryQty' else ',ChildQty2'
        if service in p.SERIAL_SERVICES or service in p.INVENTORY_SERVICES:
            params['$expand']='ServiceDetails'
        if empty:
            params['$select'] += ',CloseWhenZero'
        if service=='HVComponentIssue':
            params['$expand'] += ',CurrentSetupDetail'
        if service=='HVComponentRemove':
            params['$expand'] += '($expand=RemovalDetail)'
        data = await native(service,body,params)
        if empty:
            # Swagger marks the required collection and closure flag read-only.
            expected = dict(closeWhenZero=True, serviceDetails=[dict(container=body['container'],
                changeQtyType=2, reasonCode=body['lossReason'], recordAllQty=True, adjustThruput=False)])
            if not wire_matches(expected,data):
                raise ValueError('原生服务未生成唯一全量损失明细或未确认归零关闭。')
        if service in ('Slitting','SerializePrimaryQty','SerializeSecondaryQty'):
            from tools.container_extensions import validate_preview
            validate_preview(service,body,data,deps)
        if (not wire_matches(body,data) or not p.sql_boolean(data['ProcessESignatures'],'签名校验')
                or data['ESigRequirement'] is not None or data['AdditionalESigReqs'] not in (None,[])):
            raise ValueError('原生预览未匹配请求或存在签名要求。')
    if names:
        await available(names)
    impact = {'impact':deps['impact']} if 'impact' in deps else {}
    if service in p.INVENTORY_SERVICES:
        impact = {'impact':dict(container_qty=deps['row']['Qty'], uom_id=deps['row']['UOMId'],
                       loss_qty=deps['row']['Qty'] if service.startswith('Empty') else 0,
                       removed_qty=deps.get('candidate',{}).get('qty'))}
    return dict(**impact,service=service,action=a['action'],body=body,container_id=a.get('container_instance_id'),
                environment=p.CAMSTAR_SHOPFLOOR_BASE_URL.rstrip('/'),query_environment=p.CAMSTAR_QUERY_BASE_URL.rstrip('/'),
                modeling_environment=CAMSTAR_BASE_URL.rstrip('/'),receipt_marker=a['_receipt_marker'],
                dependencies=deps,created_names=names)


async def prepare(args):
    try:
        args['_receipt_marker']='MCP-PROD:'+uuid.uuid4().hex
        snap = await asyncio.wait_for(p.checked_snapshot(args),90)
        key, signature = uuid.uuid4().hex,p.digest(snap)
        with p.db_connect() as db:
            db.execute('INSERT INTO plans VALUES (?,?,?,?,?,NULL)',(key,signature,
                       raw_json({'arguments':args,'snapshot':snap}),'ready',time.time()))
        return raw_json(dict(plan_id=key,plan_digest=signature,state='ready',service=snap['service'],
            **({'impact':snap['impact']} if 'impact' in snap else {}),
            request=snap['body'],creation_count=len(snap['created_names']),writes_executed=False,
            execute_tool='execute_production_station_transition',verify_tool='verify_production_transaction',
            preview='static' if snap['service'] in p.START_SERVICES else (
                'RenameContainers execute=false + DB static' if snap['service']=='DBRenameContainers' else 'execute=false')))
    except (ValueError, TypeError, KeyError, AttributeError, TimeoutError, OverflowError) as exc:
        return raw_json({'executable':False,'error':str(exc) or '准备超时。'})


@mcp.tool
async def prepare_container_relocation(action:Literal['transfer','transfer_rework','inventory_transfer'],
        container_name:str,container_instance_id:str,factory_name:str,location_name:str,
        workflow_name:str|None=None,workflow_revision:str|None=None,step_name:str|None=None,
        rework_reason_name:str|None=None,comments:str='')->str:
    """准备独立容器全量转移。生产转移及返工转移须明确目标路线版本和步骤，返工另需原因。库存转移限工厂位置，不发运。"""
    if action not in MOVES:
        return raw_json({'executable':False,'error':'转移动作无效。'})
    return await prepare(dict(locals(),service=MOVES[action]))


@mcp.tool
async def prepare_container_serialization(container_name:str,container_instance_id:str,child_level_name:str,
        child_names:Annotated[list[str],Field(min_length=1,max_length=20)],comments:str='',
        variant:Literal['Serialize','SerializePrimaryQty','SerializeSecondaryQty']='Serialize')->str:
    """准备 Serialize 或主、次数量序列化，全量创建 1 至 20 个显式命名子容器，每个一单位，须逐项确认及回读。"""
    if variant not in p.SERIAL_SERVICES:
        return raw_json({'error':'未知序列化事务。'})
    return await prepare(dict(locals(),action='serialize',service=variant))


@mcp.tool
async def prepare_batch_start(container_name:str,mfgorder_name:str,product_name:str,product_revision:str,
        master_recipe_name:str,master_recipe_revision:str,level_name:str,uom_name:str,owner_name:str,
        start_reason_name:str,qty:Annotated[float,Field(strict=True,gt=0,allow_inf_nan=False)],comments:str='')->str:
    """准备单个显式命名的原生 BatchStart 生产批次，指定主配方和产品固定版本、工单、层级、单位、所有者和开工原因。仅静态检查，不循环创建普通容器。"""
    return await prepare(dict(locals(),action='batch_start',service='BatchStart'))


async def created_id(name):
    rows = await name_rows(name)
    if len(rows)!=1 or rows[0]['ContainerName']!=name:
        raise ValueError('未唯一定位计划中的新名称：'+name)
    return identifier(rows[0]['ContainerId'])


def matches(data, **refs):
    return all(identifier(q.identifier(data.get(field)))==ref['instanceId'] for field,ref in refs.items())


async def receipt(snap,cid,header=None):
    service,body = snap['service'],snap['body']
    if service in p.EXTENDED_SERVICES:
        from tools.container_extensions import receipt as extended_receipt
        return await extended_receipt(snap,cid,header)
    if service=='BatchStart':
        d = body['details']
        current,_ = await p.container_state(d['containerName'],cid)
        if (number(current['Qty'])!=number(d['qty']) or not matches(current,Product=d['product'],
                ContainerLevel=d['level'],MfgOrder=d['mfgOrder'],Owner=d['owner'],UOM=d['uom'])):
            raise ValueError('批次工单、产品、层级、所有者、单位或数量未匹配。')
        return {'created':[{'name':d['containerName'],'instanceId':cid}], 'master_recipe_readback':False}
    before = snap['dependencies']['row']
    row = await lifecycle.persistent_state(cid)
    if (row['ContainerName']!=body['container']['name'] or number(row['Status'])!=1
            or number(row['ChangeCount'])<=number(before['ChangeCount']) or row['UOMId']!=before['UOMId']
            or number(row['Qty'])!=number(before['Qty'])):
        raise ValueError('原容器身份、变更次数、状态或数量不符。')
    if service=='Serialize':
        detail = body['serviceDetails'][0]
        names = detail['containerNames']
        children = await p.query_rows("SELECT TOP 21 ContainerId,ContainerName,Qty,UOMId,ParentContainerId,Status "
                                      f"FROM Container WHERE ParentContainerId='{identifier(cid)}' ORDER BY ContainerId")
        if (len(children)!=len(names) or number(row['ChildCount'])!=len(names)
                or {r['ContainerName'] for r in children}!=set(names)
                or len({identifier(r['ContainerId']) for r in children})!=len(names)):
            raise ValueError('序列化实际子容器集合未匹配，须按原清单逐项核对。')
        for child in children:
            current,_ = await p.container_state(child['ContainerName'],child['ContainerId'])
            if (child['ParentContainerId']!=cid or number(child['Qty'])!=1 or number(child['Status'])!=1
                    or child['UOMId']!=before['UOMId'] or not matches(current,Product=detail['product'],
                        ContainerLevel=detail['childContainerLevel'])):
                raise ValueError('子容器归属、产品、层级、数量或单位不符：'+child['ContainerName'])
        return {'created':children}
    current,_ = await p.container_state(row['ContainerName'],cid)
    step = body['toStep']['instanceId'] if 'toStep' in body else before['WorkflowStepId']
    if (not matches(current,Factory=body['toFactory'],Location=body['toLocation'])
            or row['WorkflowStepId']!=step or identifier(q.identifier(current['Step']))!=step
            or p.sql_boolean(row['InRework'],'返工状态')!=(service=='TransferRework')):
        raise ValueError('工厂、位置、步骤或返工状态未匹配。')
    return {'factory':body['toFactory'],'location':body['toLocation'],'step_id':step,'in_rework':row['InRework']}
