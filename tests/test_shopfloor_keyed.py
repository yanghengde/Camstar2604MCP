import asyncio
import hashlib
import json
import time
from unittest.mock import AsyncMock, MagicMock

import pytest

from core.tool_catalog import TOOL_POLICIES
from tests.test_shopfloor_put import sample
from tools import electronics_transactions as es, shopfloor_keyed as keyed, shopfloor_transactions as tx

KEY = '1' * 16


def build_doc(service, models):
    route = f'/api/{service}/{{key}}'
    op = {
        'parameters': [{'name': 'key', 'in': 'path', 'required': True, 'schema': {'type': 'string'}}],
        'requestBody': {'content': {'application/json': {'schema': {'$ref': '#/components/schemas/' + service}}}},
        'responses': {'200': {'description': 'Success'}},
    }
    return {'paths': {route: {'put': op}}, 'components': {'schemas': models}}


def fixture(monkeypatch, tmp_path, service='ActivateChangePkg'):
    saved = tx.put_models()
    models = saved['models'] | saved['overrides'][service]
    doc = build_doc(service, models)
    raw = json.dumps(doc, sort_keys=True).encode()
    stamp = hashlib.sha256(raw).hexdigest()
    body = sample(models[service], models)
    body['comments'] = 'Approved update'

    monkeypatch.setenv('CAMSTAR_APPROVED_REQUEST_DIR', str(tmp_path))
    monkeypatch.setattr(keyed, 'BASE', 'https://example.invalid/Shopfloor')
    monkeypatch.setattr(keyed, 'CAMSTAR_USERNAME', 'tester')
    monkeypatch.setattr(keyed, 'get_headers', lambda: {'Authorization': 'Basic test'})
    monkeypatch.setitem(keyed.REVIEWED, service, {**keyed.REVIEWED[service], 'sha256': stamp})

    client = MagicMock(cookies={})
    client.get = AsyncMock(return_value=MagicMock(status_code=200, content=raw, json=lambda: doc))
    client.put = AsyncMock(return_value=MagicMock(status_code=200))
    mgr = MagicMock()
    mgr.__aenter__.return_value = client
    monkeypatch.setattr(keyed.httpx, 'AsyncClient', lambda **kw: mgr)
    monkeypatch.setattr(keyed.ssl, 'create_default_context', lambda **kw: None)

    cfg = dict(
        ticket=f'SF-{service}-1',
        username='tester',
        expires=int(time.time()) + 300,
        base_url=keyed.BASE,
        key=KEY,
        route=f'PUT /api/{service}/{{key}}',
        body=body,
        contract=stamp,
    )
    return client, cfg, service


def invoke(tmp_path, cfg, service='ActivateChangePkg', key=KEY, confirm=True):
    token = keyed.digest(cfg)
    (tmp_path / (token + '.json')).write_text(json.dumps(cfg), encoding='utf8')
    return json.loads(asyncio.run(es.update_shopfloor_instance(service, key, token, confirm)))


def test_policy_and_batch_integrity():
    policy = TOOL_POLICIES['update_shopfloor_instance']
    assert policy.always_confirm is True and policy.default_visible is False
    assert len(keyed.REVIEWED) == 273
    batches = {1: 0, 2: 0}
    for svc, entry in keyed.REVIEWED.items():
        info = tx.put_contract(svc)
        assert not info['designer_abstract'], svc
        assert entry['sha256'] == info['swagger_sha256']
        assert entry['cdo_id'] == info['cdo_id']
        assert entry['batch'] in batches
        batches[entry['batch']] += 1
    assert batches == {1: 200, 2: 73}
    # Designer abstract services must never be accepted.
    for svc, row in tx.PUT_REVIEW.items():
        if row['抽象'] == 'true':
            assert svc not in keyed.REVIEWED
            out = json.loads(asyncio.run(es.update_shopfloor_instance(svc, KEY)))
            assert 'error' in out and out['submission_state'] == 'not_submitted'
        else:
            assert svc in keyed.REVIEWED


