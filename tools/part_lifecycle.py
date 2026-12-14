"""Shopfloor part resources and single-line request fulfilment."""
import re

from core.modeling_payload import normalize_modeling_payload
from tools import resource_operations as r, part_requests as orders
from tools.component_corrections import native_contract
from tools.quality import literal
from tools.quality_plans import wire_matches

SERVICES = {'create':'PartCreate', 'setup':'PartSetup', 'scrap':'PartScrap'}
FULFIL = {'issue':'PartRequestIssue', 'complete':'PartRequestComplete'}


async def by_name(name):
    return await r.query_rows('SELECT TOP 2 ResourceId,ResourceName FROM ResourceDef WHERE ResourceName='+literal(r.name(name)))


async def part_state(name, pid, *, installed_on=None):
    pid = r.identifier(pid)
    obj = await r.ReadContext(2).resolve('Parts',{'InstanceID':pid},revisioned=False)
    if obj['Name']!=r.name(name) or obj['InstanceID']!=pid:
        raise ValueError('实际零件名称或 ID 不符。')
    state = await r.operational(obj)
    r.runtime_allowed(obj,state)
    row = orders.unique(await r.query_rows(
        'SELECT TOP 2 r.ResourceId,r.FactoryId,p.ProductionStatusId,p.ProductId,p.PartQty,p.PartDecommissioned,'
        'p.PartExpiryDate,p.InProcess,p.ChangeCount,p.Availability,p.PhysicalLocationId,p.PhysicalPositionId '
        'FROM ResourceDef r JOIN ProductionStatus p ON r.ProductionStatusId=p.ProductionStatusId '
        f"WHERE r.ResourceId='{pid}' AND p.ResourceId=r.ResourceId"))
    if (row['ResourceId']!=pid or row['ProductionStatusId']!=state['ProductionStatusId']
            or row['ProductId']!=state['ProductId'] or row['ChangeCount']!=state['StatusChangeCount']
            or r.sql_boolean(row['PartDecommissioned'],'停用') or r.sql_boolean(row['InProcess'],'加工')
            or row['PartExpiryDate'] or state['ActiveMfgOrderId'] or state['MfgOrderId']):
        raise ValueError('零件身份、版本、工单或有效期超出支持范围。')
    r.identifier(row['FactoryId'])
    r.identifier(row['ProductId'])
    amount = orders.positive(orders.integer(row['PartQty'],'零件数量'))
    links = await r.query_rows('SELECT TOP 2 ResourceId,PartId,MaterialPartId,PartQty,IsFrozen,ChangeCount '
                               f"FROM A_ResourcePart WHERE PartId='{pid}'")
    if installed_on is None:
        if links:
            raise ValueError('仅支持未挂接设备的独立零件。')
    else:
        link = orders.unique(links)
        if (link['ResourceId']!=installed_on or link['PartId']!=pid or link['MaterialPartId']!=row['ProductId']
                or orders.integer(link['PartQty'],'设备零件数')!=amount or r.sql_boolean(link['IsFrozen'],'关联冻结')):
            raise ValueError('实际设备、零件及数量关联不匹配。')
    return dict(part=dict(name=obj['Name'],instanceId=pid),status=row,resource=state,quantity=amount,links=links)


async def check_reservations(pid, allowed=None):
    rows = await r.query_rows(
        'SELECT TOP 2 l.PartRequestOrderId,l.PartId,o.IsDone FROM A_PartRequestOrderPart l '
        'LEFT JOIN A_PartRequestOrder o ON o.PartRequestOrderId=l.PartRequestOrderId '
        f"WHERE l.PartId='{r.identifier(pid)}' AND (o.IsDone=0 OR o.IsDone IS NULL)")
    if rows and (not allowed or len(rows)!=1 or rows[0]['PartId']!=pid
                 or rows[0]['PartRequestOrderId']!=allowed or r.sql_boolean(rows[0]['IsDone'],'占用申请状态')):
        raise ValueError('零件存在其他未完结申请或占用身份不明。')


