import asyncio
import csv
import json
import os
from pathlib import Path
from typing import get_args
from unittest.mock import AsyncMock

import pytest

from agent.llm_client import register_tools
from agent.tool_routing import select_tools
from tools import catalog_modeling as c, electronics_catalog as es, get_tool_func, process_context

ROOT = Path(__file__).resolve().parents[1]
KEY = '00000000000000ab'
with (ROOT / 'docs/es-01-routes.csv').open(encoding='utf-8-sig') as source:
    ROUTES = list(csv.DictReader(source))


def test_inventory_and_registration():
    assert len(ROUTES) == 172
    assert set(get_args(es.Entity)) == set(es.SERVICES)
    assert {r['group'] for r in ROUTES} == set(es.SERVICES) | set(es.SERVICES.values())
    tools = asyncio.run(register_tools())
    schemas = {t['function']['name']: t['function']['parameters'] for t in tools}
    for r in ROUTES:
        assert get_tool_func(r['tool']) is getattr(c, r['tool'])
        assert r['entity'] in json.dumps(schemas[r['tool']]['properties']['entity'])
    selected = select_tools(tools, [{'role': 'user', 'content': '修改电子套件拼板定义'}])
    assert 'update_catalog_item' in {item['function']['name'] for item in selected}


@pytest.mark.parametrize('route', ROUTES, ids=[r['method'] + r['path'] for r in ROUTES])
def test_route(route):
    e, op = route['entity'], route['operation']
    if route['maintenance'] == '1':
        service = c._native_service(e)
        assert service.name == route['group']
        method, path = c.native._route(service, op, KEY if route['keyed'] == '1' else None, 'path')
    else:
        method, path = c._route(e, op)
    assert (method, path) == (route['method'], route['path'])


def test_guards(monkeypatch):
    request = AsyncMock(side_effect=AssertionError('unexpected transport'))
    monkeypatch.setattr(c.native, 'request', request)
    for call in (
        c.perform_catalog_maintenance_event('ES_BOMs', 'Delete'),
        c.perform_catalog_maintenance_event('ES_BOMs', 'Load'),
        c.perform_catalog_maintenance_event('ES_BOMs', 'New', advanced=True, second_event_name='Save'),
        c.update_catalog_maintenance('ES_BOMs', KEY, 'A', {'objectChanges': {'name': 'X'}}),
        c.request_catalog_selection_values('ES_OmlConnectorLists', 'ES_Password'),
        c.request_catalog_selection_values('ES_Settingses', 'Invalid', maintenance=True),
    ):
        assert json.loads(asyncio.run(call))['submission_state'] == 'not_submitted'
    assert not request.called
    payload = {'nested': [{'ES_Password': 'hidden', 'Password': 'hidden', 'Name': 'A'}]}
    assert es.public(payload) == {'nested': [{'Name': 'A'}]}
    with pytest.raises(ValueError):
        es.public(payload, reject=True)


def creation(e):
    fields = {'name': 'A'}
    if e in c.REVISIONED:
        fields['revision'] = '1'
    ref = {'name': 'Ref'}
    if e == 'ES_AddressPools':
        fields.update(eS_AddressType=1, numberingRule=ref, qty=2)
    if e == 'ES_CIONPIAdapters':
        fields.update(cioChannelSource=ref, cioMessageChannel=ref, inboundNameFormat='demo')
    if e == 'ES_ToolPlanMatrixs':
        fields.update(details=[{'toolPlan': ref}])
    return fields


@pytest.mark.skipif(not os.getenv('ES01_SWAGGER_DIR'), reason='requires exported Swagger files')
@pytest.mark.parametrize('e', es.SERVICES)
def test_exported_contracts(e, monkeypatch):
    folder = Path(os.environ['ES01_SWAGGER_DIR'])
    docs = {g: (folder / (g + '.json')).read_text(encoding='utf-8-sig') for g in (e, es.SERVICES[e])}
    calls = []
    rev = '1' if e in c.REVISIONED else None
    target = {'InstanceID': KEY, 'Name': 'A', 'IsRevOfRcd': True}
    if rev:
        target['Revision'] = rev

    async def transport(method, path, **kwargs):
        if path.startswith('/swagger/'):
            assert method == 'GET'
            return docs[path.split('/')[2]]
        calls.append((method, path, kwargs.get('body')))
        if path.endswith('/$count'):
            return '1'
        return json.dumps({'value': [], 'Success': True, 'ES_Password': 'hidden'})

    for module in (c, c.native, process_context):
        monkeypatch.setattr(module, 'request', transport)
    monkeypatch.setattr(c.ReadContext, 'resolve', AsyncMock(return_value=target))
    monkeypatch.setattr(c.write_checks, 'package_counts', AsyncMock(return_value={}))
    monkeypatch.setattr(c.write_checks, 'revision_result', AsyncMock(return_value={}))
    monkeypatch.setattr(c, '_find', AsyncMock(return_value=[]))
    for r in ROUTES:
        if r['entity'] != e:
            continue
        op = r['operation']
        native = r['maintenance'] == '1'
        keyed = r['keyed'] == '1'
        contract = json.loads(asyncio.run(c.get_catalog_contract(e, op, maintenance=native, keyed=keyed)))
        assert contract.get('path') == r['path'], (r, contract.get('error'))
        calls.clear()
        target_args = dict(instance_id=KEY, expected_name='A', expected_revision=rev)
        if op == 'create':
            call = c.create_catalog_item(e, creation(e))
        elif op == 'update':
            fields = {'changePackageToAssign': {'name': 'Package', 'instanceId': '00000000000000cd'}} if native else {'description': 'X'}
            call = getattr(c, r['tool'])(e, fields=fields, **target_args)
        elif op == 'delete':
            call = c.delete_catalog_item(e, **target_args)
        elif op == 'revise':
            call = c.revise_catalog_item(e, 'create_revision', 'A', '2', KEY, rev, {'description': 'X'})
        elif op in c.native.EVENT_OPERATIONS:
            call = c.perform_catalog_maintenance_event(e, 'Load' if keyed else 'New',
                advanced=op == 'advanced_event', key_format='path', **(target_args if keyed else {}))
        elif op == 'selection_values':
            call = c.request_catalog_selection_values(e, 'ObjectToChange' if native else 'SetupAccess', maintenance=native)
        elif op == 'count':
            call = c.count_catalog_items(e)
        else:
            continue
        raw = asyncio.run(call)
        matched = [body for m, p, body in calls if m == r['method'] and p == r['path'].replace('{key}', KEY)]
        assert len(matched) == 1, (r['path'], raw[:300])
        if e in es.CONNECTORS:
            assert 'hidden' not in raw
        if keyed and op in c.native.EVENT_OPERATIONS:
            field = 'data' if op == 'perform_event' else 'beforeEventData'
            assert matched[0][field]['objectToChange']['instanceId'] == KEY
