"""Native mode-5 material removal/replacement on the shared component plan store."""
import asyncio
import copy
import json
import time
import uuid

from config import CAMSTAR_SHOPFLOOR_BASE_URL
from core.http_client import request as _default_request, request
from core.modeling_payload import normalize_modeling_payload
from tools.boms import encode
from tools.component_issue import get_component_requirement
from tools.component_issue_payload import quantity, reference
from tools.component_issue_receipts import number
from tools.component_return_balance import history_balance
from tools.modeling_maintenance import request_body_schema
from tools.modeling_details import _has_next_link, raw_json
from tools.process_context import ReadContext
from tools import mcp, production_reporting as p
from typing import Literal


CORRECTIONS = {'remove': 'ComponentRemove', 'replace': 'ComponentReplace'}


async def verify_correction_preview(service, body):
    from tools.quality_plans import wire_matches
    replacing = service == CORRECTIONS['replace']
    expansion = ('ServiceDetails($expand=RemovalCandidate($expand=RemovalDetail))'
                 if replacing else 'ServiceDetails($expand=RemovalDetail)')
    raw = await request('POST', '/api/' + service, base_url=CAMSTAR_SHOPFLOOR_BASE_URL,
                        body=body, params={'execute': 'false', '$select': 'Container,ProcessESignatures,ESigRequirement,AdditionalESigReqs',
                                           '$expand': expansion},
                        response_formatter=raw_json)
    try:
        outer = json.loads(raw)
    except (ValueError, TypeError):
        raise ValueError('MES 未返回可核实的带来源退料预检。') from None
    if not isinstance(outer, dict) or _has_next_link(outer):
        raise ValueError('原生退料候选回显不完整。')
    data = outer.get('data', outer)
    if not isinstance(data, dict):
        raise ValueError('原生退换预检数据无效。')
    rows = data.get('ServiceDetails')
    planned = body['serviceDetails'][0]
    candidate = planned['removalCandidate'] if replacing else planned
    detail = candidate['removalDetail']
    if (outer.get('error') or data.get('ErrorCode') or not wire_matches({'container': body['container']}, data)
            or not p.sql_boolean(data.get('ProcessESignatures'), '原生签名校验')
            or data.get('ESigRequirement') is not None or data.get('AdditionalESigReqs') not in (None, [])
            or not isinstance(rows, list) or len(rows) != 1):
        raise ValueError('原生预检未确认退料容器、候选明细或签名校验。')
    row = rows[0]
    if replacing:
        new_refs = {key: planned[key] for key in ('issueActualHistory', 'replaceReason',
                    'isScrapReplaced', 'issueContainer', 'issueLot', 'issueStockPoint', 'substitutionReason') if key in planned}
        output_product = row.get('Product') or {}
        if output_product.get('UseROR', output_product.get('UseRor')) == 'false':
            output_product = {**output_product, 'UseROR': False}
        if (not wire_matches(new_refs, row) or reference(row.get('BOMLineItem'), parent=True) != planned['bomLineItem']
                or reference(output_product, revisioned=True) != planned['product']
                or reference(row.get('UOM')) != planned['uom']
                or number(row.get('IssueControl')) != planned['issueControl']
                or number(row.get('QtyIssued')) != quantity(planned['qtyIssued'])
                or number(row.get('QtyReplaced')) != quantity(planned['qtyReplaced'])
                or number(row.get('Qty2Issued')) != 0 or number(row.get('Qty2Replaced')) != 0
                or any(row.get(wire) not in (None, '') for key, wire in (
                    ('issueContainer', 'IssueContainer'), ('issueLot', 'IssueLot'), ('issueStockPoint', 'IssueStockPoint'),
                    ('substitutionReason', 'SubstitutionReason')) if key not in planned)):
            raise ValueError('原生预检未确认替换后的物料、来源、数量或原因。')
        row = row.get('RemovalCandidate') or {}
    actual = row.get('RemovalDetail') or {}
    for value, expected in ((row, candidate), (actual, detail)):
        if (not wire_matches({'issueActualHistory': expected['issueActualHistory']}, value)
                or number(value.get('IssueControl')) != expected['issueControl']
                or p.identifier((value.get('Product') or {}).get('InstanceId') or (value.get('Product') or {}).get('InstanceID'))
                != expected['product']['instanceId']):
            raise ValueError('原生退料候选未绑定同一原发料凭证、模式及实际产品。')
    if (number(actual.get('QtyRemoved')) != quantity(detail['qtyRemoved'])
            or number(actual.get('Qty2Removed')) != 0
            or reference(actual.get('UOM')) != detail['uom']
            or not wire_matches({'removeAllQty': detail['removeAllQty'], 'removalReason': detail['removalReason']}, actual)
            or 'removeDifferenceReason' in detail and not wire_matches(
                {'removeDifferenceReason': detail['removeDifferenceReason']}, actual)):
        raise ValueError('原生退料明细的数量、单位或原因回显不符。')


