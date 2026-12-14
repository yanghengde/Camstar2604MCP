"""Security Maintenance adapters, offline transport and synthetic identities only."""
import asyncio
from contextlib import nullcontext
import json
from unittest.mock import AsyncMock, Mock

import pytest

from core import http_client
from scripts import validate_modeling_p5_24 as review
from tools import catalog_modeling as c, catalog_security_events as sec, modeling_maintenance as native

ID = '1'*16
NAME = 'P524_SAMPLE'


def run(coro):
    return json.loads(asyncio.run(coro))


def contract(svc, method, path):
    def ref(name):
        return {'$ref':'#/components/schemas/'+name}
    def obj(**fields):
        return dict(type='object',properties=fields)
    text = dict(type='string')
    integer = dict(type='integer',format='int32')
    g = svc.name
    if g in sec.NAMED:
        service = obj(objectToChange=ref('NamedObjectRef'))
        if g==sec.PERMISSIONS:
            service['properties']['permissionType']=integer
            service['required']=['objectToChange','permissionType']
    else:
        service = obj(maintenanceLevel=integer,userName=text,groupName=text,serviceName=text,
                      permissions=dict(type='array',items=ref('V4_PermissionEntry')))
    schemas = {g:service,'NamedObjectRef':obj(instanceId=text,name=text),'EventToPerform':obj(eventName=text)}
    event = ref('EventToPerform')
    root = obj(firstEvent=event,beforeEventData=ref(g)) if path.endswith('AdvancedPerformEvent') else obj(event=event,data=ref(g))
    keys = [{'in':'path','name':'key','schema':text}] if '{key}' in path else []
    return dict(responses={'200':{}}, parameters=keys,
                declared_context_events=['Load','New','LoadPermissionsGroup','LoadPermissionsUser']),root,schemas


@pytest.fixture
def io(monkeypatch):
    trusted = object()
    monkeypatch.setattr(sec.scope.connections,'client',lambda:nullcontext(trusted))
    async def send(method,path,**kw):
        assert method=='POST' and http_client.get_client() is trusted
        body = kw['body']
        data = body.get('data',body.get('beforeEventData',{}))
        return json.dumps(dict(data, ok=True, Permissions=[{'resolvedPermission':'private'}],
                               Password='private', ObjectChanges=dict(EmailAddress='private')))
    read = AsyncMock(return_value=dict(InstanceID=ID, Name=NAME))
    locate = AsyncMock(return_value=ID)
    post = AsyncMock(side_effect=send)
    swagger = AsyncMock(side_effect=contract)
    service = AsyncMock(return_value=({}, {'EmployeeMaint':{}}))
    monkeypatch.setattr(native,'_contract',swagger)
    monkeypatch.setattr(native,'read_operation_contract',service)
    monkeypatch.setattr(native,'request',post)
    monkeypatch.setattr(sec.ReadContext,'get',read)
    monkeypatch.setattr(sec.scope.connections,'locate',locate)
    return read,locate,post,swagger,service


@pytest.mark.parametrize('g', sorted(sec.NAMED))
@pytest.mark.parametrize('advanced',[True,False])
@pytest.mark.parametrize('fmt',['odata','path'])
def test_named_load(io,g,advanced,fmt):
    read,locate,post,_,_ = io
    result = run(c.perform_catalog_maintenance_event(g,**review.sample(g,True),advanced=advanced,key_format=fmt))
    assert result['submission_state']=='acknowledged' and result['identity_readback_verified']
    assert not result['effect_verified'] and 'private' not in str(result) and NAME not in str(result)
    assert read.await_count==2 and all(call.args==(sec.NAMED[g],ID) for call in read.await_args_list)
    locate.assert_not_awaited()
    post.assert_awaited_once()
    suffix = 'AdvancedPerformEvent' if advanced else 'PerformEvent'
    key = f"('{ID}')" if fmt=='odata' else '/'+ID
    assert post.await_args.args==('POST',f'/api/{g}{key}/{suffix}')
    data = dict(objectToChange=dict(instanceId=ID,name=NAME))
    if g==sec.PERMISSIONS:
        data.update(permissionType=1)
    assert post.await_args.kwargs['body']==({'firstEvent':{'eventName':'Load'},'beforeEventData':data}
                                            if advanced else {'event':{'eventName':'Load'},'data':data})


@pytest.mark.parametrize('g',['EmployeeMaint','RoleMaint'])
@pytest.mark.parametrize('advanced',[True,False])
def test_drafts(io,g,advanced):
    result = run(c.perform_catalog_maintenance_event(g,'New',advanced=advanced))
    assert result['submission_state']=='acknowledged' and not result['identity_readback_verified']
    assert io[2].await_args.kwargs['body']=={'firstEvent' if advanced else 'event':{'eventName':'New'}}
    io[0].assert_not_awaited()


@pytest.mark.parametrize('g',sorted(sec.V4))
@pytest.mark.parametrize('entity',list(sec.SUBJECTS))
def test_v4(io,g,entity):
    args = review.sample(g,False,entity)
    result = run(c.perform_catalog_maintenance_event(g,**args,advanced=True))
    assert result['submission_state']=='acknowledged' and result['returned_permission_count']==1
    assert 'private' not in str(result) and NAME not in str(result)
    assert io[0].await_count==io[1].await_count==2
    assert io[2].await_args.args==('POST',f'/api/{g}/AdvancedPerformEvent')
    level,field,event = sec.SUBJECTS[entity]
    data = {'maintenanceLevel':level,field:NAME}
    if g==sec.SERVICE:
        data['serviceName']='EmployeeMaint'
        io[4].assert_awaited_once_with('EmployeeMaint','POST','/api/EmployeeMaint/PerformEvent')
    else:
        event='Load'
    assert io[2].await_args.kwargs['body']==dict(firstEvent={'eventName':event},beforeEventData=data)


