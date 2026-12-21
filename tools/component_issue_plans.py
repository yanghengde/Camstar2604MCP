"""Immutable material issue plans with shared participants and audited outcomes."""
import asyncio
import hashlib
import json
import sqlite3
import time
import uuid
import re
from functools import partial
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field

from tools import mcp
from tools.boms import encode
from tools.component_issue import get_component_requirement, get_component_issue_history
from tools.component_issue_payload import (EXTERNAL_SOURCE_TYPES, build_external_issue, build_quantity_issue,
    verify_quantity_echo, preview_params, reference, quantity, quantity_context)
from tools.component_return_balance import demand_return_evidence
from tools.container_inquiry import get_container_details, get_container_history
from tools.modeling_details import raw_json
from core.http_client import request
from core.transfer_attempt_lock import attempt_lock, AttemptBusy
from config import CAMSTAR_SHOPFLOOR_BASE_URL, CAMSTAR_QUERY_BASE_URL


async def bom_parent_allowed(raw_bom_line, parent_id, order_id, product_ref):
    if parent_id == order_id:
        return True
    raw_parent = raw_bom_line.get('Parent') if isinstance(raw_bom_line, dict) else None
    is_product_bom = (
        (isinstance(raw_bom_line, dict) and raw_bom_line.get('CDOTypeName') == 'ProductMaterialListItem')
        or (isinstance(raw_parent, dict) and raw_parent.get('CDOTypeName') == 'BOM')
    )
    if not is_product_bom:
        return False
    pid = (product_ref.get('InstanceId') or product_ref.get('InstanceID')) if isinstance(product_ref, dict) else None
    if not (isinstance(pid, str) and re.fullmatch(r'[0-9a-fA-F]{16}', pid)
            and isinstance(parent_id, str) and re.fullmatch(r'[0-9a-fA-F]{16}', parent_id)):
        return False
    rows = json.loads(await request(
        'POST', '/api/AdHoc', base_url=CAMSTAR_QUERY_BASE_URL,
        body={'queryText': f"SELECT TOP 1 BOMId FROM Product WHERE ProductId='{pid}'"},
        response_formatter=raw_json, retry_read_only=True,
    ))
    return isinstance(rows, list) and len(rows) == 1 and rows[0].get('BOMId') == parent_id

PLAN_DB = Path(__file__).resolve().parents[1]/'data/component_issue_plans.sqlite3'
CONTEXT_FIELDS = ('Container','Product','MfgOrder','Spec','Operation','Step','UOM',
                 'UOM2','Qty','Qty2','Status','InProcess','InRework','LastActivityDate','LastMoveDate','ContainerLevel')
TRANSIENT_FIELDS = ('InstanceID', 'Parent', 'HistoryDetail', 'SmartBarcode', 'DisplayName')
CORRECTION_SERVICES = {'ComponentRemove', 'ComponentReplace'}
DISTRIBUTION_SERVICE = 'ComponentDistribute'


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def db_connect():
    PLAN_DB.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(PLAN_DB)
    db.execute('CREATE TABLE IF NOT EXISTS plans(id TEXT PRIMARY KEY,digest TEXT,payload TEXT,state TEXT,created REAL,outcome TEXT)')
    db.execute('CREATE TABLE IF NOT EXISTS attempts(plan_id TEXT PRIMARY KEY,attempt_id TEXT,started REAL,finished REAL)')
    db.execute('CREATE TABLE IF NOT EXISTS reviews(plan_id TEXT,kind TEXT,record TEXT,PRIMARY KEY(plan_id,kind))')
    db.execute('CREATE TABLE IF NOT EXISTS receipt_checks(id TEXT PRIMARY KEY,plan_id TEXT,record TEXT,created REAL)')
    return db


def issue_mode(snapshot):
    mode = snapshot.get('issue_control', 5)  # Preserve immutable pre-upgrade mode-5 snapshots.
    if type(mode) is not int or mode not in (1, 2, 3, 4, 5):
        raise ValueError('计划追踪模式不支持。')
    return mode


def participants(snapshot):
    """Read every source/target from stored unresolved requests; fail closed."""
    body = snapshot['body']
    references = [body['container']]
    if 'batch' in body:
        references.append(body['batch'])
    for line in body.get('serviceDetails', []):
        if snapshot.get('service') == DISTRIBUTION_SERVICE:
            references.append(line['toContainer'])
        if line.get('issueContainer'):
            references.append(line['issueContainer'])
        references.extend(a['fromContainer'] for a in line.get('actuals', []) if 'fromContainer' in a)
    references.extend(a['fromContainer'] for a in body.get('issueActualDetails', []) if 'fromContainer' in a)
    origin = snapshot.get('original_source') or {}
    references.extend({'instanceId': origin[key]} for key in ('FromContainerId', 'FromBatchId') if origin.get(key))
    identifiers = set()
    for ref in references:
        value = ref['instanceId']
        if not isinstance(value, str) or not re.fullmatch('[0-9a-fA-F]{16}', value):
            raise ValueError('存储计划参与容器身份不完整，不能绕过占用。')
        identifiers.add(value.lower())
    return identifiers


def ensure_no_unresolved_material(container_id):
    if not PLAN_DB.is_file():
        return
    with db_connect() as db:
        rows = db.execute("SELECT payload FROM plans WHERE state IN ('in_flight','unknown')").fetchall()
    for (raw,) in rows:
        other = json.loads(raw)['snapshot']
        if (other['environment'] == CAMSTAR_SHOPFLOOR_BASE_URL.rstrip('/')
                and container_id.casefold() in participants(other)):
            raise ValueError('此容器有未核实的物料事务，先核对原计划。')


def bulk_requirement(snapshot):
    return {'complete': True, 'status': 'matched', 'data': {
        'ParentContainer': snapshot['context']['Container'],
        'ObjectName': (snapshot['arguments']['product_name'] if snapshot.get('substitution')
                       else snapshot['source_context']['Container']['Name']), 'IssueDetails': snapshot['constraints']}}


def bulk_reconstructed(snapshot):
    from tools.component_issue_bulk import build_preview, derived_request, checked_status
    args = snapshot['arguments']
    for key, name_key, id_key in (('context', 'container_name', 'container_instance_id'),
                                   ('source_context', 'source_container_name', 'source_container_instance_id')):
        checked_status({'complete': True, 'data': {'ContainerStatusDetails': snapshot[key]}}, args[name_key], args[id_key])
    body, balance = build_preview(snapshot['context'], snapshot['source_context'], bulk_requirement(snapshot),
                                 snapshot['source_balance'], [], args['qty'], snapshot.get('difference_reason'),
                                 issue_control=issue_mode(snapshot), return_evidence=snapshot.get('return_evidence'),
                                 substitution=snapshot.get('substitution'))
    return derived_request(body), balance


