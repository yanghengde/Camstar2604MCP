"""Electronics Suite Shopfloor context and narrowly scoped production plans."""
import hashlib
import json
import math
import re
import time
import uuid
from functools import lru_cache
from pathlib import Path

import httpx

from core.http_client import build_url, get_client, get_headers
from core.electronics_services import (Service, EXECUTABLE, FIELDS, EXTENDED, GUIDANCE,
                                       InventoryService, INVENTORY, INVENTORY_FIELDS,
                                       OperationsService, OPERATIONS, OPERATIONS_FIELDS)
from tools import shopfloor_events
from tools import electronics_inventory as inventory, electronics_operations as operations
from tools import electronics_extension as extension, mcp, production_reporting as p
from tools.modeling_details import raw_json
from tools.shopfloor_request import candidates, check_draft

@lru_cache(maxsize=1)
def catalog():
    return json.loads((Path(__file__).resolve().parents[1] / 'docs/es-03-contract.json').read_bytes())


@lru_cache(maxsize=1)
def supplement():
    return json.loads((Path(__file__).resolve().parents[1] / 'docs/shopfloor-supplement-contract.json').read_bytes())


def reject_secrets(value):
    if isinstance(value, list):
        for item in value:
            reject_secrets(item)
    elif isinstance(value, dict):
        for key, item in value.items():
            if re.search('password|credential|signature|token|passwd', key, re.I):
                raise ValueError('草稿不能提供口令、签名或令牌。')
            reject_secrets(item)


async def context(service, concrete, txn_id, live, fields, draft, include, container_id, offset, inputs, offline):
    from tools.shopfloor_transactions import describe_contract, put_contract, root_approval_contract
    saved = catalog() if service.startswith('ES_') else supplement()
    if service not in saved['digests'] or concrete is not None or txn_id is not None or container_id is not None or inputs is not None:
        raise ValueError('请指定已审核的 Shopfloor 服务。该入口不支持子类、原事务或额外的候选上下文。')
    if offline and (live or include) or offset and not include:
        raise ValueError('离线模式不能查询现场，分页须启用候选查询。')
    if fields is not None and (not 1 <= len(fields) <= 20 or
            any(not re.fullmatch(r'[A-Za-z_]\w{0,95}', k) for k in fields)):
        raise ValueError('请提供 1 至 20 个根字段名。')
    reject_secrets(draft)
    selection = saved['selections'].get(service)
    result = dict(requested=service, submitted=False, ready_for_execution=False,
                  selection_field=selection[0] if selection else None,
                  route=dict(service=service, primary_bound=service in p.ELECTRONICS,
                             tools=['prepare_electronics_transaction', 'execute_production_station_transition',
                                    'verify_production_transaction'] if service in p.ELECTRONICS else []))
    result['keyed_put'] = put_contract(service)
    if root_info := root_approval_contract(service):
        result['root_approval'] = root_info
    result['form_actions'] = shopfloor_events.INDEX.get(service, {}).get('actions', [])
    models = saved['models']
    if live or include or draft is not None and not offline:
        url = build_url('/swagger/' + service + '/swagger.json', p.CAMSTAR_SHOPFLOOR_BASE_URL)
        try:
            response = await get_client().get(url, headers=get_headers(), follow_redirects=False, timeout=180)
            response.raise_for_status()
        except httpx.HTTPError:
            raise ValueError('现场契约不可用，可指定 offline=true 检查本地草稿。') from None
        if hashlib.sha256(response.content).hexdigest() != saved['digests'][service]:
            raise ValueError('现场 Swagger 已变化，须重新审核。')
        doc = response.json()
        models = doc['components']['schemas']
        if include:
            if not selection:
                raise ValueError('没有已审核的候选字段。')
            result['selection'] = await candidates(service, doc, offset=offset, selection=selection)
    if service in OPERATIONS:
        result.update(plan_fields=OPERATIONS_FIELDS[service].split(),
                      detail_fields=operations.DETAILS.get(service,'').split(),
                      limitation=operations.LIMITS[service])
    elif service in p.ELECTRONICS:
        result['plan_fields'] = (INVENTORY_FIELDS if service in INVENTORY else FIELDS)[service].split()
    if service in GUIDANCE:
        note, targets = GUIDANCE[service]
        result.update(limitation=note, concrete_services=list(targets))
    if service in EXTENDED:
        result.update(detail_fields=extension.DETAILS.get(service, '').split(),
                      limitation=extension.LIMITS.get(service, '仅固定字段，须逐容器核对状态。'))
    result['contract'] = describe_contract(service, service, models, fields or [], draft)
    result['contract'].update(source='snapshot' if models is saved['models'] else 'live',
                              swagger_sha256=saved['digests'][service])
    return result