async def replacement_source(mode, replacement, unit, qty, old_source, target_id, name, cid, lot, stock):
    if mode == 5:
        if any(value is not None for value in (name, cid, lot, stock)):
            raise ValueError('模式5替换使用数量，来源参数须省略。')
        return {}, None
    if mode in (1, 2):
        if not isinstance(name, str) or not name.strip() or lot is not None or stock is not None:
            raise ValueError('模式1/2替换须明确新的序列或批量来源容器。')
        from tools.container_lifecycle import persistent_state
        state, source_id = await p.container_state(name, cid)
        source = reference(state.get('Container'))
        row = await persistent_state(source_id)
        if (source_id == target_id or (mode == 1 and source_id == old_source.get('FromContainerId'))
                or state.get('Status') != 1 or state.get('InProcess') is not True or state.get('InRework') is not False
                or reference(state.get('Product'), revisioned=True) != replacement or reference(state.get('UOM')) != unit
                or number(row.get('CDOTypeId')) != 1040 or number(row.get('Status')) != 1
                or number(row.get('CurrentHoldCount')) != 0 or number(row.get('ChildCount')) != 0
                or p.sql_boolean(row.get('isCarrier'), '替换来源载具标志')
                or p.sql_boolean(row.get('InRework'), '替换来源返工状态')
                or not p.sql_boolean(row.get('InProcess'), '替换来源进站状态')
                or any(row.get(key) for key in ('ParentContainerId', 'CarrierId', 'isTrackedCarrierId',
                                               'IssuedToContainerId', 'ActivityWorkflowStatusId', 'UOM2Id', 'SamplingLotId'))
                or (row.get('Qty2') not in (None, '') and number(row['Qty2']) != 0)
                or number(row.get('Qty')) != quantity(state.get('Qty')) or number(row['Qty']) < qty
                or mode == 1 and (qty != 1 or number(row['Qty']) != 1)):
            raise ValueError('新来源须为产品版本与单位匹配的合格根叶容器，且有明确足量余额。序列限完整一件。')
        p.ensure_no_unresolved_throughput(source_id)
        p.ensure_no_unresolved_quality(source_id)
        p.ensure_no_unresolved_collection(source_id)
        return {'issueContainer': source}, row
    if name is not None or cid is not None or (mode == 3 and lot is None) or (mode == 4 and (lot is not None or stock is None)):
        raise ValueError('模式3替换须明确批号，模式4替换须只提供库存点。')
    fields = {}
    for key, label in (('issueLot', lot), ('issueStockPoint', stock)):
        if label is not None:
            if not isinstance(label, str) or not label or label.strip() != label or any(ord(char) < 32 for char in label):
                raise ValueError('新来源批号或库存点须为明确的单行标识。')
            fields[key] = label
    return fields, None


_NATIVE_CONTRACT_CACHE: dict[tuple[str, str], tuple[float, dict, dict]] = {}
_NATIVE_CONTRACT_TTL = 1800.0


async def native_contract(service):
    cache_key = (CAMSTAR_SHOPFLOOR_BASE_URL.rstrip('/'), service)
    if request is _default_request:
        cached = _NATIVE_CONTRACT_CACHE.get(cache_key)
        if cached and (time.monotonic() - cached[0]) < _NATIVE_CONTRACT_TTL:
            return copy.deepcopy(cached[1]), copy.deepcopy(cached[2])
    path = f'/api/{service}'
    raw = await request('GET', f'/swagger/{service}/swagger.json',
                        base_url=CAMSTAR_SHOPFLOOR_BASE_URL, response_formatter=raw_json)
    try:
        doc = json.loads(raw)
        op = doc['paths'][path]['post']
        schemas = doc['components']['schemas']
        body_schema = request_body_schema(op, schemas, 'POST', path)
        if request is _default_request:
            _NATIVE_CONTRACT_CACHE[cache_key] = (time.monotonic(), copy.deepcopy(body_schema), copy.deepcopy(schemas))
        return body_schema, schemas
    except (ValueError, KeyError, TypeError) as exc:
        raise ValueError(f'无法确认现场 {service} 请求契约。') from exc


