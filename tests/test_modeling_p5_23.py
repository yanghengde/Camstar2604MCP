"""Base service contract, routing, typed identity and ambiguity checks with mocked MES."""
import asyncio
from contextlib import nullcontext
import json
from unittest.mock import AsyncMock

import pytest
from scripts import validate_modeling_p5_23 as review
from tools import catalog_modeling as c, catalog_base_maintenance as base, catalog_maintenance_scope as scope
from tools import catalog_maintenance_put as put, modeling_maintenance as native

ID = '1'*16
ARGS = dict(instance_id=ID, expected_name='Item')
ROW = dict(InstanceID=ID, Name='Item', Revision='A', IsFrozen=False, InstanceLocked=False, IsRevOfRcd=False)
PKG = dict(instanceId='2'*16, name='Package')
FIELDS = dict(comments='private', changePackageToAssign=PKG)


def run(coro):
    return json.loads(asyncio.run(coro))


def contract(svc, method, path):
    def ref(k):
        return {'$ref':'#/components/schemas/'+k}
    def model(**props):
        return dict(type='object', properties=props)
    text = dict(type='string')
    named = dict(instanceId=text, name=text, cdoTypeName=text)
    schemas = dict(BaseObjectRef=model(instanceId=text, cdoTypeName=text),
                   NamedObjectRef=model(**named), EventToPerform=model(eventName=text),
                   RevisionedObjectRef=model(**named,revision=text,useROR=dict(type='boolean')))
    model_name = svc.name.removesuffix('Maint')+'Entity'
    schemas[model_name] = model(name=text, description=text)
    schemas[svc.name] = model(objectToChange=ref(base.kind(svc)), objectChanges=ref(model_name),
        changePackageToAssign=ref('NamedObjectRef'), comments=text, dataVersion=dict(type='integer',format='int32'),
        changePackagesToRemove=dict(type='array',items=ref('NamedObjectRef')))
    op = dict(responses={'200':{}}, declared_context_events=['Load','New'],
              parameters=[{'in':'path','name':'key','required':True,'schema':text}])
    root = schemas[svc.name]
    if method=='POST':
        if path.endswith('AdvancedPerformEvent'):
            root = model(firstEvent=ref('EventToPerform'), beforeEventData=ref(svc.name))
        else:
            root = model(event=ref('EventToPerform'), data=ref(svc.name))
    return op, root, schemas


@pytest.fixture
def io(monkeypatch):
    monkeypatch.setattr(scope.connections, 'client', lambda: nullcontext(object()))
    monkeypatch.setattr(put,'CAMSTAR_QUERY_BASE_URL','https://test.invalid/Query')
    async def request(method,path,**kw):
        body = kw['body']
        data = body.get('data',body.get('beforeEventData',body))
        return json.dumps(dict(ObjectToChange=data['objectToChange'],ObjectChanges=dict(Password='private')))
    read = AsyncMock(return_value=ROW)
    send = AsyncMock(side_effect=request)
    swagger = AsyncMock(side_effect=contract)
    query = AsyncMock(side_effect=AssertionError('unexpected SQL'))
    monkeypatch.setattr(put.ReadContext,'get',read)
    monkeypatch.setattr(native,'_contract',swagger)
    monkeypatch.setattr(native,'request',send)
    monkeypatch.setattr(put,'query_rows',query)
    return read,send,swagger,query


def member(n):
    return [dict(PackageName='Package',PackageVersion='1',PackageStatus='Open',StatusID=None,
                 TotalRows=n,MemberRows=n,DirectRows=n,LockRows=0)]


@pytest.mark.parametrize('group',sorted(scope.BASES))
def test_typed_load(io,group):
    read,send,_,_ = io
    for advanced in (True,False):
        child = base.candidates(group,'perform_event')[0]
        svc = base.resolve(group,'perform_event',child)
        args = dict(ARGS,concrete_entity=child,advanced=advanced)
        if svc.revisioned:
            args.update(expected_revision='A')
        out = run(c.perform_catalog_maintenance_event(group,'Load',**args))
        assert out['submission_state']=='acknowledged' and out['target_echo']=='matched'
        assert 'private' not in str(out) and 'populated_change_fields' not in out
        assert read.await_count==2 and all(a.args==(child,ID) for a in read.await_args_list)
        send.assert_awaited_once()
        suffix = 'AdvancedPerformEvent' if advanced else 'PerformEvent'
        assert send.await_args.args==('POST',f"/api/{group}('{ID}')/{suffix}")
        body = send.await_args.kwargs['body']
        ref = body['beforeEventData' if advanced else 'data']['objectToChange']
        assert ref['cdoTypeName']==base.cdo(child) and ref['instanceId']==ID
        if group=='Maintenance':
            assert set(ref)=={'instanceId','cdoTypeName'}
        elif svc.revisioned:
            assert ref['useROR'] is False and ref['revision']=='A'
        read.reset_mock()
        send.reset_mock()


