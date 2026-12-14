"""Native event route tests with a simulated MES. No live POSTs."""
import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from scripts import validate_modeling_p5_19 as review
from tools import catalog_modeling as c, catalog_events as e, modeling_maintenance as native

ID = 'a'*16
ROW = dict(InstanceID=ID, Name='Item', Revision='A')
ARGS = dict(entity='TaskLists', event_name='Load', instance_id=ID, expected_name='Item', expected_revision='A')
REF = dict(instanceId=ID, name='Item', revision='A', useROR=False)


def run(**args):
    return json.loads(asyncio.run(c.perform_catalog_maintenance_event(**{**ARGS, **args})))


def model(**fields):
    return dict(type='object', properties=fields)


def ref(name):
    return {'$ref':'#/components/schemas/'+name}


def fixture(service, keyed, advanced):
    kind = e.ROUTES[service.entity][1]
    text = dict(type='string')
    target = model(name=text, instanceId=text)
    if service.revisioned:
        target['properties'].update(revision=text, useROR=dict(type='boolean'))
    schemas = {kind:target,service.name:model(objectToChange=ref(kind)), 'EventToPerform':model(eventName=text)}
    event = ref('EventToPerform')
    if advanced:
        root = model(firstEvent=event,secondEvent=event,beforeEventData=ref(service.name),afterEventData=ref(service.name))
    else:
        root = model(event=event, **({'data':ref(service.name)} if keyed else {}))
    op = dict(declared_context_events=['New','Load'], responses={'200':{}},
              parameters=[{'name':'key','in':'path','schema':text}] if keyed else [])
    return op, root, schemas


@pytest.fixture
def io(monkeypatch):
    async def swagger(service, method, path):
        assert method=='POST'
        return fixture(service, '{key}' in path, path.endswith('/AdvancedPerformEvent'))
    contract = AsyncMock(side_effect=swagger)
    read = AsyncMock(return_value=ROW)
    send = AsyncMock(return_value=json.dumps(dict(ObjectToChange=REF, Password='private')))
    monkeypatch.setattr(native,'_contract',contract)
    monkeypatch.setattr(e.ReadContext,'get',read)
    monkeypatch.setattr(native,'request',send)
    return contract,read,send


def test_published_mcp_and_preflight(io):
    _,read,send=io
    with review.prev.session() as (schemas, invoke):
        assert set(e.ROUTES) <= review.audit.choices(schemas['perform_catalog_maintenance_event']['entity'])
        info = json.loads(invoke('get_catalog_contract',dict(entity='TaskLists',maintenance=True,
            operation='advanced_event',preflight={k:v for k,v in ARGS.items() if k!='entity'})))
        assert info['preflight']['status']=='checks_passed' and info['allowed_events']==['Load']
        assert read.await_count==1
        send.assert_not_awaited()
        out = json.loads(invoke('perform_catalog_maintenance_event',dict(**ARGS,advanced=True)))
        assert out['target_echo']=='matched' and out['submission_state']=='acknowledged'
        assert not out['effect_verified'] and 'private' not in str(out)
        send.assert_awaited_once()
        assert send.await_args.kwargs['body']==dict(firstEvent=dict(eventName='Load'),beforeEventData=dict(objectToChange=REF))


def test_all_reviewed_routes_and_wire_shapes(io):
    _,read,send=io
    assert len(e.ROUTES)==len(e.BY_SERVICE)
    assert not e.ROUTES.keys() & {'ProcessTimers','Employees','RolePermissionses','Resources','SPCControls',
                                  'DataTransports','DataCollectionDefs','Products','ExternalPermissions'}
    async def exercise():
        for entity in e.ROUTES:
            service=e.service(entity)
            for advanced in (False,True):
                for keyed,fmt in ((False,'auto'),(True,'auto'),(True,'path')):
                    opts=dict(advanced=advanced,key_format=fmt)
                    event='Load' if keyed else 'New'
                    expected=dict(REF) if service.revisioned else dict(instanceId=ID,name='Item')
                    if keyed:
                        opts.update(instance_id=ID,expected_name='Item')
                        if service.revisioned:
                            opts.update(expected_revision='A')
                    send.return_value=json.dumps({'ObjectToChange':expected} if keyed else {'ok':True})
                    result=json.loads(await c.perform_catalog_maintenance_event(entity,event,**opts))
                    assert result['submission_state']=='acknowledged', (entity,result)
                    assert result['readback_required'] and not result['effect_verified']
                    suffix='AdvancedPerformEvent' if advanced else 'PerformEvent'
                    key=(f"('{ID}')" if fmt=='auto' else '/'+ID) if keyed else ''
                    assert send.await_args.args==('POST',f'/api/{service.name}{key}/{suffix}')
                    body={'firstEvent' if advanced else 'event':{'eventName':event}}
                    if keyed:
                        body['beforeEventData' if advanced else 'data']=dict(objectToChange=expected)
                    assert send.await_args.kwargs['body']==body
                    assert read.await_count==(2 if keyed else 0)
                    send.assert_awaited_once()
                    send.reset_mock()
                    read.reset_mock()
    asyncio.run(exercise())


