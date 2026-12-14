import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agent.llm_client import register_tools
from agent.tool_routing import select_tools
from tests.test_shopfloor_p6_8 import (env,group,plan_ids,prepare,run,CID,PID,STEP,FID,DEST,
    station,verify,p,batch,echo,DOC)
from tests.test_repair_jobs import key
from tools import production_activity as act, operator_log_entries as log, resource_operations as r
from tools import resource_execution as ledger, get_tool_func


async def contract(service):
    return DOC[service][service],DOC[service]


@pytest.mark.parametrize('names',[None,{'C':'New'},{'C':'D','D':'New'},{'C':'New','D':'NEW'}])
def test_name_conflicts(group,names):
    assert 'error' in prepare('rename',new_names=names)
    assert not group['writes']


def test_rename_target_taken_after_preview(group,monkeypatch):
    pair=plan_ids(prepare('rename'))
    monkeypatch.setattr(batch,'name_rows',AsyncMock(return_value=[dict(ContainerId=STEP)]))
    assert not run(station.execute_production_station_transition(*pair))['submitted']
    assert not group['writes']


def test_rename_shared_lock():
    single=dict(service='ContainerRename',container_id=STEP,body=dict(serviceDetail=dict(newName='NEW')))
    multi=dict(service='RenameContainers',records={CID:{},PID:{}},created_names=['new','other'])
    assert len(p.station_participants(single) & p.station_participants(multi))==1


def test_partial_rename(group):
    group['omit']=PID
    pair=plan_ids(prepare('rename'))
    run(station.execute_production_station_transition(*pair))
    result=run(verify.verify_production_transaction(*pair))
    assert not result['transaction_verified'] and not result['replay_allowed']
    assert [item['verified'] for item in result['receipt']['members']]==[True,False]
    assert not run(station.execute_production_station_transition(*pair))['submitted']


@pytest.fixture
def activity(group,monkeypatch):
    group['row'].update(CurrentStatusId=FID,CurrentStepPass=1,ActivityWorkflowStatusId=DEST)
    node=dict(ActivityWorkflowStatusId=DEST,ActivityStatusId=key(91),ActivityStepId=key(92),
              CurrentStatusId=FID,ContainerId=CID,ActivityState=2,ActivityEndProcessing=False,
              ChangeCount=1,ActivityChangeCount=1)
    orig=p.query_rows
    async def query(sql):
        if 'FROM ActivityWorkflowStatus' in sql:
            return [node.copy()]
        return await orig(sql)
    async def preview(service,body,params):
        assert params['execute']=='false'
        return dict(echo(body),ActivityState=node['ActivityState'],StepIsAutoParallel=False,
                    ProcessESignatures=True,ESigRequirement=None,AdditionalESigReqs=[])|group['preview']
    async def submit(method,path,body,params,**kw):
        assert params=={'execute':'true'}
        service=path.split('/')[-1]
        group['writes'].append(service)
        state,ended={'ActivityStart':(3,False),'ActivityEndProcessing':(3,True),'ActivityComplete':(4,True)}[service]
        node.update(ActivityState=state,ActivityEndProcessing=ended,ChangeCount=2,ActivityChangeCount=2)
        group['history'][CID]=dict(HistoryMainlineId=key(95),HistoryId=key(96),TxnId=FID,
            ContainerId=CID,ContainerName='C',Comments=body['comments'],TxnTypeName=service,TxnServiceName=service,
            WorkflowStepId=STEP,StepPass=1,TxnParentTypeName=None,ReversalStatus=1)
        return '{}'
    monkeypatch.setattr(p,'query_rows',query)
    monkeypatch.setattr(p,'request',submit)
    monkeypatch.setattr(act,'native_contract',contract)
    monkeypatch.setattr(act,'native',preview)
    return node


def plan(action='start'):
    return run(act.prepare_production_activity(action,'C',CID,key(92),key(91)))


@pytest.mark.parametrize('action',act.SERVICES)
def test_activity_cycle(activity,group,action):
    state,ended=act.TRANSITIONS[action][0]
    activity.update(ActivityState=state,ActivityEndProcessing=ended)
    assert run(act.get_production_activity('C',CID))['activity_state']==state
    pair=plan_ids(plan(action))
    assert run(station.execute_production_station_transition(*pair))['state']=='unknown'
    result=run(verify.verify_production_transaction(*pair))
    assert result['transaction_verified'],result
    assert not run(station.execute_production_station_transition(*pair))['submitted']
    assert group['writes']==[act.SERVICES[action]]


def test_activity_stale(activity,group):
    assert 'error' in plan('complete')
    pair=plan_ids(plan())
    activity['ActivityStatusId']=key(99)
    assert not run(station.execute_production_station_transition(*pair))['submitted']
    assert not group['writes']