def plan_quantities(snapshot):
    if snapshot.get('service') == DISTRIBUTION_SERVICE:
        return snapshot['overview']
    if snapshot.get('service') in CORRECTION_SERVICES:
        result = {'scope': snapshot['arguments']['action'], 'quantity_this_request': snapshot['arguments']['qty'],
                  **snapshot['balance']}
        if snapshot.get('original_source'):
            result.update(original_source=snapshot['original_source'], destination_specified=False)
        return result
    if issue_mode(snapshot) == 5:
        return quantity_context(snapshot)
    if issue_mode(snapshot) in EXTERNAL_SOURCE_TYPES:
        actual = snapshot['body']['serviceDetails'][0]['actuals'][0]
        remaining = quantity(snapshot['constraints']['NetQtyRequired'])
        requested = quantity(actual['qtyIssued'])
        scope = 'external_source_increment' if snapshot.get('difference_reason') else 'external_source_first_issue'
        return {'scope': scope, 'lot': actual.get('fromLot'),
                'stock_point': actual.get('fromStockPoint'), 'quantity_this_request': str(requested),
                'net_required_before': str(remaining), 'projected_net_required': str(remaining - requested),
                'external_inventory_verified': False, **return_totals(snapshot)}
    body, balance = bulk_reconstructed(snapshot)
    serial = issue_mode(snapshot) == 1
    scope = (('serial_source_post_return' if snapshot.get('return_evidence') else 'serial_source_first_issue') if serial else
             'bulk_source_increment' if snapshot.get('difference_reason') else 'bulk_source_first_issue')
    result = {'scope': scope, 'source': body['serviceDetails'][0]['actuals'][0]['fromContainer'],
            'target': body['container'], 'required': str(quantity(snapshot['constraints']['QtyRequired'])),
            'net_required_before': str(quantity(snapshot['constraints']['NetQtyRequired'])),
            'quantity_this_request': balance['quantity_this_request'],
            'source_available_before': balance['available_observed'],
            'projected_net_required': balance['projected_net_required'], **return_totals(snapshot)}
    if not serial:
        result.update(projected_source_quantity=balance['projected_source_quantity'],
                      note='预测不是库存预留；提交结果须核实同一事务的批量来源历史。')
    return result


def return_totals(snapshot):
    evidence = snapshot.get('return_evidence')
    return {key: evidence[key] for key in ('gross_issued', 'returned', 'net_issued')} if evidence else {}


async def resolve_substitution(name, revision, reason):
    if not any((name, revision, reason)):
        return None
    from tools.component_corrections import reason as resolve_reason
    from tools.process_context import ReadContext
    if not all(isinstance(value, str) and value.strip() for value in (name, revision, reason)):
        raise ValueError('替代料名称、固定版本及替代原因须同时明确。')
    ctx = ReadContext(4)
    product = await ctx.resolve('Products', {'Name': name.strip(), 'Revision': revision.strip()})
    if product.get('Status') != 1 or product.get('IsFrozen') is not False:
        raise ValueError('替代料固定版本须为活动且未冻结。')
    selected = await resolve_reason(ctx, 'SubstitutionReasons', reason)
    return {'product': {key: product.get(key) for key in ('Name', 'Revision', 'InstanceID', 'ChangeCount')},
            'reason': {key: selected.get(key) for key in ('Name', 'InstanceID', 'ChangeCount')}}


def record_substitution(snapshot, substitution):
    if substitution:
        actual = snapshot['body']['serviceDetails'][0]['actuals'][0]
        snapshot['substitution'] = substitution
        snapshot['arguments'].update(substitute_product_name=actual['product']['name'],
            substitute_product_revision=actual['product']['revision'], substitution_reason=actual['substitutionReason']['name'])


async def bulk_preview(container_name, source_container_name, product_name, product_revision, qty,
                       container_instance_id=None, source_container_instance_id=None, issue_difference_reason='',
                       *, issue_control=2, substitute_product_name='', substitute_product_revision='', substitution_reason=''):
    from tools.component_issue_bulk import preview_bulk_component_issue, preview_source_issue
    substitution = await resolve_substitution(substitute_product_name, substitute_product_revision, substitution_reason)
    if issue_control == 2 and not substitution:
        raw = await preview_bulk_component_issue(container_name, source_container_name, product_name, product_revision,
            qty, container_instance_id, source_container_instance_id, verify_serialization=True,
            issue_difference_reason=issue_difference_reason)
    else:
        raw = await preview_source_issue(container_name, source_container_name, product_name, product_revision, qty,
            container_instance_id, source_container_instance_id, True, issue_difference_reason, issue_control, substitution)
    result = json.loads(raw)
    if result.get('requires_difference_reason') and not result.get('difference_reason') and not result.get('error'):
        raise ValueError('请先用 preview_bulk_component_issue 查询差异原因，再指定明确名称。')
    if result.get('source_checks_passed') is not True or result.get('serialization_verified') is not True or result.get('error'):
        raise ValueError(result.get('error') or '来源校验或派生类型回显未通过。')
    body = result['request_preview']; line = body['serviceDetails'][0]; source = line['actuals'][0]['fromContainer']
    snap = {'issue_control': issue_control, 'environment': CAMSTAR_SHOPFLOOR_BASE_URL.rstrip('/'), 'body': body,
            'context': {k: result['target_status']['data']['ContainerStatusDetails'].get(k) for k in CONTEXT_FIELDS},
            'source_context': {k: result['source_status']['data']['ContainerStatusDetails'].get(k) for k in CONTEXT_FIELDS},
            'source_balance': result['source_balance'],
            'constraints': {k: v for k, v in result['requirement']['data']['IssueDetails'].items() if k not in TRANSIENT_FIELDS},
            'arguments': {'container_name': body['container']['name'], 'container_instance_id': body['container']['instanceId'],
                          'source_container_name': source['name'], 'source_container_instance_id': source['instanceId'],
                          'product_name': line['product']['name'], 'product_revision': line['product']['revision'], 'qty': qty}}
    if reason := result.get('difference_reason'):
        snap['difference_reason'] = reason
        snap['arguments']['issue_difference_reason'] = reason['Name']
    if result.get('return_evidence') is not None:
        snap['return_evidence'] = result['return_evidence']
    record_substitution(snap, substitution)
    rebuilt, _ = bulk_reconstructed(snap)
    if (rebuilt != body or body['container']['name'] != container_name.strip() or source['name'] != source_container_name.strip()
            or line['product']['name'] != product_name.strip() or line['product']['revision'] != product_revision.strip()
            or container_instance_id is not None and body['container']['instanceId'] != container_instance_id
            or source_container_instance_id is not None and source['instanceId'] != source_container_instance_id):
        raise ValueError('来源投料请求与双方状态、来源余额或需求不一致。')
    return snap


