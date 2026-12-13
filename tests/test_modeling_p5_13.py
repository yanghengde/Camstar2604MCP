import asyncio
from copy import deepcopy
import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from scripts import validate_modeling_p5_13 as review
from tools import catalog_modeling as c, catalog_members as m, catalog_reads

ID, A, B = '1' * 16, '2' * 16, '3' * 16
ADDR = 'user@example.invalid'
FIXTURE = json.loads((Path(__file__).parent / 'fixtures/catalog_change_fields.json').read_text('utf8'))
EMAIL, MAIL = m.EMPLOYEES, m.MAIL
ITEM = {'Name': 'Item', 'InstanceID': A}
REF = {'Name': 'Item', 'InstanceId': A}


def target(g, **extra):
    data = dict.fromkeys(catalog_reads.fields(g, True))
    data.update(Name='G', InstanceID=ID, IsFrozen=False, InstanceLocked=False)
    if g in m.GENERIC:
        data.update(EntryType=next(iter(m.TYPES[g])))
    return {**data, **extra}


def run(call):
    return json.loads(asyncio.run(call))


def update(fields, g=EMAIL):
    return run(c.update_catalog_item(g, ID, 'G', fields))


@pytest.fixture
def io(monkeypatch):
    async def contract(g, method, path):
        assert (g in m.FIELDS or g == 'EMailMessages') and method in ('POST', 'PUT')
        schema = FIXTURE['contracts'][g]
        return {'requestBody': {'content': {'application/json': {'schema': schema}}}}, FIXTURE['schemas']
    get, post = AsyncMock(), AsyncMock(return_value='{"private":"hidden"}')
    monkeypatch.setattr(c.native, 'read_operation_contract', contract)
    monkeypatch.setattr(c.ReadContext, 'get', get)
    monkeypatch.setattr(c, 'request', post)
    return get, post


def test_authenticated_create_and_remove(io):
    get, post = io
    with review.prev.session() as (schemas, invoke):
        for g in sorted(m.FIELDS):
            key = m.FIELDS[g][0]
            col = m.title(key)
            ref = dict(name='Item', instanceId=A)
            match = dict(ITEM)
            after = dict(REF)
            body = {'name': 'G', key: [ref]}
            if g in m.GENERIC:
                body['entryType'] = target(g)['EntryType']
            if g == m.REV:
                ref.update(revision='A')
                match.update(Revision='A')
                after.update(Revision='A')
            full = target(g, **{col: [after]})
            empty = target(g, **{col: []})
            get.side_effect = [match, {'value': []}, {'value': [full]}, full, full]
            post.reset_mock()
            out = json.loads(invoke('create_catalog_item', {'entity': g, 'fields': body}))
            assert out.get('submission_state') == 'acknowledged', out
            assert out['field_checks'][col] and col not in out['readback']
            post.assert_awaited_once()
            assert post.await_args.args == ('POST', '/api/' + g)
            assert post.await_args.kwargs['body'] == body

            delta = {key + '-Expanded': [{'listItemAction': 'delete', 'key': {'instanceId': A}}]}
            args = dict(instance_id=ID, expected_name='G', fields=delta)
            get.side_effect = [full, full, full]
            post.reset_mock()
            report = json.loads(invoke('get_catalog_contract', dict(entity=g, operation='update', preflight=args)))
            assert report['preflight']['expected_counts'] == {col: 0}
            post.assert_not_awaited()
            get.side_effect = [full, full, full, empty, empty]
            result = json.loads(invoke('update_catalog_item', dict(entity=g, **args)))
            assert result['submission_state'] == 'acknowledged', result
            assert result['field_checks'][col]
            assert post.await_args.args == ('PUT', '/api/' + g + '/' + ID)
            assert post.await_args.kwargs['body'] == delta
            post.assert_awaited_once()


