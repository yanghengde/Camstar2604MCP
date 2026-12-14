import asyncio
import copy
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agent.llm_client import register_tools
from agent.tool_routing import select_tools
from tests.test_quality_event_data import env as data_env, draft_env, submission_env, update_env, triage_env, DATA
from tests.test_quality_event_drafts import result,execute,snap,TOKEN
from tests.test_quality_event_triage import EVENT,OWNER,OTHER,DETAIL,SPEC
from tools import quality_event_extensions as x, quality_plans as p, get_tool_func

DOC=json.loads((Path(__file__).parents[1]/'docs/shopfloor-p6-10-contract.json').read_text())
ARGS={'failure':dict(code_name='Code',description='Crack'),'cause':dict(parent_id=DETAIL,code_name='Code',is_root_cause=False),
      'action':dict(code_name='Code'),'lot':dict(lot_name='Lot',qty=4,defective_qty=2),
      'disposition':dict(parent_id=DETAIL,code_name='Code',qty=2),
      'cross_reference':dict(related_event_name='E2',related_event_id=OTHER)}


def prepare(action,**kw):
    return result(x.prepare_quality_event_extension('E','Org',action,'Reviewed',**(ARGS[action]|kw)))


@pytest.fixture
def env(data_env,monkeypatch):
    s=data_env
    s.update(posts=[],existing=[],hook=None,timeout=False)
    s['failure']=dict(EventFailureId=DETAIL,EventDataId=DATA,Description='Crack',Comments='Original',FailureModeId=SPEC)
    s['lot']=dict(EventLotId=DETAIL,EventDataId=DATA,Lot='L',ContainerId=None,IsContainer=False,
                  PlaceOnHold=False,Qty=4,QtySampled=4,QtyDefective=2)
    old_sql=x.q.sql_rows
    async def sql(query,maximum):
        if ' FROM EventLotEventDispositions ' in query:
            return s.get('disposition_links',[])
        for action,(table,fk,cols) in x.TABLES.items():
            if query.startswith('SELECT TOP 21 '+cols+' FROM '+table+' WHERE '):
                if action in ('failure','lot') and s.get('parent')==action:
                    return [copy.deepcopy(s[action])]
                return copy.deepcopy(s['existing'])
        return await old_sql(query,maximum)
    monkeypatch.setattr(x.q,'sql_rows',sql)
    monkeypatch.setattr(x,'schema_check',AsyncMock())
    old_asset=x.e.t.asset
    async def asset(kind,**kw):
        if kind in x.CODES.values():
            return dict(entity=x.e.t.ASSETS[kind][0],InstanceID=SPEC,Name='Code',ChangeCount=1,IsFrozen=False)
        return await old_asset(kind,**kw)
    monkeypatch.setattr(x.e.t,'asset',asset)
    old_record=x.e.t.event_record
    async def record(name='',instance_id=None):
        if instance_id==OTHER:
            return dict(s['event'],EventName='E2',EventId=OTHER)
        return await old_record(name,instance_id)
    monkeypatch.setattr(x.e.t,'event_record',record)
    async def request(method,path,**kw):
        service=path.split('/')[2]
        if method=='GET':
            return json.dumps(DOC[service])
        assert path=='/api/'+service+'/PerformEvent'
        data=json.loads(await x.e.request('POST','/api/UpdateEventData/PerformEvent',**kw))['data']
        data.update(User={'InstanceId':OWNER},ProcessESignatures=True,EventFailureDetails=[],
                    EventLotDetails=[],EventFailureActionDetails=[],QualityCrossReferences=[])
        if service=='UpdateEventFailureCauses':
            data['EventFailureDetails']=[dict(EventFailure={'InstanceId':DETAIL},Description='Crack',Comments='Original',
                FailureMode=dict(Name='Mode',InstanceId=SPEC),EventFailureCauseDetails=[])]
        if service=='UpdateEventDispositions':
            data['EventLotDetails']=[dict(EventLot={'InstanceId':DETAIL},Lot='L',Qty=4,QtySampled=4,
                QtyDefective=2,QtyPendingDisp=2,IsContainer=False,PlaceOnHold=False,EventDispositionDetails=[])]
        if s['hook']:
            s['hook'](data)
        return json.dumps(dict(data=data))
    monkeypatch.setattr(x,'request',request)
    async def submit(method,url,**kw):
        assert method=='POST' and kw['params']=={'execute':'true'} and not kw['follow_redirects']
        assert kw['headers']['Authorization']==TOKEN
        s['posts'].append((url.split('/')[-1],kw['json']))
        if s['timeout']:
            raise TimeoutError(TOKEN)
        return SimpleNamespace(status_code=200,text=TOKEN)
    monkeypatch.setattr(s['client'],'request',AsyncMock(side_effect=submit))
    return s


