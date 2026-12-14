"""Target-bound Modeling connection writes. Never contact the configured transport."""
from ipaddress import ip_address
import json
import os
import re
import ssl
from typing import Literal, get_args
from urllib.parse import urlsplit

import httpx

from config import CAMSTAR_BASE_URL, CAMSTAR_TIMEOUT
from core.http_client import get_headers
from tools.modeling_details import _has_next_link

Entity = Literal['FTPTransports', 'SMTPTransports', 'MSMQTransports', 'WebServiceTransports',
                 'SignalRConfigurations', 'AIServers', 'TargetSystems']
ENTITIES = frozenset(get_args(Entity))
SIGNAL = 'SignalRConfigurations'
TRANSPORTS = {g for g in ENTITIES if g.endswith('Transports')}
PASSWORD_REQUIRED = {'MSMQTransports', 'WebServiceTransports'}
REQUIRED = {
    'FTPTransports': {'name', 'transportType'},
    'SMTPTransports': {'name', 'transportType'},
    'MSMQTransports': {'name', 'transportType', 'url', 'userName', 'password'},
    'WebServiceTransports': {'name', 'userName', 'password'},
    SIGNAL: {'name', 'hubName', 'serverURL'},
    'AIServers': {'name'},
    'TargetSystems': {'name', 'camstarVersion', 'ipAddress', 'mdbVersion', 'userName'},
}
# Keep endpoint and principal fixed on PUT. A server profile owns these values.
BOUND = {
    **{g: {'transportType', 'url', 'userName'} for g in TRANSPORTS},
    SIGNAL: {'serverURL', 'hubName'},
    'AIServers': {'ipAddress', 'userName', 'port'},
    'TargetSystems': {'ipAddress', 'userName', 'port'},
}
SETTINGS = {
    'SMTPTransports': {'port', 'useSSL'},
    SIGNAL: {'enableLog'},
    'TargetSystems': {'camstarVersion', 'mdbVersion'},
    'AIServers': {'camstarVersion', 'mdbVersion'},
}
EDM = {'url': 'URL', 'ipAddress': 'IPAddress', 'mdbVersion': 'MDBVersion', 'serverURL': 'ServerURL'}
TYPES = {'port': 'integer', 'useSSL': 'boolean', 'enableLog': 'boolean'}
PROFILE_PREFIX = 'CAMSTAR_CONNECTION_PROFILE_'
PASSWORD_PREFIX = 'CAMSTAR_CONNECTION_PASSWORD_'


def column(k):
    return EDM.get(k, k[0].upper() + k[1:])


def scope(g, method, schema):
    fields = {'description', 'notes'} | ({'name'} if method == 'POST' else set())
    settings = BOUND[g] | SETTINGS.get(g, set())
    props = schema.get('properties', {})
    keys = settings | fields | {'name'} | ({'password'} if g != SIGNAL else set())
    valid = (method in ('POST', 'PUT') and set(schema.get('required', [])) == REQUIRED[g]
             and all(props.get(k, {}).get('type') == TYPES.get(k, 'string') and not props[k].get('readOnly')
                     and (k == 'password' or not props[k].get('writeOnly')) for k in keys))
    return dict(write_enabled=valid, writable_fields=sorted(fields) if valid else [],
                profile_fields=sorted(settings), connection_profile_required=True,
                password_required=g in PASSWORD_REQUIRED, credential_readback_verified=False,
                support_note=('仅使用服务端 connection_profile。fields 不接收地址、账号、口令。修改不得改绑目标。'
                              if valid else '连接配置契约已变化，停止写入。'))


def text(value):
    return isinstance(value, str) and bool(value) and value == value.strip() and all(c.isprintable() for c in value)


def host(value):
    if re.fullmatch(r'[0-9.]+', value):
        return ip_address(value).version == 4
    return len(value) <= 253 and all(re.fullmatch(r'[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?', part)
                                     for part in value.split('.'))


