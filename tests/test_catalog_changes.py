"""All writes use a mock transport and a projection of deployed Swagger schemas."""
import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from core.catalog_reads import PROJECTED
from tools import catalog_modeling as catalog, catalog_changes as changes, catalog_reads, site_policy_catalog

ID = '00000000000000ab'
MEMBER = '00000000000000cd'
SCHEMAS = json.loads(Path(__file__).with_name('fixtures').joinpath('catalog_change_fields.json').read_text('utf8'))


def run(coro):
    return json.loads(asyncio.run(coro))


def record(g, **attrs):
    row = dict.fromkeys(catalog_reads.fields(g, True))
    row.update(Name='A', InstanceID=ID, IsFrozen=False, InstanceLocked=False)
    return {**row, **attrs}


@pytest.fixture
def io(monkeypatch):
    async def swagger(entity, method, path):
        schema = SCHEMAS['contracts'][entity]
        return {'requestBody': {'content': {'application/json': {'schema': schema}}}}, SCHEMAS['schemas']
    monkeypatch.setattr(catalog.native, 'read_operation_contract', swagger)
    get = AsyncMock()
    monkeypatch.setattr(catalog.ReadContext, 'get', get)
    submit = AsyncMock(return_value='{"private":"hidden"}')
    monkeypatch.setattr(catalog, 'request', submit)
    return get, submit


@pytest.mark.parametrize('g', sorted(changes.CREATABLE - changes.connections.ENTITIES - changes.special.CREATE))
def test_create_then_read_by_name_and_id(io, g):
    get, submit = io
    body = {'name': 'A', 'description': 'd'}
    if g == 'EMailMessages':
        body.update(sender='sender@example.invalid', subject='Test', message='Body')
    if g in changes.definitions.ENTITIES:
        from scripts.validate_modeling_p5_12 import examples
        body.update(examples({'name': 'Label', 'instanceId': MEMBER})[g])
    if g in changes.LABELS:
        body['labelValue'] = 'label'
    if g == 'PriorityCodes':
        body['relativePriority'] = 0
    after = record(g, **{k[0].upper()+k[1:]: v for k, v in body.items()})
    reads = [{'value': []}, {'value': [after]}, after]
    if g == changes.definitions.PORTAL:
        reads.insert(0, record('MessageCategoryLabels', Name='Label', InstanceID=MEMBER))
    get.side_effect = reads
    result = run(catalog.create_catalog_item(g, body))
    assert result.get('submission_state') == 'acknowledged', result
    assert all(result['field_checks'].values()) and 'hidden' not in str(result)
    assert submit.await_count == 1 and submit.await_args.args == ('POST', '/api/' + g)
    assert submit.await_args.kwargs['body'] == body


@pytest.mark.parametrize('g', sorted(changes.UPDATABLE - {'isImages'} - changes.connections.ENTITIES - changes.special.UPDATE))
def test_sparse_update_verifies_original_identity(io, g):
    get, submit = io
    get.side_effect = [record(g), record(g, Notes='note')]
    result = run(catalog.update_catalog_item(g, ID, 'A', {'notes': 'note'}))
    checks = {'Name': True, 'Notes': True} if g in changes.SPC else {'Notes': True}
    assert result.get('field_checks') == checks, result
    assert submit.await_count == 1 and submit.await_args.args == ('PUT', f'/api/{g}/{ID}')
    expected = {'name': 'A', 'notes': 'note'} if g in changes.SPC else {'notes': 'note'}
    assert submit.await_args.kwargs['body'] == expected


@pytest.mark.parametrize('g', sorted(site_policy_catalog.EXTRA_GROUPS))
def test_group_member_add(io, monkeypatch, g):
    get, submit = io
    member = {'Name': 'B', 'InstanceID': MEMBER}
    resolve = AsyncMock(return_value=member)
    monkeypatch.setattr(catalog.ReadContext, 'resolve', resolve)
    get.side_effect = [record(g), record(g, Entries=[]), record(g), record(g, Entries=[member])]
    body = {'entries-Expanded': [{'listItemAction': 'add', 'value': {'name': 'B'}}]}
    result = run(catalog.update_catalog_item(g, ID, 'A', body))
    assert result.get('field_checks') == {'Entries': True}, result
    assert resolve.await_args.args[0] == site_policy_catalog.EXTRA_GROUPS[g]
    assert submit.await_args.kwargs['body']['entries-Expanded'][0]['value']['instanceId'] == MEMBER