REFERENCES = dict(resource='Resources', product='Products', workflow='Workflows', level='ContainerLevels',
                  owner='Owners', startReason='StartReasons', mfgOrder='MfgOrders')


def exact(obj, keys):
    if not isinstance(obj, dict) or set(obj) != set(keys.split()) or any(
            v is None or isinstance(v, str) and (not v.strip() or v != v.strip()) for v in obj.values()):
        raise ValueError('须完整提供以下字段且不含额外字段：' + keys)


def positive(value):
    if type(value) not in (float, int) or not math.isfinite(value) or value <= 0:
        raise ValueError('数量必须是有限正数。')


def validate(service, body):
    if service in OPERATIONS:
        check_draft(service, body, supplement()['models'])
        return operations.validate(service, body)
    if service in INVENTORY:
        check_draft(service, body, supplement()['models'])
        return inventory.validate(service, body)
    if service not in EXECUTABLE:
        raise ValueError('未开放此交易。')
    exact(body, FIELDS[service])
    models = catalog()['models']
    check_draft(service, body, models)
    if service in EXTENDED:
        return extension.validate(service, body)
    containers = []
    names = []
    if 'container' in body:
        containers.append(body['container'])
    if service == 'ES_PanelPCBStart':
        names.append(body['containerName'])
        numbers = set()
        for row in body['eS_SerialNumbers']:
            exact(row, 'eS_PCBNumber eS_PanelSerialNumber eS_PCBSerialNumber')
            if row['eS_PanelSerialNumber'] != names[0] or row['eS_PCBNumber'] in numbers or row['eS_PCBNumber'] < 0:
                raise ValueError('拼板序列号不符或板位重复、无效。')
            numbers.add(row['eS_PCBNumber'])
            names.append(row['eS_PCBSerialNumber'])
        if not numbers or body['qty'] != len(numbers) or len(set(n.casefold() for n in names)) != len(names):
            raise ValueError('单拼板数量须与唯一 PCB 序列号清单一致。')
    if service == 'ES_ComponentIssue':
        containers = body['containers']
        if not containers or body['processMaterialConsumption'] is not True:
            raise ValueError('必须明确待投料容器和物料消耗标志。')
    if service == 'ES_Move' and body['eS_PerformMove'] is not True:
        raise ValueError('仅支持明确执行普通电子过站。')
    if service == 'ES_CompleteFAI':
        positive(body['componentInspected'])
    for row in body.get('serviceDetails', []):
        if service == 'ES_MultiContainerDefect':
            exact(row, 'container defectDetails')
            containers.append(row['container'])
            if not row['defectDetails']:
                raise ValueError('缺陷明细不能为空。')
            for defect in row['defectDetails']:
                exact(defect, 'reasonCode')
                exact(defect['reasonCode'], 'name')
        else:
            qty = 'qtyRequested' if service == 'ES_MaterialRequest' else 'qtyRequired'
            exact(row, 'product ' + qty)
            positive(row[qty])
    for ref in containers:
        exact(ref, 'name instanceId')
    if len({ref['instanceId'].lower() for ref in containers}) != len(containers):
        raise ValueError('容器重复。')
    return containers, names


