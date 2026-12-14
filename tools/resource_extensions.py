"""Shopfloor HV component loading and class-scoped maintenance activation."""
import re

from core.modeling_payload import normalize_modeling_payload
from tools import resource_operations as r
from tools.component_corrections import native_contract
from tools.quality_plans import wire_matches

REQS = {'date':'DateReqs','recurring_date':'RecurringDateReqs','throughput':'ThruputReqs'}
HV = 'HVResourceSetup'
CLASS = 'MaintClassActivation'


def one(rows):
    if len(rows)!=1:
        raise ValueError('设备、配置或事务记录未唯一匹配。')
    return rows[0]


def integer(value):
    return r.sql_number(value,'数量、标识或版本',integer=True)


def label(value):
    value = r.text(value,'组件标识、名称或批号',100)
    if r.name(value)!=value:
        raise ValueError('标识不接受首尾空格。')
    return value


async def reference(entity, name, deps, revision=''):
    ref,obj = await r.resolve_ref(entity,r.name(name),deps,revision)
    if obj.get('IsFrozen') is not False or obj.get('InstanceLocked') is True:
        raise ValueError('引用冻结、锁定或状态不明确。')
    return ref


async def preview(service, body):
    schema, schemas = await native_contract(service)
    if (set(schema.get('required',[]))-body.keys()
            or normalize_modeling_payload(service,body,schema,schemas,strict=True)!=body):
        raise ValueError('现场设备请求契约不匹配。')
    fields = tuple(k[0].upper()+k[1:] for k in body if k!='comments')
    fields += ('DataCollectionDef','EmailGroup')
    if service==HV:
        fields += ('CurrentSetup','ProductChanges')
    data = await r.guarded_preview(service,body,fields,expand='ServiceDetails')
    if (not wire_matches(body,data) or any(data[k] not in (None,[]) for k in
            ('DataCollectionDef','EmailGroup','AdditionalESigReqs','ESigRequirement'))):
        raise ValueError('预检身份、明细、签名、采集或通知要求不符。')
    if service==HV:
        if data['CurrentSetup'] or data['ProductChanges']:
            raise ValueError('不覆盖已有上料配置或联动产品变更。')
    else:
        item = one(data['ServiceDetails'])
        if item.get('Resource') or r.sql_boolean(item['IsBatchProcessing'],'批处理'):
            raise ValueError('预检回显了单设备或批处理目标。')
    return data


async def hv_state(name,rid):
    obj = await r.read_resource(r.name(name),r.identifier(rid))
    if obj['Name']!=name or obj['InstanceID']!=rid:
        raise ValueError('设备名称与实例 ID 不符。')
    state = await r.operational(obj)
    r.runtime_allowed(obj,state)
    config = one(await r.query_rows('SELECT TOP 2 ResourceId,ChangeCount,UseHVTraceability,HVSetupId FROM ResourceDef '
                                    f"WHERE ResourceId='{rid}'"))
    if (state['ResourceId']!=rid or config['ResourceId']!=rid or not r.sql_boolean(config['UseHVTraceability'],'HV追溯')
            or integer(config['ChangeCount'])!=integer(state['ResourceChangeCount'])):
        raise ValueError('设备未启用 HV 追溯或版本不一致。')
    return dict(state=state,config=config)


