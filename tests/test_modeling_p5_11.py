import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from scripts import validate_modeling_p5_11 as review
from tools import catalog_modeling as catalog, catalog_changes as changes, catalog_reads

ID = '00000000000000ab'
SCHEMAS = json.loads((Path(__file__).parent / 'fixtures/catalog_change_fields.json').read_text('utf8'))['contracts']


def fields(g):
    body = {'name': 'P511', 'notes': 'test'}
    if g == 'EMailMessages':
        body.update(sender='sender@example.invalid', subject='subject-511', message='body-511')
    return body


@pytest.fixture
def io(monkeypatch):
    async def contract(group, method, path):
        assert group in changes.NEW_CREATE and method == 'POST' and path == '/api/' + group
        return {'requestBody': {'content': {'application/json': {'schema': SCHEMAS[group]}}}}, {}
    get = AsyncMock()
    post = AsyncMock(return_value='{"internal":"hidden"}')
    monkeypatch.setattr(catalog.ReadContext, 'get', get)
    monkeypatch.setattr(catalog.native, 'read_operation_contract', contract)
    monkeypatch.setattr(catalog, 'request', post)
    return get, post


def run(coro):
    return json.loads(asyncio.run(coro))


@pytest.mark.parametrize('group', sorted(changes.NEW_CREATE))
def test_preflight_and_duplicate(io, group):
    get, post = io
    get.side_effect = [{'value': []}, {'value': [{'InstanceID': ID, 'Name': 'P511'}]}]
    result = run(catalog.get_catalog_contract(group, 'create', preflight=fields(group)))
    assert result['preflight']['status'] == 'checks_passed'
    assert result['preflight']['validated_fields'] == sorted(fields(group))
    assert result['preflight']['submission_state'] == 'not_submitted'
    assert 'sender@example.invalid' not in str(result)
    assert 'error' in run(catalog.create_catalog_item(group, fields(group)))
    post.assert_not_awaited()


@pytest.mark.parametrize('group', sorted(changes.NEW_CREATE))
def test_unknown_never_retried(io, group):
    get, post = io
    get.return_value = {'value': []}
    post.side_effect = TimeoutError()
    data = run(catalog.create_catalog_item(group, fields(group)))
    assert data['submission_state'] == 'unknown' and data['readback_required']
    post.assert_awaited_once()


@pytest.mark.parametrize('group,key', [
    ('DocumentViewers', 'commandLine'), ('EMailDistributions', 'externalRecipients'),
    ('UIPageFlows', 'layout'), ('UIPreferences', 'uiPrefFieldDefs'), ('UIVirtualPages', 'codeBehindFile'),
    ('NamedObjectGroups', 'entries'), ('RevisionedObjectGroups', 'groups'), ('UserCodeGroups', 'entryType'),
    ('EMailMessages', 'sendEMailOnTxnFailure')])
def test_unsafe_fields_even_if_declared(io, monkeypatch, group, key):
    get, post = io
    monkeypatch.setitem(SCHEMAS[group]['properties'], key, {'type': 'string'})
    assert 'error' in run(catalog.create_catalog_item(group, {**fields(group), key: 'x'}))
    post.assert_not_awaited()
    get.assert_not_awaited()


@pytest.mark.parametrize('bad', [{'subject': '  '}, {'sender': 'a\nb'}, {'subject': 'a\rb'}])
def test_mail_invalid_headers(io, bad):
    group = 'EMailMessages'
    assert 'error' in run(catalog.create_catalog_item(group, {**fields(group), **bad}))
    io[1].assert_not_awaited()


@pytest.mark.parametrize('match', [True, False])
def test_message_readback_is_private(io, match):
    get, post = io
    g = 'EMailMessages'
    record = dict.fromkeys(catalog_reads.fields(g, True))
    record.update(InstanceID=ID, Name='P511', Notes='test', Sender='sender@example.invalid',
                  Subject='subject-511', Message='body-511' if match else 'different')
    get.side_effect = [{'value': []}, {'value': [record]}, record]
    data = run(catalog.create_catalog_item(g, fields(g)))
    assert data['field_checks']['Message'] is match
    assert data['submission_state'] == ('acknowledged' if match else 'unknown')
    assert not any(value in str(data) for value in ('hidden', 'sender@example.invalid', 'subject-511', 'body-511'))
    post.assert_awaited_once()


def test_review_scope():
    rows = review.inventory()
    assert len(rows) == 87
    assert sum(r['跟进类别'] == '业务写入或下载待验' for r in rows) == 65
    assert sum(r['类别'] == '文件' for r in rows) == 7
    assert len(changes.NEW_CREATE) == 9


def test_authenticated_mcp_create_all_nine_with_mock_mes(io):
    get, post = io
    with review.prev.session() as (schemas, invoke):
        assert changes.NEW_CREATE <= review.audit.choices(schemas['create_catalog_item']['entity'])
        for group in sorted(changes.NEW_CREATE):
            body = fields(group)
            record = dict.fromkeys(catalog_reads.fields(group, True))
            record.update(InstanceID=ID, IsFrozen=False, InstanceLocked=False)
            record.update({k[0].upper() + k[1:]: v for k, v in body.items()})
            get.side_effect = [{'value': []}, {'value': [record]}, record]
            post.reset_mock()
            result = json.loads(invoke('create_catalog_item', {'entity': group, 'fields': body}))
            assert result['submission_state'] == 'acknowledged' and all(result['field_checks'].values())
            post.assert_awaited_once()
            assert post.await_args.args == ('POST', '/api/' + group)
            assert post.await_args.kwargs['body'] == body
