import asyncio
import copy
import json
from unittest.mock import AsyncMock

import pytest

from agent.llm_client import register_tools
from tools import component_corrections as correction, component_issue_plans as issues
from tools import container_lifecycle as life, production_reporting as production, production_station as station
from tools import production_verification as verification
from tools.component_issue_payload import build_quantity_issue, quantity_context
from tools.component_return_balance import history_balance


def key(char):
    return char * 16


C, A, B, P, L, U, M, W, S, T, F = map(key, 'abcdef01234')


def ref(name, id_, **extra):
    return {'Name': name, 'InstanceId': id_, **extra}


def run(coro):
    return json.loads(asyncio.run(coro))


def requirement(removal=True):
    return {'complete': True, 'status': 'matched', 'data': {
        'ParentContainer': ref('C', C),
        'IssueDetails': {
            'IssueControl': 5, 'QtyRequired': 10, 'QtyIssued': 10, 'NetQtyRequired': 3 if removal else 0,
            'ActualQtyIssued': 0, 'Qty2Required': 0, 'NetQty2Required': 0, 'Qty2Issued': 0, 'ActualQty2Issued': 0,
            'RemovalHistoryDetails': [ref('History', B)] if removal else [], 'ValidateQtyDifference': True,
            'Product': ref('Part', P, Revision='1'), 'BOMLineItem': ref('Line', L, Parent=ref('MO', M)),
            'UOM': ref('EA', U),
        },
    }}


def history_rows():
    actual = {'IssueActualsHistoryId': A, 'TxnId': F, 'ProductId': P, 'ToContainerId': C, 'Qty': '10',
              'Qty2': '0', 'FromContainerId': None, 'FromLot': None, 'FromStockPoint': None,
              'FromBatchId': None, 'IssueControl': '5', 'UOMId': U, 'ProductMaterialListItemId': L,
              'ReversalStatus': '1'}
    removed = {'RemoveHistoryDetailId': B, 'IssueActualsHistoryId': A, 'TxnId': F, 'ProductId': P,
               'ContainerId': C, 'QtyRemoved': '3', 'Qty2Removed': '0', 'IssueControl': '5',
               'UOMId': U, 'ReversalStatus': '1'}
    return actual, removed


def test_post_return_issue_reuses_incremental_builder_and_validates_history(monkeypatch):
    actual, removed = history_rows()
    query = AsyncMock(side_effect=[[actual], [removed], [actual], [{**removed, 'ReversalStatus': '2'}]])
    monkeypatch.setattr(production, 'query_rows', query)
    req = requirement()
    evidence = asyncio.run(history_balance(req))
    assert (evidence['gross_issued'], evidence['returned'], evidence['net_issued']) == ('10', '3', '7')
    assert evidence['actuals'][0]['available'] == '7'
    body = build_quantity_issue(req, 3, ref('Partial', F), evidence)
    assert body['serviceDetails'][0]['actualQtyIssued'] == 3
    assert 'qtyIssued' not in body['serviceDetails'][0]
    preview = quantity_context({'constraints': req['data']['IssueDetails'], 'body': body, 'return_evidence': evidence})
    assert (preview['scope'], preview['projected_net_required']) == ('post_return_issue', '0')
    with pytest.raises(ValueError):
        build_quantity_issue(req, 4, ref('Partial', F), evidence)
    with pytest.raises(ValueError):
        build_quantity_issue(req, 3, ref('Partial', F))
    with pytest.raises(ValueError, match='冲销'):
        asyncio.run(history_balance(req))