async def class_scope(cid,req):
    cid,req = r.identifier(cid),r.identifier(req)
    rows = await r.query_rows(
        'SELECT TOP 51 r.ResourceId,r.ResourceName,r.ChangeCount,r.IsFrozen,r.MaintenanceClassId,'
        'r.ParentResourceId,r.ProductionStatusId,(SELECT COUNT(*) FROM ResourceDef c WHERE c.ParentResourceId=r.ResourceId) AS ChildCount,'
        '(SELECT COUNT(*) FROM AssignedMaintReq a WHERE a.ParentId=r.ResourceId '
        f"AND a.MaintenanceReqId='{req}') AS DirectCount FROM ResourceDef r "
        f"WHERE r.MaintenanceClassId='{cid}' ORDER BY r.ResourceId")
    ids = [r.identifier(x['ResourceId']) for x in rows]
    if not 1<=len(ids)<=50 or len(set(ids))!=len(ids):
        raise ValueError('维护类要求 1 至 50 台唯一设备。')
    for row in rows:
        if (row['MaintenanceClassId']!=cid or row['ParentResourceId'] or integer(row['ChildCount'])
                or integer(row['DirectCount']) or r.sql_boolean(row['IsFrozen'],'设备冻结')):
            raise ValueError('维护类包含层级、冻结设备或已有同一要求的直接关联。')
        r.name(row['ResourceName'])
        r.identifier(row['ProductionStatusId'])
        integer(row['ChangeCount'])
    assigned = await r.query_rows(
        'SELECT TOP 2 AssignedMaintReqId,ParentId,MaintenanceReqId,ActivationDateGMT,ChangeCount,IsFrozen '
        f"FROM AssignedMaintReq WHERE ParentId='{cid}' AND MaintenanceReqId='{req}'")
    statuses = []
    if assigned:
        link = one(assigned)
        aid = r.identifier(link['AssignedMaintReqId'])
        if (link['ParentId']!=cid or link['MaintenanceReqId']!=req or not link['ActivationDateGMT']
                or r.sql_boolean(link['IsFrozen'],'维护类关联冻结')):
            raise ValueError('原维护类关联无法确认。')
        statuses = await status_rows(aid)
        if (len(statuses)!=len(ids) or {x['ResourceId'] for x in statuses}!=set(ids)
                or len({r.identifier(x['MaintenanceStatusId']) for x in statuses})!=len(ids)
                or any(x['AssignedMaintReqId']!=aid or x['JobId'] for x in statuses)):
            raise ValueError('维护状态未完整覆盖当前成员或存在关联维修单。')
    return dict(members=rows,resource_ids=ids,assignment=assigned,statuses=statuses,activated=bool(assigned))


async def status_rows(aid):
    return await r.query_rows('SELECT TOP 51 MaintenanceStatusId,AssignedMaintReqId,ResourceId,ChangeCount,JobId '
                              f"FROM MaintenanceStatus WHERE AssignedMaintReqId='{r.identifier(aid)}' ORDER BY ResourceId")


async def resolve_class(args,deps):
    cls = await reference('MaintenanceClasses',args['maintenance_class_name'],deps)
    if cls['instanceId']!=r.identifier(args['maintenance_class_id']):
        raise ValueError('维护类名称和 ID 不匹配。')
    req = await reference(REQS[args['maintenance_req_kind']],args['maintenance_req_name'],deps,
                          r.name(args['maintenance_req_revision']))
    return cls,req,await class_scope(cls['instanceId'],req['instanceId'])


async def snapshot(args):
    marker = args['_marker']
    if not re.fullmatch(r'MCP-RES:[0-9a-f]{32}',marker):
        raise ValueError('事务标记无效。')
    comments = r.text(args['comments'],'备注',180)
    body = dict(comments=marker+(' '+comments if comments else ''),printLabels=False)
    deps = []
    if args['kind']=='hv_setup':
        service = HV
        rid,name = args['resource_instance_id'],args['resource_name']
        before = await hv_state(name,rid)
        if before['config']['HVSetupId']:
            raise ValueError('仅支持首次上料，不覆盖已有配置。')
        numbers = [args[k] for k in ('device_id','mc_id','slot','sub_slot')]
        if any(type(x) is not int or not 0<=x<=2147483647 for x in numbers):
            raise ValueError('设备编号、机台编号和槽位须为非负整数。')
        product = await reference('Products',args['product_name'],deps,r.name(args['product_revision']))
        line = dict(compId=label(args['component_id']),compName=label(args['component_name']),
                    lotNo=label(args['lot_no']),slot=args['slot'],subSlot=args['sub_slot'],product=product)
        body.update(resource=dict(name=name,instanceId=rid),deviceId=args['device_id'],mcId=args['mc_id'],
                    serviceDetails=[line])
        resources = ['resource:'+rid]
        expected = dict(component=line,first_setup=True)
        await preview(service,body)
        if await hv_state(name,rid)!=before:
            raise ValueError('上料预检期间设备或配置变化。')
    else:
        service = CLASS
        cls,req,before = await resolve_class(args,deps)
        rid,name = None,cls['name']
        target = args['activated']
        ids = args['resource_ids']
        if (type(target) is not bool or target==before['activated'] or not isinstance(ids,list)
                or sorted(r.identifier(x) for x in ids)!=sorted(before['resource_ids'])):
            raise ValueError('启停目标无变化或未明确匹配全部成员 ID。')
        line = dict(maintenanceClass=cls,activated=target,originalActivated=not target,isBatchProcessing=False)
        body.update(maintenanceReq=req,serviceDetails=[line])
        resources = ['maintenance-class:'+cls['instanceId']]+['resource:'+x for x in before['resource_ids']]
        expected = dict(activated=target,resource_ids=before['resource_ids'])
        data = await preview(service,body)
        if integer(one(data['ServiceDetails'])['ResourceCount'])!=len(ids):
            raise ValueError('预检设备总数和原维护类不匹配。')
        if await class_scope(cls['instanceId'],req['instanceId'])!=before:
            raise ValueError('维护类成员或关联在预检期间变化。')
    return dict(kind=args['kind'],action=args['kind'],service=service,name=name,resource_id=rid,
                resources=resources,dependencies=deps,method='POST',path='/api/'+service,
                execute_params={'execute':'true'},body=body,before=before,expected=expected,
                native_preview=dict(echo_verified=True))


