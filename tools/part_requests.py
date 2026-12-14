"""Single material-line spare part requests on the shared resource plan ledger."""
import re

from core.modeling_payload import normalize_modeling_payload
from tools import resource_operations as r
from tools.component_corrections import native_contract
from tools.quality_plans import wire_matches

SERVICES = {
    'create': 'PartRequest', 'acknowledge': 'PartRequestAcknowledge',
    'assign': 'PartRequestAssign', 'update': 'PartRequestUpdate',
    'cancel': 'PartRequestCancel', 'cancel_acknowledge': 'PartRequestCancelAcknowledge',
}


def integer(value, label):
    return int(r.sql_number(value, label, integer=True))


def positive(value):
    if type(value) is not int or not 1 <= value <= 2147483647:
        raise ValueError('备件数量必须为正整数。')
    return value


def unique(rows):
    if len(rows) != 1:
        raise ValueError('设备、申请单或原生历史未唯一匹配。')
    return rows[0]


async def read_order(rid, oid, *, include_physical=False):
    rid, oid = r.identifier(rid), r.identifier(oid)
    order = unique(await r.query_rows(
        'SELECT TOP 2 PartRequestOrderId,PartRequestOrderName,ResourceId,RequestStatus,RequestType,'
        'JobId,IsDone,IsFrozen,ChangeCount,LastIntegrationTxnId,RequireAcknowledgeEmail '
        f"FROM A_PartRequestOrder WHERE PartRequestOrderId='{oid}' AND ResourceId='{rid}'"))
    if (order['ResourceId'] != rid or order['PartRequestOrderId'] != oid
            or not r.name(order['PartRequestOrderName']) or not r.name(order['RequestStatus'])):
        raise ValueError('无法核实原申请单及设备。')
    line = unique(await r.query_rows(
        'SELECT TOP 2 PartRequestOrderMaterialPartId,PartRequestOrderId,MaterialPartId,RequestPartQty,'
        'AssignPartQty,IsFrozen,ChangeCount FROM A_PartRequestOrderMaterialPart '
        f"WHERE PartRequestOrderId='{oid}'"))
    if line['PartRequestOrderId'] != oid or not include_physical and await r.query_rows(
            f"SELECT TOP 1 PartRequestOrderPartId FROM A_PartRequestOrderPart WHERE PartRequestOrderId='{oid}'"):
        raise ValueError('仅支持单行物料且未绑定具体零件实例的申请。')
    for key in ('PartRequestOrderMaterialPartId','MaterialPartId'):
        r.identifier(line[key])
    for row in (order, line):
        integer(row['ChangeCount'], '版本')
    qty = positive(integer(line['RequestPartQty'], '申请数'))
    assigned = integer(line['AssignPartQty'], '分配数')
    if not 0 <= assigned <= qty:
        raise ValueError('分配数不在申请范围内。')
    result = dict(order=order, line=line, requested=qty, assigned=assigned)
    if include_physical:
        from tools.part_lifecycle import bound_line
        lines = await bound_line(oid)
        if len(lines)>1 or any(x['PartRequestOrderId']!=oid or x['MaterialPartId']!=line['MaterialPartId'] for x in lines):
            raise ValueError('仅支持原物料对应的一条实物关联。')
        result['physical'] = lines
    return result


async def mail_policy(rid):
    row = unique(await r.query_rows(
        'SELECT TOP 2 r.ResourceId,f.FactoryId,f.ChangeCount,f.PartRequestEmailGroupId '
        f"FROM ResourceDef r JOIN Factory f ON f.FactoryId=r.FactoryId WHERE r.ResourceId='{r.identifier(rid)}'"))
    r.identifier(row['FactoryId'])
    if row['ResourceId'] != rid or row['PartRequestEmailGroupId']:
        raise ValueError('工厂配置了备件邮件通知或设备身份不符，不自动发送。')
    return row


def validate_preview(body, echo, before):
    if any(key not in echo for key in ('ESigRequirement','AdditionalESigReqs')):
        raise ValueError('原生签名要求未完整回显。')
    if not wire_matches(body, echo):
        raise ValueError('原生预检未完整回显设备、申请、数量或控制参数。')
    for key in ('Job','JobOrder','EmailGroup','DataCollectionDef','RequestOrderParts'):
        if echo[key] not in (None, []):
            raise ValueError('原生预检含关联工单、通知、采集或零件实例。')
    if before:
        status = before['order']['RequestStatus']
        expected = echo['RequestStatusExpected']
        if (echo['RequestStatus'] != status or not isinstance(expected, str)
                or status not in {s.strip() for s in expected.split(',')}):
            raise ValueError('申请单状态未获原生动作许可。')
    elif echo.get('RequestOrder'):
        raise ValueError('新建预检返回已有申请引用。')
    details = echo['ServiceDetails']
    if not body.get('serviceDetails') and details not in (None, []):
        raise ValueError('状态操作不得隐式修改明细。')
    for item in details or []:
        if any(item.get(k) for k in ('Part','PartName','PartToReplace','PartToReplaceName','MaintenanceReq',
                                      'PhysicalLocation','PhysicalPosition')):
            raise ValueError('不支持替换、指定实物或保养联动。')
        for key in ('ScrapQty','PartQty','PartToReplaceQty','AssignPartQty','RequestPartQty'):
            if key[0].lower()+key[1:] not in body['serviceDetails'][0] and item.get(key) not in (None,0,'0'):
                raise ValueError('返回了未请求的数量变化。')


