"""Exercise published adapters with no external HTTP or real profile bindings."""
import asyncio
import json
from contextlib import nullcontext
from unittest.mock import AsyncMock, Mock

import pytest

from core import http_client
from scripts import validate_modeling_p5_21 as review
from tools import catalog_modeling as catalog, catalog_maintenance_scope as scope
from tools import catalog_maintenance_put as put, catalog_special as special, modeling_maintenance as native

ID = 'a'*16
ROW = dict(InstanceID=ID, Name='Target', IsFrozen=False, InstanceLocked=False,
           Description='before', Notes=None, Revision='A', IsRevOfRcd=True)
TARGET = dict(instance_id=ID, expected_name='Target')
FIELDS = dict(comments='internal', objectChanges=dict(description='after'))


def run(coro):
    return json.loads(asyncio.run(coro))


def contract(svc, method, path):
    def ref(name):
        return {'$ref':'#/components/schemas/'+name}
    def model(**fields):
        return dict(type='object', properties=fields)
    text = dict(type='string')
    kind = scope.ROUTES[svc.entity][1]
    changes = model(name=text, description=text, notes=text, revision=text)
    if svc.entity == special.GROUP:
        changes.update(required=['name'])
        changes['properties'].update(domainName=text, fullName=text)
    service = model(objectToChange=ref(kind), comments=text, dataVersion=dict(type='integer', format='int32'),
                    objectChanges=ref('Changes'), changePackageToAssign=ref('NamedObjectRef'),
                    changePackagesToRemove=dict(type='array', items=ref('NamedObjectRef')))
    schemas = dict(NamedObjectRef=model(instanceId=text, name=text),
                   RevisionedObjectRef=model(name=text, instanceId=text, revision=text, useROR=dict(type='boolean')),
                   Changes=changes, EventToPerform=model(eventName=text))
    schemas[svc.name] = service
    root = service
    if method == 'POST':
        if path.endswith('AdvancedPerformEvent'):
            root = model(firstEvent=ref('EventToPerform'), beforeEventData=ref(svc.name))
        else:
            root = model(event=ref('EventToPerform'), data=ref(svc.name))
    keys = [{'in':'path', 'name':'key', 'required':True, 'schema':text}] if '{key}' in path else []
    return dict(responses={'200':{}}, declared_context_events=['New','Load'], parameters=keys), root, schemas


@pytest.fixture
def io(monkeypatch):
    trusted = object()
    monkeypatch.setattr(scope.connections, 'client', lambda: nullcontext(trusted))
    async def request(method, path, **kw):
        assert http_client.get_client() is trusted
        body = kw['body']
        ctx = body.get('data', body.get('beforeEventData', body))
        return json.dumps(dict(ok=True, ObjectToChange=ctx.get('objectToChange'),
                               ObjectChanges=dict(Description='private', Password='private')))
    send = AsyncMock(side_effect=request)
    read = AsyncMock(return_value=ROW)
    monkeypatch.setattr(native, '_contract', AsyncMock(side_effect=contract))
    monkeypatch.setattr(native, 'request', send)
    monkeypatch.setattr(put.ReadContext, 'get', read)
    monkeypatch.setattr(put, 'query_rows', AsyncMock(side_effect=AssertionError('unexpected query')))
    monkeypatch.setattr(special.net, 'locate', AsyncMock(return_value=ID))
    return read, send


@pytest.mark.parametrize('entity', sorted(scope.NAMES))
def test_events(io, entity):
    read, send = io
    for advanced in (False, True):
        for keyed in (True, False):
            args = TARGET.copy() if keyed else {}
            if entity == 'isImages' and keyed:
                args.update(expected_revision='A')
            event = 'Load' if keyed else 'New'
            out = run(catalog.perform_catalog_maintenance_event(entity, event, advanced=advanced, **args))
            assert out['submission_state']=='acknowledged' and out['response_scope']=='identity_only'
            assert 'private' not in str(out) and 'populated_change_fields' not in out
            suffix = 'AdvancedPerformEvent' if advanced else 'PerformEvent'
            key = f"('{ID}')" if keyed else ''
            assert send.await_args.args==('POST', '/api/'+scope.NAMES[entity]+key+'/'+suffix)
            assert read.await_count==(2 if keyed else 0)
            assert http_client._request_client.get() is None
            send.assert_awaited_once()
            send.reset_mock()
            read.reset_mock()