def test_material_correction_runs_existing_executor_once(monkeypatch, tmp_path):
    monkeypatch.setattr(issues, 'PLAN_DB', tmp_path / 'material.sqlite')
    monkeypatch.setattr(production, 'PLAN_DB', tmp_path / 'production.sqlite')

    async def build(action, *args, **kwargs):
        return {'service': correction.CORRECTIONS[action], 'issue_control': 5,
                'environment': issues.CAMSTAR_SHOPFLOOR_BASE_URL.rstrip('/'),
                'arguments': {'action': action, 'container_name': 'C', 'container_instance_id': C,
                              'product_name': 'Part', 'qty': 3},
                'context': {'Container': ref('C', C)}, 'balance': {'net_issued': '10'},
                'body': {'container': {'name': 'C', 'instanceId': C}, 'serviceDetails': [{'example': 'stub'}]}}

    monkeypatch.setattr(correction, 'correction_snapshot', build)
    for callback in ('get_component_requirement', 'get_component_issue_history', 'get_container_history'):
        monkeypatch.setattr(issues, callback, AsyncMock(return_value='{}'))
    post = AsyncMock(return_value='{"CompletionMsg":"committed"}')
    monkeypatch.setattr(issues, 'request', post)
    verify = AsyncMock(return_value={'complete': True, 'verified_success': True, 'verification_method': 'native'})
    monkeypatch.setattr(correction, 'correction_receipt', verify)
    for action, service in correction.CORRECTIONS.items():
        plan = run(correction.prepare_component_correction(action, 'C', 'Part', '1', A, 3, 'Reason', C))
        metadata = {k: plan[k] for k in ('plan_id', 'plan_digest')}
        assert service in issues.confirmation_summary(**metadata)
        out = run(issues.issue_components(**metadata))
        assert out['state'] == 'unknown'
        assert post.call_args.args == ('POST', '/api/' + service)
        assert post.call_args.kwargs['params']['execute'] == 'true'
        assert run(issues.issue_components(**metadata))['submitted'] is False
        assert run(issues.reconcile_component_issue(**metadata))['verified_success']
    assert post.await_count == 2


def test_removal_receipt_binds_original_actual_and_native_quantities(monkeypatch):
    mid, txn, hid, rid = map(key, '5678')
    payload = {'marker': 'Codex issue ' + 'b' * 32, 'snapshot': {
        'arguments': {'action': 'remove', 'issue_actual_history_id': A, 'qty': 3},
        'body': {'container': {'instanceId': C}},
        'unit': {'instanceId': U}, 'original': {'instanceId': P},
        'reasons': {'remove': {'Name': 'Reason', 'InstanceID': F}, 'difference': None},
    }}
    head = {'HistoryMainlineId': mid, 'TxnId': txn, 'ContainerId': C, 'Comments': payload['marker'],
            'TxnTypeName': 'ComponentRemove', 'TxnServiceName': 'ComponentRemove', 'ReversalStatus': '1'}
    header = {'ComponentRemoveHistoryId': hid, 'HistoryMainlineId': mid}
    detail = {'RemoveHistoryDetailId': rid, 'ComponentRemoveHistoryId': hid, 'IssueActualsHistoryId': A,
              'ProductId': P, 'UOMId': U, 'QtyRemoved': '3', 'Qty2Removed': '0', 'IssueControl': '5',
              'RemovalReasonId': F}
    monkeypatch.setattr(production, 'query_rows', AsyncMock(side_effect=[
        [head], [header], [detail], [head], [header], [{**detail, 'IssueActualsHistoryId': B}],
    ]))
    assert asyncio.run(correction.correction_receipt(payload))['verified_success']
    assert not asyncio.run(correction.correction_receipt(payload))['verified_success']


