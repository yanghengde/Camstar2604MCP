import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from agent.llm_client import register_tools
from agent.tool_routing import select_tools
from core.tool_catalog import TOOL_POLICIES
from tools import shopfloor_tasks as tasks, get_tool_func
from tests.test_quality_event_checklist import env as event_env, closure_env, base_env, read

OWNER, LIST, ITEM, STEP, SET, OPTION = [str(i)*16 for i in range(1,7)]


def wire(value):
    if isinstance(value, list):
        return [wire(v) for v in value]
    if isinstance(value,dict):
        return {k[0].upper()+k[1:]:wire(v) for k,v in value.items()}
    return value


def call(task=True, **changes):
    if task:
        args = dict(container_name='C', container_instance_id=OWNER, task_list_id=LIST,
                    task_id=ITEM, passed=False, task_comment='failed')
        fn = tasks.execute_container_task
    else:
        args = dict(trackable_object_id=OWNER,checklist_id=LIST,
                    answers=[dict(entry_id=ITEM,response_item_id=OPTION,comment='checked')])
        fn = tasks.execute_checklist
    return json.loads(asyncio.run(fn(**(args | changes))))


@pytest.fixture
def env(monkeypatch,tmp_path):
    state = dict(calls=[],echo={},event=[],frozen=False,submitted=False)
    monkeypatch.setattr(tasks.prod,'PLAN_DB',tmp_path/'plans.db')
    for name in ('ensure_no_unresolved_collection','ensure_no_unresolved_quality'):
        monkeypatch.setattr(tasks.prod,name,lambda cid: None)
    monkeypatch.setattr(tasks,'container_snapshot',AsyncMock(return_value={
        'Step':{'InstanceId':STEP},'InProcess':True,'Spec':{'InstanceId':SET}}))
    async def get(self,entity,key,params=None):
        procedure = dict(InstanceID=OPTION,Name='EP',Revision='A')
        if entity=='Specs':
            return dict(InstanceID=SET,ElectronicProcedure=procedure)
        if entity=='ElectronicProcedures':
            return dict(procedure,EProcedureDetails=[{'TaskList':dict(
                InstanceID=state.get('listed',LIST),Name='L',Revision='1')}])
        if entity=='TaskLists':
            assert key==LIST and params=={'$expand':'Tasks'}
            return dict(InstanceID=LIST,Name='L',Revision='1',Tasks=[dict(InstanceID=ITEM,Name='T')])
        assert entity=='ResponseSets' and key==SET
        return dict(InstanceID=SET, Responses=[dict(InstanceID=OPTION)])
    monkeypatch.setattr(tasks.ReadContext,'get',get)
    async def query(sql,limit):
        assert 'FROM Event' in sql
        return state['event']
    monkeypatch.setattr(tasks.q,'sql_rows',query)
    async def snapshot(owner,cid,saved):
        assert (owner,cid)==(OWNER,LIST)
        done = state['submitted'] and not state.get('mismatch')
        return dict(checklist={'IsFrozen':state['frozen']},
                    entries=[dict(ChecklistEntryId=ITEM,IsFrozen=False,UserComments='checked' if done else None,
                                  CommentsEntry=3,ResponseSetId=SET,EntryRequired=True)],
                    responses=[dict(ChecklistEntryId=ITEM,ResponseItemId=OPTION)] if done else [])
    monkeypatch.setattr(tasks.check,'read_checklist',snapshot)
    async def history(sql):
        assert state['marker'] in sql
        return [dict(ContainerId=OWNER, Comments=state['marker'],TxnTypeName='ExecuteTask',
                     TxnServiceName='ExecuteTask',TxnParentTypeName=None,ReversalStatus=1,
                     WorkflowStepId=STEP,TxnId=SET)] if not state.get('timeout') else []
    monkeypatch.setattr(tasks.prod,'query_rows',history)
    async def post(method,path,body,params,**kw):
        assert method=='POST' and not kw.get('retry_read_only')
        state['calls'].append((path,params['execute']))
        if params['execute']=='false':
            state.update(body=body,marker=body['comments'])
            return json.dumps(dict(wire(body),TaskType=3,ProcessESignatures=True,ESigRequirement=None,
                                   AdditionalESigReqs=[]) | state['echo'])
        assert body==state['body']
        state['submitted']=True
        if state.get('timeout'):
            raise TimeoutError()
        kw['request_evidence']['http_status']=200
        return 'private'
    monkeypatch.setattr(tasks,'request',post)
    return state


def test_task(env):
    assert call()['state']=='history_matched'
    assert env['calls']==[('/api/ExecuteTask','false'),('/api/ExecuteTask','true')]
    assert env['body']['pass'] is False and env['body']['task']['parent']=={'instanceId':LIST}


def test_unrelated_task_list(env):
    env['listed']=STEP
    assert not call()['submitted'] and not env['calls']


def test_standalone(env):
    result=call(False)
    assert result['state']=='values_matched' and not result['transaction_verified']
    assert env['calls']==[('/api/ExecuteChecklist','false'),('/api/ExecuteChecklist','true')]
    row=env['body']['serviceDetails'][0]
    assert row['userResponses']==[dict(responseItem=dict(instanceId=OPTION,parent=dict(instanceId=SET)),responseSelected=True)]


@pytest.mark.parametrize('task,changes',[(True,{'passed':1}),(True,{'task_id':STEP}),
    (True,{'container_instance_id':"'"*16}), (False,{'answers':[]}),
    (False,{'answers':[dict(entry_id=ITEM,response_item_id=OPTION)]}),
    (False,{'answers':[dict(entry_id=ITEM,comment='abc',response_item_id=STEP)]}),
    (False,{'answers':[dict(entry_id=ITEM,comment='abc',response_item_id=OPTION)]*2})])
def test_invalid_no_call(env,task,changes):
    assert call(task,**changes)['state']=='not_submitted' and not env['calls']


@pytest.mark.parametrize('block',[{'event':[{}]},{'frozen':True}])
def test_block_parent(env,block):
    env.update(block)
    assert not call(False)['submitted'] and not env['calls']


@pytest.mark.parametrize('echo',[{'TaskType':1},{'Pass':True},{'ESigRequirement':{}},{'AdditionalESigReqs':[{}]}])
def test_echo(env,echo):
    env['echo']=echo
    assert not call()['submitted'] and len(env['calls'])==1


def test_timeout(env):
    env['timeout']=True
    assert call()['state']=='unknown' and len(env['calls'])==2


def test_mismatch(env):
    env['mismatch']=True
    assert call(False)['state']=='unknown' and len(env['calls'])==2


def test_event_load_only(event_env,monkeypatch):
    async def respond(method,path,**kw):
        if method=='GET':
            return json.dumps(event_env['contract'])
        assert path=='/api/UpdateEventChecklist/PerformEvent'
        assert kw['body']['event']=={'eventName':'Load'}
        return json.dumps(wire(kw['body']['inputData']))
    monkeypatch.setattr(tasks.check,'request',AsyncMock(side_effect=respond))
    data=read(load_event_checklist=True)['checklist_context']
    assert data['native_load']['identity_matched'] and not data['execution_ready']
    assert tasks.check.request.await_count==2


def test_routes():
    registry=asyncio.run(register_tools())
    for prompt,name in [('执行容器任务','execute_container_task'),('提交独立检查表','execute_checklist')]:
        assert TOOL_POLICIES[name].always_confirm and get_tool_func(name) is getattr(tasks,name)
        selected=select_tools(registry,[dict(role='user',content=prompt)])
        assert name in {t['function']['name'] for t in selected}
