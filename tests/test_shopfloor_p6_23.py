import asyncio
import copy
import json
from pathlib import Path

import pytest

from agent.llm_client import register_tools
from agent.tool_routing import select_tools
from tests.test_shopfloor_p6_19 import (flow,site,data_env,draft_env,submission_env,update_env,triage_env,
    EVENT,OTHER,OWNER,ROLE,TASK,result,execute,plans,x)
from tests.test_quality_event_checklist import env,closure_env,base_env,read,CHECKLIST,ENTRY
from tools import shopfloor_tasks

PLAN,SECOND,NEW = 'b'*16,'e'*16,'f'*16
DOC = json.loads((Path(__file__).parents[1]/'docs/shopfloor-p6-23-contract.json').read_bytes())
ARGS = dict(reassign=dict(new_assignee_name='Recipient',new_assignee_id=NEW),
            reorder=dict(activity_plan_id=PLAN,ordered_activity_ids=[SECOND,TASK]))


@pytest.fixture
def process(flow,monkeypatch):
    s = flow
    sql0,load0,member0 = x.q.sql_rows,x.request,x.auth.membership
    row = dict(ActivityId=TASK,ActivityName='Activity',ParentId=PLAN,Sequence='10',ChangeCount=1,
               CDOTypeId=7694,Stage=20,IsFrozen=False,AutoStart=False,AutoExecute=False,
               AutoComplete=False,AssigneeId=OWNER,AssigneeRoleId=ROLE,FirstRoutedOnGMT=None,LastCompletedOnGMT=None)
    s.update(items=[row,dict(row,ActivityId=SECOND,ActivityName='Second',Sequence='20')],
             mask=18,reply={},allowed=True)

    async def sql(query,limit):
        if 'FROM Activity WHERE ParentId=' in query:
            return copy.deepcopy(s['items'])
        if 'FROM ActivityPrerequisites ' in query:
            return s.get('deps',[])
        rows = await sql0(query,limit)
        if 'FROM ActivityPlan WHERE' in query:
            rows[0].update(AssigneeId=OWNER,AssigneeRoleId=ROLE)
        if 'FROM Activity WHERE ActivityId=' in query:
            rows[0]['AllowReassignment'] = s['allowed']
        return rows

    async def schema(service):
        return DOC[service][service],DOC[service]

    async def membership(key,org,role):
        if key!=NEW:
            return await member0(key,org,role)
        if s.get('denied'):
            raise ValueError('Denied')
        return dict(actor=dict(Name='Recipient',InstanceID=NEW,entity='Employees',ChangeCount=1))

    async def load(method,path,**kw):
        d = json.loads(await load0(method,path,**kw))
        if 'ReorderProcessObject' in path:
            d.update(ProcessObjectDetails=dict(InstanceId=PLAN),ServiceDetails=[
                dict(ProcessObject=dict(InstanceId=TASK,Name='Activity'),Sequence=10),
                dict(ProcessObject=dict(InstanceId=SECOND,Name='Second'),Sequence=20)])
        else:
            d.update(CurrentAssignee=dict(InstanceId=OWNER),CurrentRole=dict(InstanceId=ROLE))
        return json.dumps(d|s['reply'])

    monkeypatch.setattr(x.q,'sql_rows',sql)
    monkeypatch.setattr(x.auth,'membership',membership)
    monkeypatch.setattr(x,'native_contract',schema)
    monkeypatch.setattr(x,'request',load)
    return s


def prepare(action,**params):
    return result(x.prepare_quality_process_object(action,'E',EVENT,'Org',TASK,'Activity',20,'Reviewed',
                                                  **(ARGS[action]|params)))


@pytest.mark.parametrize('action',ARGS)
def test_cycle(process,action):
    ctx = result(x.get_quality_process_object_context(action,'E',EVENT,'Org',TASK))
    assert ctx['write_supported'] and not ctx['submitted'],ctx
    ready = prepare(action)
    assert ready.get('confirmation_required'),ready
    body = ready['request_preview']['body']
    if action=='reassign':
        assert body['assignee']['instanceId']==NEW and body['assigneeRole']['instanceId']==ROLE
        assert 'currentAssignee' not in body
    else:
        assert body['processObject']['instanceId']==PLAN
        assert [r['ActivityId'] for r in ctx['siblings']]==[TASK,SECOND]
        assert [(r['processObject']['instanceId'],r['sequence']) for r in body['serviceDetails']]==[
            (SECOND,10),(TASK,20)]
    assert execute(ready)['state']=='unknown'
    assert 'error' in execute(ready)
    assert process['posts']==[(x.SERVICES[action][0],body)]
    proof = result(plans.inspect_quality_transaction(ready['plan_id'],ready['plan_digest']))
    assert not proof['verified_success'] and not proof['retry_allowed'],proof