@pytest.mark.parametrize('group', sorted(scope.BASE_PUT))
@pytest.mark.parametrize('remove',[True,False])
def test_only_package_on_base(io,group,remove):
    read,send,_,query = io
    child = base.candidates(group,'update')[0]
    svc = base.resolve(group,'update',child)
    query.side_effect = [member(int(remove)),member(int(remove)),member(int(not remove))]
    args = dict(ARGS,concrete_entity=child)
    if svc.revisioned:
        args.update(expected_revision='A')
    fields = dict(comments='x',changePackagesToRemove=[PKG]) if remove else FIELDS
    out = run(c.update_catalog_maintenance(group,fields=fields,**args))
    assert out['effect_verified'] and out['submission_state']=='acknowledged'
    assert send.await_args.args==('PUT',f'/api/{group}/{ID}')
    assert all(call.args==(child,ID) for call in read.await_args_list)
    body = send.await_args.kwargs['body']
    assert body['objectToChange']['cdoTypeName']==base.cdo(child)
    assert 'objectChanges' not in body
    assert run(c.update_catalog_maintenance(group,fields=dict(comments='x', objectChanges=dict(description='x')),
                                            **args))['submission_state']=='not_submitted'
    send.assert_awaited_once()


def test_mcp(io):
    with review.prior.prev.session() as (schemas,invoke):
        args = dict(entity='MaintenanceReqMaint',maintenance=True,operation='perform_event')
        info = json.loads(invoke('get_catalog_contract',args))
        assert set(info['concrete_entities'])=={'DateReqs','ThruputReqs','RecurringDateReqs'}
        assert not info['write_enabled']
        target = dict(ARGS,expected_revision='A',event_name='Load')
        info = json.loads(invoke('get_catalog_contract',dict(args,concrete_entity='DateReqs',preflight=target)))
        assert info['preflight']['status']=='checks_passed' and info['cdo_type_name']=='DateReq'
        io[1].assert_not_awaited()
        out = json.loads(invoke(review.EVENT,dict(target,entity=args['entity'],concrete_entity='DateReqs')))
        assert out['submission_state']=='acknowledged'
        io[3].side_effect = [member(0),member(0),member(1)]
        out = json.loads(invoke(review.UPDATE,dict(ARGS,entity='UserCodeMaint',concrete_entity='Owners',
                                                   fields=FIELDS)))
        assert out['effect_verified']


@pytest.mark.parametrize('group,child', [('Maintenance','ProcessTimers'), ('NamedDataObjectMaint','Employees'),
    ('MaintenanceReqMaint','BOMs'), ('BillMaint',None), ('DataTransportMaint','DataTransports'),
    ('UserCodeMaint','../Owners'), ('NamedDataObjectMaint','OperatorLogs'), ('Customers','Owners')])
def test_no_wrong_child(io,group,child):
    assert run(c.perform_catalog_maintenance_event(group,'Load',concrete_entity=child,**ARGS))['submission_state']=='not_submitted'
    assert run(c.update_catalog_maintenance(group,fields=FIELDS,concrete_entity=child,**ARGS))['submission_state']=='not_submitted'
    for mock in io:
        mock.assert_not_awaited()


@pytest.mark.parametrize('reply',['{}','{"ok":true}',TimeoutError('private'),
    '{"ObjectToChange":{"instanceId":"1111111111111111","name":"Item","cdoTypeName":"Other"}}',
    '{"ObjectToChange":{"instanceId":"1111111111111111","name":"Item","cdoTypeName":"Owner","CDOTypeName":"Owner"}}'])
def test_no_fallback(io,reply):
    io[1].side_effect=[reply]
    result = run(c.perform_catalog_maintenance_event('UserCodeMaint','Load',concrete_entity='Owners',**ARGS))
    assert result['submission_state']=='unknown' and 'private' not in str(result)
    io[1].assert_awaited_once()


def test_rejected_schema_and_identity(io):
    read,send,swagger,_ = io
    args = dict(entity='BillMaint',concrete_entity='BOMs',event_name='Load',**ARGS)
    assert run(c.perform_catalog_maintenance_event(**args))['stage']=='identity'
    args.update(expected_revision='A')
    read.return_value = dict(ROW,**{'@odata.type':'#modeling.OtherEntity'})
    assert run(c.perform_catalog_maintenance_event(**args))['stage']=='identity'
    op,root,schemas = contract(base.resolve('BillMaint','perform_event','BOMs'),'POST','')
    schemas['RevisionedObjectRef']['properties']['cdoTypeName']['readOnly']=True
    swagger.side_effect=None
    swagger.return_value=(op,root,schemas)
    assert run(c.perform_catalog_maintenance_event(**args))['stage']=='contract'
    assert run(c.perform_catalog_maintenance_event('BillMaint','New',concrete_entity='BOMs'))['submission_state']=='not_submitted'
    send.assert_not_awaited()