@pytest.mark.parametrize('service', sorted(keyed.REVIEWED))
def test_describe_and_body_validation_all_batch1(service, monkeypatch, tmp_path):
    # 1. Offline describe never touches the network.
    monkeypatch.setattr(keyed.httpx, 'AsyncClient', lambda **kw: pytest.fail('unexpected network'))
    described = json.loads(asyncio.run(es.update_shopfloor_instance(service, KEY)))
    assert described['submission_state'] == 'not_submitted'
    assert described['contract'] == keyed.REVIEWED[service]['sha256']
    assert described['source'] == 'snapshot' and described['live_verified'] is False
    assert described['route'] == f'PUT /api/{service}/{{key}}'

    # 2. Approved manifest body validation against saved model for every service in Batch 1.
    saved = tx.put_models()
    models = saved['models'] | saved['overrides'][service]
    body = sample(models[service], models)
    body['comments'] = 'Batch1 review'
    monkeypatch.setenv('CAMSTAR_APPROVED_REQUEST_DIR', str(tmp_path))
    monkeypatch.setattr(keyed, 'BASE', 'https://example.invalid/Shopfloor')
    monkeypatch.setattr(keyed, 'CAMSTAR_USERNAME', 'tester')
    cfg = dict(
        ticket=f'T-{service}',
        username='tester',
        expires=int(time.time()) + 300,
        base_url=keyed.BASE,
        key=KEY,
        route=f'PUT /api/{service}/{{key}}',
        body=body,
        contract=keyed.REVIEWED[service]['sha256'],
    )
    token = keyed.digest(cfg)
    (tmp_path / (token + '.json')).write_text(json.dumps(cfg), encoding='utf8')
    checked_body, receipt = keyed.approved(token, service, KEY, cfg['contract'], models)
    assert checked_body == body and not receipt.exists()


def test_keyed_preview_submit_and_no_replay(tmp_path, monkeypatch):
    client, cfg, service = fixture(monkeypatch, tmp_path)
    preview = invoke(tmp_path, cfg, service, confirm=False)
    assert preview['approved'] is True and preview['submission_state'] == 'not_submitted'
    client.put.assert_not_awaited()

    submitted = invoke(tmp_path, cfg, service, confirm=True)
    assert submitted['submission_state'] == 'http_200_unverified'
    assert submitted['readback_required'] is True and submitted['retry'] is False
    client.put.assert_awaited_once_with(
        f'{keyed.BASE}/api/{service}/{KEY}',
        headers={'Authorization': 'Basic test'},
        json=cfg['body'],
    )
    # Replaying the same ticket fails closed.
    replay = invoke(tmp_path, cfg, service, confirm=True)
    assert 'error' in replay and replay['submission_state'] == 'not_submitted'
    assert client.put.await_count == 1


@pytest.mark.parametrize('change', [
    {'contract': '0' * 64},
    {'expires': 1},
    {'username': 'other'},
    {'base_url': 'https://other.invalid/Shopfloor'},
    {'key': '2' * 16},
    {'route': 'POST /api/ActivateChangePkg'},
    {'body': {}},
    {'body': {'instanceID': KEY, 'changePackage': {'instanceId': KEY}}},
    {'body': {'password': 'secret', 'changePackage': {'instanceId': KEY}}},
    {'body': {'cioAdapterName': 'x', 'changePackage': {'instanceId': KEY}}},
    {'body': {'unknownField': 1, 'changePackage': {'instanceId': KEY}}},
    {'body': {'comments': 'missing required'}},
])
def test_fail_closed(tmp_path, monkeypatch, change):
    client, cfg, service = fixture(monkeypatch, tmp_path)
    result = invoke(tmp_path, dict(cfg, **change), service, confirm=True)
    assert 'error' in result and result['submission_state'] == 'not_submitted'
    client.put.assert_not_awaited()


def test_invalid_keys_and_unknown_no_replay(tmp_path, monkeypatch):
    client, cfg, service = fixture(monkeypatch, tmp_path)
    for bad_key in ('0' * 16, 'A1', '../foo', 'g' * 16):
        out = invoke(tmp_path, cfg, service, key=bad_key, confirm=True)
        assert 'error' in out and out['submission_state'] == 'not_submitted'
    client.put.assert_not_awaited()

    client.put.side_effect = TimeoutError()
    unknown = invoke(tmp_path, cfg, service, confirm=True)
    assert unknown['submission_state'] == 'unknown' and unknown['retry'] is False
    assert 'error' in invoke(tmp_path, cfg, service, confirm=True)
    assert client.put.await_count == 1


def test_changed_live_swagger_rejected(tmp_path, monkeypatch):
    client, cfg, service = fixture(monkeypatch, tmp_path)
    monkeypatch.setitem(keyed.REVIEWED, service, {**keyed.REVIEWED[service], 'sha256': 'f' * 64})
    out = invoke(tmp_path, cfg, service, confirm=True)
    assert 'error' in out and out['submission_state'] == 'not_submitted'
    client.put.assert_not_awaited()