async def external_preview(container_name, product_name, product_revision, qty, container_instance_id=None,
                           external_lot=None, external_stock_point=None, issue_difference_reason='',
                           substitute_product_name='', substitute_product_revision='', substitution_reason=''):
    from tools.component_issue_bulk import checked_status, verify_echo
    from tools.component_issue_reasons import choose, select_for_request
    if (not all(isinstance(v, str) and v.strip() for v in (container_name, product_name, product_revision))
            or not isinstance(issue_difference_reason, str)):
        raise ValueError('明确容器、产品名称和固定版本必填。')
    mode = 3 if external_lot is not None else 4
    status = json.loads(await get_container_details(container_name, container_instance_id))
    current, target = checked_status(status, container_name.strip(), container_instance_id)
    order = reference(current.get('MfgOrder'))
    reference(current.get('Spec'), revisioned=True)
    reference(current.get('Operation')); reference(current.get('Step'))
    requirement = json.loads(await get_component_requirement(target['name'], product_name.strip(), target['instanceId']))
    evidence = await demand_return_evidence(requirement)
    substitution = await resolve_substitution(substitute_product_name, substitute_product_revision, substitution_reason)
    body = build_external_issue(requirement, qty, mode, external_lot, external_stock_point,
                                selection_only=True, return_evidence=evidence, substitution=substitution)
    line = body['serviceDetails'][0]
    raw_bom_line = requirement['data']['IssueDetails'].get('BOMLineItem')
    if (body['container'] != target or requirement['data'].get('ObjectName') != product_name.strip()
            or line['product']['name'] != product_name.strip() or line['product']['revision'] != product_revision.strip()
            or not await bom_parent_allowed(raw_bom_line, line['bomLineItem']['parent']['instanceId'], order['instanceId'], current.get('Product'))):
        raise ValueError('目标、固定产品版本、匹配来源或工单需求行不一致。')
    reason = None
    if quantity(qty) < quantity(line['qtyRequired']):
        if not issue_difference_reason.strip():
            raise ValueError('请用 get_component_issue_difference_reasons 按同一外部来源核对差异原因。')
        reason = choose(await select_for_request(body), issue_difference_reason.strip())
        body = build_external_issue(requirement, qty, mode, external_lot, external_stock_point, reason,
                                    return_evidence=evidence, substitution=substitution)
    elif issue_difference_reason.strip():
        raise ValueError('完整首次投料无需差异原因。')
    raw = await request('POST', '/api/ComponentIssue', base_url=CAMSTAR_SHOPFLOOR_BASE_URL,
                        body=body, params=preview_params(body), response_formatter=raw_json)
    verify_echo(json.loads(raw.split('Response: ', 1)[-1]), body)
    snapshot = {'issue_control': mode, 'environment': CAMSTAR_SHOPFLOOR_BASE_URL.rstrip('/'), 'body': body,
            'context': {k: current.get(k) for k in CONTEXT_FIELDS},
            'constraints': {k: v for k, v in requirement['data']['IssueDetails'].items() if k not in TRANSIENT_FIELDS},
            'arguments': {'container_name': target['name'], 'container_instance_id': target['instanceId'],
                          'product_name': line['product']['name'], 'product_revision': line['product']['revision'],
                          'qty': qty, 'external_lot': external_lot, 'external_stock_point': external_stock_point}}
    if reason is not None:
        snapshot['difference_reason'] = reason
        snapshot['arguments']['issue_difference_reason'] = reason['Name']
    if evidence is not None:
        snapshot['return_evidence'] = evidence
    record_substitution(snapshot, substitution)
    return snapshot


async def variant_preview(snapshot, variant, batch_name, batch_instance_id):
    from tools import container_lifecycle, production_reporting as production
    from tools.component_corrections import native_contract
    from core.modeling_payload import normalize_modeling_payload
    from tools.quality_plans import wire_matches
    if variant not in ('ComponentIssueR2', 'BatchDispense') or issue_mode(snapshot) != 5:
        raise ValueError('仅支持模式5数量投料。')
    body = snapshot['body']
    params = preview_params(body)
    params['$select'] += ',ProcessESignatures,ESigRequirement,AdditionalESigReqs'
    snapshot['service'] = variant
    snapshot['arguments']['variant'] = variant
    if variant == 'BatchDispense':
        cid = production.identifier(batch_instance_id)
        row = await container_lifecycle.persistent_state(cid)
        if (row['ContainerName'] != batch_name or cid.lower() == body['container']['instanceId'].lower()
                or production.sql_number(row['CDOTypeId'],'类型',integer=True) != 7939
                or production.sql_number(row['Status'],'状态',integer=True) != 1
                or production.sql_number(row['CurrentHoldCount'],'冻结数',integer=True) != 0
                or production.sql_boolean(row['ProductionComplete'],'完工')):
            raise ValueError('须指定独立于目标的有效未完工生产批次。')
        ensure_no_unresolved_material(cid)
        production.ensure_no_unresolved_throughput(cid)
        snapshot['batch_state'] = row
        snapshot['arguments'].update(batch_name=batch_name, batch_instance_id=cid)
        body.update(batch={'name':batch_name,'instanceId':cid})
        params['$select'] += ',Batch,UseMaterialFromBatch'
    schema, schemas = await native_contract(variant)
    if normalize_modeling_payload(variant, body, schema, schemas, strict=True) != body:
        raise ValueError('投料变体契约与原请求不一致。')
    raw = await request('POST','/api/'+variant,base_url=CAMSTAR_SHOPFLOOR_BASE_URL,
                        body=body,params=params,response_formatter=raw_json)
    response = json.loads(raw.split('Response: ',1)[-1])
    verify_quantity_echo(response,body)
    data = response.get('data',response)
    if (not production.sql_boolean(data['ProcessESignatures'],'签名')
            or data['ESigRequirement'] is not None or data['AdditionalESigReqs'] not in (None,[])
            or 'batch' in body and not wire_matches({'batch':body['batch'],'useMaterialFromBatch':False},data)):
        raise ValueError('签名要求或批次回显未通过。')