def https(value):
    u = urlsplit(value)
    return (text(value) and not any(c in value for c in '?#@\\ ') and u.scheme == 'https' and u.hostname
            and host(u.hostname) and not u.netloc.endswith(':') and u.port != 0)


def endpoint(g, values):
    if 'port' in values and (type(values['port']) is not int or not 1 <= values['port'] <= 65535):
        return False
    if g == SIGNAL:
        return https(values['serverURL']) and re.fullmatch(r'[\w.-]+', values['hubName'])
    if g not in TRANSPORTS:
        return bool(ip_address(values['ipAddress']))
    url = values['url']
    if g == 'WebServiceTransports':
        return https(url)
    if g == 'MSMQTransports':
        match = re.fullmatch(r'FormatName:Direct=(OS|TCP):([^\\]+)\\(?:private\$\\)?([\w.-]+)', url, re.I)
        return (match and match[3] not in ('.', '..') and
                (host(match[2]) if match[1].upper() == 'OS' else ip_address(match[2]).version == 4))
    server, sep, port = url.partition(':')
    if g == 'SMTPTransports':
        return not sep and host(server) and values['useSSL'] is True
    return host(server) and (not sep or (port.isascii() and port.isdigit() and 1 <= int(port) <= 65535))


def profile(g, method, args):
    create = method == 'POST'
    expected = {'fields', 'connection_profile'} | (set() if create else {'instance_id', 'expected_name'})
    if not isinstance(args, dict) or set(args) != expected:
        raise ValueError
    alias, fields = args['connection_profile'], args['fields']
    if not isinstance(alias, str) or not re.fullmatch('[A-Z0-9_]{1,64}', alias):
        raise ValueError
    if not isinstance(fields, dict) or fields.keys() - ({'description', 'notes'} | ({'name'} if create else set())):
        raise ValueError
    if any(not isinstance(v, str) or '\x00' in v for v in fields.values()):
        raise ValueError
    name = fields.get('name') if create else args['expected_name']
    key = args.get('instance_id')
    if not text(name) or (not create and not valid_id(key)):
        raise ValueError
    config = json.loads(os.environ[PROFILE_PREFIX + alias])
    binding = dict(entity=g, name=name)
    if not create:
        binding['instance_id'] = key
    settings = config.pop('settings')
    password = config.pop('use_password')
    if (config != binding or type(password) is not bool or (password and g == SIGNAL)
            or (not password and g in PASSWORD_REQUIRED) or not isinstance(settings, dict)
            or settings.keys() != BOUND[g] | SETTINGS.get(g, set())):
        raise ValueError
    for k, value in settings.items():
        if k in ('enableLog', 'useSSL'):
            if type(value) is not bool:
                raise ValueError
        elif k != 'port' and not text(value):
            raise ValueError
    if not endpoint(g, settings):
        raise ValueError
    body = {**settings, **fields, 'name': name}
    if password:
        secret = os.environ[PASSWORD_PREFIX + alias]
        if not secret.strip() or '\x00' in secret:
            raise ValueError
        body['password'] = secret
    return key, body


def valid_id(value):
    return isinstance(value, str) and value != '0' * 16 and re.fullmatch('[a-fA-F0-9]{16}', value)


def client():
    if not https(CAMSTAR_BASE_URL):
        raise ValueError
    tls = ssl.create_default_context(cafile=os.getenv('CAMSTAR_CONNECTION_CA_FILE') or None)
    return httpx.AsyncClient(verify=tls, timeout=CAMSTAR_TIMEOUT, follow_redirects=False, trust_env=False)


async def read(http, path, params):
    res = await http.get(CAMSTAR_BASE_URL.rstrip('/') + path, params=params, headers=get_headers())
    if res.status_code != 200:
        raise ValueError
    data = res.json()
    if not isinstance(data, dict) or _has_next_link(data) or any(k.casefold() in ('error', 'errorcode') for k in data):
        raise ValueError
    return data