@pytest.mark.parametrize('patch',[dict(StepIsAutoParallel=True),dict(ESigRequirement={'Name':'x'}),
                                  dict(ActivityState=4),dict(CurrentStep={})])
def test_activity_preview(activity,group,patch):
    group['preview']=patch
    assert 'error' in plan()


def test_no_activity_effect(activity):
    pair=plan_ids(plan())
    run(station.execute_production_station_transition(*pair))
    activity['ActivityState']=2
    assert not run(verify.verify_production_transaction(*pair))['transaction_verified']


@pytest.fixture
def book(monkeypatch,tmp_path):
    monkeypatch.setattr(ledger,'PLAN_DB',tmp_path/'res.db')
    monkeypatch.setattr(r,'read_resource',AsyncMock(return_value=dict(Name='Press',InstanceID=CID,IsFrozen=False)))
    monkeypatch.setattr(r,'operational',AsyncMock(return_value=dict(ProductionStatusId=STEP,ChildCount=0,IsFrozen=False)))
    config=dict(Name='Ops',InstanceID=FID,IsFrozen=False,IsNDO=True,IsRDO=False,IsContainer=False,
                IsQualityObject=False,LogObjectType=0,NamedDataObject=dict(InstanceId=CID),ObjectInstanceId=CID,
                LogEntryTypeGroup=dict(InstanceId=DEST))
    refs=dict(OperatorLogs=config,LogEntryTypes=dict(Name='Shift',InstanceID=PID,IsFrozen=False))
    monkeypatch.setattr(r.ReadContext,'resolve',AsyncMock(side_effect=lambda g,*a,**k:refs[g]))
    monkeypatch.setattr(log,'schema_check',AsyncMock())
    monkeypatch.setattr(log,'native_contract',contract)
    header={}
    detail={}
    writes=[]
    async def query(sql):
        if 'FROM LogEntryTypeGroupEntries' in sql:return [dict(EntriesId=PID)]
        assert 'FROM RecordLogEntryHistory' in sql
        return [detail]
    async def preview(method,path,body,params,**kw):
        assert params['execute']=='false'
        return json.dumps(dict(echo(body),AttachDocumentDetails=[],Container=None,QualityObject=None,
            RevisionedObject=None,ProcessESignatures=True,ESigRequirement=None,AdditionalESigReqs=[]))
    async def submit(method,url,json,**kw):
        assert kw['params']=={'execute':'true'} and url.endswith('/RecordLogEntry')
        writes.append(url)
        common=dict(HistoryMainlineId=key(71),HistoryId=key(72),TxnId=key(73))
        header.update(common,ResourceId=CID,TxnTypeName='RecordLogEntry',TxnServiceName='RecordLogEntry',
                      TxnParentTypeName=None,ReversalStatus=1,Comments=json['comments'])
        detail.update(common,RecordLogEntryHistoryId=key(74),OperatorLogId=FID,LogEntryTypeId=PID,LogEntry=json['logEntry'])
        return SimpleNamespace(status_code=200,text='{}',json=lambda:{})
    monkeypatch.setattr(r,'query_rows',query)
    monkeypatch.setattr(r,'request',preview)
    monkeypatch.setattr(r,'history_headers',AsyncMock(return_value=[header]))
    monkeypatch.setattr(ledger,'get_client',lambda:SimpleNamespace(request=submit))
    return config,detail,writes


def entry():
    return run(r.prepare_resource_log_entry('Press',CID,'Ops',FID,'Shift','Check performed'))


@pytest.mark.parametrize('change',[{},dict(LogEntry='other'),dict(OperatorLogId=PID),dict(TxnId=STEP)])
def test_log_cycle(book,change):
    pair=plan_ids(entry())
    run(ledger.execute_resource_change(*pair))
    book[1].update(change)
    result=run(ledger.reconcile_resource_change(*pair))
    assert result['verified_success']==(not change),result
    assert not run(ledger.execute_resource_change(*pair))['submitted']
    assert len(book[2])==1


def test_log_binding(book):
    book[0]['ObjectInstanceId']=PID
    assert 'error' in entry()
    assert not book[2]


def test_tools():
    registry=asyncio.run(register_tools())
    for prompt,tool in [('登记操作日志','prepare_resource_log_entry'),('活动开始','prepare_production_activity'),
                        ('查询生产活动','get_production_activity'),('容器批量改名','prepare_container_batch')]:
        assert callable(get_tool_func(tool))
        assert tool in {t['function']['name'] for t in select_tools(registry,[dict(role='user',content=prompt)])}