async def receipt(snap,outcome):
    body = snap['body']
    line = one(body['serviceDetails'])
    if snap['service']==CLASS:
        reply = outcome.get('response')
        if (not 200<=outcome.get('http_status',0)<300 or not isinstance(reply,dict)
                or any(reply.get(k) for k in ('error','Error','ErrorCode','errors'))
                or not isinstance(reply.get('value'),str)
                or not re.match(r'^(?:Maintenance Class Activation|Maint Class Activation|MaintClassActivation) completed(?: |[.]|$)',reply['value'])):
            raise ValueError('维护类启停缺少原生成功确认，不能仅凭关联状态判断成功。')
        cid,req = line['maintenanceClass']['instanceId'],body['maintenanceReq']['instanceId']
        after = await class_scope(cid,req)
        identity = ('ResourceId','ResourceName','ProductionStatusId')
        if (after['activated']!=line['activated'] or after['resource_ids']!=snap['before']['resource_ids']
                or any(a[k]!=b[k] for a,b in zip(after['members'],snap['before']['members']) for k in identity)):
            raise ValueError('维护类成员或目标激活状态不一致。')
        if not line['activated']:
            aid = one(snap['before']['assignment'])['AssignedMaintReqId']
            if await status_rows(aid):
                raise ValueError('原维护类关联仍存在设备维护状态。')
        return dict(verified_success=True,activated=after['activated'],member_count=len(after['members']),
                    verification_basis='native_ack_and_class_membership',evidence=after)
    rid = r.identifier(snap['resource_id'])
    header = one(await r.history_headers(rid,body['comments'],limit=2))
    mid = r.identifier(header['HistoryMainlineId'])
    if (header['ResourceId']!=rid or header['Comments']!=body['comments'] or header['TxnTypeName']!=HV
            or header['TxnServiceName']!=HV or header['TxnParentTypeName'] or integer(header['ReversalStatus'])!=1):
        raise ValueError('HV 上料历史的设备、服务、标记或冲销状态不符。')
    history = one(await r.query_rows(
        'SELECT TOP 2 HVResourceSetupHistoryId,HistoryMainlineId,HistoryId,TxnId,DeviceId,McId,ResourceId,PriorSetupId '
        f"FROM HVResourceSetupHistory WHERE HistoryMainlineId='{mid}'"))
    setup = r.identifier(history['HVResourceSetupHistoryId'])
    detail = one(await r.query_rows(
        'SELECT TOP 2 HVSetupHistoryDetailId,ParentId,HistoryId,TxnId,CompId,CompName,LotNo,Slot,SubSlot,ProductId '
        f"FROM HVSetupHistoryDetail WHERE ParentId='{setup}'"))
    r.identifier(detail['HVSetupHistoryDetailId'])
    if (history['HistoryMainlineId']!=mid or history['ResourceId']!=rid or history['PriorSetupId']
            or any(history[k]!=r.identifier(header[k]) or detail[k]!=header[k] for k in ('HistoryId','TxnId'))
            or integer(history['DeviceId'])!=body['deviceId'] or integer(history['McId'])!=body['mcId']
            or detail['ParentId']!=setup or detail['ProductId']!=line['product']['instanceId']
            or any(detail[k[0].upper()+k[1:]]!=line[k] for k in ('compId','compName','lotNo'))
            or integer(detail['Slot'])!=line['slot'] or integer(detail['SubSlot'])!=line['subSlot']):
        raise ValueError('HV 上料历史的机台、槽位、批号或产品未匹配。')
    current = await hv_state(snap['name'],rid)
    if current['config']['HVSetupId']!=setup:
        raise ValueError('设备当前配置未指向本次 HV 上料历史。')
    return dict(verified_success=True,hv_setup_id=setup,transaction_id=header['TxnId'],
                verification_basis='hv_setup_history_and_active_pointer',
                evidence=dict(header=header,history=history,detail=detail,current=current))
