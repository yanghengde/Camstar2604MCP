import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from tools import catalog_modeling as catalog, catalog_write_checks as checks, process_context


ROLE = 'RolePermissionses'
PROCESS = 'ProductionProcesses'
ID = '00000000000000ab'
ROW = dict(Name='Private', InstanceID=ID, IsFrozen=False, InstanceLocked=False)
SAMPLE = json.dumps({'value': [ROW]})
EMPTY = '{"value":[]}'
DENIED = '❌ HTTP 400 Error\nPrivate not authorized to perform the service'


def run(coro):
    return json.loads(asyncio.run(coro))


@pytest.fixture
def transport(monkeypatch):
    async def contract(entity, operation, *args):
        method = dict(create='POST', update='PUT', delete='DELETE', revise='PATCH')[operation]
        path = '/api/' + entity + ('/{key}' if method in ('DELETE', 'PUT') else '')
        props = {key: {'type': 'string'} for key in ('name', 'revision', 'description')}
        props.update(executionMode={'type': 'integer'}, isRevOfRcd={'type': 'boolean'},
                     eProcedureDetails={'type': 'array', 'items': {'type': 'object'}})
        schema = {'type': 'object', 'properties': props}
        return method, path, {'requestBody': {'content': {'application/json': {'schema': schema}}}}, {}

    read, submit = AsyncMock(), AsyncMock()
    monkeypatch.setattr(catalog, '_contract', contract)
    monkeypatch.setattr(process_context, 'request', read)
    monkeypatch.setattr(catalog, 'request', submit)
    yield read, submit
    assert all(call.args[0] == 'GET' for call in read.await_args_list)


@pytest.mark.parametrize('entity,action', [(g, a) for g, actions in checks.PREFLIGHT.items() for a in actions])
def test_no_submission_when_lookup_fails(transport, entity, action):
    read, submit = transport
    if entity == ROLE:
        read.side_effect = [EMPTY, SAMPLE, DENIED] if action == 'create' else [DENIED]
    else:
        read.return_value = '❌ HTTP 400 Error\nPrivate 2424886 Non-persistent field'
    revision = 'A' if entity == PROCESS else None
    fields = {'description': 'After'}
    if action == 'create':
        values = dict(name='New')
        if revision:
            values.update(revision=revision, executionMode=1, eProcedureDetails=[])
        result = run(catalog.create_catalog_item(entity, values))
    elif action == 'update':
        result = run(catalog.update_catalog_item(entity, ID, 'Private', fields, revision))
    elif action == 'delete':
        result = run(catalog.delete_catalog_item(entity, ID, 'Private', revision))
    else:
        result = run(catalog.revise_catalog_item(entity, 'create_revision', 'Private', 'B', ID, 'A', fields))
    submit.assert_not_awaited()
    assert result['submission_state'] == 'not_submitted'
    assert result.get('error_code') == ('permission_denied' if entity == ROLE else '2424886'), result
    assert 'Private' not in str(result)


@pytest.mark.parametrize('options,status', [({}, 'sample_readable'), (dict(name='Private', instance_id=ID), 'checks_passed')])
def test_readable_is_not_write_authorization(transport, options, status):
    read, submit = transport
    read.side_effect = ([] if options else [SAMPLE]) + [json.dumps(ROW)]
    result = run(catalog.get_catalog_contract(ROLE, 'delete', preflight=options))['preflight']
    assert result['status'] == status
    assert result['write_permission'] == 'unverified'
    assert 'Private' not in str(result) and ID not in str(result)
    submit.assert_not_awaited()


@pytest.mark.parametrize('detail', [dict(IsFrozen=True), dict(InstanceLocked=None), dict(Name='Wrong'),
                                    {'Permissions@odata.nextLink': 'Private'}])
def test_fail_closed_on_invalid_detail(transport, detail):
    read, submit = transport
    read.return_value = json.dumps({**ROW, **detail})
    result = run(catalog.get_catalog_contract(ROLE, 'update', preflight=dict(name='Private', instance_id=ID)))
    assert result['write_enabled'] is False and result['preflight']['status'] == 'blocked'
    submit.assert_not_awaited()


@pytest.mark.parametrize('options', [{}, {'name': 'New', 'other': True}, {'name': ''}])
def test_invalid_creation_input(transport, options):
    read, submit = transport
    result = run(catalog.get_catalog_contract(ROLE, 'create', preflight=options))
    assert result['preflight']['error_code'] == 'invalid_input'
    read.assert_not_awaited()
    submit.assert_not_awaited()


@pytest.mark.parametrize('responses,reason', [([EMPTY, EMPTY], 'no_sample'), ([SAMPLE], 'duplicate'),
                                             ([EMPTY, SAMPLE, DENIED], 'permission_denied')])
def test_role_create_probe(transport, responses, reason):
    read, submit = transport
    read.side_effect = responses
    result = run(catalog.get_catalog_contract(ROLE, 'create', preflight={'name': 'Private'}))
    assert result['preflight']['error_code'] == reason
    assert result['write_enabled'] is False
    submit.assert_not_awaited()


@pytest.mark.parametrize('failure', [TimeoutError(), DENIED, json.dumps(dict(ROW, Description='Wrong'))])
def test_uncertain_role_create_never_retries(transport, failure):
    read, submit = transport
    submit.return_value = '✅ POST succeeded (HTTP 201)'
    read.side_effect = [json.dumps({'value': [dict(ROW, Description='After')]}), failure]
    result = run(catalog._submit_managed(ROLE, 'POST', '/api/' + ROLE, {'description': 'After'}, {'Name': 'Private'}))
    assert result['submission_state'] == 'unknown' and result['readback_required'] and not result['verified']
    submit.assert_awaited_once()
    assert read.await_count == 2


@pytest.mark.parametrize('ror,versions,code', [
    (False, None, 'invalid_source'), (True, [dict(ROW, Revision='B')], 'duplicate'), (True, [], None),
])
def test_target_revision_preflight(transport, ror, versions, code):
    read, submit = transport
    read.side_effect = [json.dumps(dict(ROW, Revision='A', IsRevOfRcd=ror)), json.dumps({'value': versions})]
    options = dict(name='Private', instance_id=ID, revision='A', new_revision='B')
    result = run(catalog.get_catalog_contract(PROCESS, 'revise', preflight=options))['preflight']
    assert result.get('error_code') == code
    assert result['status'] == ('blocked' if code else 'checks_passed')
    assert read.await_count == (2 if ror else 1)
    submit.assert_not_awaited()


@pytest.mark.parametrize('ack', ['{}', '{"success":false}', TimeoutError()])
def test_delete_uncertain_ack(transport, ack):
    _, submit = transport
    submit.side_effect = [ack, '❌ HTTP 404 Error\n']
    result = run(catalog._submit(ROLE, 'DELETE', '/api/' + ROLE + '/' + ID, None, instance_id=ID))
    assert result['submission_state'] == 'unknown' and result['readback_required']
    assert 'mes_response' not in result
    assert [call.args[0] for call in submit.await_args_list] in (['DELETE'], ['DELETE', 'GET'])