async def preview(container_name, product_name, product_revision, qty, container_instance_id=None, issue_difference_reason='',
                  qty2=None, substitute_product_name='', substitute_product_revision='', substitution_reason='',
                  variant='ComponentIssue', batch_name=None, batch_instance_id=None):
    if not all(isinstance(v, str) and v.strip() for v in (container_name, product_name, product_revision)):
        raise ValueError('明确容器、产品名称和固定版本必填。')
    if quantity(qty) <= 0:
        raise ValueError('本次数量须为有限正数。')
    if not isinstance(issue_difference_reason, str):
        raise ValueError('差异原因须为明确名称。')
    status = json.loads(await get_container_details(container_name, container_instance_id))
    current = status.get('data', {}).get('ContainerStatusDetails', {})
    target = reference(current.get('Container'))
    if (status.get('complete') is not True or target['name'] != container_name.strip()
            or container_instance_id is not None and target['instanceId'] != container_instance_id
            or type(current.get('Status')) is not int or current.get('Status') != 1 or current.get('InProcess') is not True):
        raise ValueError('须核对明确活动、在制容器身份；当前状态不满足受限投料计划。')
    order = reference(current.get('MfgOrder'))
    spec = reference(current.get('Spec'), revisioned=True)
    reference(current.get('Operation')); reference(current.get('Step'))
    requirement = json.loads(await get_component_requirement(target['name'], product_name.strip(), target['instanceId']))
    detail = requirement.get('data', {}).get('IssueDetails') or {}
    return_evidence = None
    if detail.get('RemovalHistoryDetails'):
        from tools.component_return_balance import history_balance
        return_evidence = await history_balance(requirement)
    substitution = await resolve_substitution(substitute_product_name, substitute_product_revision, substitution_reason)
    reason = None
    if issue_difference_reason.strip():
        from tools.component_issue_reasons import selections, choose, select_for_request
        if substitution:
            from tools.component_issue_payload import reason_selection_body
            selection = reason_selection_body(requirement, qty, return_evidence, substitution=substitution)
            options = await select_for_request(selection)
        else:
            options = await selections(requirement, qty, return_evidence) if return_evidence else await selections(requirement, qty)
        reason = choose(options, issue_difference_reason.strip())
    body = build_quantity_issue(requirement, qty, reason, return_evidence, qty2=qty2, substitution=substitution)
    line = body['serviceDetails'][0]
    raw_bom_line = requirement['data']['IssueDetails'].get('BOMLineItem')
    if (body['container'] != target or line['product']['name'] != product_name.strip()
            or line['product']['revision'] != product_revision.strip()
            or not await bom_parent_allowed(raw_bom_line, line['bomLineItem']['parent']['instanceId'], order['instanceId'], current.get('Product'))):
        raise ValueError('目标、固定产品版本或需求行所属工单不匹配；不支持替代料/BOM跨对象推断。')
    # Query IssueDetails.InstanceID is ephemeral. Bind business rules, never that ID.
    constraints = {k: v for k, v in requirement['data']['IssueDetails'].items()
                   if k not in ('InstanceID', 'Parent', 'HistoryDetail', 'SmartBarcode', 'DisplayName')}
    context = {key: current.get(key) for key in ('Container','Product','MfgOrder','Spec','Operation','Step','UOM',
               'UOM2','Qty','Qty2','Status','InProcess','InRework','LastActivityDate','LastMoveDate','ContainerLevel')}
    snapshot = {'environment': CAMSTAR_SHOPFLOOR_BASE_URL.rstrip('/'), 'body': body,
                'context': context, 'constraints': constraints,
                'arguments': {'container_name': target['name'], 'container_instance_id': target['instanceId'],
                              'product_name': line['product']['name'], 'product_revision': line['product']['revision'], 'qty': qty}}
    if reason is not None:
        snapshot['difference_reason'] = reason
        snapshot['arguments']['issue_difference_reason'] = reason['Name']
    if return_evidence is not None:
        snapshot['return_evidence'] = return_evidence
    if qty2 is not None:
        snapshot['arguments']['qty2'] = qty2
    record_substitution(snapshot, substitution)
    if variant != 'ComponentIssue':
        await variant_preview(snapshot, variant, batch_name, batch_instance_id)
        return snapshot
    raw = await request('POST', '/api/ComponentIssue', base_url=CAMSTAR_SHOPFLOOR_BASE_URL,
                        body=body, params=preview_params(body), response_formatter=raw_json)
    verify_quantity_echo(json.loads(raw.split('Response: ', 1)[-1]), body)
    return snapshot