async def bound_line(oid):
    return await r.query_rows('SELECT TOP 2 PartRequestOrderPartId,PartRequestOrderId,MaterialPartId,PartId,'
                              'PartQty,IsFrozen,ChangeCount FROM A_PartRequestOrderPart '
                              f"WHERE PartRequestOrderId='{r.identifier(oid)}'")


def check_bound(lines, oid, pid, material, qty):
    line = orders.unique(lines)
    r.identifier(line['PartRequestOrderPartId'])
    if (line['PartRequestOrderId']!=oid or line['PartId']!=pid or line['MaterialPartId']!=material
            or orders.integer(line['PartQty'],'绑定数')!=qty or r.sql_boolean(line['IsFrozen'],'申请实物冻结')):
        raise ValueError('申请绑定实物或数量不匹配。')


async def preview(service,body,before=None):
    schema,schemas = await native_contract(service)
    if (set(schema.get('required',[]))-body.keys()
            or normalize_modeling_payload(service,body,schema,schemas,strict=True)!=body):
        raise ValueError('现场零件服务契约不匹配。')
    fields = [k[0].upper()+k[1:] for k in body if k!='comments']
    fields += ['EmailGroup','DataCollectionDef']
    if service!='PartSetup':
        fields += ['Job','JobOrder','RequestOrderParts','ServiceDetails','RequestOrder']
    if before:
        fields += ['RequestStatus','RequestStatusExpected']
    expand = 'PartDetails' if service=='PartCreate' else 'ServiceDetails' if service!='PartSetup' else None
    echo = await r.guarded_preview(service,body,tuple(dict.fromkeys(fields)),expand=expand)
    if (not wire_matches(body,echo) or any(echo[k] not in (None,[]) for k in
            ('EmailGroup','DataCollectionDef','ESigRequirement','AdditionalESigReqs'))):
        raise ValueError('原生零件预检未核实请求、邮件、签名或采集要求。')
    if service!='PartSetup':
        if echo['Job'] or echo['JobOrder'] or not before and echo['RequestOrder']:
            raise ValueError('不接受隐式关联维修单或申请单。')
        if 'serviceDetails' not in body and echo['ServiceDetails'] not in (None,[]):
            raise ValueError('服务返回未请求的明细。')
        if echo['RequestOrderParts'] not in (None,[]):
            if not before or not before['physical']:
                raise ValueError('原生预检返回意外实物。')
            line = orders.unique(echo['RequestOrderParts'])
            bound = before['physical'][0]
            if (r.ref_id(line['Part'])!=bound['PartId'] or r.ref_id(line['MaterialPart'])!=bound['MaterialPartId']
                    or orders.integer(line['PartQty'],'实物数')!=before['assigned']):
                raise ValueError('原生实物回显不符。')
    if before:
        status = before['order']['RequestStatus']
        allowed = echo['RequestStatusExpected']
        if (echo['RequestStatus']!=status or not isinstance(allowed,str)
                or status not in {x.strip() for x in allowed.split(',')}):
            raise ValueError('当前申请状态未获原生动作许可。')
        for item in echo['ServiceDetails'] or []:
            if (any(item.get(k) for k in ('PartName','PartToReplace','PartToReplaceName','MaintenanceReq','PhysicalLocation','PhysicalPosition'))
                    or any(item.get(k) not in (None,0,'0') for k in ('ScrapQty','PartToReplaceQty','AssignPartQty','RequestPartQty'))):
                raise ValueError('不接受联动报废、替换、保养或位置变更。')
        return dict(echo_verified=True,status=status,allowed=allowed)
    return dict(echo_verified=True)


