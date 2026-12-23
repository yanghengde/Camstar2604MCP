import asyncio
import json
import time
from unittest.mock import AsyncMock, MagicMock

import pytest

from tools import queries, query_keyed as keyed
from core.tool_catalog import TOOL_POLICIES


def fixture(monkeypatch, tmp_path):
    service = 'ContainerInquiry'
    route = '/api/ContainerInquiry/{key}'
    schema = {'properties': {'name': {}, 'instanceID': {}, 'secret': {'readOnly': True}}}
    op = {'parameters': [{'name': 'key', 'in': 'path', 'required': True, 'schema': {'type': 'string'}}],
          'requestBody': {'content': {'application/json': {'schema': {'$ref': '#/components/schemas/'+service}}}},
          'responses': {'200': {}}}
    doc = {'paths': {route: {'put': op}}, 'components': {'schemas': {service: schema}}}
    monkeypatch.setenv('CAMSTAR_APPROVED_REQUEST_DIR', str(tmp_path))
    monkeypatch.setattr(keyed, 'BASE', 'https://example.invalid/Query')
    monkeypatch.setattr(keyed, 'CAMSTAR_USERNAME', 'tester')
    monkeypatch.setattr(keyed, 'get_headers', lambda: {'Authorization': 'test'})
    client = MagicMock(cookies={})
    client.get = AsyncMock(return_value=MagicMock(status_code=200, json=lambda: doc))
    client.put = AsyncMock(return_value=MagicMock(status_code=200))
    mgr = MagicMock()
    mgr.__aenter__.return_value = client
    monkeypatch.setattr(keyed.httpx, 'AsyncClient', lambda **kw: mgr)
    monkeypatch.setattr(keyed.ssl, 'create_default_context', lambda **kw: None)
    cfg = dict(ticket='T1', username='tester', expires=int(time.time())+300, base_url=keyed.BASE,
               key='A1', route='PUT '+route, body={'name': 'demo'}, contract=keyed.contract(doc, service)[0])
    monkeypatch.setattr(keyed, "REVIEWED", {service: cfg["contract"]})
    return client, cfg


def invoke(tmp_path, cfg, key='A1', confirm=True):
    token = keyed.digest(cfg)
    (tmp_path/(token+'.json')).write_text(json.dumps(cfg), encoding='utf8')
    return json.loads(asyncio.run(queries.update_query_inquiry('ContainerInquiry', key, token, confirm)))


def test_keyed_once(tmp_path, monkeypatch):
    assert TOOL_POLICIES['update_query_inquiry'].always_confirm
    client, cfg = fixture(monkeypatch, tmp_path)
    assert invoke(tmp_path, cfg, confirm=False)['approved']
    client.put.assert_not_awaited()
    assert invoke(tmp_path, cfg)['submission_state'] == 'http_200_unverified'
    client.put.assert_awaited_once_with(keyed.BASE+'/api/ContainerInquiry/A1',
                                        headers={'Authorization': 'test'}, json=cfg['body'])
    assert 'error' in invoke(tmp_path, cfg)
    assert client.put.await_count == 1


@pytest.mark.parametrize('change', [{'contract': 'x'}, {'expires': 1}, {'username': 'other'},
                                    {'body': {'secret': 1}}, {'body': {'instanceID': 'A2'}},
                                    {'body': {'unknown': 0}}, {'key': 'B1'}, {'base_url': 'other'}])
def test_fail_closed(tmp_path, monkeypatch, change):
    client, cfg = fixture(monkeypatch, tmp_path)
    assert 'error' in invoke(tmp_path, dict(cfg, **change))
    client.put.assert_not_awaited()


def test_unknown_no_replay(tmp_path, monkeypatch):
    client, cfg = fixture(monkeypatch, tmp_path)
    client.put.side_effect = TimeoutError()
    assert invoke(tmp_path, cfg)['submission_state'] == 'unknown'
    assert 'error' in invoke(tmp_path, cfg)
    assert client.put.await_count == 1
    assert 'error' in invoke(tmp_path, cfg, '../x')

def test_describe_all_offline():
    assert len(keyed.REVIEWED) == 73
    for service, stamp in keyed.REVIEWED.items():
        result = json.loads(asyncio.run(queries.update_query_inquiry(service, 'A1')))
        assert result['contract'] == stamp and result['source'] == 'snapshot'
        assert result['submission_state'] == 'not_submitted'
    for name in ('AdHoc', 'AdvancedQuery', 'NewUnknown'):
        assert 'error' in json.loads(asyncio.run(queries.update_query_inquiry(name, 'X')))


def test_changed_contract(tmp_path, monkeypatch):
    client, cfg = fixture(monkeypatch, tmp_path)
    keyed.REVIEWED['ContainerInquiry'] = 'changed'
    assert 'error' in invoke(tmp_path, cfg)
    client.put.assert_not_awaited()

def test_query_post_routes(monkeypatch):
    from scripts.audit_full_swagger import DOCS, normalized
    send = AsyncMock(return_value='{}')
    monkeypatch.setattr(queries, 'request_query', send)
    live = json.loads((DOCS/'swagger-supplement.json').read_bytes())['Query']
    for group, record in live.items():
        for operation in normalized(record['operations']):
            if not operation.startswith('POST '):
                continue
            if group == 'AdvancedQuery':
                call = queries.execute_advanced_query('Example')
            elif group == 'AdHoc':
                call = queries.execute_adhoc_query('SELECT 1')
            elif operation.endswith('/RequestSelectionValues'):
                call = queries.request_query_selection_values(group, 'Name')
            else:
                call = queries.execute_query_inquiry(group)
            assert asyncio.run(call) == '{}'
            assert ' '.join(send.await_args.args) == operation.replace('{key}', 'Example')
    assert send.await_count == 148