@pytest.mark.parametrize('action,state,params',[
    ('reassign',dict(denied=True),{}),('reassign',dict(allowed=False),{}),
    ('reassign',dict(mask=8),{}),('reassign',dict(reply=dict(CurrentRole=dict(InstanceId=OTHER))),{}),
    ('reassign',{},dict(new_assignee_name='Wrong')),('reassign',{},dict(new_assignee_id=OWNER)),
    ('reassign',{},dict(ordered_activity_ids=[TASK,SECOND])),
    ('reorder',dict(mask=16),{}),('reorder',dict(deps=[{}]),{}),
    ('reorder',dict(reply=dict(ServiceDetails=[])),{}),('reorder',{},dict(activity_plan_id=OTHER)),
    ('reorder',{},dict(ordered_activity_ids=[TASK,SECOND])),
    ('reorder',{},dict(ordered_activity_ids=[SECOND,SECOND])),
    ('reorder',{},dict(ordered_activity_ids=[SECOND])),
    ('reorder',{},dict(ordered_activity_ids=[OTHER,TASK]))])
def test_reject(process,action,state,params):
    process.update(state)
    assert 'plan_id' not in prepare(action,**params)
    assert not process['posts']


@pytest.mark.parametrize('patch',[dict(ParentId=OTHER),dict(Stage=45),dict(IsFrozen=True),
    dict(Sequence=10),dict(AutoStart=True),dict(CDOTypeId=7870),dict(AssigneeId=NEW)])
def test_sibling(process,patch):
    process['items'][1].update(patch)
    assert 'plan_id' not in prepare('reorder')


@pytest.mark.parametrize('action',ARGS)
def test_stale(process,action):
    ready = prepare(action)
    process['denied'] = True
    process['items'][1]['ChangeCount'] = 2
    assert 'error' in execute(ready) and not process['posts']


@pytest.mark.parametrize('action,field',[('reassign','assignee'),('reorder','serviceDetails')])
def test_contract_change(process,action,field,monkeypatch):
    service = x.SERVICES[action][0]
    monkeypatch.setitem(DOC[service][service]['properties'][field],'readOnly',True)
    assert 'plan_id' not in prepare(action)
    assert not process['posts']


def test_draft(env,monkeypatch):
    env['entries'][0]['ResponseSetId'] = PLAN
    async def options(self,entity,key,params):
        assert entity=='ResponseSets' and key==PLAN
        return dict(InstanceID=PLAN,Responses=[dict(InstanceID=SECOND)])
    monkeypatch.setattr(shopfloor_tasks.ReadContext,'get',options)
    answer = dict(entry_id=ENTRY,response_item_id=SECOND,comment='Reviewed')
    args = dict(event_instance_id=EVENT,draft_checklist_id=CHECKLIST)
    data = read(**args,draft_answers=[answer])
    assert data['complete'],data
    check = data['checklist_context']['draft_check']
    assert check['valid'] and not check['submitted'] and not check['execution_ready']
    assert 'executeChecklist' not in DOC['UpdateEventChecklist']['UpdateEventChecklist']['properties']
    for invalid in ([answer,answer],[dict(answer,comment=None)],[dict(answer,response_item_id=OTHER)]):
        assert not read(**args,draft_answers=invalid)['complete']
    assert not read(event_instance_id=EVENT,draft_checklist_id=OTHER,draft_answers=[answer])['complete']


def test_routes():
    tools = asyncio.run(register_tools())
    for prompt in ('流程任务改派','流程对象排序','事件检查表草稿'):
        names = {item['function']['name'] for item in select_tools(tools,[dict(role='user',content=prompt)])}
        assert {'prepare_quality_process_object','get_quality_event_closure_context'}<=names
