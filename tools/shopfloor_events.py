"""Fixed form queries only. No caller-selected event, payload, or second event."""
import hashlib
import json
import os
from pathlib import Path
import re
import ssl
from typing import Literal

import httpx

from config import CAMSTAR_SHOPFLOOR_BASE_URL
from core.http_client import get_headers
from tools.catalog_approved import require, unique

INDEX = json.loads((Path(__file__).resolve().parents[1] / 'core/shopfloor_forms.json').read_bytes())
Action = Literal['actions', 'signature_requirements', 'load_instance', 'wip_messages', 'wip_messages_advanced']
ROUTES = {
    'actions': ('PerformEvent', 'event', 'GetActions', 'actionDetails'),
    'signature_requirements': ('AdvancedPerformEvent', 'firstEvent', 'GetESigRequirements', 'eSigRequirement'),
    'load_instance': ('{key}/AdvancedPerformEvent', 'firstEvent', 'Load', 'instanceID'),
    'wip_messages': ('PerformEvent', 'event', 'GetWIPMsgs', 'wipMsgMgr'),
    'wip_messages_advanced': ('AdvancedPerformEvent', 'firstEvent', 'GetWIPMsgs', 'wipMsgMgr'),
}


def contract(doc, service, action):
    suffix, slot, event, field = ROUTES[action]
    path = '/api/' + service + '/' + suffix
    op = doc['paths'][path]['post']
    schemas = doc['components']['schemas']
    ref = op['requestBody']['content']['application/json']['schema']['$ref']
    model = schemas[ref.rsplit('/', 1)[-1]]
    params = op.get('parameters', [])
    require('200' in op['responses'] and not model.get('required')
            and model['properties'][slot]['$ref'] == '#/components/schemas/EventToPerform'
            and schemas['EventToPerform']['properties']['eventName']['type'] == 'string'
            and event in {x.strip() for x in doc['info']['description'].split('</b>')[-1].split(';')}
            and field in schemas[service]['properties'])
    if action == 'load_instance':
        param, = params
        require(param['in'] == 'path' and param['name'] == 'key' and param['schema']['type'] == 'string')
    else:
        require(not params)
    return path, {slot: {'eventName': event}}


def project(data, action, instance_id):
    # Do not echo form contents, employee data or signature details.
    field = ROUTES[action][-1]
    require(isinstance(data, dict) and not any(k.lower() in ('error', 'errors', 'exception') for k in data))
    match = [v for k, v in data.items() if k.lower() == field.lower()]
    value, = match
    if action == 'load_instance':
        require(value == instance_id)
        return {'identity_matched': True}
    require(isinstance(value, (list, dict)))
    values = value if isinstance(value, list) else [value]
    names = [v.get('name', v.get('Name')) for v in values[:50] if isinstance(v, dict)]
    return {'field': field, 'count': len(values),
            'names': [n for n in names if isinstance(n, str) and 0 < len(n) <= 128]}


async def run(service, action, instance_id, confirm):
    out = dict(submission_state='not_submitted', retry=False)
    try:
        entry = INDEX[service]
        require(action in entry['actions'])
        if action == 'load_instance':
            require(re.fullmatch('[0-9A-Fa-f]{16}', instance_id or ''))
        else:
            require(instance_id is None)
        suffix, slot, event, _ = ROUTES[action]
        out.update(event=event, route='/api/' + service + '/' + suffix, instance_id=instance_id)
        if confirm is not True:
            return out
        base = CAMSTAR_SHOPFLOOR_BASE_URL.rstrip('/')
        require(base.startswith('https://') and not httpx.URL(base).userinfo)
        tls = ssl.create_default_context(cafile=os.getenv('CAMSTAR_CONNECTION_CA_FILE') or None)
        async with httpx.AsyncClient(verify=tls, timeout=180, trust_env=False, follow_redirects=False) as client:
            headers = get_headers()
            require(headers.get('Authorization'))
            r = await client.get(f'{base}/swagger/{service}/swagger.json', headers=headers)
            require(r.status_code == 200 and not client.cookies
                    and hashlib.sha256(r.content).hexdigest() == entry['sha256'])
            path, body = contract(r.json(), service, action)
            out.update(submission_state='unknown')
            response = await client.post(base + path.format(key=instance_id), headers=headers, json=body)
            require(response.status_code == 200 and not client.cookies)
            out.update(submission_state='http_200_unverified')
            out.update(project(json.loads(response.content, object_pairs_hook=unique), action, instance_id))
            out.update(submission_state='field_observed')
    except (ValueError, TypeError, AttributeError, KeyError, OSError, RecursionError, httpx.HTTPError):
        out['error'] = '请核对服务、实例、可信证书、契约和返回字段。结果不明时禁止重发。'
    return out
