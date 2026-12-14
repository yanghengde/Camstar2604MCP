import asyncio
import copy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent.llm_client import register_tools
from agent.tool_routing import select_tools
from tests.test_shopfloor_p6_15 import (env,group,activity,plan_ids,run,CID,STEP,FID,DEST,station,verify,
                                        p,echo,act,key,r,ledger,get_tool_func)
from tools import business_execution as bp

DOC=json.loads((Path(__file__).parents[1]/'docs/shopfloor-p6-18-contract.json').read_bytes())
OID,PARENT,TPL,BOOK,ACTOR,WF,SRC,DST,PATH,OTHER,SS,DS,MID,TXN = map(key,range(201,215))


async def contract(service):
    return DOC[service][service],DOC[service]


@pytest.fixture
def flow(activity,group,monkeypatch):
    activity.update(LastCompletedTaskId=None,ActivityState=4,ActivityEndProcessing=True)
    old=p.query_rows
    async def query(sql):
        if 'FROM ActivityStatus ' in sql:
            return [dict(ActivityStatusId=OID,ActivityWorkflowStatusId=DEST,ActivityStepId=DST,
                         ActivityState=1,ChangeCount=1,LastCompletedTaskId=None)]
        return await old(sql)
    async def preview(service,body,params):
        assert params['execute']=='false'
        data=dict(echo(body),StepIsAutoParallel=False,StepIsLastStep=False,
                  ProcessESignatures=True,ESigRequirement=None,AdditionalESigReqs=[])
        if service=='ActivityNext':
            assert not body['completeActivity']
            if 'nextStep' in body:
                assert body['nextStep']['instanceId']==DST and body['nextActivityStatus']['instanceId']==OID
            group['previews'].append('nextStep' in body)
            data.update(ActivityState=4,NextStep=dict(InstanceId=DST),NextActivityStatus=dict(InstanceId=OID))
        return data|group['preview']
    async def submit(method,path,body,params,**kw):
        assert params=={'execute':'true'}
        service=path.split('/')[-1]
        group['writes'].append(service)
        if service=='ActivityNext':
            activity.update(ActivityStepId=DST,ActivityStatusId=OID)
        activity.update(ActivityState=2,ActivityEndProcessing=False,ChangeCount=2,ActivityChangeCount=2)
        group['history'][CID]=dict(HistoryMainlineId=MID,HistoryId=SRC,TxnId=TXN,
            ContainerId=CID,ContainerName='C',Comments=body['comments'],TxnTypeName=service,TxnServiceName=service,
            WorkflowStepId=STEP,StepPass=1,TxnParentTypeName=None,ReversalStatus=1)
        return '{}'
    monkeypatch.setattr(p,'query_rows',query)
    monkeypatch.setattr(p,'request',submit)
    monkeypatch.setattr(act,'native_contract',contract)
    monkeypatch.setattr(act,'native',preview)
    return activity


def plan(action='next',dest=DST):
    return run(act.prepare_production_activity(action,'C',CID,key(92),key(91),next_step_id=dest))


@pytest.mark.parametrize('action',act.FLOW_SERVICES)
def test_flow(flow,group,action):
    if action=='set_pending':
        flow.update(ActivityState=1,ActivityEndProcessing=False)
    pair=plan_ids(plan(action,DST if action=='next' else None))
    if action=='next':
        assert group['previews']==[False,True]
        assert DST in p.confirmation_summary(*pair) and OID in p.confirmation_summary(*pair)
    run(station.execute_production_station_transition(*pair))
    result=run(verify.verify_production_transaction(*pair))
    assert result['transaction_verified'],result
    assert not run(station.execute_production_station_transition(*pair))['submitted']
    assert group['writes']==[act.FLOW_SERVICES[action]]


@pytest.mark.parametrize('patch',[dict(StepIsLastStep=True),dict(NextActivityStatus={}),
    dict(NextStep=dict(InstanceId=OTHER)),dict(CompleteActivity=True)])
def test_bad_next(flow,group,patch):
    group['preview']=patch
    assert 'error' in plan()
    assert not group['writes']


def test_no_skip(flow):
    assert 'error' in plan('set_pending',None)
    flow['ActivityState']=3
    assert 'error' in plan()


