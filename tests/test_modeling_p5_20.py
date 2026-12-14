"""The mutation transport and all MES reads are simulated."""
import asyncio
import json
from unittest.mock import AsyncMock

import pytest
from scripts import validate_modeling_p5_20 as review
from tools import catalog_modeling as c, catalog_maintenance_put as put

ID = 'a'*16
PKG = dict(name='Package', instanceId='b'*16)
ARGS = dict(instance_id=ID, expected_name='Item', expected_revision='A')
ROW = dict(InstanceID=ID, Name='Item', Revision='A', IsFrozen=False, InstanceLocked=False,
           IsRevOfRcd=False, Description='old', Notes=None)
EDIT = dict(comments='private', objectChanges=dict(description='new'), dataVersion=12)


def contract(svc, method, path):
    assert method == 'PUT'
    def ref(name):
        return {'$ref':'#/components/schemas/'+name}
    def model(**fields):
        return dict(type='object', properties=fields)
    text = dict(type='string')
    kind = put.events.ROUTES[svc.entity][1]
    root = model(objectToChange=ref(kind), comments=text, dataVersion=dict(type='integer', format='int32'),
                 objectChanges=ref('Changes'), changePackageToAssign=ref('NamedObjectRef'),
                 changePackagesToRemove=dict(type='array', items=ref('NamedObjectRef')))
    schemas = dict(NamedObjectRef=model(instanceId=text, name=text),
                   RevisionedObjectRef=model(name=text, instanceId=text, revision=text, useROR=dict(type='boolean')),
                   Changes=model(name=text, revision=text, description=text, notes=text))
    schemas[svc.name] = root
    return dict(responses={'200':{}}, parameters=[{'in':'path','name':'key','required':True,'schema':text}]), root, schemas


@pytest.fixture
def io(monkeypatch):
    read = AsyncMock(return_value=ROW)
    send = AsyncMock(return_value='{"ok":true,"password":"private"}')
    query = AsyncMock(return_value=[])
    monkeypatch.setattr(put.native, '_contract', AsyncMock(side_effect=contract))
    monkeypatch.setattr(put.ReadContext, 'get', read)
    monkeypatch.setattr(put.native, 'request', send)
    monkeypatch.setattr(put, 'query_rows', query)
    return read, send, query


def run(fields=EDIT, **kwargs):
    return json.loads(asyncio.run(c.update_catalog_maintenance('TaskLists', fields=fields, **{**ARGS, **kwargs})))


def test_mcp_preflight_and_write(io):
    read, send, query = io
    with review.prev.session() as (schemas, invoke):
        assert set(put.events.ROUTES) <= review.audit.choices(schemas['update_catalog_maintenance']['entity'])
        args = dict(ARGS, fields=EDIT)
        info = json.loads(invoke('get_catalog_contract', dict(entity='TaskLists', maintenance=True,
                                  operation='update', preflight=args)))
        assert info['preflight']['status']=='checks_passed' and info['metadata_fields']==['description','notes']
        send.assert_not_awaited()
        read.side_effect = [ROW, ROW, dict(ROW, Description='new')]
        out = json.loads(invoke('update_catalog_maintenance', dict(args, entity='TaskLists', key_format='odata')))
        assert out['effect_verified'] and not out['comments_verified'] and 'private' not in str(out)
        send.assert_awaited_once()
        assert send.await_args.args == ('PUT', f"/api/TaskListMaint('{ID}')")
        assert send.await_args.kwargs['body'] == dict(EDIT,
            objectToChange=dict(instanceId=ID, name='Item', revision='A', useROR=False),
            objectChanges=dict(name='Item', revision='A', description='new'))
        query.assert_not_awaited()


def member(n, **kw):
    row = dict(PackageName='Package', PackageVersion='1', PackageStatus='Open', StatusID=None,
               TotalRows=str(n), DirectRows=str(n), MemberRows=str(n), LockRows='0')
    return [{**row, **kw}]


@pytest.mark.parametrize('action,n', [(put.ASSIGN,0),(put.REMOVE,1)])
def test_single_package(io, action, n):
    read, send, query = io
    query.side_effect = [member(n), member(n), member(1-n, PackageVersion='2')]
    fields = {'comments':'private', action:PKG if not n else [PKG]}
    result = json.loads(asyncio.run(c.update_catalog_maintenance('Customers', ID, 'Item', fields)))
    assert result['effect_verified'] and result['submission_state']=='acknowledged'
    assert send.await_args.args == ('PUT', '/api/CustomerMaint/'+ID)
    assert send.await_args.kwargs['body']==dict(fields, objectToChange=dict(instanceId=ID, name='Item'))
    assert query.await_count==read.await_count==3