async def snapshot(args):
    from tools.shopfloor_relocation import resolve, available
    from tools.component_issue_plans import ensure_no_unresolved_material
    from tools.container_lifecycle import persistent_state
    service, body = args['service'], args['fields']
    containers, names = validate(service, body)
    ctx = p.ReadContext(250)
    refs, states = {}, {}
    mapping = dict(REFERENCES, uom='UOMs', eS_Product='Products', eS_MACAddressPool='ES_AddressPools')
    if service == operations.review.DETACH:
        # The resource must be a Feeder. Resolve against the narrower entity in preflight.
        mapping.pop('resource')
    if service in (operations.REQUEST, operations.RECEIVE):
        mapping.update(isMaterialQueue='isMaterialQueues', isUOM='UOMs')
    for entry in [body, *body.get('serviceDetails', []), *body.get('eS_ParentIssueActualDetails', [])]:
        for field in mapping.keys() & entry.keys():
            ref = entry[field]
            versioned = field in ('product', 'workflow', 'eS_Product')
            exact(ref, 'name revision' if versioned else 'name')
            resolved, row = await resolve(ctx, mapping[field], ref['name'], ref.get('revision'))
            refs[field + ':' + p.digest(ref)] = resolved
            if field == 'mfgOrder' and any((row.get('Product') or {}).get(k.title()) != v
                                           for k, v in body['product'].items()):
                raise ValueError('工单产品版本不匹配。')
    for ref in containers:
        cid = p.identifier(ref['instanceId'])
        ensure_no_unresolved_material(cid)
        p.ensure_no_unresolved_throughput(cid)
        p.ensure_no_unresolved_collection(cid)
        p.ensure_no_unresolved_quality(cid)
        row = await persistent_state(cid)
        if (row['ContainerName'] != ref['name'] or p.sql_number(row['Status'], '状态') != 1
                or p.sql_number(row['CurrentHoldCount'], '冻结数') != 0):
            raise ValueError('容器名称、活动状态或冻结状态不符合交易条件。')
        state, _ = await p.container_state(ref['name'], cid)
        states[cid] = {k: state.get(k) for k in ('Container','Qty','Step','Product','MfgOrder','Status','Resource')}
        states[cid]['persistent'] = row
    if names:
        await available(names)
    participants = set(states) | {p.digest(['name', n.casefold()])[:16] for n in names}
    for key, ref in refs.items():
        if key.startswith('mfgOrder:'):
            participants.add(p.digest(['order', ref['instanceId'].casefold()])[:16])
        if key.startswith('resource:'):
            participants.add(ref['instanceId'])
    extra = {}
    if service in EXTENDED:
        extra['dependencies'] = await extension.preflight(service, body, refs, states, participants)
    if service in INVENTORY:
        extra['dependencies'] = await inventory.preflight(service, body, participants)
    if service in OPERATIONS:
        extra['dependencies'] = await operations.preflight(service, body, refs, participants)
    if not participants:
        raise ValueError('未绑定交易目标。')
    wire = dict(body, comments=p.receipt_comments(args))
    saved = supplement() if service in INVENTORY or service in OPERATIONS else catalog()
    if service in OPERATIONS:
        wire = operations.bind(service, wire, extra['dependencies'])
    if service in INVENTORY:
        for field, ident in extra['dependencies']['targets'].items():
            wire[field] = dict(body[field], instanceId=ident)
    check_draft(service, wire, saved['models'])
    return dict(service=service, body=wire, receipt_marker=args['_receipt_marker'], states=states,
                container_id=next(iter(states)) if service in INVENTORY else sorted(participants)[0],
                participants=sorted(participants), references=refs,
                environment=p.CAMSTAR_SHOPFLOOR_BASE_URL.rstrip('/'), query_environment=p.CAMSTAR_QUERY_BASE_URL.rstrip('/'),
                swagger_sha256=saved['digests'][service], **extra)


@mcp.tool
async def prepare_electronics_transaction(service: Service | InventoryService | OperationsService, fields: dict, comments: str = '') -> str:
    """按固定字段准备供料器解绑、库位释放、排程启动、电子缺陷登记/备注修改/删除、产品转换、空闲载具设置清除、单容器组件局部卸载、首次产线分配、缺陷重开、单行物料申请接受、排程备注和顺序互换、队列补料申请与收料、无换料缺陷维修、单容器供料器绑定、库存库位移除或转移、物料队列装卸、开工、投料、换料、收料、测试绑定、地址、指令、流转或质量交易。先查 get_shopfloor_transaction_context 的 plan_fields。
    展示完整计划，确认后用 execute_production_station_transition 单次提交，结果未知禁止重发。"""
    try:
        args = dict(service=service, fields=fields, comments=comments, _receipt_marker='MCP-PROD:' + uuid.uuid4().hex)
        snap = await snapshot(args)
        key, signature = uuid.uuid4().hex, p.digest(snap)
        with p.db_connect() as db:
            db.execute('INSERT INTO plans VALUES (?,?,?,?,?,NULL)',
                       (key, signature, raw_json(dict(arguments=args, snapshot=snap)), 'ready', time.time()))
        return raw_json(dict(plan_id=key, plan_digest=signature, service=service, request=snap['body'],
                             state='ready', writes_executed=False, expires_in_seconds=p.TTL,
                             native_validation_verified=False,
                             **({'targets_before': snap['dependencies']} if service in OPERATIONS else {})))
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError, TimeoutError) as exc:
        return raw_json(dict(submitted=False, error=str(exc)))