async def reason(ctx, entity, name):
    if not isinstance(name, str) or not name.strip():
        raise ValueError('请明确指定对应原生原因名称。')
    row = await ctx.resolve(entity, {'Name': name.strip()}, revisioned=False)
    if row.get('IsFrozen') is not False:
        raise ValueError('原因已冻结或冻结状态未知。')
    return row


def wire_ref(row):
    return {'name': row['Name'], 'instanceId': p.identifier(row['InstanceID'])}


async def correction_snapshot(action, container_name, product_name, product_revision, issue_actual_history_id,
                              qty, removal_reason, container_instance_id=None, remove_difference_reason='',
                              replacement_product_name='', replacement_product_revision='', replace_reason='',
                              substitution_reason='', scrap_replaced=False, replacement_source_container_name=None,
                              replacement_source_container_instance_id=None, replacement_lot=None, replacement_stock_point=None):
    from tools.component_issue_plans import CONTEXT_FIELDS
    if action not in CORRECTIONS or not all(isinstance(v, str) and v.strip()
                                            for v in (container_name, product_name, product_revision)):
        raise ValueError('请明确动作、目标容器、原产品及固定版本。')
    aid = p.identifier(issue_actual_history_id)
    requested = quantity(qty)
    if requested <= 0:
        raise ValueError('本次退换数量须为正数。')
    status, cid = await p.container_state(container_name, container_instance_id)
    p.ensure_no_unresolved_throughput(cid)
    p.ensure_no_unresolved_quality(cid)
    target = reference(status.get('Container'))
    if status.get('Status') != 1 or status.get('InProcess') is not True or status.get('InRework') is not False:
        raise ValueError('材料退换限活动、在制且正式状态为非返工的目标容器。')
    order = reference(status.get('MfgOrder'))
    reference(status.get('Spec'), revisioned=True)
    reference(status.get('Step'))
    reference(status.get('Operation'))
    requirement = json.loads(await get_component_requirement(target['name'], product_name.strip(), cid))
    if requirement.get('complete') is not True or requirement.get('status') != 'matched':
        raise ValueError('无法取得明确的原物料需求。')
    data = requirement['data']
    row = data['IssueDetails']
    original = reference(row.get('Product'), revisioned=True)
    line = reference(row.get('BOMLineItem'), parent=True)
    unit = reference(row.get('UOM'))
    mode = row.get('IssueControl')
    from tools.component_issue_plans import bom_parent_allowed
    if (reference(data.get('ParentContainer')) != target or original['name'] != product_name.strip()
            or original['revision'] != product_revision.strip()
            or not await bom_parent_allowed(row.get('BOMLineItem'), line['parent']['instanceId'], order['instanceId'], status.get('Product'))
            or type(mode) is not int or mode not in (1, 2, 3, 4, 5)
            or any(quantity(row.get(f)) != 0 for f in (
                'Qty2Required', 'NetQty2Required', 'Qty2Issued', 'ActualQty2Issued', 'ActualQtyIssued'))):
        raise ValueError('原需求、固定版本、工单或单数量契约不符。')
    balance = await history_balance(requirement)
    originals = [entry for entry in balance['actuals'] if entry['actual_id'] == aid]
    if len(originals) != 1 or requested > number(originals[0]['available']):
        raise ValueError('原发料凭证不属于需求行、已退尽或数量超出可退余额。')
    actual_product_id = originals[0].get('actual_product_id')
    issued_product = original
    if actual_product_id:
        matching = [reference(entry, revisioned=True) for entry in row.get('ProductSubstitutes', [])
                    if isinstance(entry, dict) and (entry.get('InstanceId') or entry.get('InstanceID')) == actual_product_id]
        if len(matching) != 1:
            raise ValueError('实际投料的固定版本替代料身份不唯一。')
        issued_product = matching[0]
    source = originals[0].get('source') if mode != 5 else None
    source_states = {}
    if mode != 5:
        if not source or mode == 1 and requested != 1:
            raise ValueError('带来源退料须核实原生追溯，序列退料必须整件。')
        from tools.container_lifecycle import persistent_state
        for source_id in sorted({source[key] for key in ('FromContainerId', 'FromBatchId') if source.get(key)}):
            p.ensure_no_unresolved_throughput(source_id)
            p.ensure_no_unresolved_quality(source_id)
            p.ensure_no_unresolved_collection(source_id)
            source_state = await persistent_state(source_id)
            if source_state['ContainerId'] == cid:
                raise ValueError('原发料来源与目标相同，不能准备带来源退料。')
            source_states[source_id] = source_state
    if quantity(row['QtyRequired']) != number(balance['net_issued']) + quantity(row['NetQtyRequired']):
        raise ValueError('需求余额与原生发料和退料证据不一致。')
    ctx = ReadContext(10)
    removal = await reason(ctx, 'RemovalReasons', removal_reason)
    removal_detail = {'issueActualHistory': {'instanceId': aid}, 'issueControl': mode,
                      'product': issued_product, 'uom': unit, 'qtyRemoved': qty, 'qty2Removed': 0,
                      'removalReason': wire_ref(removal), 'removeAllQty': mode == 1}
    reference_designator = row.get('ReferenceDesignator')
    if reference_designator:
        removal_detail['referenceDesignator'] = reference_designator
    difference = None
    if remove_difference_reason:
        difference = await reason(ctx, 'RemoveDifferenceReasons', remove_difference_reason)
        removal_detail['removeDifferenceReason'] = wire_ref(difference)
    candidate = {'issueActualHistory': {'instanceId': aid}, 'issueControl': mode, 'product': issued_product,
                 'qtyIssued': float(number(originals[0]['issued'])),
                 'netQtyIssued': float(number(originals[0]['available'])), 'netQty2Issued': 0,
                 'removalDetail': removal_detail}
    if reference_designator:
        candidate['referenceDesignator'] = reference_designator
    replacement = replacement_reason = substitution = None
    new_source = None
    source_arguments = (replacement_source_container_name, replacement_source_container_instance_id,
                        replacement_lot, replacement_stock_point)
    if action == 'remove':
        if (any((replacement_product_name, replacement_product_revision, replace_reason, substitution_reason, scrap_replaced))
                or any(value is not None for value in source_arguments)):
            raise ValueError('只退料时不要传入替换或报废参数。')
        detail = candidate
    else:
        if not all(isinstance(v, str) and v.strip() for v in (replacement_product_name, replacement_product_revision)):
            raise ValueError('替换须明确新产品及固定版本。')
        obj = await ctx.resolve('Products', {'Name': replacement_product_name.strip(),
                                             'Revision': replacement_product_revision.strip()})
        replacement = reference(obj, revisioned=True)
        frozen = obj.get('IsFrozen')
        if obj.get('Status') != 1 or frozen is True or (source or actual_product_id) and frozen is not False:
            raise ValueError('替换产品版本须为活动且未冻结。')
        replacement_reason = await reason(ctx, 'ReplaceReasons', replace_reason)
        if p.sql_boolean(replacement_reason.get('IsScrapRemoved'), '替换原因报废选项') != scrap_replaced:
            raise ValueError('替换原因的报废配置与明确的 scrap_replaced 选项不一致。')
        if replacement != original:
            substitutes = row.get('ProductSubstitutes')
            if (row.get('AllowSubstitution') is not True or not isinstance(substitutes, list) or _has_next_link(requirement)
                    or sum(reference(item, revisioned=True) == replacement for item in substitutes) != 1):
                raise ValueError('替换产品并非此需求认可的固定版本替代料。')
            substitution = await reason(ctx, 'SubstitutionReasons', substitution_reason)
        elif substitution_reason:
            raise ValueError('同产品版本替换不填写替代原因。')
        source_fields, new_source = await replacement_source(mode, replacement, unit, requested, source or {}, cid,
                                                              *source_arguments)
        detail = {'bomLineItem': line, 'issueActualHistory': {'instanceId': aid},
                  'container': target, 'product': replacement, 'uom': unit, 'issueControl': mode,
                  'qtyReplaced': qty, 'qty2Replaced': 0, 'qtyIssued': qty, 'qty2Issued': 0,
                  'isScrapReplaced': scrap_replaced, 'replaceReason': wire_ref(replacement_reason),
                  'removalCandidate': candidate, **source_fields}
        if substitution:
            detail['substitutionReason'] = wire_ref(substitution)
    service = CORRECTIONS[action]
    schema, schemas = await native_contract(service)
    body = normalize_modeling_payload(service, {'container': target, 'serviceDetails': [detail]},
                                     schema, schemas, strict=True)
    if source or actual_product_id:
        await verify_correction_preview(service, body)
    args = {'action': action, 'container_name': target['name'], 'container_instance_id': cid,
            'product_name': original['name'], 'product_revision': original['revision'], 'issue_actual_history_id': aid,
            'qty': qty, 'removal_reason': removal['Name'], 'remove_difference_reason': remove_difference_reason,
            'replacement_product_name': replacement_product_name, 'replacement_product_revision': replacement_product_revision,
            'replace_reason': replace_reason, 'substitution_reason': substitution_reason, 'scrap_replaced': scrap_replaced}
    snapshot = {'environment': CAMSTAR_SHOPFLOOR_BASE_URL.rstrip('/'), 'service': service, 'issue_control': mode,
            'body': body, 'context': {key: status.get(key) for key in CONTEXT_FIELDS}, 'arguments': args,
            'balance': balance, 'line': line, 'unit': unit, 'original': original, 'replacement': replacement,
            'reasons': {'remove': removal, 'difference': difference, 'replace': replacement_reason, 'substitute': substitution}}
    if actual_product_id:
        snapshot['issued_product'] = issued_product
    if source:
        snapshot['original_source'] = source
        snapshot['original_source_states'] = source_states
    if action == 'replace' and source:
        snapshot['arguments'].update(replacement_source_container_name=source_fields.get('issueContainer', {}).get('name'),
            replacement_source_container_instance_id=source_fields.get('issueContainer', {}).get('instanceId'),
            replacement_lot=source_fields.get('issueLot'), replacement_stock_point=source_fields.get('issueStockPoint'))
        snapshot['replacement_source_state'] = new_source
    return snapshot


