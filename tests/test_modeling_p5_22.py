"""Simulated private child records and Maintenance event transport."""
import asyncio
from contextlib import nullcontext
import json
from unittest.mock import AsyncMock

import pytest
from scripts import validate_modeling_p5_22 as review
from tools import catalog_context_events as ctx, catalog_modeling as catalog

ROW = dict(ParentID='1'*16, RelatedID='2'*16, ChildID='3'*16, RowVersionCount='1', IsFrozen='0')


def contract(svc, method, path):
    def model(**props):
        return dict(type='object', properties=props)
    def ref(name):
        return {'$ref':'#/components/schemas/'+name}
    text = dict(type='string')
    dt = dict(type='string', format='date-time')
    g = svc.name
    named = ref('NamedObjectRef')
    version = ref('RevisionedObjectRef')
    base = ref('BaseObjectRef')
    schemas = dict(BaseObjectRef=model(instanceId=text), NamedObjectRef=model(name=text, instanceId=text),
                   RevisionedObjectRef=model(name=text, instanceId=text, revision=text, useROR=dict(type='boolean')),
                   SubentityRef=model(instanceId=text, parent=base), EventToPerform=model(eventName=text))
    schemas[g] = model(objectToChange=named if g==ctx.CALENDAR else ref('SubentityRef'),
                       parentDataObject=base if g==ctx.ASSIGNED else named, maintenanceReq=version, role=named,
                       trainingRequirement=version, shiftStart=dt, shiftEnd=dt, workspaceId=dict(type='integer'))
    slot = ref('EventToPerform')
    root = (model(firstEvent=slot, beforeEventData=ref(g)) if path.endswith('AdvancedPerformEvent')
            else model(event=slot, data=ref(g)))
    params = [{'in':'path','name':'key','schema':text}] if '{key}' in path else []
    return dict(parameters=params, declared_context_events=['Load','New'], responses={'200':{}}), root, schemas


@pytest.fixture
def io(monkeypatch):
    monkeypatch.setattr(ctx.scope.connections, 'client', lambda: nullcontext(object()))
    monkeypatch.setattr(ctx,'CAMSTAR_QUERY_BASE_URL','https://test.invalid/Query')
    async def read(entity, key, params):
        name = 'parent' if key=='1'*16 else 'related'
        if entity=='Employees' and key=='2'*16:
            name = 'target_employee'
        return dict(InstanceID=key, Name='P522_'+name, Revision='A')
    async def query(sql):
        if '3'*16 not in sql:
            return []
        return [dict(ROW, RelatedID='1')] if 'UIPersonalization' in sql else [ROW]
    async def send(method, path, **kw):
        assert method=='POST'
        body = kw['body']
        data = body.get('beforeEventData', body.get('data'))
        return json.dumps(dict(data, Password='private', ObjectChanges=dict(Content='private',
            MfgCalendarShifts=[dict(InstanceID='4'*16, ShiftStart='2026-12-01T00:00:00+08:00',
                                    ShiftEnd='2026-12-01T12:00:00+08:00')])))
    mocks = [AsyncMock(side_effect=f) for f in (read,query,send,contract)]
    monkeypatch.setattr(ctx.ReadContext,'get',mocks[0])
    monkeypatch.setattr(ctx,'query_rows',mocks[1])
    monkeypatch.setattr(ctx.native,'request',mocks[2])
    monkeypatch.setattr(ctx.native,'_contract',mocks[3])
    return mocks


def sample(g, keyed=True):
    args = review.sample(g, keyed)
    if g==ctx.DELEGATION:
        args['context']['assigned_employee']['name']='P522_parent'
    return args


def run(g, args, **kw):
    return json.loads(asyncio.run(catalog.perform_catalog_maintenance_event(g, **args, **kw)))


@pytest.mark.parametrize('g', sorted(ctx.scope.CONTEXT))
@pytest.mark.parametrize('advanced', [False,True])
def test_load(io, g, advanced):
    read, query, send, _ = io
    args = sample(g)
    result = run(g, args, advanced=advanced)
    assert result['submission_state']=='acknowledged' and 'private' not in str(result)
    assert not result['effect_verified'] and result['identity_readback_verified']
    send.assert_awaited_once()
    key = args['instance_id']
    assert send.await_args.args[1]==f"/api/{g}('{key}')/"+('AdvancedPerformEvent' if advanced else 'PerformEvent')
    body = send.await_args.kwargs['body']
    data = body['beforeEventData' if advanced else 'data']
    if g==ctx.CALENDAR:
        assert result['returned_shift_count']==1
        query.assert_not_awaited()
    else:
        assert query.await_count==3
        if g==ctx.DELEGATION:
            assert data==dict(objectToChange=dict(instanceId=key))
        else:
            assert data['objectToChange']==dict(instanceId=key,parent=dict(instanceId='1'*16))
        if g in ctx.DRAFTS:
            assert data[ctx.LINK[g]]['useROR'] is False
    assert read.await_count==3*len(ctx.shape(g))