def test_mcp(io):
    read, send = io
    with review.prior.prev.session() as (schemas, invoke):
        for tool, entities in ((review.UPDATE, scope.PUT),(review.EVENT, scope.NAMES)):
            choices = review.prior.audit.choices(schemas[tool]['entity'])
            assert set(entities) <= choices
            allowed = scope.PACKAGE_SERVICES | scope.ContextPackage if tool == review.UPDATE else scope.BLOCKED.keys()
            from tools import catalog_approved as approved
            assert choices.intersection(scope.BLOCKED) <= set(allowed) | (approved.PUT if tool==review.UPDATE else approved.EVENT)
            assert 'native_scope' in schemas[tool]
            if tool==review.UPDATE:
                assert not choices.intersection(scope.NAMES.keys()-scope.PUT-approved.PUT)
        info = json.loads(invoke('get_catalog_contract', dict(entity='FactoryMaint', operation='update',
                            maintenance=True, preflight=dict(TARGET, fields=FIELDS))))
        assert info['preflight']['status']=='checks_passed' and info['maintenance_entity']=='Factories'
        send.assert_not_awaited()
        read.side_effect = [ROW, ROW, dict(ROW, Description='after')]
        result = json.loads(invoke(review.UPDATE, dict(entity='Factories', fields=FIELDS, **TARGET)))
        assert result['effect_verified'] and send.await_args.args==('PUT', '/api/FactoryMaint/'+ID)
        result = json.loads(invoke(review.EVENT, dict(entity='FTPTransports', event_name='New')))
        assert result['submission_state']=='acknowledged' and 'private' not in str(result)


@pytest.mark.parametrize('failure', ['none','profile','drift','package','protected_field'])
def test_special_profile(io, monkeypatch, failure):
    read, send = io
    group = special.GROUP
    key = ID if failure!='profile' else 'b'*16
    monkeypatch.setenv(special.PREFIX+'SAFE', json.dumps(dict(name='Target', instance_id=key, entity=group)))
    before = dict(ROW, DomainName='private', FullName='private')
    after = dict(before, Description='after')
    fields = FIELDS
    if failure=='drift':
        after['DomainName']='changed'
    if failure=='package':
        fields = dict(comments='x', changePackageToAssign=dict(name='pkg',instanceId='b'*16))
    if failure=='protected_field':
        fields = dict(comments='x', objectChanges=dict(domainName='other'))
    read.side_effect = [before, before, after]
    info = run(catalog.get_catalog_contract(group, 'update', maintenance=True))
    assert info['allowed_actions']==[put.EDIT] and info['special_profile_required']
    result = run(catalog.update_catalog_maintenance(group, **TARGET, fields=fields, special_profile='SAFE'))
    assert 'private' not in str(result)
    if failure in ('none','drift'):
        assert result['effect_verified']==(failure=='none')
        assert result['submission_state']==('unknown' if failure=='drift' else 'acknowledged')
        send.assert_awaited_once()
        body = send.await_args.kwargs['body']
        assert 'SAFE' not in str(body) and body['objectChanges']==dict(name='Target',description='after')
    else:
        assert result['submission_state']=='not_submitted'
        send.assert_not_awaited()


def test_restrictions_and_tls(io, monkeypatch):
    read, send = io
    for entity in scope.NAMES.keys()-scope.TEXT:
        assert run(catalog.update_catalog_maintenance(entity, **TARGET, fields=FIELDS))['submission_state']=='not_submitted'
    for entity in ('Resources','Employees','Roles','SPCControls','ProcessTimers','RolePermissionses', *scope.BLOCKED):
        assert run(catalog.perform_catalog_maintenance_event(entity, 'New'))['submission_state']=='not_submitted'
    for kw in [dict(fields={}), dict(parameters=[]), dict(advanced=True, second_event_name='Execute')]:
        assert run(catalog.perform_catalog_maintenance_event('Factories','New',**kw))['submission_state']=='not_submitted'
    monkeypatch.setattr(scope.connections, 'client', Mock(side_effect=OSError('private')))
    assert run(catalog.perform_catalog_maintenance_event('Sites','New'))['stage']=='tls'
    assert run(catalog.update_catalog_maintenance('Factories', **TARGET, fields=FIELDS))['stage']=='tls'
    read.assert_not_awaited()
    send.assert_not_awaited()


def test_unknown(io):
    read, send = io
    send.side_effect = ['{"ok":true,"objectToChange":{"name":"other"}}']
    result = run(catalog.perform_catalog_maintenance_event('Factories', 'Load', **TARGET))
    assert result['submission_state']=='unknown' and result['target_echo']=='conflict'
    send.assert_awaited_once()


def test_untrusted_swagger(monkeypatch):
    monkeypatch.setattr(scope.connections, 'client', lambda: nullcontext(object()))
    send = AsyncMock(return_value='❌ Request failed: ConnectError(CERTIFICATE_VERIFY_FAILED private)')
    monkeypatch.setattr(native, 'request', send)
    for op, args in [('perform_event', dict(event_name='Load', **TARGET)), ('update', dict(fields=FIELDS, **TARGET))]:
        out = run(catalog.get_catalog_contract('Factories', op, maintenance=True, preflight=args))
        assert out['error_code']=='certificate_verify_failed' and out['preflight']['status']=='blocked'
        assert out['submission_state']=='not_submitted' and 'private' not in str(out)
    assert [c.args[0] for c in send.await_args_list]==['GET','GET']
