"""No live submissions. Exercise the actual preflight, routes and two readback checks."""
import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from core.catalog_reads import PROJECTED, VERSIONED
from tools import catalog_deletion as d, catalog_modeling as c, catalog_reads

ID = '0000000000001234'
NAME = "A'B"
ABSENT = '❌ HTTP 404 Error\nURL: redacted'
OP = {'parameters': [{'name': 'key', 'in': 'path', 'schema': {'type': 'string'}, 'required': True}],
      'responses': {'200': {'description': 'Success'}}}


def run(coro):
    return json.loads(asyncio.run(coro))


def sql_row(g):
    return {'TargetId': ID, 'TargetName': NAME, 'ChangeCount': '3', 'IsFrozen': 'false',
            **{f'N{i}': '0' for i in range(len(d.COMMON + d.LINKS[g]))}}


def target(g):
    return {**dict.fromkeys(catalog_reads.fields(g, True)), 'InstanceID': ID, 'Name': NAME,
            'IsFrozen': False, 'InstanceLocked': False, 'Entries': [], 'Groups': [],
            'ResolvedEntries': [], 'DefaultForObjectTypes': []}


@pytest.fixture
def io(monkeypatch):
    async def swagger(g, method, path):
        if method == 'DELETE':
            return OP, {}
        return {'requestBody': {'content': {'application/json': {'schema': {'type': 'object'}}}}}, {}
    monkeypatch.setattr(c.native, 'read_operation_contract', swagger)
    get, query, submit = AsyncMock(), AsyncMock(), AsyncMock()
    monkeypatch.setattr(d.ReadContext, 'get', get)
    monkeypatch.setattr(d, 'query_rows', query)
    monkeypatch.setattr(d, 'request', submit)
    return get, query, submit


@pytest.mark.parametrize('g', sorted(d.ENABLED))
def test_clean_delete(io, g):
    get, query, submit = io
    get.side_effect = [target(g)] * (3 if g in d.CHECK_GROUPS else 2) + [{'value': []}]
    query.return_value = [sql_row(g)]
    submit.side_effect = ['✅ DELETE succeeded (HTTP 200, empty body).', ABSENT]
    out = run(c.delete_catalog_item(g, ID, NAME))
    assert out['original_instance_missing'] and not out['readback_required']
    assert [call.args for call in submit.await_args_list] == [
        (m, f'/api/{g}/{ID}') for m in ('DELETE', 'GET')]
    assert query.await_count == 2
    assert ID in d.sql(g, ID) and NAME not in d.sql(g, ID)
    assert get.await_args.kwargs['params']['$filter'] == "Name eq 'A''B'"


@pytest.mark.parametrize('g', sorted(d.ENABLED))
def test_references_block_both_preview_and_execution(io, g):
    get, query, submit = io
    get.return_value = target(g)
    row = sql_row(g)
    row['N0'] = '1'
    query.return_value = [row]
    preview = run(c.get_catalog_item(g, instance_id=ID, view='deletion_impact'))
    assert preview['complete'] and preview['decision'] == 'blocked'
    assert d.COMMON[0] in preview['blockers']
    assert run(c.delete_catalog_item(g, ID, NAME))['submission_state'] == 'not_submitted'
    submit.assert_not_awaited()


@pytest.mark.parametrize('patch', [
    {'IsFrozen': True}, {'InstanceLocked': True}, {'InstanceLocked': None},
    {'Name': 'other'}, {'InstanceID': '0' * 16}, {'Entries': [{}]}, {'Groups': [{}]},
    {'ResolvedEntries': [{}]}, {'DefaultForObjectTypes': [5]}, {'Entries@odata.nextLink': 'more'}])
def test_group_protections(io, patch):
    get, query, submit = io
    g = 'BuyReasonGroups'
    get.return_value = {**target(g), **patch}
    query.return_value = [sql_row(g)]
    assert 'error' in run(c.delete_catalog_item(g, ID, NAME))
    submit.assert_not_awaited()


@pytest.mark.parametrize('change', [{'TargetName': 'other'}, {'N0': None}, {'N1': 1}, {'ChangeCount': '4'}])
def test_drift_or_invalid_query(io, change):
    get, query, submit = io
    g = 'PriorityCodes'
    get.return_value = target(g)
    query.side_effect = [[sql_row(g)], [{**sql_row(g), **change}]]
    out = run(c.delete_catalog_item(g, ID, NAME))
    assert out['decision'] == 'unknown' and not out['complete']
    submit.assert_not_awaited()


@pytest.mark.parametrize('replies', [
    [TimeoutError()], ['❌ HTTP 500 Error private'], ['{"success":false}'], ['{"ErrorCode":1}'],
    ['{}', '❌ HTTP 403 Error private'], ['{}', '{}'], ['{}', ABSENT]])
def test_no_retry_or_false_success(io, replies):
    get, query, submit = io
    g = 'Occupations'
    get.side_effect = [target(g), target(g), {'value': [target(g)]}]
    query.return_value = [sql_row(g)]
    submit.side_effect = replies
    out = run(c.delete_catalog_item(g, ID, NAME))
    assert out['submission_state'] == 'unknown' and out['readback_required']
    assert 'private' not in str(out)
    assert sum(call.args[0] == 'DELETE' for call in submit.await_args_list) == 1


def test_contracts_and_no_bypass(io):
    assert set(d.LIMITS) == PROJECTED - d.ENABLED
    assert set(d.REVISION_LIMITS) == VERSIONED - {'isImages'}
    for g in PROJECTED:
        assert run(c.get_catalog_contract(g, 'delete'))['write_enabled'] == (g in d.ENABLED | d.guarded.ENTITIES | d.guarded.typed.DIRECT)
        if g not in d.ENABLED | d.guarded.ENTITIES | d.guarded.typed.DIRECT:
            assert 'error' in run(c.delete_catalog_item(g, ID, NAME))
    for g in d.REVISION_LIMITS:
        contract = run(c.get_catalog_contract(g, 'revise'))
        assert contract['write_enabled'] is False
        assert contract['revision_alternatives']
        if g == 'Bills':
            assert {item['tool'] for item in contract['revision_alternatives']} == {'prepare_bom_change', 'revise_catalog_item'}
        for action in ('create_revision', 'set_current'):
            assert 'error' in run(c.revise_catalog_item(g, action, NAME, '2', ID, '1'))
    with pytest.raises(ValueError):
        d.contract('Occupations', {**OP, 'requestBody': {}})
    assert 'error' in run(c.delete_catalog_item('Occupations', ID, NAME, '1'))
    for mock in io:
        mock.assert_not_awaited()
