import asyncio
from contextlib import nullcontext
import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from tools import catalog_maintenance_put as put, catalog_modeling as catalog, catalog_approved as approved
from tools.catalog_maintenance_scope import SUPPLEMENT_EVENTS


def contract(group):
    path = Path('tmp/full-swagger') / f'Modeling-{group}.json'
    if not path.exists():
        pytest.skip('requires exported Modeling contract')
    return json.loads(path.read_bytes())


@pytest.mark.parametrize('entity', sorted(SUPPLEMENT_EVENTS))
def test_package(monkeypatch, entity):
    group, kind = SUPPLEMENT_EVENTS[entity]
    doc = contract(group)
    op = doc['paths'][f'/api/{group}/{{key}}']['put']
    read = AsyncMock(return_value=(op, doc['components']['schemas']))
    monkeypatch.setattr(put.native, 'read_operation_contract', read)
    monkeypatch.setattr(put.extra.connections, 'client', lambda: nullcontext(object()))
    monkeypatch.setattr(put, 'snapshot', AsyncMock(return_value=({}, {}, ())))
    send = AsyncMock()
    monkeypatch.setattr(put.native, 'request', send)
    fields = {'comments': 'review', put.ASSIGN: {'name':'Package', 'instanceId':'2'*16}}
    args = dict(instance_id='1'*16, expected_name='Fixture', fields=fields)
    if kind == 'RevisionedObjectRef':
        args['expected_revision'] = 'R1'
    result = json.loads(asyncio.run(catalog.get_catalog_contract(
        entity, 'update', maintenance=True, preflight=args)))
    assert result['allowed_actions'] == [put.ASSIGN, put.REMOVE]
    assert result['preflight']['status'] == 'checks_passed'
    args['fields'] = dict(comments='review', objectChanges={'description':'bad'})
    bad = json.loads(asyncio.run(catalog.update_catalog_maintenance(entity, **args)))
    assert bad['submission_state'] == 'not_submitted'
    send.assert_not_awaited()


@pytest.mark.parametrize('route', sorted(approved.EXTRA_ROUTES))
def test_approved_contract(route):
    g, action, keyed = route
    doc = contract(g)
    method, path = approved.EXTRA_ROUTES[route]
    op = doc['paths'][path][method.lower()]
    approved.validate_path(op, action, keyed)
    assert '200' in op['responses']
    _, required, _ = approved.catalog_reads.SUPPLEMENT_FORMS[g]
    schemas = doc['components']['schemas']
    body = None
    if action != 'delete':
        root = approved.native.request_body_schema(op, schemas, method, path)
        assert root['required'] == required
        body = {'description': 'Review'}
        if action == 'revise':
            body['isRevOfRcd'] = False
        for k in required:
            prop = root['properties'][k]
            body[k] = {'name':'Fixture'} if '$ref' in prop else {
                'string':'Fixture', 'integer':1, 'boolean':True, 'number':1}[prop['type']]
    cfg = dict(observer=g, revision='Fixture' if 'revision' in required else None,
               projection=['Description'], name='Fixture', body=body)
    approved.validate_extra(g, action, cfg)
    approved.validate_body(g, action, cfg, op, schemas, path)


@pytest.mark.parametrize('entity', sorted(approved.EXTRA_REVISE))
def test_approved_revise_lifecycle(monkeypatch, tmp_path, entity):
    import time
    from unittest.mock import Mock
    doc = contract(entity)
    op = doc['paths'][f'/api/{entity}']['patch']
    schemas = doc['components']['schemas']
    stamp = approved.digest([op, schemas])
    monkeypatch.setenv('CAMSTAR_APPROVED_REQUEST_DIR', str(tmp_path))
    monkeypatch.setattr(approved, 'CAMSTAR_USERNAME', 'reviewer')
    monkeypatch.setattr(approved.net, 'CAMSTAR_BASE_URL', 'https://camstar.example/Modeling')
    monkeypatch.setattr(approved.native, 'read_operation_contract', AsyncMock(return_value=(op, schemas)))

    source_id = '1' * 16
    new_id = '2' * 16
    before_rows = []
    after_rows = [dict(Name='ItemA', Revision='R2', Description='Rev 2', IsRevOfRcd=False)]
    ror_row = dict(InstanceID=source_id, Name='ItemA', Revision='R1', IsFrozen=False,
                   InstanceLocked=False, IsRevOfRcd=True)
    cfg = dict(
        ticket=f'CHG-{entity}-1', expires=int(time.time()) + 3600,
        base_url='https://camstar.example/Modeling', username='reviewer',
        route=f'PATCH /api/{entity}', name='ItemA', key=None, revision='R2',
        body=dict(name='ItemA', revision='R2', description='Rev 2', isRevOfRcd=False),
        contract=stamp, observer=entity, projection=['Description'],
        before=approved.digest(before_rows), after=approved.digest(after_rows),
        evidence='unit-test', nonce='a' * 64,
    )
    token = approved.digest(cfg)
    (tmp_path / f'{token}.json').write_text(json.dumps(cfg), encoding='utf-8')

    created = {'done': False}

    async def fake_read(client, path, params):
        assert path == f'/api/{entity}'
        if 'IsRevOfRcd eq true' in params['$filter']:
            return dict(value=[ror_row])
        if created['done']:
            return dict(value=[dict(InstanceID=new_id, **after_rows[0])])
        return dict(value=[])

    class FakeClient:
        cookies = {}
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def request(self, method, url, headers=None, **kwargs):
            assert method == 'PATCH'
            assert url == f'https://camstar.example/Modeling/api/{entity}'
            assert kwargs.get('json') == cfg['body']
            created['done'] = True
            return Mock(status_code=200, content=json.dumps(dict(InstanceID=new_id, Name='ItemA', Revision='R2')).encode())

    monkeypatch.setattr(approved.net, 'client', lambda: FakeClient())
    monkeypatch.setattr(approved.net, 'read', fake_read)
    monkeypatch.setattr(approved.net, 'get_headers', lambda: {'Authorization': 'Basic test'})

    # Missing approved_request is refused
    missing = json.loads(asyncio.run(catalog.revise_catalog_item(
        entity, 'create_revision', 'ItemA', 'R2', source_id, 'R1')))
    assert 'error' in missing

    # Describe contract
    described = json.loads(asyncio.run(catalog.get_catalog_contract(
        entity, 'revise', keyed=False, approved_request='describe')))
    assert described['contract'] == stamp and described['method'] == 'PATCH' and described['tool'] == 'revise_catalog_item'

    # Preview with valid token
    preview = json.loads(asyncio.run(catalog.get_catalog_contract(
        entity, 'revise', keyed=False, approved_request=token)))
    assert preview['write_enabled'] is True and preview['submission_state'] == 'not_submitted'

    # Reject wrong source ROR key
    wrong_src = json.loads(asyncio.run(catalog.revise_catalog_item(
        entity, 'create_revision', 'ItemA', 'R2', '9' * 16, 'R1', approved_request=token)))
    assert wrong_src['submission_state'] == 'not_submitted' and not created['done']

    # Execute approved PATCH
    executed = json.loads(asyncio.run(catalog.revise_catalog_item(
        entity, 'create_revision', 'ItemA', 'R2', source_id, 'R1', approved_request=token)))
    assert executed['submission_state'] == 'acknowledged' and executed['observation_verified'] is True

    # Replay with same ticket is blocked
    replay = json.loads(asyncio.run(catalog.revise_catalog_item(
        entity, 'create_revision', 'ItemA', 'R2', source_id, 'R1', approved_request=token)))
    assert replay['submission_state'] == 'not_submitted' and 'error' in replay
