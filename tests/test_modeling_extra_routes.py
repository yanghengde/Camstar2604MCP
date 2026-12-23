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
        for k in required:
            prop = root['properties'][k]
            body[k] = {'name':'Fixture'} if '$ref' in prop else {
                'string':'Fixture', 'integer':1, 'boolean':True, 'number':1}[prop['type']]
    cfg = dict(observer=g, revision='Fixture' if 'revision' in required else None,
               projection=['Description'], name='Fixture', body=body)
    approved.validate_extra(g, action, cfg)
    approved.validate_body(g, action, cfg, op, schemas, path)