def checked(row, expected_digest, plan_id):
    if not row or row[0] != expected_digest:
        raise ValueError('计划不存在或摘要不匹配。')
    payload = json.loads(row[1]); snap = payload['snapshot']; args = snap['arguments']
    if digest(snap) != expected_digest or snap['environment'] != CAMSTAR_SHOPFLOOR_BASE_URL.rstrip('/'):
        raise ValueError('存储计划摘要或环境不一致。')
    if (payload.get('plan_id') != plan_id or not isinstance(plan_id, str) or not re.fullmatch('[0-9a-f]{32}', plan_id)
            or payload.get('marker') != 'Codex issue '+plan_id or snap.get('marker') != payload['marker']):
        raise ValueError('计划唯一审计标记不匹配。')
    if snap.get('service') == DISTRIBUTION_SERVICE:
        lines = snap['body']['serviceDetails']
        if (not 2 <= len(lines) <= 8 or len(participants(snap)) != len(lines) + 1 or issue_mode(snap) != 2
                or snap['body']['container']['instanceId'] != args.get('source_container_instance_id')
                or len(args['destinations']) != len(lines)):
            raise ValueError('分配计划的来源、目标或模式不一致。')
        return payload
    target = reference(snap['context']['Container'])
    if snap.get('service') in CORRECTION_SERVICES:
        expected_action = 'remove' if snap['service'] == 'ComponentRemove' else 'replace'
        if (args.get('action') != expected_action or args.get('container_instance_id') != target['instanceId']
                or args.get('container_name') != target['name'] or snap['body'].get('container') != target
                or len(snap['body'].get('serviceDetails', [])) != 1
                or (issue_mode(snap) != 5 and not snap.get('original_source'))):
            raise ValueError('物料退换计划身份或服务不匹配。')
        return payload
    if snap.get('service') not in (None,'ComponentIssueR2','BatchDispense'):
        raise ValueError('计划包含未知的物料事务。')
    line = snap['body']['serviceDetails'][0]
    expected_args = {'container_name': target['name'], 'container_instance_id': target['instanceId'],
                     'product_name': line['product']['name'], 'product_revision': line['product']['revision'],
                     'qty': line['actualQtyIssued']}
    if issue_mode(snap) in (1, 2):
        source = reference(snap['source_context']['Container'])
        expected_args.update(source_container_name=source['name'], source_container_instance_id=source['instanceId'])
        rebuilt, _ = bulk_reconstructed(snap)
        if rebuilt != snap['body']:
            raise ValueError('来源计划必须匹配原单组派生实际量及差异原因。')
    elif issue_mode(snap) in EXTERNAL_SOURCE_TYPES:
        actual = line['actuals'][0]
        expected_args.update(external_lot=actual.get('fromLot'), external_stock_point=actual.get('fromStockPoint'))
        rebuilt = build_external_issue({'complete': True, 'status': 'matched', 'data': {
            'ParentContainer': snap['context']['Container'], 'IssueDetails': snap['constraints']}},
            args['qty'], issue_mode(snap), args.get('external_lot'), args.get('external_stock_point'),
            snap.get('difference_reason'), return_evidence=snap.get('return_evidence'), substitution=snap.get('substitution'))
        if rebuilt != snap['body']:
            raise ValueError('外部来源计划须保留明确批号或库存点及原生类型。')
    else:
        rebuilt = build_quantity_issue({'complete': True, 'status': 'matched', 'data': {
            'ParentContainer': snap['context']['Container'], 'IssueDetails': snap['constraints']}},
            line['actualQtyIssued'], snap.get('difference_reason'), snap.get('return_evidence'), qty2=args.get('qty2'),
            substitution=snap.get('substitution'))
        if 'uom2' in line:
            expected_args['qty2'] = line['actualQty2Issued']
        if snap.get('service'):
            expected_args['variant'] = snap['service']
            if snap['service'] == 'BatchDispense':
                batch = snap['batch_state']
                expected_args.update(batch_name=batch['ContainerName'], batch_instance_id=batch['ContainerId'])
                rebuilt.update(batch={'name':batch['ContainerName'],'instanceId':batch['ContainerId']})
        if rebuilt != snap['body']:
            raise ValueError('模式5存储请求超出既有仅数量契约。')
    if snap.get('substitution'):
        actual = line['actuals'][0]
        expected_args.update(substitute_product_name=actual['product']['name'],
            substitute_product_revision=actual['product']['revision'], substitution_reason=actual['substitutionReason']['name'])
    if snap.get('difference_reason') is not None:
        reason = reference(snap['difference_reason'])
        if reason != line.get('issueDifferenceReason') or reason != line['actuals'][0].get('issueDifferenceReason'):
            raise ValueError('原差异原因与两层请求不一致。')
        expected_args['issue_difference_reason'] = reason['name']
    if args != expected_args or snap['body']['container'] != target:
        raise ValueError('重读参数与原投料请求不匹配。')
    return payload


def confirmation_summary(plan_id, plan_digest):
    with db_connect() as db:
        row = db.execute('SELECT digest,payload,state,created,outcome FROM plans WHERE id=?', (plan_id,)).fetchone()
    payload = checked(row, plan_digest, plan_id)
    if row[2] != 'ready' or time.time()-row[3] > 3600:
        raise ValueError('计划已使用或过期。')
    if payload['snapshot'].get('service') == DISTRIBUTION_SERVICE:
        snap = payload['snapshot']
        return '确认一次原生物料分配。请核对所有目标、数量和来源。\n' + raw_json({
            'quantity_context': plan_quantities(snap), 'request': {**snap['body'], 'comments': payload['marker']}})
    if payload['snapshot'].get('service') in CORRECTION_SERVICES:
        snap = payload['snapshot']
        return '确认原生物料退换。\n' + raw_json({'service': snap['service'], 'balance': plan_quantities(snap),
            'request': {**snap['body'], 'comments': payload['marker']}})
    issue_control = issue_mode(payload['snapshot'])
    from_source = issue_control in (1, 2)
    label = f'确认模式{issue_control}单次来源投料：' if from_source else '确认单次仅数量投料：'
    if issue_control in EXTERNAL_SOURCE_TYPES:
        label = f'确认模式{issue_control}外部来源投料：'
    elif issue_control == 2:
        label = '确认模式2单次来源扣减投料：'
    limits = ('将按本次增量扣减来源数量，执行中及结果未知时同时占用源与目标。部分量及补投须匹配原差异原因。'
              if issue_control == 2 else '单件序列来源将参与投料，执行中及结果未知时同时占用源与目标。'
              if from_source else 'MES 记录明确批号或库存点，外部库存须按现场系统核对。'
              if issue_control in EXTERNAL_SOURCE_TYPES else '不扣来源库存；本次数量不得超剩余需求，小于原需求量须明确差异原因。')
    if payload['snapshot'].get('service'):
        label = payload['snapshot']['service']+' '+label
    return label+json.dumps({'quantity_context': plan_quantities(payload['snapshot']),
        'request': {**payload['snapshot']['body'], 'comments': payload['marker']}}, ensure_ascii=False)+'\n'+limits+'结果不明先核对原计划。'