def test_target_changed(flow):
    pair=plan_ids(plan())
    run(station.execute_production_station_transition(*pair))
    flow['ActivityStepId']=OTHER
    assert not run(verify.verify_production_transaction(*pair))['transaction_verified']


def prepare(action='standard'):
    if action=='assign':
        return run(r.prepare_activity_checklist('Inspect',OID,PARENT,'Inspect form','A',TPL))
    return run(r.prepare_business_process_move(action,'Package',OID,WF,'A',SRC,DST,PATH,'Route check'))


@pytest.fixture
def business(monkeypatch,tmp_path):
    monkeypatch.setattr(ledger,'PLAN_DB',tmp_path/'plans.db')
    state=dict(writes=[],blocked=False,preview={},header={},detail={})
    state['activity']=dict(ActivityId=OID,ActivityName='Inspect',ParentId=PARENT,Stage=1,ChangeCount=1,
        AssigneeId=ACTOR,IsFrozen=False,AutoStart=False,AutoExecute=False,AutoComplete=False,
        FirstRoutedOnGMT='2026',LastCompletedOnGMT=None,ChecklistId=None)
    state['template']=dict(ChecklistTemplateId=TPL,ChecklistTemplateName='Inspect form',Revision='A',
                           ChangeCount=1,IsFrozen=False,Status=1,ChecklistInstructions='Inspect')
    state['entry']=dict(ChecklistEntryId=SS,ChangeCount=1,IsFrozen=False,ChecklistEntryName='A',ChecklistText='Inspect',
        EntryRequired=True,Sequence=1,CommentsEntry=1,ResponseLayout=1,ResponseEntryControl=1,
        ResponseSetId=None,UserComments=None,LastCompletedOnGMT=None)
    state['package']=dict(ChangePackageId=OID,Name='Package',OwnerId=ACTOR,ChangeCount=1,CurrentStatusId=PARENT,
        Status=1,LockAllModelingInstances=False,Locklnstances=False,NotifyOwnerRoleAllStateChgs=False,
        NotifyOwnerAllStateChanges=False,TrackableObjectCurrentStatusId=PARENT,WorkflowId=WF,
        WorkflowStepId=SRC,SpecId=SS,StatusVersion=1,LastMoveDateGMT=None)
    state['workflow']=dict(BusinessProcessWorkflowId=WF,Status=1,Revision='A',ChangeCount=1,IsFrozen=False)
    state['source']=dict(WorkflowId=WF,WorkflowStepId=SRC,DefaultPathId=PATH,Sequence=1,IsFrozen=False,
        ChangeCount=1,SpecId=SS,BusinessProcessSpecId=SS,Status=1,PackageStatus=1,RequiresApproval=False,
        AssignApprovers=False,ResetApprovals=False,LockInstances=False,MoveStdValidationId=None,
        SpecFrozen=False,SubWorkflowId=None,SubWorkflowBaseId=None)
    state['dest']=dict(state['source'],WorkflowStepId=DST,Sequence=2,SpecId=DS,BusinessProcessSpecId=DS)
    state['path']=dict(PathId=PATH,FromStepId=SRC,ToStepId=DST,IsFrozen=False,ChangeCount=1,
                       TxnDetailsId=None,ReturnToStepId=None,EndReworkStepId=None,ReEntryStepId=None)
    async def query(sql):
        if 'SELECT 1 AS Blocked' in sql:return [{'Blocked':1}] if state['blocked'] else []
        if 'FROM WorkflowStepPathSelectors' in sql or 'FROM BPSpecBizRuleTxnMap' in sql:return []
        if 'FROM ChecklistEntry ' in sql:
            return [dict(state['entry'],ParentId=TPL if TPL in sql else BOOK)]
        if 'FROM Checklist ' in sql:return [dict(ChecklistId=BOOK,ParentId=OID,ChecklistInstructions='Inspect',IsFrozen=False)]
        for table,k in [('Activity','activity'),('ChecklistTemplate','template'),('ChangePackage','package'),
                        ('BusinessProcessWorkflow','workflow'),('WorkflowStep','source' if SRC in sql else 'dest'),
                        ('Path','path'),('HistoryMainline','header'),('ChangePackageMoveHistory','detail'),
                        ('AssignChecklistHistory','detail')]:
            if 'FROM '+table+' ' in sql:return [copy.deepcopy(state[k])]
        raise AssertionError(sql)
    async def preview(method,path,body,params,**kw):
        assert params['execute']=='false'
        data=dict(echo(body),Employee=dict(InstanceId=ACTOR),DataCollectionDef=None,EmailGroup=None,
                  ProcessESignatures=True,AdditionalESigReqs=[],ESigRequirement=None,
                  ToStep=dict(InstanceId=DST),WorkflowStack=[],ToWorkflowStack=[])
        return json.dumps(data|state['preview'])
    async def submit(method,url,json,**kw):
        assert kw['params']=={'execute':'true'}
        service=url.split('/')[-1]
        state['writes'].append(service)
        state['header'].update(HistoryMainlineId=MID,HistoryId=OID,TxnId=TXN,EmployeeId=ACTOR,Comments=json['comments'],
                               TxnTypeName=service,TxnServiceName=service,TxnParentTypeName=None,ReversalStatus=1)
        state['detail'].update(HistoryId=OID,TxnId=TXN)
        if service=='AssignChecklist':
            state['activity'].update(ChecklistId=BOOK,ChangeCount=2)
            state['detail'].update(AssignChecklistHistoryId=OTHER,HistoryMainlineId=MID,ChecklistId=BOOK)
        else:
            state['package'].update(WorkflowStepId=DST,SpecId=DS,StatusVersion=2)
            state['detail'].update(ChangePackageMoveHistoryId=OTHER,ParentId=MID,StepId=SRC,
                                   ToStepId=DST,ToWorkflowId=WF,PathId=PATH)
        return SimpleNamespace(status_code=200,text='{}',json=lambda:{})
    monkeypatch.setattr(r,'query_rows',query)
    monkeypatch.setattr(r,'request',preview)
    monkeypatch.setattr(bp,'native_contract',contract)
    monkeypatch.setattr(ledger,'get_client',lambda:SimpleNamespace(request=submit))
    return state