@mcp.tool
async def prepare_component_correction(
    action: Literal['remove', 'replace'], container_name: str, product_name: str, product_revision: str,
    issue_actual_history_id: str, qty: float, removal_reason: str, container_instance_id: str | None = None,
    remove_difference_reason: str = '', replacement_product_name: str = '', replacement_product_revision: str = '',
    replace_reason: str = '', substitution_reason: str = '', scrap_replaced: bool = False,
    replacement_source_container_name: str | None = None, replacement_source_container_instance_id: str | None = None,
    replacement_lot: str | None = None, replacement_stock_point: str | None = None,
) -> str:
    """按原凭证准备模式1–5单笔退料或替换，限单单位。替换须明确新产品版本、原因和适用的新来源。带来源或已投替代料的计划须通过原生非执行预检，实际退回去向以MES历史为准。"""
    from tools import component_issue_plans as plans
    try:
        snap = await asyncio.wait_for(correction_snapshot(
            action, container_name, product_name, product_revision, issue_actual_history_id, qty, removal_reason,
            container_instance_id, remove_difference_reason, replacement_product_name, replacement_product_revision,
            replace_reason, substitution_reason, scrap_replaced,
            **(dict(replacement_source_container_name=replacement_source_container_name,
                    replacement_source_container_instance_id=replacement_source_container_instance_id,
                    replacement_lot=replacement_lot, replacement_stock_point=replacement_stock_point)
               if any(value is not None for value in (replacement_source_container_name,
                   replacement_source_container_instance_id, replacement_lot, replacement_stock_point)) else {}),
        ), 90)
        key = uuid.uuid4().hex
        snap['marker'] = 'Codex issue ' + key
        digest = plans.digest(snap)
        with plans.db_connect() as db:
            db.execute('INSERT INTO plans VALUES (?,?,?,?,?,NULL)', (key, digest,
                       raw_json({'plan_id': key, 'marker': snap['marker'], 'snapshot': snap}), 'ready', time.time()))
        return encode({'plan_id': key, 'plan_digest': digest, 'state': 'ready',
                       'service': snap['service'], 'request_preview': snap['body'], 'balance': plans.plan_quantities(snap),
                       'submitted': False, 'confirmation_required': True, 'native_execution_verified': False})
    except (ValueError, TypeError, KeyError, AttributeError, asyncio.TimeoutError) as exc:
        return encode({'submitted': False, 'error': str(exc) or '物料退换准备超时。'})