@pytest.mark.parametrize('g', sorted(site_policy_catalog.EXTRA_GROUPS))
def test_view_and_remove_direct_member(io, g):
    get, submit = io
    member = {'Name': 'B', 'InstanceID': MEMBER}
    full = record(g, Entries=[member], Groups=[], ResolvedEntries=[member], DefaultForObjectTypes=[], Secret='hidden')
    get.side_effect = [record(g), full, record(g), full, record(g), record(g, Entries=[])]
    view = run(catalog.get_catalog_item(g, instance_id=ID, include_details=True))
    assert view['data']['Entries'] == [member] and 'hidden' not in str(view)
    delta = {'entries-Expanded': [{'listItemAction': 'delete', 'key': {'name': 'B'}}]}
    result = run(catalog.update_catalog_item(g, ID, 'A', delta))
    assert result['field_checks'] == {'Entries': True}
    assert submit.await_count == 1 and submit.await_args.args[0] == 'PUT'


def test_not_submitted_on_invalid_fields_duplicate_or_lock(io):
    get, submit = io
    for g, body in [('PriorityCodes', {'relativePriority': True}), ('PriorityCodes', {'relativePriority': 2**31}),
                    ('Occupations', {'name': 'new'}), ('UserLabels', {'labelValue': ' '}),
                    ('BuyReasonGroups', {'entries': []}), ('SummaryTableDefs', {'summarySQL': 'x'})]:
        assert 'error' in run(catalog.update_catalog_item(g, ID, 'A', body))
    assert 'error' in run(catalog.create_catalog_item('UserLabels', {'name': 'A'}))
    assert 'error' in run(catalog.create_catalog_item('SellReasonGroups', {'name': 'A', 'groups': [{'name': 'A'}]}))
    get.return_value = {'value': [record('Occupations')]}
    assert 'error' in run(catalog.create_catalog_item('Occupations', {'name': 'A'}))
    for patch in [dict(Name='other'), dict(IsFrozen=True), dict(InstanceLocked=True), dict(IsFrozen=None)]:
        get.return_value = record('Occupations', **patch)
        assert 'error' in run(catalog.update_catalog_item('Occupations', ID, 'A', {'notes': 'x'}))
    submit.assert_not_awaited()


def test_no_retry_when_unverified(io):
    get, submit = io
    get.return_value = record('Occupations')
    for response in ('{}', '❌ HTTP 500 Error private'):
        submit.return_value = response
        result = run(catalog.update_catalog_item('Occupations', ID, 'A', {'notes': 'unconfirmed'}))
        assert result['submission_state'] == 'unknown' and result['readback_required']
        assert 'private' not in str(result)
        submit.assert_awaited_once()
        submit.reset_mock()


def test_permissions_and_published_contracts(io):
    assert set(changes.BLOCKED) == PROJECTED - changes.UPDATABLE
    assert set(changes.CREATE_LIMITS) == changes.UPDATABLE - changes.CREATABLE
    for g in PROJECTED:
        for op, allowed in [('create', changes.CREATABLE), ('update', changes.UPDATABLE)]:
            if g in allowed:
                result = run(catalog.get_catalog_contract(g, op))
                assert result['write_enabled'] and result['writable_fields']
            else:
                with pytest.raises(ValueError):
                    catalog._route(g, op)
    io[1].assert_not_awaited()


def test_spc_chart_group_members_read_only(io):
    get, submit = io
    g = 'SPCChartDefGroups'
    member = {'Name': 'B', 'InstanceID': MEMBER}
    get.side_effect = [record(g), record(g, Entries=[], Groups=[], ResolvedEntries=[member], DefaultForObjectTypes=[])]
    view = run(catalog.get_catalog_item(g, instance_id=ID, include_details=True))
    assert view['data']['Entries'] == [] and view['data']['ResolvedEntries'] == [member]
    assert 'error' in run(catalog.update_catalog_item(g, ID, 'A', {'entries': []}))
    submit.assert_not_awaited()


