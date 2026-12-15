import asyncio
import json
from pathlib import Path

import pytest

from tests.test_shopfloor_p6_11 import (site,data_env,draft_env,submission_env,update_env,triage_env,
    EVENT,OTHER,ORG,ROLE,OWNER,PRIORITY,echo,TOKEN,result,execute)
from tools import quality_process_objects as x, quality_plans as plans

DOC = json.loads((Path(__file__).parents[1]/'docs/shopfloor-p6-19-contract.json').read_text())
TASK = 'a'*16


@pytest.fixture
def flow(site,monkeypatch):
    s = site
    s['event'].update(ProcessModelId=OTHER,Category=1)
    s.update(stage=20,mask=511,changes={})
    ids = [TASK,'b'*16,'c'*16,OTHER,EVENT]
    old = x.q.sql_rows

    async def sql(query,limit):
        if 'FROM QualityCrossReference ' in query:
            return []
        if 'WHERE ProcessObjectId=' in query:
            return s['history']
        for i,(table,kind,typ) in enumerate(x.CHAIN):
            if f'FROM {table} WHERE' in query:
                row = {kind+'Id':ids[i],kind+'Name':kind}
                row.update(ParentId=ids[i+1],CDOTypeId=typ,Stage=45,ChangeCount=1,
                           IsFrozen=False,AutoStart=False,AutoComplete=False)
                if not i:
                    row.update(dict.fromkeys(x.EXTRA.split(',')))
                    row.update(AssigneeId=OWNER,AssigneeRoleId=ROLE,Designated=False,
                               IsRequired=False,AutoExecute=False,Stage=s['stage'])
                    row.update(s['changes'])
                return [row]
        return await old(query,limit)

    async def schema(service):
        return DOC[service][service],DOC[service]

    monkeypatch.setattr(x,'native_contract',schema)
    monkeypatch.setattr(x.q,'sql_rows',sql)
    async def load(method,path,**kw):
        assert path.endswith('/PerformEvent') and path.split('/')[2] in x.NAMES
        d=echo(kw['body']['inputData'])
        assert kw['body']['event']=={'eventName':'Load'} and kw['bound_headers']['Authorization']==TOKEN
        d.update(AvailableActions=s['mask'],Employee={'InstanceId':OWNER},User={'InstanceId':OWNER},
            IgnoreProcessModel=False,ProcessESignatures=True,ESigRequirement=None,AdditionalESigReqs=[],
            QualityESigDetail=None,ESigDetails=[],ParametricData=None,DataCollectionDef=None,
            ApprovalRequired=s['approval'],ApprovalSheetMap=None,ApprovalSheetTemplate=None,ApprovalSheetStatus=None,
            RegulatoryReportDetails=s['report_list'])
        d['QualityObjectDetail']=dict(Category=s['event']['Category'],Status=1,Organization={'InstanceId':ORG},
            Owner={'InstanceId':OWNER},Role={'InstanceId':ROLE},PriorityLevel={'InstanceId':PRIORITY},
            ProcessModel={"InstanceId":OTHER},TriageComplete=True,IsCARRequiredToClose=False,UserHasRole=True,UserIsOwner=True,
            IsApprovalRequired=False,CompletionApprovalSheet=None,CompletionApprovalStatus=None,EntryForApproval=None)
        d.update(ProcessObjectDetails={'InstanceId':s.get('echo_id',TASK)},ApprovalSheetDetails=[])
        return json.dumps(d)
    monkeypatch.setattr(x,'request',load)
    return s


def prepare(action,stage):
    return result(x.prepare_quality_process_object(action,'E',EVENT,'Org',TASK,'Activity',stage,'Reviewed'))


@pytest.mark.parametrize('action,stage',[('open',50),('designate',20),('route',20),('complete',45),('void',20)])
def test_cycle(flow,action,stage):
    flow['mask'] = dict(open=64,designate=4,route=8,complete=32,void=128)[action]
    flow['stage'] = stage
    ready = prepare(action,stage)
    assert ready.get('state')=='ready' and ready['confirmation_required'],ready
    body = ready['request_preview']['body']
    assert body['processObject']==dict(instanceId=TASK,name='Activity')
    if action=='complete':
        assert body['completionComments']=='Reviewed'
    if action=='route':
        assert body['assignee']['instanceId']==OWNER
    assert execute(ready)['state']=='unknown'
    assert 'error' in execute(ready)
    assert flow['posts']==[(x.SERVICES[action][0],body)]
    check = result(plans.inspect_quality_transaction(ready['plan_id'],ready['plan_digest']))
    assert check['history_candidates']==[] and not check['retry_allowed']


def test_modify_evidence(flow,monkeypatch):
    from tools import quality_contract_evidence
    from unittest.mock import AsyncMock
    check = AsyncMock(return_value={'write_supported':False})
    monkeypatch.setattr(quality_contract_evidence,'evidence',check)
    context = result(x.get_quality_process_object_context('modify','E',EVENT,'Org',TASK,include_contract_evidence=True))
    assert not context['contract_evidence']['write_supported'] and not context['submitted']
    check.assert_awaited_once_with('ModifyProcessObject')


def test_modify_read_only(flow):
    context = result(x.get_quality_process_object_context('modify','E',EVENT,'Org',TASK))
    assert not context['write_supported']
    assert 'plan_id' not in prepare('modify',20)


@pytest.mark.parametrize('change',[dict(mask=4),dict(mask=134217736),dict(echo_id=OTHER),
    dict(changes=dict(IsFrozen=True)),dict(changes=dict(ParentId=OTHER)),dict(stage=45),
    dict(changes=dict(ChecklistId=OTHER)),dict(changes=dict(AssigneeId=OTHER)),dict(notify=True)])
def test_invalid(flow,change):
    flow.update(change)
    assert 'plan_id' not in prepare('route',20)
    assert not flow['posts']


def test_role_drift(flow):
    ready = prepare('route',20)
    flow['changes']['AssigneeRoleId'] = OTHER
    assert 'error' in execute(ready)
    assert not flow['posts']


@pytest.mark.parametrize('action,changes',[('void',dict(IsRequired=True)),('designate',dict(Designated=True)),
    ('route',dict(AutoExecute=True)),('route',dict(AutoComplete=True))])
def test_restricted_actions(flow,action,changes):
    flow['changes'] = changes
    assert 'plan_id' not in prepare(action,20)
    assert not flow['posts']


def test_routing():
    from agent.llm_client import register_tools
    from agent.tool_routing import select_tools
    tools = asyncio.run(register_tools())
    for prompt in ('作废流程任务','重开流程对象','RouteProcessObject'):
        selected = select_tools(tools,[dict(role='user',content=prompt)])
        assert {'prepare_quality_process_object','get_quality_process_object_context'} <= {
            item['function']['name'] for item in selected}
