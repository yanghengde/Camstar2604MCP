"""Exercise reason and group changes offline against captured request schema subsets."""
import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from tools import catalog_modeling as catalog


ID = '00000000000000ab'
MEMBER = '00000000000000cd'
ROOT = {'InstanceID': ID, 'Name': 'G'}
ENTRY = {'Name': 'A', 'InstanceID': MEMBER}
GROUPS = {'CompDefectReasonGroups': 'ComponentDefectReasons',
          'LocalReworkReasonGroups': 'LocalReworkReasons',
          'ContDefectReasonGroups': 'ContainerDefectReasons',
          'ReworkReasonGroups': 'ReworkReasons'}


def run(coro):
    return json.loads(asyncio.run(coro))


@pytest.fixture
def write(monkeypatch):
    data = json.loads(Path(__file__).with_name('fixtures').joinpath('production_contracts.json').read_text('utf8'))
    contracts = {c['name']: c for c in data['contracts']}

    async def contract(entity, method, path):
        source = contracts[entity]
        assert method.lower() in source['paths'][path]
        ref = '#/components/schemas/' + source['request_schema']
        return {'requestBody': {'content': {'application/json': {'schema': {'$ref': ref}}}}}, source['schemas']

    monkeypatch.setattr(catalog.native, 'read_operation_contract', contract)
    monkeypatch.setattr(catalog, '_find', AsyncMock(return_value=[]))
    monkeypatch.setattr(catalog.ReadContext, 'get', AsyncMock(side_effect=AssertionError('unexpected read')))
    submit = AsyncMock(return_value='{}')
    monkeypatch.setattr(catalog, 'request', submit)
    return submit


@pytest.mark.parametrize('entity', ['ComponentDefectReasons', 'LocalReworkReasons', 'RemoveDifferenceReasons'])
def test_reason_mutations(monkeypatch, write, entity):
    after = {**ENTRY, 'Description': 'checked'}
    monkeypatch.setattr(catalog.ReadContext, 'resolve', AsyncMock(return_value=after))
    created = run(catalog.create_catalog_item(entity, {'Name': 'A', 'Description': 'checked'}))
    assert created['field_checks'] == {'Name': True, 'Description': True}
    assert write.call_args.args == ('POST', '/api/' + entity)
    updated = run(catalog.update_catalog_item(entity, MEMBER, 'A', {'description': 'checked'}))
    assert updated['field_checks'] == {'Description': True}
    assert write.call_args.args == ('PUT', '/api/' + entity + '/' + MEMBER)
    assert write.call_args.kwargs['body'] == {'description': 'checked'}
    catalog._find.return_value = [ENTRY]
    assert 'error' in run(catalog.create_catalog_item(entity, {'name': 'A'}))
    assert 'error' in run(catalog.delete_catalog_item(entity, MEMBER, 'A'))
    assert write.await_count == 2


@pytest.mark.parametrize('entity', GROUPS)
def test_group_creation_and_detail(monkeypatch, write, entity):
    full = {**ROOT, 'Entries': [ENTRY], 'Groups': [], 'ResolvedEntries': [ENTRY], 'DefaultForObjectTypes': []}
    resolve = AsyncMock(side_effect=[ENTRY, ROOT, ROOT])
    monkeypatch.setattr(catalog.ReadContext, 'resolve', resolve)
    get = AsyncMock(return_value=full)
    monkeypatch.setattr(catalog.ReadContext, 'get', get)
    result = run(catalog.create_catalog_item(entity, {'name': 'G', 'entries': [{'name': 'A'}]}))
    assert resolve.await_args_list[0].args[0] == GROUPS[entity]
    assert write.call_args.kwargs['body']['entries'] == [{'name': 'A', 'instanceId': MEMBER}]
    assert result['field_checks'] == {'Name': True, 'Entries': True}
    detail = run(catalog.get_catalog_item(entity, instance_id=ID, include_details=True))
    assert detail['complete'] and detail['data']['ResolvedEntries'] == [ENTRY]
    assert '$expand' not in get.call_args.args[2]
    assert 'Groups' in get.call_args.args[2]['$select']


@pytest.mark.parametrize('entity', GROUPS)
@pytest.mark.parametrize('action', ['add', 'delete'])
def test_group_delta_and_readback(monkeypatch, write, entity, action):
    adding = action == 'add'
    before = {**ROOT, 'Entries': [] if adding else [ENTRY]}
    after = {**ROOT, 'Entries': [ENTRY] if adding else []}
    monkeypatch.setattr(catalog.ReadContext, 'resolve', AsyncMock(side_effect=[ROOT, ENTRY, ROOT] if adding else [ROOT, ROOT]))
    monkeypatch.setattr(catalog.ReadContext, 'get', AsyncMock(side_effect=[before, after]))
    delta = {'listItemAction': action, 'value' if adding else 'key': {'name': 'A'}}
    result = run(catalog.update_catalog_item(entity, ID, 'G', {'entries-Expanded': [delta]}))
    assert result['field_checks'] == {'Entries': True}
    assert write.await_count == 1