async def correction_receipt(payload):
    """Require the native history for both incoming and outgoing sides of a replacement."""
    evidence = {'complete': False, 'verified_success': False, 'reads': []}

    async def one(label, sql):
        rows = await p.query_rows(sql)
        evidence['reads'].append({'table': label, 'rows': rows})
        if len(rows) != 1:
            raise ValueError(f'{label} 未返回唯一因果记录。')
        return rows[0]

    try:
        snap = payload['snapshot']
        service = CORRECTIONS[snap['arguments']['action']]
        cid = p.identifier(snap['body']['container']['instanceId'])
        marker = payload['marker'].replace("'", "''")
        main = await one('HistoryMainline',
            'SELECT TOP 2 HistoryMainlineId,TxnId,ContainerId,TxnTypeName,TxnServiceName,'
            'TxnParentTypeName,ReversalStatus,Comments FROM HistoryMainline '
            f"WHERE ContainerId='{cid}' AND Comments=N'{marker}'")
        mid = p.identifier(main.get('HistoryMainlineId'))
        txn = p.identifier(main.get('TxnId'))
        if (main.get('ContainerId') != cid or main.get('Comments') != payload['marker']
                or main.get('TxnTypeName') != service or main.get('TxnServiceName') != service
                or main.get('TxnParentTypeName') or number(main.get('ReversalStatus')) != 1):
            raise ValueError('物料退换主线服务、目标、标记或冲销状态不符。')
        replacing = service == 'ComponentReplace'
        table = 'ComponentReplaceHistory' if replacing else 'ComponentRemoveHistory'
        header = await one(table, f"SELECT TOP 2 {table}Id,HistoryMainlineId FROM {table} WHERE HistoryMainlineId='{mid}'")
        if header.get('HistoryMainlineId') != mid:
            raise ValueError('退换历史头与主线不符。')
        hid = p.identifier(header.get(table + 'Id'))
        swap = None
        if replacing:
            swap = await one('ComponentReplaceHistoryDetail',
                'SELECT TOP 2 ParentId,RemovalDetailsId,IssueDetailsId,ReplaceReasonId,SubstitutionReasonId,'
                f"IsScrapReplaced FROM ComponentReplaceHistoryDetail WHERE ParentId='{hid}'")
            criteria = f"RemoveHistoryDetailId='{p.identifier(swap.get('RemovalDetailsId'))}'"
        else:
            criteria = f"ComponentRemoveHistoryId='{hid}'"
        mode = snap.get('issue_control', 5)
        source = snap.get('original_source')
        destination_columns = ',TxnId,DestinationContainerId,DestinationLot,DestinationStockPoint ' if source else ' '
        removed = await one('RemoveHistoryDetail',
            'SELECT TOP 2 RemoveHistoryDetailId,ComponentRemoveHistoryId,IssueActualsHistoryId,ProductId,'
            'QtyRemoved,Qty2Removed,IssueControl,UOMId,RemovalReasonId,RemoveDifferenceReasonId' + destination_columns +
            f'FROM RemoveHistoryDetail WHERE {criteria}')
        old = snap['arguments']
        reasons = snap['reasons']
        difference = wire_ref(reasons['difference'])['instanceId'] if reasons['difference'] else None
        if (replacing and removed.get('RemoveHistoryDetailId') != swap.get('RemovalDetailsId')
                or removed.get('IssueActualsHistoryId') != old['issue_actual_history_id']
                or removed.get('ProductId') != snap.get('issued_product', snap['original'])['instanceId']
                or removed.get('UOMId') != snap['unit']['instanceId'] or number(removed.get('IssueControl')) != mode
                or number(removed.get('QtyRemoved')) != quantity(old['qty']) or number(removed.get('Qty2Removed')) != 0
                or removed.get('RemovalReasonId') != wire_ref(reasons['remove'])['instanceId']
                or (removed.get('RemoveDifferenceReasonId') or None) != difference
                or not replacing and removed.get('ComponentRemoveHistoryId') != hid):
            raise ValueError('退料明细与原发料、单位、原因或本次数量不匹配。')
        if source:
            aid = p.identifier(old['issue_actual_history_id'])
            origin = await one('IssueActualsHistory',
                'SELECT TOP 2 IssueActualsHistoryId,ProductId,ToContainerId,TxnId,FromContainerId,FromLot,FromStockPoint,FromBatchId '
                f"FROM IssueActualsHistory WHERE IssueActualsHistoryId='{aid}'")
            original_txn = next((entry['txn'] for entry in snap['balance']['actuals'] if entry['actual_id'] == aid), None)
            if (not original_txn or removed.get('TxnId') != txn or origin.get('IssueActualsHistoryId') != aid
                    or origin.get('TxnId') != original_txn or origin.get('ToContainerId') != cid
                    or origin.get('ProductId') != removed.get('ProductId')
                    or any(k not in origin or origin[k] != v for k, v in source.items())):
                raise ValueError('退料原凭证、来源或事务归因不一致。')
            evidence['original_issue_source'] = source
            evidence['native_return_destination'] = {
                key: removed.get(key) for key in ('DestinationContainerId', 'DestinationLot', 'DestinationStockPoint')
            }
        if replacing:
            substitute = wire_ref(reasons['substitute'])['instanceId'] if reasons['substitute'] else None
            if (swap.get('ParentId') != hid or swap.get('ReplaceReasonId') != wire_ref(reasons['replace'])['instanceId']
                    or (swap.get('SubstitutionReasonId') or None) != substitute
                    or p.sql_boolean(swap.get('IsScrapReplaced'), '原生替换报废选项') != old['scrap_replaced']):
                raise ValueError('替换原因、报废选项或原生父子链不匹配。')
            issue_id = p.identifier(swap.get('IssueDetailsId'))
            tracked_fields = (',a.FromBatchId,a.CDOTypeId,a.SubstitutionReasonId,a.TxnId,d.TxnId AS DetailTxnId '
                              if source else ' ')
            new = await one('IssueActualsHistory',
                'SELECT TOP 2 a.IssueActualsHistoryId,a.IssueHistoryDetailId,a.ToContainerId,a.ProductId,a.Qty,a.Qty2,'
                'a.FromContainerId,a.FromLot,a.FromStockPoint,d.ProductMaterialListItemId,d.UOMId,d.IssueControl' + tracked_fields +
                'FROM IssueActualsHistory a JOIN IssueHistoryDetail d ON d.IssueHistoryDetailId=a.IssueHistoryDetailId '
                f"WHERE a.IssueHistoryDetailId='{issue_id}'")
            p.identifier(new.get('IssueActualsHistoryId'))
            planned = snap['body'].get('serviceDetails', [{}])[0]
            expected_source = {'FromContainerId': planned.get('issueContainer', {}).get('instanceId'),
                               'FromLot': planned.get('issueLot'), 'FromStockPoint': planned.get('issueStockPoint')}
            if (new.get('IssueHistoryDetailId') != issue_id or new.get('ToContainerId') != cid
                    or new.get('ProductId') != snap['replacement']['instanceId']
                    or new.get('ProductMaterialListItemId') != snap['line']['instanceId']
                    or new.get('UOMId') != snap['unit']['instanceId'] or number(new.get('IssueControl')) != mode
                    or number(new.get('Qty')) != quantity(old['qty']) or number(new.get('Qty2')) != 0
                    or any(key not in new or (new[key] or None) != value for key, value in expected_source.items())):
                raise ValueError('替换后的实际投料与原需求和替换数量不符。')
            if source:
                from tools.component_issue_bulk import SOURCE_TYPES
                from tools.component_issue_payload import EXTERNAL_SOURCE_TYPES
                expected_type = (SOURCE_TYPES if mode in SOURCE_TYPES else EXTERNAL_SOURCE_TYPES)[mode][2]
                if (new.get('DetailTxnId') != p.identifier(new.get('TxnId')) or number(new.get('CDOTypeId')) != expected_type
                        or 'FromBatchId' not in new or new['FromBatchId']
                        or (new.get('SubstitutionReasonId') or None) != substitute):
                    raise ValueError('替换后的实际投料类型、追溯或替代原因不符。')
                evidence['replacement_issue_source'] = expected_source
        evidence.update(complete=True, verified_success=True, transaction_id=txn, mainline_id=mid,
                        verification_method='unique_marker_native_material_correction_chain')
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        evidence['error'] = str(exc)
    return evidence