async def snapshot(args):
    action = args['action']
    fulfil = args['kind']=='part_fulfilment'
    service = (FULFIL if fulfil else SERVICES)[action]
    create = service=='PartCreate'
    pid = args['part_id']
    name = r.name(args['part_name'])
    if create and pid is not None:
        raise ValueError('新建零件不接受已有 ID。')
    if not create:
        pid = r.identifier(pid)
    marker = args['_marker']
    reason = r.text(args['comments'],'备注',180)
    if not re.fullmatch(r'MCP-RES:[0-9a-f]{32}',marker) or action=='scrap' and not reason.strip():
        raise ValueError('事务标记无效或未提供报废原因。')
    qty = orders.positive(args['quantity'])
    deps = []
    product,obj = await r.resolve_ref('Products',r.name(args['material_name']),deps,revision=r.name(args['material_revision']))
    if obj.get('IsFrozen') is not False or obj.get('InstanceLocked') is True:
        raise ValueError('备件产品已冻结或锁定。')
    mid = product['instanceId']
    body = dict(comments=marker+(' '+reason if reason else ''),printLabels=False)
    if service!='PartSetup':
        body.update(autoComplete=False,requireAcknowledgeEmail=False)
    resources = ['resource-name:'+name.casefold()]
    before = device = policy = part = None
    rid = pid
    target = qty
    if create:
        if await by_name(name):
            raise ValueError('零件名称已占用。')
        factory,config = await r.resolve_ref('Factories',r.name(args['factory_name']),deps)
        if config.get('IsFrozen') is not False or config.get('InstanceLocked') is True:
            raise ValueError('工厂不可用。')
        factory_id = factory['instanceId']
        body['partDetails'] = dict(name=name,product=product,partQty=qty,factory=factory)
    else:
        if args.get('factory_name') is not None:
            raise ValueError('已有零件不允许更换工厂。')
        resources.append('resource:'+pid)
        if fulfil:
            rid = r.identifier(args['resource_instance_id'])
            if rid==pid:
                raise ValueError('设备与领用零件不能相同。')
        part = await part_state(name,pid,installed_on=rid if action=='complete' else None)
        factory_id = part['status']['FactoryId']
        if part['status']['ProductId']!=mid:
            raise ValueError('零件对应的产品版本不符。')
        body['resource'] = part['part']
        if action=='setup':
            if qty==part['quantity']:
                raise ValueError('设置数量未变化。')
            body.update(product=product,partQty=qty,updateParams=False,updateTools=False,
                        skipStatusModelVerification=False)
        elif action=='scrap':
            target = part['quantity']-qty
            if target<=0:
                raise ValueError('报废须保留正余额，不执行整件停用。')
            body['scrapQty'] = qty
        else:
            device_obj = await r.read_resource(r.name(args['resource_name']),rid)
            if device_obj['InstanceID']!=rid or device_obj['Name']!=args['resource_name']:
                raise ValueError('目标设备身份不符。')
            device = await r.operational(device_obj)
            r.runtime_allowed(device_obj,device)
            policy = await orders.mail_policy(rid)
            oid = r.identifier(args['request_order_id'])
            before = await orders.read_order(rid,oid,include_physical=True)
            order = before['order']
            if (order['PartRequestOrderName']!=r.name(args['request_order_name']) or order['JobId']
                    or any(r.sql_boolean(order[k],k) for k in ('IsDone','IsFrozen','RequireAcknowledgeEmail'))
                    or r.sql_boolean(before['line']['IsFrozen'],'物料冻结') or policy['FactoryId']!=factory_id
                    or before['line']['MaterialPartId']!=mid
                    or not (qty==before['assigned']==before['requested']==part['quantity'])):
                raise ValueError('仅支持同厂、未结束、无工单及邮件联动的单行全量分配申请。')
            if before['physical'] or action=='complete':
                check_bound(before['physical'],oid,pid,mid,qty)
            resources.extend(['resource:'+rid,'part-order:'+oid])
            body.update(resource=dict(name=device_obj['Name'],instanceId=rid),
                        requestOrder=dict(name=order['PartRequestOrderName'],instanceId=oid),
                        requestType=orders.integer(order['RequestType'],'申请类型'))
            if action=='issue':
                body['serviceDetails']=[dict(part=part['part'],materialPart=product,partQty=qty)]
    if not create:
        await check_reservations(pid,oid if fulfil and before['physical'] else None)
    echo = await preview(service,body,before)
    if create and await by_name(name):
        raise ValueError('预检期间新名称被占用。')
    if fulfil and (await orders.read_order(rid,oid,include_physical=True)!=before or await orders.mail_policy(rid)!=policy):
        raise ValueError('预检期间申请或通知配置变化。')
    if not create:
        await check_reservations(pid,oid if fulfil and before['physical'] else None)
    if not create and await part_state(name,pid,installed_on=rid if action=='complete' else None)!=part:
        raise ValueError('预检期间零件状态变化。')
    return dict(kind=args['kind'],action=action,service=service,name=name,resource_id=rid,part_id=pid,
                resources=resources,dependencies=deps,method='POST',path='/api/'+service,execute_params={'execute':'true'},
                body=body,before=before or part,part_before=part,state_before=device,factory=policy,native_preview=echo,
                expected=dict(part_name=name,material_id=mid,quantity=target,factory_id=factory_id))


