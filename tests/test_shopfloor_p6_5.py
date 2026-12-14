import copy
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agent.llm_client import register_tools
from agent.tool_routing import select_tools
from scripts.component_issue_fault_harness import echo
from tests.test_repair_jobs import RID, MODEL, ORDER, STATUS, STAGE, JOB, key, run
from tools import collection_submission, repair_jobs as jobs, resource_execution as plans, resource_operations as r

DEST = key(22)
DOC = json.loads((Path(__file__).resolve().parents[1]/'docs/shopfloor-p6-5-contract.json').read_text())
PROGRESS = dict(to_stage_name='Verify',to_stage_sequence=2)


def prepare(action='progress', **args):
    options = PROGRESS if action=='progress' else {'comments':'Duplicate work order'}
    return run(r.prepare_resource_repair(action,'Press',resource_instance_id=RID,
        job_order_name='MO-1',job_order_instance_id=ORDER,**(options | args)))


@pytest.fixture
def env(monkeypatch,tmp_path):
    monkeypatch.setattr(plans,'PLAN_DB',tmp_path/'resource.db')
    monkeypatch.setattr(collection_submission,'PLAN_DB',tmp_path/'collection.db')
    monkeypatch.setattr(r,'read_resource',AsyncMock(return_value=dict(InstanceID=RID,Name='Press',IsFrozen=False)))
    monkeypatch.setattr(r,'operational',AsyncMock(return_value=dict(ResourceId=RID,ProductionStatusId=STATUS,
                                                                   IsFrozen='false',ChildCount='0')))
    objects = {'JobOrders':dict(Name='MO-1',InstanceID=ORDER,IsFrozen=False,JobModel={'InstanceId':MODEL}),
               'JobModels':dict(Name='Repair',InstanceID=MODEL,IsFrozen=False),
               'JobStages':dict(Name='Verify',InstanceID=DEST,IsFrozen=False)}
    monkeypatch.setattr(r.ReadContext,'resolve',AsyncMock(side_effect=lambda g,*a,**k:objects[g]))
    job = dict(JobOrderName='MO-1',JobOrderId=ORDER,JobModelId=MODEL,ResourceId=RID,JobId=JOB,StageId=STAGE,
               StageSequence='1',JobStatus='Assigned',ActiveClockOnCount=0,ChangeCount=4,IsFrozen=False,
               CancelDate=None,CompleteDate=None)
    detail = dict(IsFrozen=False,Checklist=[],DataCollectionDef=None,DocumentSet=None)
    link = dict(ToStage={'InstanceId':DEST},ToStageSequence=2,IsFrozen=False,ToStageSelector=None)
    details = [dict(detail,Stage={'InstanceId':STAGE},StageSequence=1,ToStages=[link]),
               dict(detail,Stage={'InstanceId':DEST},StageSequence=2,ToStages=[])]
    state = dict(job=job,details=details,link=link,workers=[],preview={},writes=[],header={},history={})
    async def get(self,g,mid,params):
        assert g=='JobModels' and mid==MODEL and params['$expand']=='Details($expand=Checklist,ToStages)'
        return dict(InstanceID=MODEL,Details=copy.deepcopy(details))
    monkeypatch.setattr(r.ReadContext,'get',get)
    async def schema(g):
        schemas=DOC[g]['schemas']
        return schemas[g],schemas
    monkeypatch.setattr(jobs,'native_contract',schema)
    async def sql(query):
        if 'FROM A_JobModelDetail d' in query:
            assert STAGE in query and 'd.StageSequence=1' in query
            return [dict(StageId=STAGE,StageSequence=1,ChecklistCount=0,IsFrozen=False,
                         RequireSymptomCode=False,RequireCauseCode=False,RequireRepairCode=False)]
        if 'FROM A_JobOrderDetail' in query:
            return [dict(ResourceId=RID)]
        if 'FROM A_JobTechnician' in query:
            return state['workers']
        if 'FROM A_Job WHERE' in query:
            return [job.copy()]
        if 'FROM MaintenanceStatus' in query:
            return state.get('maintenance',[])
        if 'FROM A_JobTxnHistory' in query:
            return [state['history'].copy()]
        raise AssertionError(query)
    monkeypatch.setattr(r,'query_rows',sql)
    monkeypatch.setattr(r,'history_headers',AsyncMock(side_effect=lambda *a,**kw:[state['header'].copy()]))
    async def preview(method,path,*,body,params,**kwargs):
        assert method=='POST' and params['execute']=='false'
        assert path in ('/api/JobProgress','/api/JobCancel')
        data=dict(echo(body),Stage={'InstanceId':STAGE},StageSequence=1,JobStatus='Assigned',
                  JobStatusExpected='Assigned, Created',ProcessESignatures=True,ChecklistOnly=False)
        return json.dumps({'data':data|state['preview']})
    monkeypatch.setattr(r,'request',preview)
    async def submit(method,url,*,json,params,**kwargs):
        assert method=='POST' and params=={'execute':'true'}
        service=url.split('/')[-1]
        state['writes'].append(service)
        if service=='JobProgress':
            job.update(StageId=DEST,StageSequence=2,JobStatus='In progress')
        else:
            assert service=='JobCancel'
            job.update(CancelDate='2026-12-14T10:00:00',JobStatus='Cancelled')
        job.update(ChangeCount=5,LastIntegrationTxnId=key(91))
        state['header'].update(HistoryMainlineId=key(90),HistoryId=JOB,TxnId=key(92),ResourceId=RID,
                               TxnTypeName=service,TxnServiceName=service,Comments=json['comments'],ReversalStatus=1)
        state['history'].update(HistoryMainlineId=key(90),HistoryId=JOB,TxnId=key(92),IntegrationTxnId=key(91),
            JobTxnHistoryId=key(93),JobId=JOB,JobOrderId=ORDER,JobOrderName='MO-1',JobModelId=MODEL,
            StageId=job['StageId'],FromJobStatus='Assigned',JobStatus=job['JobStatus'])
        return SimpleNamespace(status_code=200,text='{}',json=lambda:{})
    monkeypatch.setattr(plans,'get_client',lambda:SimpleNamespace(request=submit))
    return state