@pytest.mark.parametrize('g', sorted(m.FIELDS))
def test_add_and_preserve_existing(io, g):
    get, post = io
    key = m.FIELDS[g][0]
    col = m.title(key)
    original = {'Name':'Old', 'InstanceId': B}
    before = target(g, **{col: [original]})
    ref, item, wire = dict(REF), dict(ITEM), {'name':'Item'}
    if g == m.REV:
        ref['Revision'] = item['Revision'] = wire['revision'] = 'X'
        original['Revision'] = 'A'
    after = target(g, **{col: [ref, original]})
    delta = {key + '-Expanded': [{'listItemAction': 'add', 'value': wire}]}
    get.side_effect = [before, before, {'value': [item]}, before, after, after]
    result = update(delta, g)
    assert result['submission_state'] == 'acknowledged', result
    assert post.await_args.kwargs['body'][key + '-Expanded'][0]['value']['instanceId'] == A
    post.assert_awaited_once()


@pytest.mark.parametrize('mode', ['duplicate', 'missing', 'locked', 'frozen', 'partial', 'stale', 'spc'])
def test_block_unsafe_delta(io, mode):
    get, post = io
    g = 'NamedObjectGroups'
    before = target(g, Entries=[REF] if mode == 'duplicate' else [])
    before.update(InstanceLocked=mode == 'locked', IsFrozen=mode == 'frozen')
    if mode == 'partial':
        before['Entries@odata.nextLink'] = 'hidden'
    if mode == 'spc':
        before['EntryType'] = 'SPCChartDef'
    get.side_effect = [before, before, ITEM, target(g, Entries=[REF])]
    delta = {'listItemAction': 'add', 'value': {'instanceId': A}}
    if mode == 'missing':
        delta = {'listItemAction': 'delete', 'key': {'instanceId': A}}
    assert 'error' in update({'entries-Expanded': [delta]}, g)
    post.assert_not_awaited()


@pytest.mark.parametrize('mode', ['timeout', 'lost_other', 'partial', 'mismatch'])
def test_unknown_does_not_retry(io, mode):
    get, post = io
    old = {'Name': 'Old', 'InstanceId': B}
    before = target(EMAIL, Entries=[old])
    after = target(EMAIL, Entries=[REF] if mode == 'lost_other' else [old, REF])
    if mode == 'partial':
        after['Entries@odata.nextLink'] = 'hidden'
    if mode == 'timeout':
        post.side_effect = TimeoutError
    if mode == 'mismatch':
        after['InstanceID'] = B
    get.side_effect = [before, before, ITEM, before, after, after]
    result = update({'entries-Expanded': [{'listItemAction': 'add', 'value': {'instanceId': A}}]})
    assert result['submission_state'] == 'unknown' and result['readback_required']
    assert 'hidden' not in str(result)
    post.assert_awaited_once()


def test_external_address_checked_and_not_echoed(io):
    get, post = io
    before = target(MAIL, ExternalRecipients=[ADDR], RoleRecipients=[REF], EmployeeRecipients=[])
    after = target(MAIL, ExternalRecipients=[])
    get.side_effect = [before, before]
    view = run(c.get_catalog_item(MAIL, instance_id=ID, include_details=True))
    assert view['data']['ExternalRecipients'] == [{'index': 0, 'masked': True}]
    assert ADDR not in str(view)
    delta = {'externalRecipients-Expanded': [{'listItemAction': 'delete', 'index': 0, 'value': ADDR}]}
    get.side_effect = [before, before, before, after, after]
    result = update(delta, MAIL)
    assert result['field_checks']['ExternalRecipients'] and ADDR not in str(result)
    assert post.await_args.kwargs['body'] == {'externalRecipients-Expanded': [{'listItemAction':'delete', 'index':0}]}
    assert delta['externalRecipients-Expanded'][0]['value'] == ADDR