def test_tracked_removal_verifies_original_source_and_reports_native_destination(monkeypatch):
    mid, txn, hid, rid, original_txn = map(key, '56789')
    marker = 'Codex issue ' + 'b' * 32
    source = {'FromContainerId': '', 'FromBatchId': '', 'FromLot': 'L17', 'FromStockPoint': 'Store-A'}
    req = requirement()
    req['data']['IssueDetails']['IssueControl'] = 3
    status = {'Container': ref('C', C), 'MfgOrder': ref('Order', W), 'Spec': ref('Spec', S, Revision='A'),
              'Step': ref('Step', S), 'Operation': ref('Op', F), 'Status': 1, 'InProcess': True, 'InRework': False}
    row = req['data']['IssueDetails']
    row['BOMLineItem']['Parent'] = status['MfgOrder']
    monkeypatch.setattr(production, 'container_state', AsyncMock(return_value=(status, C)))
    monkeypatch.setattr(correction, 'get_component_requirement', AsyncMock(return_value=json.dumps(req)))
    balance = {'net_issued': str(row['QtyRequired'] - row['NetQtyRequired']), 'actuals': [
        {'actual_id': A, 'issued': '3', 'available': '3', 'source': source, 'txn': original_txn}]}
    monkeypatch.setattr(correction, 'history_balance', AsyncMock(return_value=balance))
    monkeypatch.setattr(correction, 'reason', AsyncMock(return_value={'Name': 'Reason', 'InstanceID': F}))
    monkeypatch.setattr(correction, 'native_contract', AsyncMock(return_value=({}, {})))
    monkeypatch.setattr(correction, 'normalize_modeling_payload', lambda service, body, *a, **k: body)
    preview = {'Container': ref('C', C), 'ProcessESignatures': 'true', 'ServiceDetails': [{
        'IssueActualHistory': {'InstanceId': A}, 'IssueControl': '3', 'Product': ref('Part', P),
        'RemovalDetail': {'IssueActualHistory': {'InstanceId': A}, 'IssueControl': '3', 'Product': ref('Part', P),
                          'UOM': row['UOM'], 'QtyRemoved': '3', 'Qty2Removed': '0',
                          'RemovalReason': ref('Reason', F), 'RemoveAllQty': 'false'}}]}
    preview_request = AsyncMock(side_effect=lambda *a, **k: json.dumps({'data': preview}))
    monkeypatch.setattr(correction, 'request', preview_request)
    snap = asyncio.run(correction.correction_snapshot('remove', 'C', row['Product']['Name'],
        row['Product']['Revision'], A, 3, 'Reason', C))
    assert snap['original_source'] == source and snap['issue_control'] == 3
    assert preview_request.call_args.kwargs['params']['execute'] == 'false'
    preview['ServiceDetails'][0]['RemovalDetail']['IssueActualHistory']['InstanceId'] = B
    with pytest.raises(ValueError, match='原发料凭证'):
        asyncio.run(correction.verify_correction_preview('ComponentRemove', snap['body']))
    head = {'HistoryMainlineId': mid, 'TxnId': txn, 'ContainerId': C, 'Comments': marker,
            'TxnTypeName': 'ComponentRemove', 'TxnServiceName': 'ComponentRemove', 'ReversalStatus': '1'}
    header = {'ComponentRemoveHistoryId': hid, 'HistoryMainlineId': mid}
    removed = {'RemoveHistoryDetailId': rid, 'ComponentRemoveHistoryId': hid, 'IssueActualsHistoryId': A,
               'ProductId': P, 'UOMId': U, 'IssueControl': '3', 'QtyRemoved': '3', 'Qty2Removed': '0',
               'TxnId': txn, 'RemovalReasonId': F, 'DestinationStockPoint': 'Store-B'}
    origin = {**source, 'IssueActualsHistoryId': A, 'ProductId': P, 'ToContainerId': C, 'TxnId': original_txn}
    monkeypatch.setattr(production, 'query_rows', AsyncMock(side_effect=[
        [head], [header], [removed], [origin], [head], [header], [removed], [{**origin, 'FromLot': 'Wrong'}]]))
    payload = {'marker': marker, 'snapshot': snap}
    receipt = asyncio.run(correction.correction_receipt(payload))
    assert receipt['verified_success'] and receipt['original_issue_source']['FromLot'] == 'L17'
    assert receipt['native_return_destination']['DestinationStockPoint'] == 'Store-B'
    assert not asyncio.run(correction.correction_receipt(payload))['verified_success']


