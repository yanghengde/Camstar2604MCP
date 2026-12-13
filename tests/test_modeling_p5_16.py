"""Fake Modeling server only. No external transport, credentials or network."""
import asyncio
import json
from pathlib import Path

import httpx
import pytest

from scripts import validate_modeling_p5_16 as review
from tools import catalog_connections as conn, catalog_modeling as catalog


ID = 'a' * 16
NAME = "Example'16"
ALIAS = 'TEST_CONFIG'
SECRET = 'private-credential'
BASE = 'https://mes.invalid/Modeling'
USER = 'private-account'
ENTITIES = sorted(conn.ENTITIES)


def settings(g):
    if g == conn.SIGNAL:
        return dict(serverURL='https://private.invalid/hub', hubName='Hub', enableLog=False)
    if g in conn.TRANSPORTS:
        values = dict(userName=USER, url='private.invalid', transportType=g.removesuffix('Transports'))
        if g == 'SMTPTransports':
            values.update(port=587, useSSL=True)
        if g == 'MSMQTransports':
            values.update(url=r'FormatName:Direct=OS:private.invalid\private$\q')
        if g == 'WebServiceTransports':
            values.update(url='https://private.invalid/endpoint')
        return values
    return dict(userName=USER, ipAddress='192.0.2.7', port=443, camstarVersion='test', mdbVersion='test')


def configure(monkeypatch, g, create=False, **changes):
    cfg = dict(entity=g, name=NAME, settings=settings(g), use_password=g != conn.SIGNAL)
    if not create:
        cfg['instance_id'] = ID
    monkeypatch.setenv(conn.PROFILE_PREFIX + ALIAS, json.dumps({**cfg, **changes}))
    monkeypatch.setenv(conn.PASSWORD_PREFIX + ALIAS, SECRET)
    args = dict(connection_profile=ALIAS, fields={'notes': 'updated'})
    if create:
        args['fields']['name'] = NAME
    else:
        args.update(instance_id=ID, expected_name=NAME)
    return args


@pytest.fixture
def mes(monkeypatch):
    schemas = json.loads((Path(__file__).parent / 'fixtures/catalog_change_fields.json').read_text('utf8'))
    async def contract(g, method, path):
        assert path == '/api/' + g + ('/{key}' if method == 'PUT' else '')
        return {'requestBody': {'content': {'application/json': {'schema': schemas['contracts'][g]}}}}, {}
    monkeypatch.setattr(catalog.native, 'read_operation_contract', contract)
    monkeypatch.setattr(conn, 'CAMSTAR_BASE_URL', BASE)
    monkeypatch.setattr(conn, 'get_headers', lambda: {'Authorization': 'Bearer dummy'})
    state = dict(writes=[], gets=[], before={}, after={}, exists=True, reply={'success': True})
    def handle(req):
        assert req.url.host == 'mes.invalid' and req.headers['authorization'] == 'Bearer dummy'
        g = req.url.path.split('/')[3]
        if req.method != 'GET':
            state['writes'].append((req.method, req.url.path, json.loads(req.content)))
            if state.get('timeout'):
                raise httpx.ReadTimeout(SECRET)
            return httpx.Response(state.get('status', 200), json=state['reply'])
        state['gets'].append(req)
        assert 'password' not in str(req.url).lower()
        if req.url.path.endswith('/' + g):
            assert req.url.params['$filter'] == "Name eq 'Example''16'"
            rows = [dict(Name=NAME, InstanceID=ID)] if state['exists'] or state['writes'] else []
            return httpx.Response(200, json={'value': rows, **state.get('page', {})})
        assert req.url.path.endswith('/' + ID)
        data = {conn.column(k): v for k, v in settings(g).items()}
        data.update(Name=NAME, InstanceID=ID, IsFrozen=False, InstanceLocked=False,
                    Notes='updated' if state['writes'] else 'old', Description='same')
        assert set(req.url.params['$select'].split(',')) == set(data)
        data.update(state['after'] if state['writes'] else state['before'])
        return httpx.Response(200, json={**data, 'Password': SECRET})
    monkeypatch.setattr(conn, 'client', lambda: httpx.AsyncClient(transport=httpx.MockTransport(handle)))
    return state


def call(g, args):
    return json.loads(asyncio.run(catalog.update_catalog_item(g, **args)))


def safe(out):
    assert not any(v in str(out) for v in [ALIAS, SECRET, USER, 'private.invalid', '192.0.2.7'])


def test_authenticated_mcp_all_routes(monkeypatch, mes):
    with review.prev.session() as (_, invoke):
        for g in ENTITIES:
            for create in (True, False):
                mes.update(exists=not create, writes=[])
                action = 'create' if create else 'update'
                args = configure(monkeypatch, g, create)
                preview = json.loads(invoke('get_catalog_contract', dict(entity=g, operation=action, preflight=args)))
                safe(preview['preflight'])
                assert preview['preflight']['status'] == 'checks_passed' and not mes['writes']
                assert preview['preflight']['password_will_be_submitted'] == (g != conn.SIGNAL)
                if not create:
                    assert preview['preflight']['changed_fields'] == ['Notes']
                result = json.loads(invoke(action + '_catalog_item', dict(entity=g, **args)))
                safe(result)
                assert result['submission_state'] == 'acknowledged' and result['instance_id'] == ID
                assert not result['credential_readback_verified'] and not result['connectivity_verified']
                payload = dict(name=NAME, notes='updated', **settings(g))
                if g != conn.SIGNAL:
                    payload['password'] = SECRET
                path = '/Modeling/api/' + g + ('' if create else '/' + ID)
                assert mes['writes'] == [('POST' if create else 'PUT', path, payload)]


