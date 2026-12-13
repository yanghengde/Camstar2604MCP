import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from tools import catalog_modeling as catalog, catalog_write_checks as checks, process_context

ID = '00000000000000ab'
CASES = [(child, op) for child in checks.WRITE_BASE for op in checks.GUARDED[child]]
ROW = dict(Name='Probe', InstanceID=ID, IsFrozen=False, InstanceLocked=False)
EMPTY = '{"value":[]}'


def run(coro):
    return json.loads(asyncio.run(coro))


@pytest.fixture
def transport(monkeypatch):
    fields = {key: {'type': 'string'} for key in ('name', 'revision', 'description')}
    fields.update(jobModel={'type': 'object', 'properties': {'instanceId': {'type': 'string'}}},
                  isRevOfRcd={'type': 'boolean'}, executionMode={'type': 'integer'},
                  eProcedureDetails={'type': 'array', 'items': {'type': 'object'}})
    schema = {'type': 'object', 'properties': fields}
    op = {'requestBody': {'content': {'application/json': {'schema': schema}}}}
    monkeypatch.setattr(catalog.native, 'read_operation_contract', AsyncMock(return_value=(op, {})))
    read, write = AsyncMock(), AsyncMock(side_effect=TimeoutError())
    monkeypatch.setattr(process_context, 'request', read)
    monkeypatch.setattr(catalog, 'request', write)
    yield read, write
    assert all(call.args[0] == 'GET' for call in read.await_args_list)


def test_mapping():
    assert len(CASES) == 30
    for base, children in checks.WRITE_TYPES.items():
        assert set(children) <= set(catalog.catalog_reads.SUBTYPES[base])
        assert set(children) <= catalog.WRITABLE_CATALOG_ENTITIES
        assert all((c in catalog.REVISIONED) == (base in catalog.REVISIONED) for c in children)


@pytest.mark.parametrize('child,op', CASES)
def test_contract_and_probe(transport, child, op):
    read, write = transport
    base = checks.WRITE_BASE[child]
    parent = run(catalog.get_catalog_contract(base, op))
    assert child in parent['concrete_entities']
    read.assert_not_awaited()
    read.return_value = EMPTY
    options = {}
    if op == 'create':
        options['name'] = 'Probe'
        if child in catalog.REVISIONED:
            options['revision'] = 'A'
    result = run(catalog.get_catalog_contract(child, op, preflight=options))
    assert result['base_entity'] == base
    assert result['path'] == parent['path'].replace(base, child)
    probe = result['preflight']
    assert probe['checked_entity'] == child and probe['write_permission'] == 'unverified'
    if op == 'create':
        assert probe['status'] == 'checks_passed' and probe['duplicate_check'] == 'clear'
    else:
        assert probe['error_code'] == 'no_sample' and result['write_enabled'] is False
    read.assert_awaited_once()
    assert read.await_args.args[1] == '/api/' + child
    write.assert_not_awaited()


@pytest.mark.parametrize('child,op', CASES)
def test_bound_route_no_retry(transport, child, op):
    read, write = transport
    revision = 'A' if child in catalog.REVISIONED else None
    target = dict(ROW, Revision='A', IsRevOfRcd=True) if revision else ROW
    read.side_effect = [EMPTY] if op == 'create' else [json.dumps(target), EMPTY]
    fields = {'description': 'After'}
    if op == 'create':
        fields['name'] = 'Probe'
        if revision:
            fields.update(revision='A', executionMode=1, eProcedureDetails=[])
        if child == 'JobOrders':
            fields['jobModel'] = {'instanceId': ID}
            read.side_effect = [EMPTY, json.dumps(ROW)]
        result = run(catalog.create_catalog_item(child, fields))
    elif op == 'update':
        result = run(catalog.update_catalog_item(child, ID, 'Probe', fields, revision))
    elif op == 'delete':
        result = run(catalog.delete_catalog_item(child, ID, 'Probe', revision))
    else:
        result = run(catalog.revise_catalog_item(child, 'create_revision', 'Probe', 'B', ID, 'A', fields))
    assert result['submission_state'] == 'unknown', result
    write.assert_awaited_once()
    method = dict(create='POST', update='PUT', delete='DELETE', revise='PATCH')[op]
    path = '/api/' + child + ('/' + ID if op in ('delete', 'update') else '')
    assert write.await_args.args == (method, path)
    entities = [c.args[1].split('/')[2] for c in read.await_args_list]
    if child == 'JobOrders' and op == 'create':
        assert entities == ['JobOrders', 'JobModels']
    else:
        assert set(entities) == {child}


@pytest.mark.parametrize('child', checks.WRITE_BASE)
def test_incomplete_state_blocks_delete(transport, child):
    read, write = transport
    read.return_value = json.dumps(dict(ROW, Revision='A', InstanceLocked=None))
    result = run(catalog.delete_catalog_item(child, ID, 'Probe', 'A' if child in catalog.REVISIONED else None))
    assert result['error_code'] == 'state_unverified'
    write.assert_not_awaited()


def test_revision_collision(transport):
    read, write = transport
    read.side_effect = [json.dumps(dict(ROW, Revision='A', IsRevOfRcd=True)),
                        json.dumps({'value': [dict(ROW, Revision='B')]})]
    options = dict(name='Probe', instance_id=ID, revision='A', new_revision='B')
    probe = run(catalog.get_catalog_contract('MasterRecipes', 'revise', preflight=options))['preflight']
    assert probe['error_code'] == 'duplicate'
    assert 'Revision' in read.await_args.kwargs['params']['$select']
    write.assert_not_awaited()


@pytest.mark.parametrize('name,state', [('Probe', 'acknowledged'), ('Other', 'unknown')])
def test_update_checks_name_on_readback(transport, name, state):
    read, write = transport
    write.side_effect = None
    write.return_value = '✅ PUT succeeded (HTTP 200)'
    read.side_effect = [json.dumps(ROW), json.dumps(dict(ROW, Name=name, Description='After'))]
    result = run(catalog.update_catalog_item('JobStages', ID, 'Probe', {'description': 'After'}))
    assert result['submission_state'] == state
    write.assert_awaited_once()
    assert read.await_count == 2


def test_duplicate_does_not_fall_back(transport):
    read, write = transport
    read.return_value = json.dumps({'value': [ROW]})
    result = run(catalog.create_catalog_item('JobStages', {'name': 'Probe'}))
    assert result['error_code'] == 'duplicate'
    read.assert_awaited_once()
    write.assert_not_awaited()