@mcp.tool
async def prepare_component_issue(container_name: str, product_name: str, product_revision: str,
                                  qty: Annotated[float, Field(strict=True, gt=0, allow_inf_nan=False)],
                                  container_instance_id: str | None = None, issue_difference_reason: str = '',
                                  serial_container_name: str | None = None,
                                  serial_container_instance_id: str | None = None,
                                  external_lot: str | None = None, external_stock_point: str | None = None,
                                  qty2: Annotated[float, Field(strict=True, gt=0, allow_inf_nan=False)] | None = None,
                                  substitute_product_name: str = '', substitute_product_revision: str = '',
                                  substitution_reason: str = '',
                                  variant: Literal['ComponentIssue','ComponentIssueR2','BatchDispense']='ComponentIssue',
                                  batch_name: str | None=None, batch_instance_id: str | None=None) -> str:
    """R2 和 BatchDispense 限单单位模式5，批次配料须指定批名和ID，不扣批次库存。准备模式5数量投料、模式1单件序列来源或模式3/4批号/库存点投料。部分量须指定差异原因，退料后补投核对原生净额。可指定需求允许的固定版本替代料及替代原因。模式5双单位限首次完整需求。"""
    try:
        if serial_container_instance_id is not None and serial_container_name is None:
            raise ValueError('指定序列来源ID时须同时提供序列来源名称。')
        external = external_lot is not None or external_stock_point is not None
        substitution_arguments = {}
        if any((substitute_product_name, substitute_product_revision, substitution_reason)):
            substitution_arguments = dict(substitute_product_name=substitute_product_name,
                substitute_product_revision=substitute_product_revision, substitution_reason=substitution_reason)
        if variant == 'BatchDispense':
            if not batch_name or not batch_instance_id:
                raise ValueError('批次配料须明确批名和ID。')
        elif batch_name is not None or batch_instance_id is not None:
            raise ValueError('仅批次配料接受批次参数。')
        if variant != 'ComponentIssue':
            if external or serial_container_name is not None or substitution_arguments or qty2 is not None or issue_difference_reason:
                raise ValueError('投料变体仅支持无替代、无差异的单单位模式5。')
            substitution_arguments.update(variant=variant,batch_name=batch_name,batch_instance_id=batch_instance_id)
        if qty2 is not None and (external or serial_container_name is not None or issue_difference_reason != ''):
            raise ValueError('双单位投料限模式5首次完整需求。')
        if external:
            if serial_container_name is not None:
                raise ValueError('批号或库存点投料仅接受该外部来源。')
            snap = await asyncio.wait_for(external_preview(container_name, product_name, product_revision, qty,
                container_instance_id, external_lot, external_stock_point, issue_difference_reason, **substitution_arguments), 90)
        elif serial_container_name is None:
            snap = await asyncio.wait_for(preview(container_name, product_name, product_revision, qty,
                container_instance_id, issue_difference_reason, **({'qty2': qty2} if qty2 is not None else {}),
                **substitution_arguments), 90)
        else:
            snap = await asyncio.wait_for(bulk_preview(container_name, serial_container_name, product_name,
                product_revision, qty, container_instance_id, serial_container_instance_id,
                issue_difference_reason, issue_control=1, **substitution_arguments), 90)
        identifier = uuid.uuid4().hex
        snap['marker'] = 'Codex issue '+identifier
        fingerprint = digest(snap)
        payload = {'plan_id': identifier, 'marker': 'Codex issue '+identifier, 'snapshot': snap}
        with db_connect() as db:
            db.execute('INSERT INTO plans VALUES (?,?,?,?,?,NULL)',
                       (identifier, fingerprint, json.dumps(payload, ensure_ascii=False), 'ready', time.time()))
        return encode({'plan_id': identifier, 'plan_digest': fingerprint, 'state': 'ready',
                       'request_preview': snap['body'], 'quantity_context': plan_quantities(snap), 'serialization_verified': True, 'submitted': False,
                       'confirmation_required': True, 'expires_in_seconds': 3600,
                       'note': '实际执行仍须通过现场业务校验。'})
    except (ValueError, TypeError, KeyError, AttributeError, asyncio.TimeoutError) as error:
        return encode({'submitted': False, 'error': str(error) or '预览超时。'})


@mcp.tool
async def prepare_bulk_component_issue(container_name: str, source_container_name: str, product_name: str,
        product_revision: str, qty: Annotated[float, Field(strict=True, gt=0, allow_inf_nan=False)],
        container_instance_id: str | None = None, source_container_instance_id: str | None = None,
        issue_difference_reason: str = '', substitute_product_name: str = '', substitute_product_revision: str = '',
        substitution_reason: str = '') -> str:
    """准备模式2单来源扣减投料计划，支持明确允许的固定版本替代料。来源产品版本和单位须与计划一致。部分量须指定上下文差异原因，退料后补投复核原生净额。确认后使用 issue_components。"""
    try:
        snap = await asyncio.wait_for(bulk_preview(container_name, source_container_name, product_name,
            product_revision, qty, container_instance_id, source_container_instance_id,
            **({'issue_difference_reason': issue_difference_reason} if issue_difference_reason != '' else {}),
            **(dict(substitute_product_name=substitute_product_name, substitute_product_revision=substitute_product_revision,
                    substitution_reason=substitution_reason) if any((substitute_product_name, substitute_product_revision,
                                                                    substitution_reason)) else {})), 90)
        identifier = uuid.uuid4().hex
        snap['marker'] = 'Codex issue '+identifier
        fingerprint = digest(snap)
        payload = {'plan_id': identifier, 'marker': snap['marker'], 'snapshot': snap}
        with db_connect() as db:
            db.execute('INSERT INTO plans VALUES (?,?,?,?,?,NULL)',
                (identifier, fingerprint, json.dumps(payload, ensure_ascii=False), 'ready', time.time()))
        return encode({'plan_id': identifier, 'plan_digest': fingerprint, 'state': 'ready', 'issue_control': 2,
            'request_preview': snap['body'], 'quantity_context': plan_quantities(snap),
            'occupied_container_ids_on_submit': sorted(participants(snap)), 'serialization_verified': True,
            'submitted': False, 'confirmation_required': True, 'expires_in_seconds': 3600,
            'note': '提交前重读双方状态/余额/需求。当前预测不预留库存，不证明现场执行许可。'})
    except (ValueError, TypeError, KeyError, AttributeError, asyncio.TimeoutError) as error:
        return encode({'submitted': False, 'error': str(error) or '模式2计划预览超时。'})


@mcp.tool
async def get_component_issue_plan(plan_id: str) -> str:
    """本地查询投料计划、原请求和持久化结果。in_flight/unknown不得重放，过期须重新规划。"""
    with db_connect() as db:
        row = db.execute('SELECT digest,payload,state,created,outcome FROM plans WHERE id=?', (plan_id,)).fetchone()
    if not row:
        return encode({'error': '计划不存在。'})
    return encode({'plan_id': plan_id, 'plan_digest': row[0], 'plan': json.loads(row[1]), 'state': row[2],
                   'expired': time.time()-row[3] > 3600, 'outcome': json.loads(row[4]) if row[4] else None})