def test_tracked_replacement_of_issued_substitute_binds_both_native_materials(monkeypatch):
    from scripts.component_issue_fault_harness import echo

    req = requirement()
    row = req['data']['IssueDetails']
    row.update(IssueControl=3, AllowSubstitution=True, ProductSubstitutes=[ref('Previously issued', B, Revision='B')])
    cid, source = C, {'FromContainerId': '', 'FromBatchId': '', 'FromLot': 'Prior lot', 'FromStockPoint': 'Prior stock'}
    mid, txn, hid, rid, original_txn = map(key, '56789')
    status = {'Container': ref('C', cid), 'MfgOrder': row['BOMLineItem']['Parent'],
              'Spec': ref('Spec', S, Revision='A'), 'Step': ref('Step', S), 'Operation': ref('Op', F),
              'Status': 1, 'InProcess': True, 'InRework': False}
    monkeypatch.setattr(production, 'container_state', AsyncMock(return_value=(status, cid)))
    monkeypatch.setattr(correction, 'get_component_requirement', AsyncMock(return_value=json.dumps(req)))
    monkeypatch.setattr(correction, 'history_balance', AsyncMock(return_value={'net_issued': '7', 'actuals': [
        {'actual_id': A, 'issued': '3', 'available': '3', 'source': source,
         'txn': original_txn, 'actual_product_id': B}]}))
    monkeypatch.setattr(correction.ReadContext, 'resolve', AsyncMock(
        return_value={'Name': 'Part', 'InstanceID': P, 'Revision': '1', 'Status': 1, 'IsFrozen': False}))
    monkeypatch.setattr(correction, 'reason', AsyncMock(
        return_value={'Name': 'Reason', 'InstanceID': F, 'IsScrapRemoved': False}))
    monkeypatch.setattr(correction, 'native_contract', AsyncMock(return_value=({}, {})))
    monkeypatch.setattr(correction, 'normalize_modeling_payload', lambda service, body, *a, **k: body)

    async def preview(method, path, *, body, params, **kwargs):
        assert (method, path, params['execute']) == ('POST', '/api/ComponentReplace', 'false')
        return json.dumps({'data': {**echo(body), 'ProcessESignatures': 'true'}})

    monkeypatch.setattr(correction, 'request', preview)
    snap = asyncio.run(correction.correction_snapshot('replace', 'C', 'Part', '1', A, 3, 'Reason', cid,
        replacement_product_name='Part', replacement_product_revision='1', replace_reason='Reason',
        replacement_lot='New lot', replacement_stock_point='New stock'))
    detail = snap['body']['serviceDetails'][0]
    assert detail['removalCandidate']['product']['instanceId'] == B
    assert detail['product']['instanceId'] == P and detail['issueLot'] == 'New lot'

    marker = 'Codex issue ' + 'b' * 32
    head = {'HistoryMainlineId': mid, 'TxnId': txn, 'ContainerId': cid, 'Comments': marker,
            'TxnTypeName': 'ComponentReplace', 'TxnServiceName': 'ComponentReplace', 'ReversalStatus': '1'}
    header = {'ComponentReplaceHistoryId': hid, 'HistoryMainlineId': mid}
    swap = {'ParentId': hid, 'RemovalDetailsId': rid, 'IssueDetailsId': L,
            'ReplaceReasonId': F, 'IsScrapReplaced': 'false'}
    removed = {'RemoveHistoryDetailId': rid, 'IssueActualsHistoryId': A, 'ProductId': B, 'UOMId': U,
               'IssueControl': '3', 'QtyRemoved': '3', 'Qty2Removed': '0', 'TxnId': txn, 'RemovalReasonId': F}
    origin = {**source, 'IssueActualsHistoryId': A, 'ProductId': B, 'ToContainerId': cid, 'TxnId': original_txn}
    incoming = {'IssueActualsHistoryId': T, 'IssueHistoryDetailId': L, 'ToContainerId': cid, 'ProductId': P,
                'ProductMaterialListItemId': L, 'UOMId': U, 'IssueControl': '3', 'Qty': '3', 'Qty2': '0',
                'FromContainerId': '', 'FromLot': 'New lot', 'FromStockPoint': 'New stock', 'FromBatchId': '',
                'CDOTypeId': '6940', 'TxnId': txn, 'DetailTxnId': txn}
    sequence = [[head], [header], [swap], [removed], [origin]]
    monkeypatch.setattr(production, 'query_rows', AsyncMock(side_effect=[
        *sequence, [incoming], *sequence, [{**incoming, 'FromLot': 'Wrong lot'}]]))
    payload = {'marker': marker, 'snapshot': snap}
    receipt = asyncio.run(correction.correction_receipt(payload))
    assert receipt['verified_success'], receipt
    assert receipt['replacement_issue_source']['FromLot'] == 'New lot'
    assert not asyncio.run(correction.correction_receipt(payload))['verified_success']