def test_mcp_preflight(io):
    args = review.sample(sec.SERVICE,False,'Employees')
    with review.prior.prev.session() as (schemas,invoke):
        choices = review.prior.audit.choices(schemas[review.TOOL]['entity'])
        assert sec.scope.SECURITY<=choices
        assert sec.scope.SECURITY.intersection(review.prior.audit.choices(schemas['update_catalog_maintenance']['entity'])) == {'EmployeeMaint','RoleMaint','RolePermissionsMaint',*sec.V4}
        result = json.loads(invoke('get_catalog_contract',dict(entity=sec.SERVICE,maintenance=True,
                           operation='advanced_event',keyed=False,preflight=args)))
        assert result['preflight']['status']=='checks_passed' and not result['permission_changes_enabled']
        io[2].assert_not_awaited()
        result = json.loads(invoke(review.TOOL,dict(entity=sec.SERVICE,advanced=True,**args)))
        assert result['submission_state']=='acknowledged'
        io[2].assert_awaited_once()


@pytest.mark.parametrize('event',['Save','PermissionsCopy','SavePermissionsUser','SavePermissionsGroup',
                                  'Execute','AddPermissions','DeletePermissions','LoadPermissionsGroup','Load'])
def test_no_privilege_changes(io,event):
    args = review.sample(sec.SERVICE,False,'Employees')
    args['event_name']=event
    result = run(c.perform_catalog_maintenance_event(sec.SERVICE,advanced=True,**args))
    assert result['submission_state']=='not_submitted'
    for call in io:
        call.assert_not_awaited()


def test_target_tampering(io):
    g = sec.SERVICE
    args = review.sample(g,False,'Employees')
    for bad in [dict(advanced=False),dict(instance_id=ID),dict(fields={}),dict(parameters=[]),
                dict(second_event_name='Save'),dict(before_event_data={}),dict(after_event_data={}),
                dict(expected_name=NAME),dict(concrete_entity='Roles')]:
        assert run(c.perform_catalog_maintenance_event(g,**{**args,'advanced':True,**bad}))['submission_state']=='not_submitted'
    for change in [dict(service_name='../Roles'),dict(subject_id='0'*16),dict(maintenanceLevel=3),
                   dict(subject_entity='Roles'),dict(copyFromServiceName='RoleMaint'),dict(userName='other')]:
        opts = dict(args,context={**args['context'],**change})
        assert run(c.perform_catalog_maintenance_event(g,advanced=True,**opts))['submission_state']=='not_submitted'
    for value in (None,True,-1,2**31,'1'):
        opts = review.sample(sec.PERMISSIONS,True)
        opts['context']['permission_type']=value
        assert run(c.perform_catalog_maintenance_event(sec.PERMISSIONS,**opts))['submission_state']=='not_submitted'
    for call in io:
        call.assert_not_awaited()


def test_role_denied(io):
    io[0].side_effect=ValueError('❌ HTTP 400 Error {"ErrorCode":13369354,"Message":"private"}')
    result = run(c.get_catalog_contract(sec.PERMISSIONS,'perform_event',maintenance=True,
                                        preflight=review.sample(sec.PERMISSIONS,True)))
    assert result['native_error_code']=='13369354' and result['preflight']['status']=='blocked'
    assert 'private' not in str(result)
    io[2].assert_not_awaited()


@pytest.mark.parametrize('bad',['timeout','missing','other','copy','mismatch','after','denied'])
def test_ambiguous_no_retry(io,bad):
    args = review.sample(sec.SERVICE,False,'Employees')
    reply = dict(maintenanceLevel=1,userName=NAME,serviceName='EmployeeMaint')
    if bad=='after':
        io[1].side_effect=[ID,'2'*16]
    elif bad=='other':
        reply['groupName']='other'
    elif bad=='copy':
        reply['copyFromServiceName']='RoleMaint'
    elif bad=='mismatch':
        reply['serviceName']='RoleMaint'
    elif bad=='missing':
        reply.pop('userName')
    raw = json.dumps(reply)
    if bad=='timeout':
        raw=TimeoutError('private')
    elif bad=='denied':
        raw='❌ HTTP 400 Error {"ErrorCode":13369354,"Message":"private"}'
    io[2].side_effect=[raw]
    result = run(c.perform_catalog_maintenance_event(sec.SERVICE,advanced=True,**args))
    assert result['submission_state']=='unknown' and result['readback_required']
    assert 'private' not in str(result)
    io[2].assert_awaited_once()


def test_drift_and_tls(io,monkeypatch):
    args = review.sample(sec.SERVICE,False,'Employees')
    io[1].return_value='2'*16
    assert run(c.perform_catalog_maintenance_event(sec.SERVICE,advanced=True,**args))['stage']=='identity'
    io[4].return_value=({}, {})
    assert run(c.perform_catalog_maintenance_event(sec.SERVICE,advanced=True,**args))['stage']=='contract'
    monkeypatch.setattr(sec.scope.connections,'client',Mock(side_effect=OSError('private')))
    assert run(c.perform_catalog_maintenance_event(sec.SERVICE,advanced=True,**args))['stage']=='tls'
    io[2].assert_not_awaited()


def test_route():
    from agent.tool_routing import select_tools
    names = {'get_catalog_contract',review.TOOL}
    def selected(message):
        tools = [{'function':{'name':name}} for name in names]
        return {t['function']['name'] for t in select_tools(tools,[dict(role='user',content=message)])}
    assert selected('执行 V4_ServiceSecurity LoadPermissionsUser')==names
    assert selected('只读预查 V4_ServiceSecurity LoadPermissionsGroup')=={'get_catalog_contract'}