def test_wrong_external_index(io):
    get, post = io
    before = target(MAIL, ExternalRecipients=['other@example.invalid', ADDR])
    get.side_effect = [before, before]
    result = update({'externalRecipients-Expanded': [{'listItemAction':'delete','index':0,'value':ADDR}]}, MAIL)
    assert 'error' in result and ADDR not in str(result)
    post.assert_not_awaited()


@pytest.mark.parametrize('bad', ['bad', 'a@example.invalid\r\nb@c.invalid', 'a@b.invalid;foo@bar.invalid'])
def test_bad_address(io, bad):
    result = run(c.create_catalog_item(MAIL, {'name':'G', 'externalRecipients':[bad]}))
    assert 'error' in result
    io[1].assert_not_awaited()


def test_no_nested_cycle(io):
    get, post = io
    before = target(EMAIL, Groups=[])
    child = dict(ITEM, Groups=[{'InstanceId':ID}])
    get.side_effect = [before, before, ITEM, child]
    result = update({'groups-Expanded':[{'listItemAction':'add', 'value':{'instanceId': A}}]})
    assert 'error' in result
    post.assert_not_awaited()


@pytest.mark.parametrize('g,body', [
    (EMAIL, {'entries': []}), (EMAIL, {'entries-Expanded': [{'listItemAction':'change'}]}),
    (EMAIL, {'entries-Expanded':[{'listItemAction':'delete','key':{'name':'Item'}}]}),
    (EMAIL, {'emailTransport':{'name':'x'}}), (MAIL, {'externalRecipients':[ADDR]}),
    (m.REV, {'entries-Expanded':[{'listItemAction':'add','value':{'name':'Item'}}]}),
    (m.REV, {'entries-Expanded':[{'listItemAction':'add','value':{'name':'Item','useROR':True}}]})])
def test_local_block(io, g, body):
    assert 'error' in update(deepcopy(body), g)
    io[0].assert_not_awaited()
    io[1].assert_not_awaited()


@pytest.mark.parametrize('key,value', [('subject','Private Subject'), ('message','Private\nBody'),
                                       ('sender','sender@example.invalid')])
def test_sparse_mail_template_update(io, key, value):
    get, post = io
    g = 'EMailMessages'
    get.side_effect = [target(g), target(g, **{m.title(key): value})]
    result = update({key: value}, g)
    assert result['submission_state'] == 'acknowledged'
    assert result['field_checks'] == {m.title(key): True}
    assert value not in str(result)
    post.assert_awaited_once()
    assert post.await_args.kwargs['body'] == {key: value}
    assert get.await_args.args[1] == ID


def test_template_rejects_multiple_headers(io):
    assert 'error' in update({'subject':'Subject\nOther'}, 'EMailMessages')
    io[1].assert_not_awaited()


def test_distribute_without_exposing_addresses(io):
    get, post = io
    body = {'name': 'G', 'employeeRecipients': [{'instanceId': A}],
            'roleRecipients': [{'instanceId': B}], 'externalRecipients': [ADDR]}
    after = target(MAIL, EmployeeRecipients=[REF], RoleRecipients=[{'Name':'Role', 'InstanceId':B}],
                   ExternalRecipients=[ADDR])
    get.side_effect = [ITEM, {'Name':'Role','InstanceID':B}, {'value':[]}, {'value':[after]}, after, after]
    out = run(c.create_catalog_item(MAIL, body))
    assert out['submission_state'] == 'acknowledged'
    assert ADDR not in str(out)
    assert [call.args[0] for call in get.await_args_list[:2]] == ['Employees','Roles']
    post.assert_awaited_once()


def test_child_group_type_must_match(io):
    get, post = io
    g = 'NamedObjectGroups'
    get.side_effect = [ITEM, dict(ITEM, EntryType='Vendor', Groups=[])]
    out = run(c.create_catalog_item(g, {'name':'G', 'entryType':'Customer', 'groups':[{'instanceId': A}]}))
    assert 'error' in out
    post.assert_not_awaited()