@pytest.mark.parametrize('g', ENTITIES)
def test_no_inline_values_or_cross_binding(monkeypatch, mes, g):
    args = configure(monkeypatch, g)
    for override in [dict(fields={k: SECRET}) for k in ('url', 'userName', 'password', 'dbPassword', 'name')] + [
        dict(password_secret=ALIAS), dict(expected_revision='A'), dict(connection_profile='../test'),
        dict(expected_name='other'), dict(instance_id='b' * 16), dict(connection_profile=None)
    ]:
        result = call(g, {**args, **override})
        assert result['submission_state'] == 'not_submitted'
        safe(result)
    configure(monkeypatch, g, entity='other')
    assert call(g, args)['submission_state'] == 'not_submitted'
    assert not mes['gets'] and not mes['writes']


@pytest.mark.parametrize('g', ENTITIES)
def test_dup_and_protection(monkeypatch, mes, g):
    args = configure(monkeypatch, g, True)
    assert json.loads(asyncio.run(catalog.create_catalog_item(g, **args)))['stage'] == 'identity'
    args = configure(monkeypatch, g)
    for change in [dict(InstanceLocked=True), dict(IsFrozen=True), dict(InstanceID='f'*16),
                   {conn.column(sorted(conn.BOUND[g])[0]): 'unexpected'}]:
        mes['before'] = change
        result = call(g, args)
        safe(result)
        assert result['submission_state'] == 'not_submitted'
    mes['page'] = {'@odata.nextLink': SECRET}
    assert call(g, args)['stage'] == 'identity'
    assert not mes['writes']


@pytest.mark.parametrize('g,change', [
    ('FTPTransports', {'url': 'host:65536'}), ('FTPTransports', {'url': 'user:pass@host'}),
    ('SMTPTransports', {'useSSL': False}), ('SMTPTransports', {'port': True}),
    ('MSMQTransports', {'url': 'private.invalid'}), ('WebServiceTransports', {'url': 'http://private.invalid'}),
    (conn.SIGNAL, {'serverURL': 'https://user@private.invalid'}), (conn.SIGNAL, {'enableLog': 1}),
    ('TargetSystems', {'ipAddress': 'not an IP'}), ('AIServers', {'dbPassword': SECRET})])
def test_invalid_profile(monkeypatch, mes, g, change):
    args = configure(monkeypatch, g, settings={**settings(g), **change})
    result = call(g, args)
    safe(result)
    assert result['stage'] == 'profile' and not mes['gets'] and not mes['writes']


@pytest.mark.parametrize('g', sorted(conn.PASSWORD_REQUIRED))
def test_password_required(monkeypatch, mes, g):
    args = configure(monkeypatch, g, use_password=False)
    assert call(g, args)['stage'] == 'profile'
    configure(monkeypatch, g)
    monkeypatch.delenv(conn.PASSWORD_PREFIX + ALIAS)
    assert call(g, args)['stage'] == 'profile'
    assert not mes['gets'] and not mes['writes']


@pytest.mark.parametrize('failure', [dict(timeout=True), dict(status=302), dict(status=500),
    dict(reply={'error': SECRET}), dict(reply={}), dict(reply={'success': 0}), dict(after={'Notes': 'old'}),
    dict(after={'URL': SECRET}), dict(after={'Port': False}), dict(after={'Name': 'other'})])
def test_unknown_redacted_without_resubmit(monkeypatch, mes, failure):
    mes.update(failure)
    g = 'SMTPTransports'
    result = call(g, configure(monkeypatch, g))
    safe(result)
    assert result['submission_state'] == 'unknown' and result['readback_required']
    assert len(mes['writes']) == 1


def test_omit_password_when_disabled(monkeypatch, mes):
    g = 'SMTPTransports'
    args = configure(monkeypatch, g, use_password=False)
    assert call(g, args)['submission_state'] == 'acknowledged'
    assert 'password' not in mes['writes'][0][2]


@pytest.mark.parametrize('g', ENTITIES)
def test_changed_contract_stops_before_profile(g, mes):
    schema = json.loads((Path(__file__).parent / 'fixtures/catalog_change_fields.json').read_text('utf8'))['contracts'][g]
    schema['required'].append('extra')
    out = asyncio.run(conn.change(g, 'POST', {}, schema, preview=False))
    assert out['stage'] == 'contract' and out['submission_state'] == 'not_submitted'
    assert not mes['gets'] and not mes['writes']


def test_client_verified_no_redirect(monkeypatch):
    monkeypatch.setattr(conn, 'CAMSTAR_BASE_URL', 'http://mes.invalid')
    with pytest.raises(ValueError):
        conn.client()
    monkeypatch.setattr(conn, 'CAMSTAR_BASE_URL', BASE)
    monkeypatch.delenv('CAMSTAR_CONNECTION_CA_FILE', raising=False)
    monkeypatch.setattr(conn.httpx, 'AsyncClient', lambda **kwargs: kwargs)
    opts = conn.client()
    assert opts['verify'].check_hostname and not opts['follow_redirects'] and not opts['trust_env']