@pytest.mark.parametrize('action,service', [*life.SERVICES.items(), ('close','DBClose')])
def test_lifecycle_uses_station_executor_and_native_receipt(monkeypatch, tmp_path, action, service):
    monkeypatch.setattr(production, 'PLAN_DB', tmp_path / 'production.sqlite')
    monkeypatch.setattr(issues, 'PLAN_DB', tmp_path / 'material.sqlite')
    status = {'Status': 1, 'InProcess': False, 'Workflow': ref('WF', W, Revision='A'), 'Step': ref('S', S),
              'ContainerLevel': ref('BOX', L)}
    state = {'ContainerId': C, 'Status': '1', 'InProcess': 'false', 'InRework': 'false', 'isCarrier': 'false',
             'ChildCount': '0', 'CurrentHoldCount': '0', 'ProductionComplete': 'false',
             'WorkflowStepId': S, 'CurrentStepPass': '1', 'Qty': '10', 'Qty2': '0', 'UOMId': U, 'UOM2Id': None}
    after = {**state, 'Status': '2'} if action == 'close' else {**state, 'WorkflowStepId': T}
    monkeypatch.setattr(production, 'container_state', AsyncMock(return_value=(status, C)))
    state_read = AsyncMock(side_effect=[copy.deepcopy(state), copy.deepcopy(state), after, after])
    monkeypatch.setattr(life, 'persistent_state', state_read)
    monkeypatch.setattr(life, 'persistent_step', AsyncMock(return_value={'WorkflowId': W}))
    monkeypatch.setattr(life.ReadContext, 'resolve', AsyncMock(return_value={'AllowMove': True}))
    monkeypatch.setattr(life, 'destination', AsyncMock(return_value={
        'workflow': {'name': 'New', 'revision': 'B', 'instanceId': W, 'useROR': False},
        'step': {'WorkflowStepName': 'Target', 'WorkflowStepId': T}, 'spec': {'instanceId': F},
    }))
    monkeypatch.setattr(production, 'request', AsyncMock(return_value='{"CompletionMsg":"Submitted"}'))
    opts = {} if action == 'close' else {'target_workflow_name': 'New', 'target_workflow_revision': 'B',
                                       'target_step_name': 'Target'}
    if service == 'DBClose':
        from tools import shopfloor_hpe
        opts.update(engine='hpe_exclusive',change_status_reason='Reason')
        monkeypatch.setattr(life.ReadContext,'resolve',AsyncMock(return_value=dict(Name='Reason',InstanceID=F,IsFrozen=False)))
        monkeypatch.setattr(shopfloor_hpe,'guard',AsyncMock())
    result = run(station.prepare_production_station_transition('C', action, C, **opts))
    assert result['state'] == 'ready', result
    mid, hid, txn = key('7'), key('8'), key('9')
    marker = result['request']['comments']
    head = {'HistoryMainlineId': mid, 'HistoryId': hid, 'TxnId': txn, 'ContainerId': C, 'ContainerName': 'C',
            'TxnTypeName': service, 'TxnServiceName': service, 'TxnParentTypeName': None, 'Comments': marker,
            'WorkflowStepId': S, 'StepPass': '1', 'ReversalStatus': '1'}
    move = {'MoveHistoryId': key('6'), 'HistoryMainlineId': mid, 'HistoryId': hid, 'TxnId': txn,
            'StepId': S, 'ToStepId': T, 'ToSpecId': F, 'MoveAllQty': 'true', 'CloseFlag': 'false',
            **{k: state[k] for k in ('Qty', 'Qty2', 'UOMId', 'UOM2Id')}}

    async def query(sql):
        return [move] if 'FROM MoveHistory' in sql else [head]

    monkeypatch.setattr(production, 'query_rows', query)
    ids = {k: result[k] for k in ('plan_id', 'plan_digest')}
    assert run(station.execute_production_station_transition(**ids))['state'] == 'unknown'
    assert production.request.call_args.args == ('POST', '/api/' + service)
    assert run(verification.verify_production_transaction(**ids))['transaction_verified']
    assert run(station.execute_production_station_transition(**ids))['submitted'] is False
    production.request.assert_awaited_once()


def test_recovery_tools_register():
    tools = {entry['function']['name'] for entry in asyncio.run(register_tools())}
    assert {'prepare_component_correction', 'issue_components', 'reconcile_component_issue',
            'prepare_production_station_transition', 'execute_production_station_transition',
            'verify_production_transaction'} <= tools