async def receipt(snap):
    """Attribute only committed root history, never infer component quantities or yield."""
    marker = snap['receipt_marker']
    if not re.fullmatch(r'MCP-PROD:[0-9a-f]{32}', marker):
        raise ValueError('缺少交易标记。')
    rows = await p.query_rows(
        'SELECT TOP 101 HistoryMainlineId,TxnId,ContainerId,ResourceId,TxnTypeName,TxnServiceName,'
        'TxnParentTypeName,ReversalStatus,Comments,isFailed FROM HistoryMainline '
        f"WHERE Comments LIKE N'{marker}%' ORDER BY HistoryMainlineId")
    roots = [row for row in rows if not row.get('TxnParentTypeName')]
    if not roots or len(rows) > 100 or len({p.identifier(r['TxnId']) for r in roots}) != 1:
        raise ValueError('未找到唯一事务，须人工核对原始历史。')
    for row in roots:
        p.identifier(row['HistoryMainlineId'])
        if (row['TxnTypeName'] != snap['service'] or row['TxnServiceName'] != snap['service']
                or row['Comments'] != snap['body']['comments']
                or p.sql_boolean(row['isFailed'], '失败标志')
                or p.sql_number(row['ReversalStatus'], '冲销状态', integer=True) != 1):
            raise ValueError('历史标记、服务或提交状态不符。')
    if snap['service'] in OPERATIONS:
        return await operations.receipt(snap, roots)
    if snap['service'] in INVENTORY:
        if len(roots) != 1 or roots[0].get('ContainerId') not in snap['states']:
            raise ValueError('历史容器与计划不一致。')
        return await inventory.receipt(snap, roots)
    expected = set(snap['states'])
    if snap['service'] == 'ES_PanelPCBStart':
        from tools.shopfloor_relocation import created_id
        expected.add(await created_id(snap['body']['containerName']))
    if snap['service'] == 'ES_BulkStart':
        from tools.shopfloor_relocation import created_id
        for name in snap['body']['eS_SerialNumbers']:
            expected.add(await created_id(name))
    if snap['service'] == 'ES_ParentChildIssue':
        expected = {snap['body']['container']['instanceId']}
    if expected and expected != {r['ContainerId'] for r in roots}:
        raise ValueError('主历史未覆盖计划容器。')
    for key, ref in snap['references'].items():
        if key.startswith('resource:') and any(r['ResourceId'] != ref['instanceId'] for r in roots):
            raise ValueError('主历史资源不匹配。')
    if snap['service'] in EXTENDED:
        return await extension.receipt(snap, roots)
    return dict(verified=True, header=roots, receipt_marker=marker, snapshot_digest=p.digest(snap),
                note='仅核实主事务提交，未逐项验证子板、物料数量或质量结果。')


@mcp.tool
async def inspect_shopfloor_form(service: str, action: shopfloor_events.Action,
                                instance_id: str | None = None, confirm: bool = False) -> str:
    """先查 get_shopfloor_transaction_context 的 form_actions。actions 查询空表动作，signature_requirements 查询空表签名要求，wip_messages/wip_messages_advanced 查询导入导出空表 WIP 消息，load_instance 仅核对服务实例 ID。confirm=true 单次调用，不执行主事务，不证明有权提交。"""
    return raw_json(await shopfloor_events.run(service, action, instance_id, confirm))


@mcp.tool
async def update_shopfloor_instance(service: str, instance_id: str, approved_request: str = 'describe',
                                    confirm: bool = False) -> str:
    """Shopfloor 非抽象服务带键 PUT（按批次审核）。默认只读本地契约摘要，提交须核对现场 Swagger 摘要、单次部署审批摘要及 confirm=true。HTTP 200 仍须独立核实业务结果，禁止重发或切换根 POST。"""
    from tools.shopfloor_keyed import submit
    return raw_json(await submit(service, instance_id, approved_request, confirm))


@mcp.tool
async def execute_approved_shopfloor_transaction(service: str, approved_request: str = 'describe',
                                                 confirm: bool = False) -> str:
    """受限非抽象 Shopfloor 根 POST 审批提交。默认只读本地契约摘要与限制说明，提交须核对现场 Swagger 摘要、单次部署审批摘要及 confirm=true。HTTP 200 仍须独立核实业务结果与事务历史，禁止重发。"""
    from tools.shopfloor_keyed import submit_root
    return raw_json(await submit_root(service, approved_request, confirm))