@pytest.mark.parametrize('g', sorted(ctx.DRAFTS))
def test_advanced_draft(io, g):
    args = sample(g,False)
    assert run(g,args)['submission_state']=='not_submitted'
    result = run(g,args,advanced=True)
    assert result['submission_state']=='acknowledged'
    io[2].assert_awaited_once()
    assert io[2].await_args.args[1]==f'/api/{g}/AdvancedPerformEvent'
    body = io[2].await_args.kwargs['body']
    assert set(body)=={'firstEvent','beforeEventData'} and 'objectToChange' not in body['beforeEventData']
    io[1].side_effect=None
    io[1].return_value=[ROW]
    assert run(g,args,advanced=True)['stage']=='relationship'
    io[2].assert_awaited_once()


def test_mcp_context(io):
    g = ctx.TRAINING
    args = sample(g)
    with review.prior.prev.session() as (schemas, invoke):
        info = json.loads(invoke('get_catalog_contract', dict(entity=g, operation='perform_event',
                                                               maintenance=True, preflight=args)))
        assert info['preflight']['status']=='checks_passed' and info['key_target']=='child'
        io[2].assert_not_awaited()
        result = json.loads(invoke(review.TOOL, dict(entity=g, key_format='path', **args)))
        assert result['context_echo_verified']
        assert io[2].await_args.args[1]==f'/api/{g}/'+('3'*16)+'/PerformEvent'


@pytest.mark.parametrize('mode',['missing','multiple','child','parent','related','drift','after','echo','timeout'])
def test_fail_closed(io, mode):
    g = ctx.RESOURCE
    read, query, send, _ = io
    wrong = dict(ROW, RowVersionCount='2')
    if mode=='missing':
        query.side_effect=[[]]
    elif mode=='multiple':
        query.side_effect=[[ROW,ROW]]
    elif mode in ('child','parent','related'):
        query.side_effect=[[{**ROW,mode.title()+'ID':'a'*16}]]
    elif mode=='drift':
        query.side_effect=[[ROW],[wrong]]
    elif mode=='after':
        query.side_effect=[[ROW],[ROW],[wrong]]
    elif mode=='timeout':
        send.side_effect=TimeoutError('private')
    else:
        send.side_effect=['{"ObjectToChange":{"InstanceID":"3333333333333333"}}']
    result = run(g,sample(g))
    if mode in ('after','echo','timeout'):
        assert result['submission_state']=='unknown' and result['readback_required']
        send.assert_awaited_once()
    else:
        assert result['submission_state']=='not_submitted'
        send.assert_not_awaited()
    assert 'private' not in str(result)


def test_forbidden(io):
    for g in (ctx.TRAINING,ctx.CLASS):
        for extra in [dict(fields={}), dict(second_event_name='Execute'), dict(expected_name='x')]:
            assert run(g,sample(g),**extra)['submission_state']=='not_submitted'
        for bad in [dict(instance_id='0'*16), dict(event_name='ExecuteAdd'),dict(context={})]:
            assert run(g,{**sample(g),**bad})['submission_state']=='not_submitted'
        args = sample(g)
        args['context']['related']['useROR']=True
        assert run(g,args)['stage']=='context'
    for g in ('WIPMsgMaint','SubentityMaintenance'):
        assert run(g,sample(ctx.ROLE))['submission_state']=='not_submitted'
    for mock in io[:3]:
        mock.assert_not_awaited()


def test_calendar_interval(io):
    args = sample(ctx.CALENDAR)
    data = ctx.prepare(ctx.CALENDAR,True,args)
    args['context']['shift_start']=args['context']['shift_end']
    assert run(ctx.CALENDAR,args)['stage']=='context'
    io[2].assert_not_awaited()
    data['objectChanges']=dict(mfgCalendarShifts=[dict(instanceID='a'*16,shiftStart=data['shiftEnd'],
                                                       shiftEnd='2026-12-03T00:00:00+08:00')])
    io[2].side_effect=[json.dumps(data)]
    assert run(ctx.CALENDAR,sample(ctx.CALENDAR))['submission_state']=='unknown'
    io[2].assert_awaited_once()


@pytest.mark.parametrize('changes', [
    {'InstanceID':'5'*16}, {'Parent':{'InstanceId':'5'*16}},
    {'TrainingRequirement':{'InstanceID':'2'*16,'Name':'P522_related','Revision':'B','UseROR':False}},
])
def test_conflicting_nested_identity(io, changes):
    args = sample(ctx.TRAINING)
    data = ctx.prepare(ctx.TRAINING, True, args)
    io[2].side_effect=[json.dumps(dict(data, ObjectChanges=changes))]
    result = run(ctx.TRAINING, args)
    assert result['submission_state']=='unknown' and result['stage']=='echo'
    io[2].assert_awaited_once()