@pytest.mark.parametrize('action', ['close', 'nonstandard_move'])
def test_related_lifecycle_prepares_and_claims_the_complete_hierarchy(monkeypatch, tmp_path, action):
    monkeypatch.setattr(production, 'PLAN_DB', tmp_path / 'production.sqlite')
    monkeypatch.setattr(issues, 'PLAN_DB', tmp_path / 'material.sqlite')
    before = {'ContainerId': C, 'ContainerName': 'C', 'CDOTypeId': '1040', 'Status': '1',
              'InProcess': 'false', 'InRework': 'false', 'isCarrier': 'false', 'ParentContainerId': '',
              'ChildCount': '1', 'CurrentHoldCount': '0', 'ProductionComplete': 'false',
              'CurrentStatusId': M, 'WorkflowStepId': S, 'SpecId': F, 'CurrentStepPass': '1',
              'Qty': '10', 'Qty2': '0', 'UOMId': U, 'UOM2Id': None}
    child = {**before, 'ContainerId': A, 'ContainerName': 'Child', 'ParentContainerId': C, 'ChildCount': '0'}
    view = {'root_id': C, 'containers': {C: before, A: child}, 'children': {C: [A], A: []}, 'carriers': {}}
    monkeypatch.setattr(life, 'scope_view', AsyncMock(return_value=view))
    state = {C: before, A: child}

    async def current(name, cid):
        return {'Status': 1, 'Step': ref('S', S), 'Workflow': ref('WF', W),
                'ContainerLevel': ref('BOX', L)}, cid

    async def query(sql):
        if 'WHERE CurrentStatusId' in sql:
            return [{'ContainerId': C}, {'ContainerId': A}]
        return []

    async def request(method, path, *, body, params, **kwargs):
        calls.append(params['execute'])
        if params['execute'] == 'true':
            return '{}'
        data = {'Container': ref('C', C), 'Comments': body['comments'], 'ESigRequirement': None,
                'AdditionalESigReqs': [], 'IncludeChildren': 'true', 'ChildCount': '1', 'ProcessESignatures': 'true'}
        if action == 'nonstandard_move':
            data.update(MoveAllQty='true', Close='false', ToWorkflow=ref('New', W, Revision='B', UseRor='false'),
                        ToSpecStep=ref('Target', T, Parent={'InstanceId': W}))
        return json.dumps({'data': data})

    calls = []
    monkeypatch.setattr(production, 'container_state', current)
    monkeypatch.setattr(production, 'query_rows', query)
    monkeypatch.setattr(production, 'request', request)
    monkeypatch.setattr(life, 'persistent_state', AsyncMock(side_effect=lambda cid: state[cid]))
    monkeypatch.setattr(life, 'persistent_step', AsyncMock(return_value={'WorkflowId': W}))
    monkeypatch.setattr(life.ReadContext, 'resolve', AsyncMock(return_value={'AllowMove': True}))
    monkeypatch.setattr(life, 'destination', AsyncMock(return_value={
        'workflow': {'name': 'New', 'revision': 'B', 'instanceId': W, 'useROR': False},
        'step': {'WorkflowStepName': 'Target', 'WorkflowStepId': T}, 'spec': {'instanceId': F},
    }))
    options = {} if action == 'close' else {'target_workflow_name': 'New', 'target_workflow_revision': 'B',
                                          'target_step_name': 'Target'}
    incomplete = run(station.prepare_production_station_transition('C', action, C, related_container_ids=[B], **options))
    assert incomplete['executable'] is False and calls == []
    plan = run(station.prepare_production_station_transition('C', action, C, related_container_ids=[A], **options))
    assert plan['state'] == 'ready', plan
    assert {row['instanceId'] for row in plan['confirmation_scope']['participants']} == {A, C}
    ids = {key: plan[key] for key in ('plan_id', 'plan_digest')}
    assert 'Child' in production.confirmation_summary(**ids)
    assert run(station.execute_production_station_transition(**ids))['state'] == 'unknown'
    assert calls == ['false', 'false', 'true']
    with pytest.raises(ValueError, match='未核实'):
        production.ensure_no_unresolved_throughput(A)
    assert run(station.execute_production_station_transition(**ids))['submitted'] is False
    stored = run(production.get_container_throughput_plan(plan['plan_id']))['plan']['snapshot']
    after = {**before, 'Status': '2', 'ChildCount': '0'} if action == 'close' else {**before, 'WorkflowStepId': T}
    changed_child = {**child, 'Status': '2'} if action == 'close' else {**child, 'WorkflowStepId': T}
    if action == 'nonstandard_move':
        monkeypatch.setattr(production, 'query_rows', AsyncMock(side_effect=[[{'ContainerId': A}], [{'ContainerId': A}], []]))
    with pytest.raises(ValueError, match='关联容器实际'):
        asyncio.run(life.scope_receipt(stored, after))
    state[A] = changed_child
    assert asyncio.run(life.scope_receipt(stored, after))['scope_verified']