def test_root_policy_and_inventory():
    policy = TOOL_POLICIES['execute_approved_shopfloor_transaction']
    assert policy.always_confirm is True and policy.default_visible is False
    assert len(keyed.ROOT_REVIEWED) == 34
    for svc, entry in keyed.ROOT_REVIEWED.items():
        info = tx.put_contract(svc)
        assert not info['designer_abstract'], svc
        assert entry['sha256'] == info['swagger_sha256']
        assert entry['cdo_id'] == info['cdo_id']
        assert entry['limitation'].strip()
    # Designer abstract services must never be accepted for root POST approval.
    for svc, row in tx.PUT_REVIEW.items():
        if row['抽象'] == 'true':
            assert svc not in keyed.ROOT_REVIEWED
            out = json.loads(asyncio.run(es.execute_approved_shopfloor_transaction(svc)))
            assert 'error' in out and out['submission_state'] == 'not_submitted'


@pytest.mark.parametrize('service', sorted(keyed.ROOT_REVIEWED))
def test_root_describe_and_body_validation_all(service, monkeypatch, tmp_path):
    monkeypatch.setattr(keyed.httpx, 'AsyncClient', lambda **kw: pytest.fail('unexpected network'))
    described = json.loads(asyncio.run(es.execute_approved_shopfloor_transaction(service)))
    assert described['submission_state'] == 'not_submitted'
    assert described['contract'] == keyed.ROOT_REVIEWED[service]['sha256']
    assert described['source'] == 'snapshot' and described['live_verified'] is False
    assert described['route'] == f'POST /api/{service}'

    saved = tx.put_models()
    models = saved['models'] | saved['overrides'][service]
    body = sample(models[service], models)
    body['comments'] = 'Root review'
    monkeypatch.setenv('CAMSTAR_APPROVED_REQUEST_DIR', str(tmp_path))
    monkeypatch.setattr(keyed, 'BASE', 'https://example.invalid/Shopfloor')
    monkeypatch.setattr(keyed, 'CAMSTAR_USERNAME', 'tester')
    cfg = dict(
        ticket=f'ROOT-{service}',
        username='tester',
        expires=int(time.time()) + 300,
        base_url=keyed.BASE,
        route=f'POST /api/{service}',
        body=body,
        contract=keyed.ROOT_REVIEWED[service]['sha256'],
    )
    token = keyed.digest(cfg)
    (tmp_path / (token + '.json')).write_text(json.dumps(cfg), encoding='utf8')
    checked_body, receipt = keyed.approved_root(token, service, cfg['contract'], models)
    assert checked_body == body and not receipt.exists()


def test_root_preview_submit_and_fail_closed(tmp_path, monkeypatch):
    service = 'AutoHold'
    saved = tx.put_models()
    models = saved['models'] | saved['overrides'][service]
    doc = {
        'paths': {f'/api/{service}': {'post': {
            'requestBody': {'content': {'application/json': {'schema': {'$ref': '#/components/schemas/' + service}}}},
            'responses': {'200': {'description': 'Success'}},
        }}},
        'components': {'schemas': models},
    }
    raw = json.dumps(doc, sort_keys=True).encode()
    stamp = hashlib.sha256(raw).hexdigest()
    body = sample(models[service], models)
    body['comments'] = 'Approved AutoHold'

    monkeypatch.setenv('CAMSTAR_APPROVED_REQUEST_DIR', str(tmp_path))
    monkeypatch.setattr(keyed, 'BASE', 'https://example.invalid/Shopfloor')
    monkeypatch.setattr(keyed, 'CAMSTAR_USERNAME', 'tester')
    monkeypatch.setattr(keyed, 'get_headers', lambda: {'Authorization': 'Basic test'})
    monkeypatch.setitem(keyed.ROOT_REVIEWED, service, {**keyed.ROOT_REVIEWED[service], 'sha256': stamp})

    client = MagicMock(cookies={})
    client.get = AsyncMock(return_value=MagicMock(status_code=200, content=raw, json=lambda: doc))
    client.post = AsyncMock(return_value=MagicMock(status_code=200))
    mgr = MagicMock()
    mgr.__aenter__.return_value = client
    monkeypatch.setattr(keyed.httpx, 'AsyncClient', lambda **kw: mgr)
    monkeypatch.setattr(keyed.ssl, 'create_default_context', lambda **kw: None)

    cfg = dict(
        ticket='SF-ROOT-1',
        username='tester',
        expires=int(time.time()) + 300,
        base_url=keyed.BASE,
        route=f'POST /api/{service}',
        body=body,
        contract=stamp,
    )
    token = keyed.digest(cfg)
    (tmp_path / (token + '.json')).write_text(json.dumps(cfg), encoding='utf8')

    preview = json.loads(asyncio.run(es.execute_approved_shopfloor_transaction(service, token, False)))
    assert preview['approved'] is True and preview['submission_state'] == 'not_submitted'
    client.post.assert_not_awaited()

    submitted = json.loads(asyncio.run(es.execute_approved_shopfloor_transaction(service, token, True)))
    assert submitted['submission_state'] == 'http_200_unverified'
    assert submitted['readback_required'] is True and submitted['retry'] is False
    client.post.assert_awaited_once_with(
        f'{keyed.BASE}/api/{service}',
        headers={'Authorization': 'Basic test'},
        json=body,
    )
    # Replay is blocked.
    replay = json.loads(asyncio.run(es.execute_approved_shopfloor_transaction(service, token, True)))
    assert 'error' in replay and replay['submission_state'] == 'not_submitted'
    assert client.post.await_count == 1