async def snapshot(args):
    action = args['action']
    service = SERVICES[action]
    create = action == 'create'
    marker = args['_marker']
    comments = r.text(args['comments'], '申请备注', 180)
    if not re.fullmatch(r'MCP-RES:[0-9a-f]{32}', marker) or action == 'cancel' and not comments.strip():
        raise ValueError('申请标记无效或缺少取消原因。')
    device = await r.read_resource(args['resource_name'], r.identifier(args['resource_instance_id']))
    rid = r.identifier(device['InstanceID'])
    if rid != args['resource_instance_id'] or device['Name'] != r.name(args['resource_name']):
        raise ValueError('目标设备身份不符。')
    state = await r.operational(device)
    r.runtime_allowed(device, state)
    policy = await mail_policy(rid)
    body = dict(resource=dict(name=device['Name'], instanceId=rid), autoComplete=False,
                requireAcknowledgeEmail=False, comments=marker + (' '+comments if comments else ''))
    resources = ['resource:'+rid]
    deps = []
    before = None
    if create:
        if args['request_order_name'] is not None or args['request_order_id'] is not None:
            raise ValueError('新申请使用编号规则，不接受已有申请单。')
        code = args['request_type']
        if type(code) is not int or not 0 <= code <= 2147483647:
            raise ValueError('须明确现场申请类型整数码。')
        rule, obj = await r.resolve_ref('NumberingRules', r.name(args['numbering_rule_name']), deps)
        if obj.get('IsFrozen') is not False or obj.get('InstanceLocked') is True:
            raise ValueError('编号规则不可用。')
        body.update(numbering_Rule=rule, requestType=code)
        resources.append('part-numbering:'+rule['instanceId'])
        assigned = 0
    else:
        if args['request_type'] is not None or args['numbering_rule_name'] is not None:
            raise ValueError('已有申请沿用原类型和编号。')
        oid = r.identifier(args['request_order_id'])
        before = await read_order(rid, oid)
        order = before['order']
        if (order['PartRequestOrderName'] != r.name(args['request_order_name']) or order['JobId']
                or any(r.sql_boolean(order[k],k) for k in ('IsDone','IsFrozen','RequireAcknowledgeEmail'))
                or r.sql_boolean(before['line']['IsFrozen'],'明细冻结')):
            raise ValueError('申请单不匹配、已结束、冻结、关联维修单或需发送邮件。')
        resources.append('part-order:'+oid)
        body.update(requestOrder=dict(name=order['PartRequestOrderName'],instanceId=oid),
                    requestType=integer(order['RequestType'],'申请类型'))
        qty, assigned = before['requested'], before['assigned']
        if assigned:
            raise ValueError('已分配备件，须先核实实物与库存。')
    if action in ('create','update','assign'):
        material, obj = await r.resolve_ref('Products', r.name(args['material_name']), deps,
                                            revision=r.name(args['material_revision']))
        if (obj.get('IsFrozen') is not False or obj.get('InstanceLocked') is True
                or before and material['instanceId'] != before['line']['MaterialPartId']):
            raise ValueError('备件物料被冻结、锁定或与原申请版本不同。')
        detail = dict(materialPart=material)
        amount = positive(args['quantity'])
        if action == 'assign':
            if amount > qty:
                raise ValueError('分配数不可超过原申请数。')
            detail['assignPartQty'] = assigned = amount
        else:
            if before and amount == qty:
                raise ValueError('申请数量没有变化。')
            detail['requestPartQty'] = qty = amount
        body['serviceDetails'] = [detail]
    elif any(args[k] is not None for k in ('material_name','material_revision','quantity')):
        raise ValueError('确认和取消不接受物料或数量。')
    schema, schemas = await native_contract(service)
    if (set(schema.get('required', []))-body.keys()
            or normalize_modeling_payload(service,body,schema,schemas,strict=True) != body):
        raise ValueError('备件事务请求契约变化。')
    fields = ('Resource','RequestOrder','RequestStatus','RequestStatusExpected','RequestType','AutoComplete',
              'RequireAcknowledgeEmail','ServiceDetails','Job','JobOrder','EmailGroup','DataCollectionDef','RequestOrderParts')
    if create:
        fields += ('Numbering_Rule',)
    echo = await r.guarded_preview(service, body, fields, expand='ServiceDetails')
    validate_preview(body, echo, before)
    if before and await read_order(rid,oid) != before:
        raise ValueError('原生预检期间申请单或明细有变化。')
    if await mail_policy(rid) != policy:
        raise ValueError('原生预检期间工厂通知配置变化。')
    material_id = before['line']['MaterialPartId'] if before else material['instanceId']
    return dict(kind='part_request', action=action, service=service, name=device['Name'], resource_id=rid,
                resources=resources, dependencies=deps, method='POST', path='/api/'+service,
                execute_params={'execute':'true'}, body=body, before=before, state_before=state,
                factory=policy, native_preview={k:echo[k] for k in ('RequestStatus','RequestStatusExpected')},
                expected=dict(material_id=material_id, requested=qty, assigned=assigned, auto_complete=False))