def test_active_workflow_preview_requires_native_workflow_validation(monkeypatch):
    row = {'ContainerId': C}
    activity = {'ActivityStepId': S}
    body = {'container': {'name': 'C', 'instanceId': C}}
    data = {'Container': ref('C', C), 'ESigRequirement': None, 'AdditionalESigReqs': [], 'ProcessESignatures': 'true',
            'ActivityWorkflowAllowed': 'true', 'ActivityWorkflowValidation': 'true', 'CurrentActivity': ref('S', S)}
    request = AsyncMock(side_effect=lambda *a, **k: json.dumps({'data': data}))
    monkeypatch.setattr(production, 'request', request)
    assert asyncio.run(life.native_preview('Close', body, row, None, activity))['ActivityWorkflowAllowed'] == 'true'
    assert request.call_args.kwargs['params']['execute'] == 'false'
    data['ActivityWorkflowValidation'] = 'false'
    with pytest.raises(ValueError, match='活动流程'):
        asyncio.run(life.native_preview('Close', body, row, None, activity))
    data['ActivityWorkflowValidation'] = 'true'
    del data['ESigRequirement']
    assert asyncio.run(life.native_preview('Close', body, row, None, activity))['unreported_signature_fields'] == ['ESigRequirement']
    data['ProcessESignatures'] = 'false'
    with pytest.raises(ValueError, match='签名'):
        asyncio.run(life.native_preview('Close', body, row, None, activity))


def test_activity_receipt_requires_the_same_workflow_activity_and_task(monkeypatch):
    before = {'ActivityWorkflowStatusId': A, 'ContainerId': C, 'ActivityStatusId': B,
              'ActivityStepId': S, 'ActivityEndProcessing': 'false', 'ActivityState': '1', 'LastCompletedTaskId': P}
    current = {**before, 'CurrentStatusId': M}
    monkeypatch.setattr(life, 'activity_context', AsyncMock(side_effect=[current, {**current, 'LastCompletedTaskId': W}]))
    snap = {'container_id': C, 'activity_context': before}
    evidence = asyncio.run(life.scope_receipt(snap, {'ActivityWorkflowStatusId': A}))
    assert evidence['preserved_activity_workflow'] == current
    with pytest.raises(ValueError, match='活动状态发生变化'):
        asyncio.run(life.scope_receipt(snap, {'ActivityWorkflowStatusId': A}))


def test_tracked_carrier_close_limits_effect_to_the_selected_member(monkeypatch):
    member = {'ContainerId': C, 'ContainerName': 'Member', 'CDOTypeId': '1040', 'Status': '1',
              'InProcess': 'false', 'InRework': 'false', 'CurrentHoldCount': '0', 'isCarrier': 'false',
              'CurrentStatusId': M, 'WorkflowStepId': S, 'ParentContainerId': A, 'CarrierId': B, 'ChildCount': '0'}
    tracking_root = {**member, 'ContainerId': A, 'ContainerName': 'Tracking root', 'isCarrier': 'true',
                     'ChildCount': '1', 'ParentContainerId': '', 'CarrierId': ''}
    link = {'ResourceId': B, 'isTrackingContainerId': A, 'isCarrier': 'true', 'isAssociatedCarrierId': B}
    view = {'root_id': A, 'containers': {A: tracking_root, C: member}, 'children': {A: [C], C: []},
            'carriers': {B: {'members': [member], 'tracking_identity': link}}}
    monkeypatch.setattr(life, 'scope_view', AsyncMock(return_value=view))
    monkeypatch.setattr(life, 'persistent_state', AsyncMock(return_value=tracking_root))
    scope = asyncio.run(life.related_scope(C, member, {'action': 'close', 'related_container_ids': [A]}))
    assert scope['affected'] == [C] and scope['carriers'][B]['members'] == [C]
    with pytest.raises(ValueError, match='关闭载具跟踪根'):
        asyncio.run(life.related_scope(A, tracking_root, {'action': 'close', 'related_container_ids': [C]}))
    view['carriers'][B]['tracking_identity'] = {**link, 'isAssociatedCarrierId': P}
    with pytest.raises(ValueError, match='双向核实'):
        asyncio.run(life.related_scope(C, member, {'action': 'close', 'related_container_ids': [A]}))