async def issue_locked(plan_id, plan_digest):
    with db_connect() as db:
        row = db.execute('SELECT digest,payload,state,created,outcome FROM plans WHERE id=?', (plan_id,)).fetchone()
    payload = checked(row, plan_digest, plan_id); snap = payload['snapshot']
    if row[2] != 'ready' or time.time()-row[3] > 3600:
        raise ValueError('计划已领取/使用或已过期，不允许再次提交。')
    service = snap.get('service', 'ComponentIssue')
    if service in CORRECTION_SERVICES:
        from tools.component_corrections import correction_snapshot
        builder = correction_snapshot
    elif service == DISTRIBUTION_SERVICE:
        from tools.component_distribution import distribution_snapshot
        builder = distribution_snapshot
    elif issue_mode(snap) == 1:
        builder = partial(bulk_preview, issue_control=1)
    elif issue_mode(snap) in EXTERNAL_SOURCE_TYPES:
        builder = external_preview
    else:
        builder = bulk_preview if issue_mode(snap) == 2 else preview
    refreshed = await asyncio.wait_for(builder(**snap['arguments']), 90)
    refreshed['marker'] = snap['marker']
    if digest(refreshed) != plan_digest:
        raise ValueError('需求、工序、数量、单位或约束已变化，未提交。')
    with db_connect() as db:
        db.execute('BEGIN IMMEDIATE')
        current = db.execute('SELECT digest,payload,state,created,outcome FROM plans WHERE id=?', (plan_id,)).fetchone()
        if current != row or time.time()-row[3] > 3600:
            raise ValueError('领取前存储计划变化、过期或已使用。')
        wanted = participants(snap)
        for (stored,) in db.execute("SELECT payload FROM plans WHERE state IN ('in_flight','unknown')"):
            other = json.loads(stored)['snapshot']
            if other['environment'] == snap['environment'] and participants(other) & wanted:
                raise ValueError('源或目标容器有未核实投料，不能跨模式/新计划绕过占用。')
        attempt_id = uuid.uuid4().hex
        db.execute("UPDATE plans SET state='in_flight' WHERE id=?", (plan_id,))
        db.execute('INSERT INTO attempts VALUES (?,?,?,NULL)', (plan_id, attempt_id, time.time()))
    outcome = {'state': 'unknown', 'submission_attempted': True, 'attempt_id': attempt_id,
               'issue_control': issue_mode(snap), 'occupied_container_ids': sorted(participants(snap)),
               'verified_success': False, 'retry_allowed': False,
               'note': '只提交一次；服务完成消息/当前数量/相同历史不足以自动核实，未知结果保留容器占用。'}
    try:
        body = {**snap['body'], 'comments': payload['marker']}
        outcome['response'] = await request('POST', '/api/' + service, base_url=CAMSTAR_SHOPFLOOR_BASE_URL,
            body=body, params={'execute': 'true', '$select': 'Container,CompletionMsg'}, response_formatter=raw_json)
        if service != DISTRIBUTION_SERVICE:
            args = snap['arguments']
            selector = args['product_name'] if snap.get('substitution') else args.get('source_container_name', args['product_name'])
            outcome['requirement_after'] = json.loads(await asyncio.wait_for(get_component_requirement(
                args['container_name'], selector, args['container_instance_id']), 45))
            if 'source_container_name' in args:
                outcome['source_after'] = json.loads(await asyncio.wait_for(get_container_details(
                    args['source_container_name'], args['source_container_instance_id']), 45))
            outcome['actual_history'] = json.loads(await asyncio.wait_for(get_component_issue_history(
                args['container_name'], args['container_instance_id']), 45))
            outcome['mainline_history'] = json.loads(await asyncio.wait_for(get_container_history(
                args['container_name'], args['container_instance_id'], history_source='mainline'), 45))
    except asyncio.CancelledError:
        outcome['interrupted'] = True
        raise
    except Exception as error:
        outcome['error'] = str(error)
    finally:
        with db_connect() as db:
            db.execute("UPDATE plans SET state='unknown',outcome=? WHERE id=? AND state='in_flight'",
                       (json.dumps(outcome, ensure_ascii=False), plan_id))
            db.execute('UPDATE attempts SET finished=? WHERE plan_id=? AND attempt_id=?', (time.time(), plan_id, attempt_id))
    return encode(outcome)


@mcp.tool
async def issue_components(plan_id: str, plan_digest: str) -> str:
    """单次执行已保存的投料、分配或物料退换计划。提交前重读目标、来源及适用余额；使用 reconcile_component_issue 核实原生历史。"""
    try:
        with attempt_lock(PLAN_DB, plan_id):
            from tools import production_reporting as p
            with db_connect() as db:
                row = db.execute('SELECT digest,payload,state,created,outcome FROM plans WHERE id=?', (plan_id,)).fetchone()
            keys = participants(checked(row, plan_digest, plan_id)['snapshot'])
            with p.container_execution_locks(keys):
                for cid in keys:
                    p.ensure_no_unresolved_throughput(cid, services={'Close', 'MoveNonStd', 'Ship'} | p.INVENTORY_SERVICES | p.BATCH_SERVICES)
                return await issue_locked(plan_id, plan_digest)
    except (AttemptBusy, ValueError, TypeError, KeyError, AttributeError, asyncio.TimeoutError) as error:
        return encode({'submitted': False, 'error': str(error) or '提交前核对超时。'})


def review_summary(plan_id, plan_digest, action, evidence_reference, review_note, conclusion=None):
    with db_connect() as db:
        row = db.execute('SELECT digest,payload,state,created,outcome FROM plans WHERE id=?', (plan_id,)).fetchone()
    payload = checked(row, plan_digest, plan_id)
    if row[2] != ('in_flight' if action == 'recover' else 'unknown'):
        raise ValueError('投料计划状态不满足本地管理要求。')
    if action == 'verify':
        return ('自动核实投料历史：'+json.dumps({'request': payload['snapshot']['body'], 'quantity_context': plan_quantities(payload['snapshot']), 'marker': payload['marker']}, ensure_ascii=False)
                +'\n只查询MES；唯一标记、主线、需求行、历史头及实际量全部匹配才转verified_committed并解除本计划占用。'
                 '证据缺失/歧义/错误保留unknown；原计划永不重放，不认定未提交。')
    return '投料结果本地管理：'+json.dumps({'action': action, 'request': payload['snapshot']['body'],
        'marker': payload['marker'], 'conclusion': conclusion, 'evidence_reference': evidence_reference,
        'review_note': review_note}, ensure_ascii=False)+'\n恢复仅转unknown不解锁；人工核实须检查最终服务事务/审计，原计划不能重用，不调用MES或重试。'


