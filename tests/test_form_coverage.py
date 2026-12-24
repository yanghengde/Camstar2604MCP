import asyncio
import hashlib
import json
from unittest.mock import AsyncMock, MagicMock

import pytest

from tools import shopfloor_events as forms, catalog_approved as approved
from tools import shopfloor_transactions as tx, shopfloor_request as request
from scripts import audit_shopfloor_swagger as legacy


@pytest.mark.parametrize('service', sorted(forms.INDEX))
def test_routes(service):
    entry = forms.INDEX[service]
    info = tx.put_contract(service)
    assert info['model'] == service and info['path'] == '/api/' + service + '/{key}'
    assert info['instance_id_read_only'] and not info['write_enabled']
    assert info['swagger_sha256'] == entry['sha256'] and info['key_type'] == 'string'
    assert len(entry['actions']) == len(set(entry['actions']))
    if entry.get('selection'):
        assert service not in legacy.SELECTION and service not in request.SELECTIONS
        assert tx.SELECTION_SUPPLEMENT[service] == entry
    for action in entry['actions']:
        if action == 'actions':
            assert service not in legacy.EVENTS
        if action == 'load_instance':
            assert service not in legacy.ADVANCED_KEYED
        ident = '1'*16 if action == 'load_instance' else None
        data = asyncio.run(forms.run(service, action, ident, False))
        assert data['submission_state'] == 'not_submitted'
        assert data['route'] == '/api/' + service + '/' + forms.ROUTES[action][0]
        assert 'error' in asyncio.run(forms.run(service, action, None if ident else 'x', True))


@pytest.mark.parametrize('action', forms.ROUTES)
def test_event(monkeypatch, action):
    suffix, slot, event, field = forms.ROUTES[action]
    path = '/api/Test/' + suffix
    ident = 'A'*16 if action == 'load_instance' else None
    op = {'responses': {'200': {}}, 'requestBody': {'content': {'application/json': {
        'schema': {'$ref': '#/components/schemas/Body'}}}}}
    if ident:
        op['parameters'] = [dict(name='key', location='path', schema=dict(type='string'))]
        op['parameters'][0]['in'] = 'path'
    schemas = {'Body': {'properties': {slot: {'$ref': '#/components/schemas/EventToPerform'}}},
               'Test': {'properties': {field: {}}},
               'EventToPerform': {'properties': {'eventName': {'type': 'string'}}}}
    doc = dict(info=dict(description=event), paths={path: {'post': op}}, components=dict(schemas=schemas))
    content = json.dumps(doc).encode()
    entry = dict(actions=[action], sha256=hashlib.sha256(content).hexdigest())
    monkeypatch.setitem(forms.INDEX, 'Test', entry)
    monkeypatch.setattr(forms, 'CAMSTAR_SHOPFLOOR_BASE_URL', 'https://example.invalid')
    monkeypatch.setattr(forms, 'get_headers', lambda: {'Authorization': 'test'})
    client = MagicMock()
    client.cookies = {}
    client.__aenter__.return_value = client
    client.get = AsyncMock(return_value=MagicMock(status_code=200, content=content, json=lambda: doc))
    reply = json.dumps({field: ident or [{'name':'A', 'secret':'private'}]})
    client.post = AsyncMock(return_value=MagicMock(status_code=200, content=reply))
    monkeypatch.setattr(forms.httpx, 'AsyncClient', lambda **kw: client)
    result = asyncio.run(forms.run('Test', action, ident, True))
    assert result['submission_state'] == 'field_observed' and 'private' not in str(result)
    assert client.post.await_args.kwargs['json'] == {slot: {'eventName': event}}
    entry['sha256'] = ''
    assert 'error' in asyncio.run(forms.run('Test', action, ident, True))
    client.post.assert_awaited_once()


def test_no_blind_routes():
    assert not approved.EXTRA_ROUTES.keys() & approved.ROUTES.keys()
    assert len(approved.EXTRA_ROUTES) == 179
    assert approved.EXTRA_WRITE.isdisjoint(approved.basic.ENTITIES)
    cfg = dict(observer='CIOBindings', revision=None, projection=['Description'],
               body=dict(name='A', description='B'))
    approved.validate_extra('CIOBindings', 'create', cfg)
    cfg['body']['password'] = 'hidden'
    with pytest.raises(ValueError):
        approved.validate_extra('CIOBindings', 'create', cfg)
    with pytest.raises(ValueError):
        forms.project({'InstanceID':'wrong'}, 'load_instance', 'A'*16)


def test_reviewed_forms_and_report():
    from scripts.audit_full_swagger import rows
    report = rows('swagger-mcp-audit')
    operations = {(r['模块'], r['归一化操作']): r for r in report}
    assert len(operations) == len(report)
    assert all(r['范围'].strip() for r in report if r['状态'] in ('未映射', '仅契约', '仅草稿'))
    for g, entry in forms.INDEX.items():
        for action in entry['actions']:
            op = 'POST /api/' + g + '/' + forms.ROUTES[action][0]
            row = operations['Shopfloor', op]
            assert row['入口'] == 'inspect_shopfloor_form' and action in row['范围']
        if entry.get('selection'):
            row = operations['Shopfloor', 'POST /api/' + g + '/RequestSelectionValues']
            assert row['入口'] == 'get_shopfloor_transaction_context'
            assert entry['selection'][0] in row['范围']
    for (g, action, keyed), (method, path) in approved.EXTRA_ROUTES.items():
        row = operations['Modeling', method + ' ' + path]
        assert row['状态'] == '审批适配' and row['入口'] == approved.TOOLS[action]