async def receipt(snap):
    rid = r.identifier(snap['resource_id'])
    body, service, before = snap['body'], snap['service'], snap['before']
    header = unique(await r.history_headers(rid, body['comments'], limit=2))
    mid = r.identifier(header['HistoryMainlineId'])
    txn = r.identifier(header['TxnId'])
    hid = r.identifier(header['HistoryId'])
    if (header['ResourceId'] != rid or header['Comments'] != body['comments']
            or header['TxnServiceName'] != service or header['TxnTypeName'] != service
            or header.get('TxnParentTypeName') or integer(header['ReversalStatus'],'冲销') != 1):
        raise ValueError('原生事务标记、设备、服务或冲销状态不符。')
    hist = unique(await r.query_rows(
        'SELECT TOP 2 PartTxnHistoryId,HistoryMainlineId,HistoryId,TxnId,IntegrationTxnId,RequestOrderId,'
        'RequestOrderName,RequestType,RequestStatus,FromRequestStatus,RequireAcknowledgeEmail,JobId,IsDone '
        f"FROM A_PartTxnHistory WHERE HistoryMainlineId='{mid}'"))
    oid = r.identifier(hist['RequestOrderId'])
    integration = r.identifier(hist['IntegrationTxnId'])
    r.identifier(hist['PartTxnHistoryId'])
    after = await read_order(rid,oid)
    order, line, expected = after['order'], after['line'], snap['expected']
    if (hist['HistoryMainlineId'] != mid or hist['HistoryId'] != hid or hist['TxnId'] != txn
            or hist['RequestOrderName'] != order['PartRequestOrderName']
            or hist['RequestStatus'] != order['RequestStatus'] or order['LastIntegrationTxnId'] != integration
            or any(x['JobId'] or r.sql_boolean(x['RequireAcknowledgeEmail'],'邮件')
                   or integer(x['RequestType'],'申请类型') != body['requestType'] for x in (hist,order))
            or r.sql_boolean(hist['IsDone'],'历史结束') != r.sql_boolean(order['IsDone'],'申请结束')
            or line['MaterialPartId'] != expected['material_id'] or after['requested'] != expected['requested']
            or after['assigned'] != expected['assigned']):
        raise ValueError('申请历史、当前物料、数量或状态不一致。')
    if before:
        prev = before['order']
        if (oid != prev['PartRequestOrderId'] or order['PartRequestOrderName'] != prev['PartRequestOrderName']
                or hist['FromRequestStatus'] != prev['RequestStatus']
                or integer(order['ChangeCount'],'版本') <= integer(prev['ChangeCount'],'原版本')
                or integration == prev['LastIntegrationTxnId']
                or line['PartRequestOrderMaterialPartId'] != before['line']['PartRequestOrderMaterialPartId']):
            raise ValueError('未确认原申请单及明细的连续变更。')
        if snap['action'] in ('acknowledge','cancel','cancel_acknowledge') and (
                order['RequestStatus'] == prev['RequestStatus'] and not r.sql_boolean(order['IsDone'],'结束')):
            raise ValueError('未核实申请状态推进。')
    elif hist['FromRequestStatus']:
        raise ValueError('新建事务带原申请状态。')
    if snap['action'] in ('assign','update') and (
            integer(line['ChangeCount'],'明细版本') <= integer(before['line']['ChangeCount'],'原明细版本')):
        raise ValueError('申请明细版本未推进。')
    if snap['action'] not in ('cancel','cancel_acknowledge') and r.sql_boolean(order['IsDone'],'结束'):
        raise ValueError('申请被意外完结。')
    return dict(verified_success=True, action=snap['action'], transaction_id=txn, request_order_id=oid,
                request_order_name=order['PartRequestOrderName'], request_status=order['RequestStatus'],
                verification_basis='part_transaction_history_and_order', evidence=dict(header=header,history=hist,after=after))