@pytest.mark.parametrize('entity', ['ContDefectReasonGroups', 'ReworkReasonGroups'])
def test_group_list_does_not_report_unexpanded_members(monkeypatch, entity):
    get = AsyncMock(return_value={'value': [{**ROOT, 'Entries': [], 'Groups': [], 'ResolvedEntries': []}]})
    monkeypatch.setattr(catalog.ReadContext, 'get', get)
    result = run(catalog.list_catalog_items(entity, name='G'))
    assert result['rows'] == [ROOT]
    assert get.call_args.kwargs['params']['$select'] == 'InstanceID,Name'
    assert get.call_args.kwargs['params']['$filter'] == "Name eq 'G'"


@pytest.mark.parametrize('entity', ['ContDefectReasonGroups', 'ReworkReasonGroups'])
def test_subgroup_stays_in_same_catalog(monkeypatch, write, entity):
    child = {**ENTRY, 'Groups': []}
    resolve = AsyncMock(side_effect=[child, child, ROOT])
    monkeypatch.setattr(catalog.ReadContext, 'resolve', resolve)
    monkeypatch.setattr(catalog.ReadContext, 'get', AsyncMock(return_value={**ROOT, 'Groups': [ENTRY]}))
    result = run(catalog.create_catalog_item(entity, {'name': 'G', 'groups': [{'name': 'A'}]}))
    assert all(call.args[0] == entity for call in resolve.await_args_list)
    assert result['field_checks']['Groups']
    assert write.call_args.kwargs['body']['groups'] == [{'name': 'A', 'instanceId': MEMBER}]


@pytest.mark.parametrize('fields', [
    {'entries': []}, {'entries-Expanded': []}, {'resolvedEntries': []}, {'newEntry': {'name': 'A'}}, {'isFrozen': True},
    {'groups-Expanded': [{'listItemAction': 'add', 'value': {'name': 'G'}}]},
    {'entries-Expanded': [{'listItemAction': 'delete', 'index': 0}]},
    {'entries-Expanded': [{'listItemAction': 'add', 'value': {'cdoTypeName': 'Other'}}]},
])
def test_no_blind_replacement_or_self_reference(monkeypatch, write, fields):
    monkeypatch.setattr(catalog.ReadContext, 'resolve', AsyncMock(return_value=ROOT))
    assert 'error' in run(catalog.update_catalog_item('CompDefectReasonGroups', ID, 'G', fields))
    write.assert_not_awaited()


def test_group_reference_protection(monkeypatch, write):
    entity = 'CompDefectReasonGroups'
    resolve = AsyncMock(side_effect=[ENTRY, ENTRY, {**ENTRY, 'IsFrozen': True}, {**ENTRY, 'Groups': [ROOT]}])
    monkeypatch.setattr(catalog.ReadContext, 'resolve', resolve)
    dup = {'name': 'G', 'entries': [{'name': 'A'}, {'instanceId': MEMBER}]}
    assert '重复' in run(catalog.create_catalog_item(entity, dup))['error']
    assert '冻结' in run(catalog.create_catalog_item(entity, {'name': 'G', 'entries': [{'name': 'A'}]}))['error']
    assert '循环' in run(catalog.create_catalog_item(entity, {'name': 'G', 'groups': [{'name': 'A'}]}))['error']
    write.assert_not_awaited()


@pytest.mark.parametrize('before', [{**ROOT, 'Entries': [ENTRY]}, {**ROOT, 'Entries': [], 'Entries@odata.nextLink': 'next'}])
def test_incomplete_or_duplicate_add(monkeypatch, write, before):
    monkeypatch.setattr(catalog.ReadContext, 'resolve', AsyncMock(side_effect=[ROOT, ENTRY]))
    monkeypatch.setattr(catalog.ReadContext, 'get', AsyncMock(return_value=before))
    fields = {'entries-Expanded': [{'listItemAction': 'add', 'value': {'name': 'A'}}]}
    assert 'error' in run(catalog.update_catalog_item('LocalReworkReasonGroups', ID, 'G', fields))
    write.assert_not_awaited()


def test_timeout_no_resubmit(write):
    write.return_value = '❌ Request timed out'
    result = run(catalog.create_catalog_item('LocalReworkReasons', {'name': 'A'}))
    assert result['submission_state'] == 'unknown' and result['readback_required']
    write.assert_awaited_once()


def test_partial_readback_requires_review(monkeypatch, write):
    monkeypatch.setattr(catalog.ReadContext, 'resolve', AsyncMock(return_value=ROOT))
    result = run(catalog.update_catalog_item('LocalReworkReasons', ID, 'G', {'description': 'changed'}))
    assert result['readback_required'] and result['field_checks'] == {'description': False}
    write.assert_awaited_once()


def test_locked_target_and_missing_member(monkeypatch, write):
    resolve = AsyncMock(side_effect=[{**ROOT, 'InstanceLocked': True}, ValueError('未唯一匹配')])
    monkeypatch.setattr(catalog.ReadContext, 'resolve', resolve)
    assert '锁定' in run(catalog.update_catalog_item('LocalReworkReasons', ID, 'G', {'notes': 'x'}))['error']
    result = run(catalog.create_catalog_item('CompDefectReasonGroups', {'name': 'G', 'entries': [{'name': 'B'}]}))
    assert '未唯一匹配' in result['error']
    write.assert_not_awaited()