@pytest.mark.parametrize('bad',[{}, dict(EDIT, comments=' '), dict(EDIT, objectToChange={}),
    dict(EDIT, objectChanges={'password':'private'}), dict(EDIT, objectChanges={'name':'rename'}),
    dict(EDIT, dataVersion=True), dict(EDIT, dataVersion=-1), dict(EDIT, changePackageToAssign=PKG),
    dict(comments='x', changePackagesToRemove=[PKG, PKG]),
    dict(comments='x', changePackageToAssign=dict(PKG, instanceId="' OR '1'='1"))])
def test_invalid_input(io, bad):
    assert run(bad)['stage']=='payload'
    for mock in io:
        mock.assert_not_awaited()


@pytest.mark.parametrize('row',[dict(ROW, IsFrozen=True), dict(ROW, InstanceLocked=None), dict(ROW, Revision='B'),
                                dict(ROW, Description='new'), dict(ROW, Name='other'), dict(ROW, IsRevOfRcd='false')])
def test_unsafe_before(io, row):
    io[0].return_value = row
    assert run()['submission_state']=='not_submitted'
    io[1].assert_not_awaited()


@pytest.mark.parametrize('rows',[[],member(1, DirectRows='0'),member(1, LockRows='1'),member(1, PackageName='x'),
                                 member(1)*2,member(0)])
def test_unsafe_package(io, rows):
    io[2].return_value = rows
    assert run(dict(comments='x', changePackagesToRemove=[PKG]))['stage']=='before'
    io[1].assert_not_awaited()


def test_contract_and_drift(io):
    assert run(expected_revision=None)['stage']=='payload'
    io[0].side_effect = [ROW,dict(ROW, Description='changed')]
    assert run()['stage']=='recheck'
    svc = put.events.service('TaskLists')
    op, root, schemas = contract(svc,'PUT','')
    schemas['Changes']['required']=['scheduleDate']
    assert put.check(svc, op, root, schemas)==[]
    root['properties']['comments']['readOnly']=True
    with pytest.raises(ValueError):
        put.check(svc, op, root, schemas)
    io[1].assert_not_awaited()


@pytest.mark.parametrize('reply',[TimeoutError('private'), '{}', '{"error":"private"}', '{"ok":true}',
                                  '{"objectToChange":{"revision":"B"}}'])
def test_unknown_no_retry(io, reply):
    io[1].side_effect = [reply]
    result = run()
    assert result['submission_state']=='unknown' and result['readback_required'] and 'private' not in str(result)
    io[1].assert_awaited_once()


@pytest.mark.parametrize('entity', ['BusinessProcessSpecs','BusinessProcessWorkflows'])
def test_read_denied_stops_before_write(io, entity):
    io[0].side_effect = ValueError('❌ HTTP 400 Error\nResponse: {"ErrorCode":"13369354","Message":"private"}')
    out = json.loads(asyncio.run(c.update_catalog_maintenance(entity, fields=EDIT, **ARGS)))
    assert out['native_error_code']=='13369354' and out['submission_state']=='not_submitted'
    assert 'private' not in str(out)
    io[1].assert_not_awaited()


@pytest.mark.parametrize('last', [member(0),member(1, TotalRows='2'),member(1, PackageStatus='Closed')])
def test_package_effect_unknown(io, last):
    io[2].side_effect = [member(0), member(0), last]
    out = run(dict(comments='x', changePackageToAssign=PKG))
    assert out['stage']=='readback' and out['submission_state']=='unknown'
    io[1].assert_awaited_once()


def test_agent():
    from agent.tool_routing import select_tools
    names = {'get_catalog_contract','update_catalog_maintenance'}
    def selected(text):
        tools = [{'function':{'name':n}} for n in names]
        return {t['function']['name'] for t in select_tools(tools,[dict(role='user',content=text)])}
    assert selected('请提交 CustomerMaint PUT')==names
    assert selected('只读预查原生维护 PUT')=={'get_catalog_contract'}
