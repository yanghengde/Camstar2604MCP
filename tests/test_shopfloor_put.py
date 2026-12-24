import asyncio
import json

import pytest

from tools import shopfloor_transactions as tx
from tools.tool_discovery import get_shopfloor_transaction_context

KEY = '1' * 16


def sample(schema, models):
    name = schema.get('$ref', '').split('/')[-1]
    if name:
        schema = models[name]
    if name.endswith('Ref'):
        return dict(instanceId=KEY)
    if schema['type'] == 'object':
        obj = {k: sample(schema['properties'][k], models) for k in schema.get('required', [])
               if not schema['properties'][k].get('readOnly')}
        if not obj and name.endswith('StartDetails'):
            obj['binSize'] = '1'
        return obj
    if schema['type'] == 'array':
        return [sample(schema['items'], models)]
    return {'integer':1, 'boolean':True, 'number':1, 'string':'Example'}[schema['type']]


@pytest.mark.parametrize('service', sorted(tx.PUT_REVIEW))
def test_offline_body(service, monkeypatch):
    monkeypatch.setattr(tx, 'get_client', lambda: pytest.fail('unexpected network'))
    saved = tx.put_models()
    models = saved['models'] | saved['overrides'][service]
    body = sample(models[service], models)
    body['comments'] = 'Review'

    async def run():
        result = await tx.validate_put(service, KEY, body, False)
        info = result['keyed_put']
        assert info['edm_key'] == 'InstanceID' and info['validation']['shape_checked']
        assert not result['submitted'] and not info['write_enabled'] and not info['instance_verified']
        for invalid in (dict(body, InstanceID=KEY), dict(body, comments=3), dict(body, unrecognized=1)):
            with pytest.raises(ValueError):
                await tx.validate_put(service, KEY, invalid, False)
        for field in info['response_only_required']:
            with pytest.raises(ValueError, match='只读'):
                await tx.validate_put(service, KEY, {**body, field: 1}, False)
        if info['request_required']:
            bad = body.copy()
            bad.pop(info['request_required'][0])
            with pytest.raises(ValueError):
                await tx.validate_put(service, KEY, bad, False)
    asyncio.run(run())


def test_context_rejects_mixed_arguments():
    for kw in (dict(put_instance_id='../foo'), dict(put_instance_id=KEY, include_candidates=True),
               dict(put_instance_id=KEY, txn_id=KEY), dict(put_instance_id=KEY, request_draft={'password':'x'})):
        result = json.loads(asyncio.run(get_shopfloor_transaction_context('Start', **kw)))
        assert 'error' in result and not result['submitted']