async def locate(http, path, name):
    result = await read(http, path, {'$select': 'InstanceID,Name', '$top': 2,
                                    '$filter': "Name eq '" + name.replace("'", "''") + "'"})
    rows = result['value']
    if not isinstance(rows, list) or len(rows) > 1:
        raise ValueError
    if not rows:
        return None
    if rows[0]['Name'] != name or not valid_id(rows[0]['InstanceID']):
        raise ValueError
    return rows[0]['InstanceID']


async def detail(http, path, key, expected):
    cols = sorted(expected.keys() | {'InstanceID', 'IsFrozen', 'InstanceLocked', 'Description', 'Notes'})
    row = await read(http, path + '/' + key, {'$select': ','.join(cols)})
    if (row['InstanceID'] != key or row['Name'] != expected['Name']
            or row['IsFrozen'] is not False or row['InstanceLocked'] is not False):
        raise ValueError
    return {k: row[k] for k in cols}


def matches(row, expected):
    return all(type(row[k]) is type(v) and row[k] == v for k, v in expected.items())


def check_reply(reply, method):
    if reply.status_code not in (200, 201, 204):
        raise ValueError
    if reply.content.strip():
        from tools.modeling_maintenance import _acknowledged
        if not isinstance(reply.json(), dict) or not _acknowledged(reply.text, method, strict=True):
            raise ValueError


async def change(g, method, args, schema, *, preview):
    result = dict(entity=g, submission_state='not_submitted', write_permission='unverified',
                  credential_readback_verified=False, connectivity_verified=False)
    stage = 'contract'
    try:
        if not scope(g, method, schema)['write_enabled']:
            raise ValueError
        stage = 'profile'
        key, body = profile(g, method, args)
        expected = {column(k): v for k, v in body.items() if k != 'password'}
        path = '/api/' + g
        stage = 'tls'
        async with client() as http:
            stage = 'identity'
            if await locate(http, path, body['name']) != key:
                raise ValueError
            submitted = set(expected)
            changed = sorted(submitted)
            if key:
                stage = 'target'
                before = await detail(http, path, key, expected)
                fixed = BOUND[g] | ({'port'} if g == 'SMTPTransports' else set())
                stage = 'binding'
                if not matches(before, {column(k): body[k] for k in fixed}):
                    raise ValueError
                stage = 'stability'
                if before != await detail(http, path, key, expected):
                    raise ValueError
                changed = sorted(k for k in submitted if not matches(before, {k: expected[k]}))
                for col in ('Description', 'Notes'):
                    expected.setdefault(col, before[col])
            if preview:
                return dict(result, status='checks_passed', validated_fields=sorted(submitted),
                            changed_fields=changed, password_will_be_submitted='password' in body)
            url = CAMSTAR_BASE_URL.rstrip('/') + path + ('/' + key if key else '')
            headers = get_headers()
            stage = 'submission'
            result.update(submission_state='unknown', readback_required=True)
            reply = await http.request(method, url, headers=headers, json=body)
            check_reply(reply, method)
            stage = 'readback'
            found = await locate(http, path, body['name'])
            if not found or (key and found != key) or not matches(await detail(http, path, found, expected), expected):
                raise ValueError
        result.update(submission_state='acknowledged', instance_id=found, readback_required=False,
                      field_checks={k: True for k in expected})
        result.pop('write_permission')
    except (ValueError, TypeError, OSError, KeyError, AttributeError, httpx.HTTPError, httpx.InvalidURL, OverflowError, IndexError):
        result['stage'] = stage
        # No exception text, endpoint, server response or profile values cross the MCP boundary.
        if result['submission_state'] == 'unknown':
            result['warning'] = '连接保存结果未核实，请只读复查，不自动重发。'
        else:
            result.update(status='blocked', error='核对配置别名、目标绑定、必填字段、证书以及对象身份和保护状态。')
    return result