def test_context_exposes_keyed_put_and_root_approval_metadata():
    from tools.tool_discovery import get_shopfloor_transaction_context

    acp = json.loads(asyncio.run(get_shopfloor_transaction_context('ActivateChangePkg')))
    assert acp['keyed_put']['approved_write_available'] is True
    assert acp['keyed_put']['approved_tool'] == 'update_shopfloor_instance'
    assert acp['keyed_put']['write_enabled'] is False

    ah = json.loads(asyncio.run(get_shopfloor_transaction_context('AutoHold')))
    assert ah['root_approval']['available'] is True
    assert ah['root_approval']['tool'] == 'execute_approved_shopfloor_transaction'
    assert ah['root_approval']['route'] == 'POST /api/AutoHold'

    sf = json.loads(asyncio.run(get_shopfloor_transaction_context('ShopFloor')))
    assert sf['designer_abstract'] is True
    assert sf['keyed_put']['approved_write_available'] is False
    assert 'root_approval' not in sf

    exp_txns = json.loads(asyncio.run(get_shopfloor_transaction_context('ExportImportTxns')))
    exp = json.loads(asyncio.run(get_shopfloor_transaction_context('Export')))
    assert {'wip_messages', 'wip_messages_advanced'} <= set(exp_txns['form_actions'])
    assert 'wip_messages_advanced' in exp['form_actions']


def test_tool_routing_for_new_shopfloor_and_modeling_queries():
    from agent.llm_client import register_tools
    from agent.tool_routing import routing_instructions, select_tools

    tools = asyncio.run(register_tools())
    for prompt in (
        '我想做 ProductConversion 产品转换，查一下它的事务上下文和 plan_fields',
        '帮我查 ResourceComponentSetup 和 isLoadUnloadCarrier 的事务上下文',
        '查看 ActivateChangePkg 带键 PUT 实例更新的契约和审批要求',
        '帮我查 ExportImportTxns 和 Export 支持哪些 form_actions',
    ):
        names = {t['function']['name'] for t in select_tools(tools, [{'role': 'user', 'content': prompt}])}
        assert 'get_shopfloor_transaction_context' in names, prompt

    for prompt, expected_tool in (
        ('帮我查系统里有多少个 Feeders 和 FeederPlans', 'count_catalog_items'),
        ('我想给 CIOMessageMaps 升版（PATCH），查一下契约和审批要求', 'get_catalog_contract'),
        ('帮我查 CIOUserQueryMaint 的 Load 事件契约和 native_scope', 'get_catalog_contract'),
        ('帮我查 ES_NDOsMaint 的原生维护契约和子类', 'get_catalog_contract'),
    ):
        msgs = [{'role': 'user', 'content': prompt}]
        selected = select_tools(tools, msgs)
        names = {t['function']['name'] for t in selected}
        assert expected_tool in names, (prompt, expected_tool)

    cio_msgs = [{'role': 'user', 'content': '我想给 CIOMessageMaps 升版（PATCH），查一下契约和审批要求'}]
    ri = routing_instructions(select_tools(tools, cio_msgs), cio_msgs)
    assert "operation='revise'" in ri and "approved_request='describe'" in ri