def review(plan_id, plan_digest, action, evidence_reference, review_note, conclusion=None):
    try:
        if (not isinstance(evidence_reference, str) or not 1 <= len(evidence_reference.strip()) <= 1000
                or not isinstance(review_note, str) or not 1 <= len(review_note.strip()) <= 4000
                or action == 'resolve' and conclusion not in ('committed', 'not_committed')):
            raise ValueError('须有最终证据引用、说明与明确人工结论。')
        with attempt_lock(PLAN_DB, plan_id), db_connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT digest,payload,state,created,outcome FROM plans WHERE id=?', (plan_id,)).fetchone()
            payload = checked(row, plan_digest, plan_id)
            attempt = db.execute('SELECT * FROM attempts WHERE plan_id=?', (plan_id,)).fetchone()
            if row[2] != ('in_flight' if action == 'recover' else 'unknown') or not attempt:
                raise ValueError('状态错误或缺少受锁保护的提交尝试，不更改计划。')
            state = 'unknown' if action == 'recover' else 'manually_confirmed_'+conclusion
            record = {'action': action, 'evidence_reference': evidence_reference.strip(), 'review_note': review_note.strip(),
                      'conclusion': conclusion, 'previous_state': row[2], 'previous_outcome': json.loads(row[4]) if row[4] else None,
                      'attempt': attempt, 'created': time.time(), 'automatically_verified': False}
            outcome = {'state': state, 'review': record, 'verified_success': False, 'retry_allowed': False,
                       'original_plan_reusable': False, 'locks_released': action == 'resolve'}
            db.execute('INSERT INTO reviews VALUES (?,?,?)', (plan_id, action, json.dumps(record, ensure_ascii=False)))
            db.execute('UPDATE plans SET state=?,outcome=? WHERE id=?', (state, json.dumps(outcome, ensure_ascii=False), plan_id))
        return encode({'state_changed': True, 'mes_write_performed': False, **outcome})
    except (AttemptBusy, ValueError, TypeError, KeyError, AttributeError) as error:
        return encode({'state_changed': False, 'error': str(error)})


@mcp.tool
async def recover_component_issue_attempt(plan_id: str, plan_digest: str, evidence_reference: str, review_note: str) -> str:
    """经运维确认取得同机进程锁，将有尝试记录且无本地执行者的in_flight转unknown，保留占用及审计。不证明服务端终止，不调用MES/重试；完整锁文件及升级客户端适用，须确认。"""
    return review(plan_id, plan_digest, 'recover', evidence_reference, review_note)


@mcp.tool
async def resolve_component_issue_outcome(plan_id: str, plan_digest: str,
        conclusion: Literal['committed', 'not_committed'], evidence_reference: str, review_note: str) -> str:
    """人工核对最终服务端事务/审计后保存unknown投料计划的人工结论，仅解除本计划占用，原计划不重用。当前数量/空历史不能证明结果，不是自动验证。无MES写入；直接MCP须同等审批。"""
    return review(plan_id, plan_digest, 'resolve', evidence_reference, review_note, conclusion)


@mcp.tool
async def reconcile_component_issue(plan_id: str, plan_digest: str) -> str:
    """按唯一标记核实投料、分配、退料或替换的原生历史。全部目标匹配后保存已核实状态并解除占用。"""
    try:
        with attempt_lock(PLAN_DB, plan_id):
            with db_connect() as db:
                row = db.execute('SELECT digest,payload,state,created,outcome FROM plans WHERE id=?', (plan_id,)).fetchone()
                payload = checked(row, plan_digest, plan_id)
                attempt = db.execute('SELECT * FROM attempts WHERE plan_id=?', (plan_id,)).fetchone()
                if row[2] != 'unknown' or not attempt:
                    raise ValueError('仅核实有受锁保护尝试记录的unknown计划；in_flight须先安全恢复。')
            if payload['snapshot'].get('service') in CORRECTION_SERVICES:
                from tools.component_corrections import correction_receipt
                evidence = await asyncio.wait_for(correction_receipt(payload), 60)
            elif payload['snapshot'].get('service') == DISTRIBUTION_SERVICE:
                from tools.component_distribution import distribution_receipt
                evidence = await asyncio.wait_for(distribution_receipt(payload), 60)
            elif issue_mode(payload['snapshot']) in (1, 2, 3, 4):
                from tools.component_issue_bulk_receipts import planned_receipt
                evidence = await asyncio.wait_for(planned_receipt(payload), 60)
            else:
                from tools.component_issue_receipts import receipt
                evidence = await asyncio.wait_for(receipt(payload), 60)
            verified = evidence.get('complete') is True and evidence.get('verified_success') is True
            record = {'check_id': uuid.uuid4().hex, 'plan_id': plan_id, 'plan_digest': plan_digest,
                      'created': time.time(), 'attempt': attempt, 'evidence': evidence,
                      'automatically_verified': verified, 'previous_state': row[2],
                      'previous_outcome': json.loads(row[4]) if row[4] else None}
            with db_connect() as db:
                db.execute('BEGIN IMMEDIATE')
                current = db.execute('SELECT digest,payload,state,created,outcome FROM plans WHERE id=?', (plan_id,)).fetchone()
                current_attempt = db.execute('SELECT * FROM attempts WHERE plan_id=?', (plan_id,)).fetchone()
                if current != row or current_attempt != attempt:
                    raise ValueError('核实期间本地计划或尝试记录变化，不更新状态。')
                db.execute('INSERT INTO receipt_checks VALUES (?,?,?,?)',
                           (record['check_id'], plan_id, json.dumps(record, ensure_ascii=False), record['created']))
                if verified:
                    outcome = {'state': 'verified_committed', 'verified_success': True, 'retry_allowed': False,
                               'locks_released': True, 'original_plan_reusable': False, 'verification': record,
                               'verification_method': evidence['verification_method']}
                    db.execute('INSERT INTO reviews VALUES (?,?,?)', (plan_id, 'verify', json.dumps(record, ensure_ascii=False)))
                    db.execute('UPDATE plans SET state=?,outcome=? WHERE id=?',
                               ('verified_committed', json.dumps(outcome, ensure_ascii=False), plan_id))
            return encode({'state_changed': verified, 'state': 'verified_committed' if verified else 'unknown',
                           'verified_success': verified, 'locks_released': verified, 'original_plan_reusable': False,
                           'mes_write_performed': False, 'retry_allowed': False, 'check_id': record['check_id'],
                           'evidence': evidence})
    except (AttemptBusy, ValueError, TypeError, KeyError, AttributeError, asyncio.TimeoutError) as error:
        return encode({'state_changed': False, 'verified_success': False, 'locks_released': False,
                       'mes_write_performed': False, 'retry_allowed': False,
                       'error': str(error) or '核实超时，结果仍未知。'})