@pytest.mark.parametrize('action,service',[('progress','JobProgress'),('cancel','JobCancel')])
def test_full_cycle(env,action,service):
    ready=prepare(action)
    assert ready.get('state')=='ready',ready
    body=ready['request_preview']['body']
    assert all(body[k] is False for k in ('autoClockOn','autoClockOff','autoCompleteMaintenance'))
    if action=='progress':
        assert body['toStage']==dict(name='Verify',instanceId=DEST) and body['toStageSequence']==2
    else:
        assert 'toStage' not in body and body['comments'].endswith('Duplicate work order')
    ids=ready['plan_id'],ready['plan_digest']
    assert run(plans.execute_resource_change(*ids))['state']=='unknown'
    assert run(plans.execute_resource_change(*ids))['submitted'] is False
    result=run(plans.reconcile_resource_change(*ids))
    assert result['verified_success'] and result['action']==action
    assert result['stage_id']==(DEST if action=='progress' else STAGE)
    assert env['writes']==[service]


@pytest.mark.parametrize('action,options',[('cancel',{'comments':'  '}),('cancel',PROGRESS),
    ('progress',{'to_stage_sequence':True}),('progress',{'to_stage_sequence':1}),
    ('progress',{'to_stage_name':''}),('cancel',{'technician_name':'Tech'})])
def test_inputs(env,action,options):
    result=prepare(action,**options)
    assert result['submitted'] is False and 'error' in result and not env['writes']


@pytest.mark.parametrize('action',['progress','cancel'])
def test_pending_timer_and_maintenance(env,action):
    env['workers']=[dict(JobId=JOB,ClockOnDate='2026-12-14T09:00:00',LastClockOffDate=None)]
    assert 'error' in prepare(action)
    env.update(workers=[],maintenance=[dict(MaintenanceStatusId=key(80))])
    assert 'error' in prepare(action) and not env['writes']


def test_null_status_filter(env):
    env['preview']['JobStatusExpected']=None
    assert prepare()['state']=='ready'


def test_ambiguous_or_complex_transition(env):
    env['details'][0]['ToStages'].append(env['link'].copy())
    assert 'error' in prepare()
    env['details'][0]['ToStages'].pop()
    env['details'][1]['Checklist']=[{}]
    assert 'error' in prepare() and not env['writes']


@pytest.mark.parametrize('field,change',[
    ('job',{'ActiveClockOnCount':1}),('job',{'CompleteDate':'done'}),('job',{'CancelDate':'cancelled'}),
    ('link',{'ToStageSelector':'rule'}),('link',{'IsFrozen':True}),('link',{'ToStageSequence':7}),
    ('preview',{'JobStatusExpected':'Complete'}),('preview',{'ToStageSequence':3}),
    ('preview',{'ChecklistOnly':True}),('preview',{'AutoClockOff':True}),
    ('preview',{'ESigRequirement':{'Name':'Required'}}),('preview',{'StageSequence':3})])
def test_guards(env,field,change):
    env[field].update(change)
    assert 'error' in prepare() and not env['writes']


def test_changed_transition(env):
    plan=prepare()
    env['link']['IsFrozen']=True
    assert not run(plans.execute_resource_change(plan['plan_id'],plan['plan_digest']))['submitted']
    assert not env['writes']


@pytest.mark.parametrize('action,change',[('progress',{'StageSequence':1}),('progress',{'StageId':STAGE}),
    ('cancel',{'CancelDate':None}),('cancel',{'LastIntegrationTxnId':key(99)})])
def test_incomplete_evidence(env,action,change):
    plan=prepare(action)
    ids=plan['plan_id'],plan['plan_digest']
    run(plans.execute_resource_change(*ids))
    env['job'].update(change)
    assert not run(plans.reconcile_resource_change(*ids))['verified_success']
    assert run(plans.get_resource_change_plan(ids[0]))['state']=='unknown'


def test_registry():
    import asyncio
    tools=asyncio.run(register_tools())
    for prompt in ['推进维修工单阶段','取消维修工单','JobProgress','JobCancel']:
        selected=select_tools(tools,[dict(role='user',content=prompt)])
        assert 'prepare_resource_repair' in {t['function']['name'] for t in selected}