@pytest.mark.parametrize('opts',[
    {'event_name':'Execute'}, {'event_name':'New'}, {'event_name':'Freeze'}, {'event_name':'Load '},
    {'instance_id':None}, {'instance_id':'0'*16}, {'expected_revision':None}, {'expected_name':'wrong'},
    {'entity':'Customers'}, {'fields':{}}, {'parameters':[]}, {'before_event_data':{}},
    {'advanced':True,'second_event_name':'Execute'}, {'advanced':True,'after_event_data':{}},
    {'entity':'ProcessTimers'}, {'entity':'RolePermissionses'}, {'entity':'TaskListMaint'},
])
def test_reject_before_post(io,opts):
    assert run(**opts)['submission_state']=='not_submitted'
    io[2].assert_not_awaited()


@pytest.mark.parametrize('mode',['declaration','target','slot','key','required','event'])
def test_drift_blocks_execution(io, mode):
    op,root,schemas=fixture(e.service('TaskLists'),True,False)
    if mode=='declaration':
        op['declared_context_events']=['New']
    if mode=='target':
        schemas['TaskListMaint']['properties']['objectToChange']=ref('NamedObjectRef')
    if mode=='slot':
        root['properties']['data']=ref('Other')
    if mode=='key':
        op['parameters']=[]
    if mode=='required':
        root['required']=['extra']
    if mode=='event':
        schemas['EventToPerform']['properties']['eventName']['readOnly']=True
    io[0].side_effect=None
    io[0].return_value=op,root,schemas
    assert run()['stage']=='contract'
    io[2].assert_not_awaited()


@pytest.mark.parametrize('reply',[TimeoutError('private'), '{}', '{"error":"private"}', '{"ok":true}',
    '{"success":0}', json.dumps({'ObjectToChange':dict(REF,revision='B')})])
def test_unknown_never_replays(io,reply):
    io[2].side_effect=[reply]
    result=run()
    assert result['submission_state']=='unknown' and 'private' not in str(result)
    io[2].assert_awaited_once()


def test_agent_event_routing():
    from agent.tool_routing import select_tools
    tools = [{'function': {'name': name}} for name in ('perform_catalog_maintenance_event','get_catalog_contract')]
    def selected(text):
        return {x['function']['name'] for x in select_tools(tools,[dict(role='user',content=text)])}
    assert selected('请执行 CustomerMaint 的 Load') == {x['function']['name'] for x in tools}
    assert selected('只读预查 CustomerMaint Load') == {'get_catalog_contract'}


def test_new_summarizes_only_known_fields(io):
    op,root,schemas=fixture(e.service('Customers'),False,False)
    schemas['CustomerMaint']['properties']['objectChanges']=ref('CustomerEntity')
    schemas['CustomerEntity']=model(name={},description={},password={})
    io[0].side_effect=None
    io[0].return_value=op,root,schemas
    io[2].return_value=json.dumps({'ObjectChanges':dict(Name=None,Description='private',Password='private',Extra='private')})
    result=json.loads(asyncio.run(c.perform_catalog_maintenance_event('Customers','New')))
    assert result['populated_change_fields']==['description'] and 'private' not in str(result)


def test_conflicting_readback_and_declarations(io):
    io[1].side_effect=[ROW,dict(ROW,Revision='other')]
    assert run()['submission_state']=='unknown'
    io[2].assert_awaited_once()
    assert native.context_events({'info':{'description':'<b>List of events: </b>NewRev; LoadESigDetails; NewCopy'}})==[]
    assert native.context_events({'info':{'description':'<b>List of events: </b>New; Load; Execute'}})==['Load','New']