@pytest.mark.parametrize('action',list(ARGS))
def test_cycle(env,action):
    env['parent']=x.PARENTS.get(action)
    ctx=result(x.get_quality_event_extension_context('E','Org',action))
    assert ctx.get('event_id')==EVENT,ctx
    ready=prepare(action)
    assert ready.get('state')=='ready',ready
    assert ready['confirmation_required']
    ids=ready['plan_id'],ready['plan_digest']
    assert x.SERVICES[action] in p.confirmation_summary(*ids)
    assert execute(ready)['state']=='unknown'
    assert 'error' in execute(ready)
    assert env['posts']==[(x.SERVICES[action],ready['request_preview']['body'])]
    proof=result(p.inspect_quality_transaction(*ids))
    assert proof.get('complete') and not proof['verified_success'] and not proof['retry_allowed'],proof
    assert TOKEN.encode() not in p.PLAN_DB.read_bytes()


@pytest.mark.parametrize('action,kw',[('lot',dict(defective_qty=5)),('disposition',dict(qty=1)),
    ('cause',dict(parent_id=OTHER)),('cross_reference',dict(related_event_id=EVENT)),('failure',dict(qty=1))])
def test_invalid(env,action,kw):
    env['parent']=x.PARENTS.get(action)
    assert 'error' in prepare(action,**kw)
    assert not env['posts']


def test_existing_or_omitted_data(env):
    env['parent']='failure'
    env['hook']=lambda d:d['EventFailureDetails'][0].update(FailureSeverity={'InstanceId':OTHER})
    assert 'error' in prepare('cause')
    env['hook']=None
    env['existing']=[dict(EventFailureCauseId=OTHER,ParentId=DETAIL,CauseCodeId=SPEC,IsRootCause=True,Comments='old')]
    assert 'error' in prepare('cause')
    assert not env['posts']


def test_stale(env):
    ready=prepare('lot')
    env['event']['ChangeCount']+=1
    assert 'error' in execute(ready)
    assert not env['posts']


def test_permission_and_signature(env):
    env['hook']=lambda d:d['QualityObjectDetail'].update(UserIsOwner=False)
    assert 'error' in prepare('failure')
    env['hook']=lambda d:d.update(ESigRequirement=dict(Name='Required'))
    assert 'error' in prepare('failure')
    env['hook']=None
    env['roots']['Organizations']['QualityESigTxns']=[8760]
    assert 'error' in prepare('failure')
    assert not env['posts']


def test_timeout(env):
    env['timeout']=True
    ready=prepare('failure')
    assert execute(ready)['state']=='unknown'
    assert 'error' in execute(ready)
    assert len(env['posts'])==1 and TOKEN.encode() not in p.PLAN_DB.read_bytes()


def test_registry():
    tools=asyncio.run(register_tools())
    for prompt in ('失效原因','事件处置','事件交叉引用'):
        names={t['function']['name'] for t in select_tools(tools,[dict(role='user',content=prompt)])}
        for name in ('get_quality_event_extension_context','prepare_quality_event_extension'):
            assert get_tool_func(name) is getattr(x,name)
            assert name in names


def test_disposition_link_guard(env):
    env['parent']='lot'
    env['disposition_links']=[dict(DispositionsId=OTHER,EventLotId=DETAIL,FieldId=21122,Sequence=0)]
    assert 'error' in prepare('disposition')
    assert not env['posts']


def test_matching_record_is_not_commit_proof(env):
    ready=prepare('failure')
    assert execute(ready)['state']=='unknown'
    env['existing']=[dict(env['failure'],Comments='Reviewed')]
    proof=result(p.inspect_quality_transaction(ready['plan_id'],ready['plan_digest']))
    assert proof['matching_ids']==[DETAIL]
    assert not proof['verified_success'] and not proof['retry_allowed']
    env['existing'][0]['Description']='Other'
    proof=result(p.inspect_quality_transaction(ready['plan_id'],ready['plan_digest']))
    assert not proof['matching_ids']


def test_service_disabled(env):
    env['disallowed']=[dict(EventId=EVENT,FieldId=25978,Sequence=0,DisallowedTxns=8760)]
    assert 'error' in prepare('failure')
    assert not env['posts']