async def receipt(snap):
    service,action,body = snap['service'],snap['action'],snap['body']
    expected = snap['expected']
    pid = snap['part_id']
    if action=='create':
        match = orders.unique(await by_name(snap['name']))
        if match['ResourceName']!=snap['name']:
            raise ValueError('新建零件名称不符。')
        pid = r.identifier(match['ResourceId'])
    rid = snap['resource_id'] or pid
    header = orders.unique(await r.history_headers(rid,body['comments'],limit=2))
    mid = r.identifier(header['HistoryMainlineId'])
    txn = r.identifier(header['TxnId'])
    if (header['ResourceId']!=rid or header['Comments']!=body['comments'] or header['TxnTypeName']!=service
            or header['TxnServiceName']!=service or header['TxnParentTypeName']
            or orders.integer(header['ReversalStatus'],'冲销')!=1):
        raise ValueError('设备、服务、标记或冲销不匹配。')
    fulfil = action in FULFIL
    after = await part_state(snap['name'],pid,installed_on=rid if fulfil else None)
    if (after['quantity']!=expected['quantity'] or after['status']['ProductId']!=expected['material_id']
            or after['status']['FactoryId']!=expected['factory_id']):
        raise ValueError('实际产品、工厂或零件数量不符。')
    await check_reservations(pid,body['requestOrder']['instanceId'] if action=='issue' else None)
    evidence = dict(header=header,part=after)
    if action=='setup':
        hist = orders.unique(await r.query_rows(
            'SELECT TOP 2 ResourceStatusHistoryId,HistoryMainlineId,HistoryId,TxnId,ProductId,OldProductId,'
            f"PartQty,OldPartQty FROM ResourceStatusHistory WHERE HistoryMainlineId='{mid}'"))
        r.identifier(hist['ResourceStatusHistoryId'])
        if (hist['OldProductId']!=expected['material_id'] or hist['ProductId']!=expected['material_id']
                or orders.integer(hist['OldPartQty'],'原数量')!=snap['part_before']['quantity']
                or orders.integer(hist['PartQty'],'设置数')!=expected['quantity']):
            raise ValueError('零件设置历史不一致。')
    else:
        hist = orders.unique(await r.query_rows(
            'SELECT TOP 2 PartTxnHistoryId,HistoryMainlineId,HistoryId,TxnId,IntegrationTxnId,RequestOrderId,'
            'RequestOrderName,RequestType,RequestStatus,FromRequestStatus,RequireAcknowledgeEmail,JobId,IsDone,'
            f"PartDecommissioned,ScrapQty FROM A_PartTxnHistory WHERE HistoryMainlineId='{mid}'"))
        tid = r.identifier(hist['PartTxnHistoryId'])
        if hist['JobId'] or r.sql_boolean(hist['PartDecommissioned'],'停用') or r.sql_boolean(hist['RequireAcknowledgeEmail'],'通知'):
            raise ValueError('零件历史包含意外联动。')
        if not fulfil and hist['RequestOrderId']:
            raise ValueError('独立零件事务出现关联申请。')
        if action=='scrap':
            if orders.integer(hist['ScrapQty'],'实际报废数')!=body['scrapQty']:
                raise ValueError('报废数与历史不符。')
        elif hist['ScrapQty'] not in (0,'0',None):
            raise ValueError('历史包含意外报废。')
        if fulfil:
            oid = body['requestOrder']['instanceId']
            current = await orders.read_order(rid,oid,include_physical=True)
            order, prev = current['order'],snap['before']['order']
            if (hist['RequestOrderId']!=oid or hist['RequestOrderName']!=prev['PartRequestOrderName']
                    or order['PartRequestOrderName']!=prev['PartRequestOrderName'] or order['JobId']
                    or hist['FromRequestStatus']!=prev['RequestStatus'] or hist['RequestStatus']!=order['RequestStatus']
                    or any(orders.integer(x['RequestType'],'类型')!=body['requestType']
                           or r.sql_boolean(x['IsDone'],'结束')!=(action=='complete') for x in (hist,order))
                    or r.identifier(hist['IntegrationTxnId'])!=order['LastIntegrationTxnId']
                    or order['LastIntegrationTxnId']==prev['LastIntegrationTxnId']
                    or orders.integer(order['ChangeCount'],'版本')<=orders.integer(prev['ChangeCount'],'原版本')
                    or current['line']['PartRequestOrderMaterialPartId']!=snap['before']['line']['PartRequestOrderMaterialPartId']
                    or current['line']['MaterialPartId']!=expected['material_id']
                    or current['assigned']!=expected['quantity'] or current['requested']!=expected['quantity']):
                raise ValueError('原申请、状态或数量未核实。')
            check_bound(current['physical'],oid,pid,expected['material_id'],expected['quantity'])
            evidence['order'] = current
            if action=='issue':
                detail = orders.unique(await r.query_rows(
                    'SELECT TOP 2 PartTxnHistoryDetailId,PartTxnHistoryId,HistoryId,TxnId,PartId,MaterialPartId,PartQty '
                    f"FROM A_PartTxnHistoryDetail WHERE PartTxnHistoryId='{tid}'"))
                r.identifier(detail['PartTxnHistoryDetailId'])
                if (detail['PartTxnHistoryId']!=tid or detail['TxnId']!=txn or detail['HistoryId']!=header['HistoryId']
                        or detail['PartId']!=pid or detail['MaterialPartId']!=expected['material_id']
                        or orders.integer(detail['PartQty'],'领用数')!=expected['quantity']):
                    raise ValueError('领用实物历史不符。')
                evidence['detail'] = detail
    if any(hist[k]!=r.identifier(header[k]) for k in ('HistoryMainlineId','HistoryId','TxnId')):
        raise ValueError('零件事务历史关联不一致。')
    if action in ('setup','scrap'):
        old = snap['part_before']['status']
        if (orders.integer(after['status']['ChangeCount'],'版本')<=orders.integer(old['ChangeCount'],'原版本')
                or any(after['status'][k]!=old[k] for k in ('ProductionStatusId','Availability','PhysicalLocationId','PhysicalPositionId'))):
            raise ValueError('零件版本、可用性或位置变化不符。')
    evidence['history'] = hist
    return dict(verified_success=True,transaction_id=txn,action=action,part_id=pid,quantity=after['quantity'],
                verification_basis='native_part_history_and_balance',evidence=evidence)