@pytest.fixture
def packages(monkeypatch):
    from tools import catalog_write_checks
    rows = AsyncMock(return_value=[{'PackageRows': '0', 'LockRows': 0}])
    monkeypatch.setattr(catalog_write_checks, 'query_rows', rows)
    return rows


@pytest.mark.parametrize('g', sorted(catalog.write_checks.COPYABLE))
def test_copy_reviewed_fields_once(io, packages, g):
    get, submit = io
    source = record(g, Description='D', Notes='N', RelativePriority=0, Private='hidden')
    target = dict(source, InstanceID=MEMBER, Name='B')
    get.side_effect = [source, source, {'value': []}, source, {'value': [target]}, target]
    preview = run(catalog.get_catalog_item(g, instance_id=ID, view='copy_preview'))
    assert preview['has_values'] and 'hidden' not in str(preview)
    result = run(catalog.create_catalog_item(g, {'name': 'B'}, copy_from=preview['copy_from']))
    assert result['copy_verified'] and result['instance_id'] == MEMBER
    submit.assert_awaited_once()
    expected = {'name': 'B', 'description': 'D', 'notes': 'N'}
    if g == 'PriorityCodes':
        expected['relativePriority'] = 0
    assert submit.await_args.kwargs['body'] == expected
    assert submit.await_args.args == ('POST', f'/api/{g}')
    assert packages.await_count == 3


def test_copy_rejects_stale_or_protected_source(io, packages):
    get, submit = io
    g = 'Occupations'
    src = record(g, Description='a')
    get.return_value = src
    proof = run(catalog.get_catalog_item(g, instance_id=ID, view='copy_preview'))['copy_from']

    def copy(fields=None):
        return run(catalog.create_catalog_item(g, fields or {'name': 'B'}, copy_from=proof))

    assert 'error' in copy({'name': 'a'})
    assert 'error' in copy({'name': 'B', 'description': 'replace'})
    for patch in [{'InstanceLocked': True}, {'IsFrozen': True}, {'Description': 'changed'}, {'Description': ''}]:
        get.return_value = {**src, **patch}
        assert 'error' in copy()
    get.return_value = src
    for rows in ([], [{'PackageRows': 1, 'LockRows': 0}], [{'PackageRows': 0, 'LockRows': 1}]):
        packages.return_value = rows
        assert 'error' in copy()
    packages.return_value = [{'PackageRows': 0, 'LockRows': 0}]
    get.side_effect = [src, {'value': []}, {**src, 'Notes': 'changed'}]
    assert 'error' in copy()
    submit.assert_not_awaited()


@pytest.mark.parametrize('reply', ['❌ HTTP 500 Error', '{"ok":false}', OSError('lost'), '{"ok":true}'])
def test_copy_unverified_no_retry(io, packages, reply):
    get, submit = io
    src = record('Occupations', Description='a')
    wrong = dict(src, Name='B')
    get.side_effect = [src, src, {'value': []}, src, {'value': [wrong]}, wrong]
    proof = run(catalog.get_catalog_item('Occupations', instance_id=ID, view='copy_preview'))['copy_from']
    submit.side_effect = [reply]
    result = run(catalog.create_catalog_item('Occupations', {'name': 'B'}, copy_from=proof))
    assert not result['copy_verified'] and result['submission_state'] == 'unknown' and result['readback_required']
    submit.assert_awaited_once()


def test_package_counts_are_stable_or_unknown(io, packages):
    get, submit = io
    get.return_value = record('Occupations')
    links = [{'PackageRows': 1, 'LockRows': '0'}]
    packages.return_value = links

    def check():
        return run(catalog.get_catalog_item('Occupations', instance_id=ID, view='change_package_impact'))

    assert check()['counts'] == {'PackageRows': 1, 'LockRows': 0}
    for last in ([], [{'PackageRows': -1, 'LockRows': 0}], ValueError('secret'), [{'PackageRows': 2, 'LockRows': 0}]):
        packages.side_effect = [links, last]
        result = check()
        assert result['status'] == 'unknown' and 'counts' not in result and 'secret' not in str(result)
    submit.assert_not_awaited()