@pytest.mark.parametrize('action',['standard','nonstandard','assign'])
def test_business_cycle(business,action):
    if action=='nonstandard':business['source']['DefaultPathId']=OTHER
    pair=plan_ids(prepare(action))
    assert OID in ledger.confirmation_summary(*pair)
    assert run(ledger.execute_resource_change(*pair))['state']=='unknown'
    assert not run(ledger.execute_resource_change(*pair))['submitted']
    result=run(ledger.reconcile_resource_change(*pair))
    assert result['verified_success'],result
    assert len(business['writes'])==1


@pytest.mark.parametrize('section,patch',[('dest',dict(RequiresApproval=True)),('source',dict(DefaultPathId=OTHER)),
    ('package',dict(NotifyOwnerAllStateChanges=True)),('path',dict(IsFrozen=True)),
    ('preview',dict(Employee=dict(InstanceId=OTHER))),('preview',dict(WorkflowStack=[{}])),
    ('preview',dict(ToStep=dict(InstanceId=OTHER)))])
def test_business_blocks(business,section,patch):
    business[section].update(patch)
    assert 'error' in prepare()
    assert not business['writes']


def test_movement_stale(business):
    pair=plan_ids(prepare())
    business['blocked']=True
    assert not run(ledger.execute_resource_change(*pair))['submitted']
    assert not business['writes']


@pytest.mark.parametrize('action,section,patch',[('standard','header',dict(ReversalStatus=2)),
    ('standard','detail',dict(PathId=OTHER)),('assign','detail',dict(ChecklistId=OTHER)),
    ('assign','entry',dict(ChecklistText='Changed'))])
def test_mismatch(business,action,section,patch):
    pair=plan_ids(prepare(action))
    run(ledger.execute_resource_change(*pair))
    business[section].update(patch)
    assert not run(ledger.reconcile_resource_change(*pair))['verified_success']
    assert not run(ledger.execute_resource_change(*pair))['submitted']


def test_existing_checklist(business):
    business['activity']['ChecklistId']=BOOK
    assert 'error' in prepare('assign')


def test_routing():
    registry=asyncio.run(register_tools())
    for prompt,tool in [('下一活动','prepare_production_activity'),('业务流程标准移站','prepare_business_process_move'),
                        ('流程活动分配检查表','prepare_activity_checklist')]:
        assert callable(get_tool_func(tool))
        assert tool in {t['function']['name'] for t in select_tools(registry,[dict(role='user',content=prompt)])}
