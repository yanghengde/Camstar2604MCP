import asyncio
import json
from pathlib import Path

import pytest

from tests.test_shopfloor_p6_19 import (flow,site,data_env,draft_env,submission_env,update_env,triage_env,
    EVENT,OTHER,TASK,result,execute,plans,x)
from tools import quality_lifecycle_extensions as life

DOC = json.loads((Path(__file__).parents[1]/'docs/shopfloor-p6-20-contract.json').read_text())
DATA,LOT,ASSIGN,CODE = (str(i)*16 for i in range(1,5))
ARGS = dict(submit_activity={},investigate=dict(failure_mode='Code',finding='Observed'),
            disposition=dict(disposition_name='Code',assignment_id=ASSIGN,event_lot_id=LOT,quantity=5,conforming=2),
            reprocess={},risk=dict(severity=2,occurrence=3,detection=4,rpn=24))


@pytest.fixture
def activity(flow,monkeypatch):
    s = flow
    sql0,load0,risk0,asset0 = x.q.sql_rows,x.request,life.request,x.triage.asset
    s.update(mask=2082,stage=45,reply={},qty="5.000")

    async def schema(service):
        return DOC[service][service],DOC[service]

    async def asset(kind,**kw):
        if kind in ('failure_mode','disposition'):
            return dict(entity='FailureModes' if kind=='failure_mode' else 'Dispositions',
                        Name='Code',InstanceID=CODE,ChangeCount=1)
        return await asset0(kind,**kw)

    async def sql(query,limit):
        if 'FROM ActivityNewProcessObjects ' in query or 'FROM ActivityEventFailures ' in query:
            return []
        if 'FROM FailureData ' in query:
            return s.get('prior',[])
        if 'FROM EventDisposition ' in query or 'FROM DispositionData WHERE EventLotId=' in query:
            return s.get('other_assignments',[])
        if 'FROM DispositionData ' in query:
            if s['action']!='disposition':
                return []
            return [dict(DispositionDataId=ASSIGN,ParentId=TASK,EventLotId=LOT,CDOTypeId=7799,
                         QuantityAssigned=s['qty'],QuantityDispositioned=0,QuantityConforming=0,IsFrozen=False,ChangeCount=1)]
        if 'FROM EventLot l JOIN' in query:
            return [dict(EventId=s.get('parent',EVENT),EventDataId=DATA,EventLotId=LOT,CDOTypeId=8085,
                         IsContainer=False,ContainerId=None,PlaceOnHold=False,Qty=5,ChangeCount=1,DataVersion=2)]
        if 'SELECT TOP 1 DispositionId,' in query:
            return [dict(DispositionId=CODE,DisplayConformingQuantity=True,ReconcileQuantity=True)]
        if 'RiskAssessmentId FROM Event ' in query:
            return [dict(RiskAssessmentId=s.get('risk_id'))]
        if 'FROM RiskAssessment ' in query:
            return []
        return await sql0(query,limit)

    async def load(method,path,**kw):
        if s['action']=='risk':
            d = json.loads(await risk0(method,path,**kw))
            d.update(Severity=None,Occurrence=None,Detection=None,RPN=None,RiskAssessmentNotRequired=False)
        else:
            d = json.loads(await load0(method,path,**kw))
            d.update(Activity=dict(InstanceId=TASK),CompletionComments=None,Submit=False,Failures=[],ServiceDetails=[])
            if s['action']=='disposition':
                d.update(Disposition=dict(InstanceId=CODE,Name='Code'),ServiceDetails=[dict(
                    DispositionData=dict(InstanceId=ASSIGN),EventLot=dict(InstanceId=LOT),
                    QuantityAssigned=5,QuantityConforming=0,QuantityDispositioned=0)])
        d.update(s['reply'])
        return json.dumps(d)

    monkeypatch.setattr(x.q,'sql_rows',sql)
    monkeypatch.setattr(x.triage,'asset',asset)
    for module in (x,life):
        monkeypatch.setattr(module,'request',load)
        monkeypatch.setattr(module,'native_contract',schema)
    return s


def prepare(s,action,**kw):
    s['action'] = action
    params = ARGS[action]|kw
    if action=='risk':
        s['event']['ProcessModelId'] = None
        return result(life.prepare_quality_lifecycle_action('risk','E',EVENT,'Org','Reviewed',**params))
    s['changes']['CDOTypeId'] = dict(investigate=7870,disposition=7800).get(action,7694)
    if action=='disposition':
        s['extra']['EventDataId'] = DATA
    if action=='reprocess':
        s['stage'] = 50
    return result(x.prepare_quality_process_object(action,'E',EVENT,'Org',TASK,'Activity',s['stage'],'Reviewed',**params))


@pytest.mark.parametrize('action',ARGS)
def test_cycle(activity,action):
    ready = prepare(activity,action)
    assert ready.get('state')=='ready' and ready['confirmation_required'],ready
    body = ready['request_preview']['body']
    service = (life if action=='risk' else x).SERVICES[action][0]
    if action in x.COMPLETIONS:
        assert body['submit'] is True and body['completionComments']=='Reviewed'
    if action=='investigate':
        assert 'serviceDetails' not in body and body['failures'][0]['failureMode']['instanceId']==CODE
    if action=='disposition':
        assert body['serviceDetails'][0]['quantityDispositioned']==5
    if action=='risk':
        assert body['rpn']==24 and body['riskAssessmentNotRequired'] is False
    assert execute(ready)['state']=='unknown'
    assert 'error' in execute(ready) and activity['posts']==[(service,body)]
    proof = result(plans.inspect_quality_transaction(ready['plan_id'],ready['plan_digest']))
    assert not proof['retry_allowed'] and not proof['verified_success']


@pytest.mark.parametrize('action,state,args',[
    ('submit_activity',dict(reply=dict(Activity=dict(InstanceId=OTHER))),{}),
    ('submit_activity',{},dict(finding='Unexpected')),
    ('investigate',dict(prior=[{}]),{}),('investigate',dict(reply=dict(Failures=[{}])),{}),
    ('investigate',{},dict(finding=' ')),('reprocess',dict(mask=32),{}),
    ('disposition',dict(other_assignments=[{}]),{}),('disposition',dict(qty='5.01'),{}),
    ('disposition',dict(qty=4),{}),('disposition',dict(parent=OTHER),{}),
    ('disposition',{},dict(conforming=6)),('disposition',{},dict(assignment_id=OTHER)),
    ('disposition',dict(reply=dict(ServiceDetails=[])),{}),
    ('risk',{},dict(rpn=25)),('risk',{},dict(severity=True)),
    ('risk',dict(reply=dict(RiskAssessmentNotRequired=True)),{}),('risk',dict(risk_id=OTHER),{})])
def test_reject(activity,action,state,args):
    activity.update(state)
    assert 'plan_id' not in prepare(activity,action,**args)
    assert not activity['posts']


def test_drift(activity):
    ready = prepare(activity,'disposition')
    activity['qty'] = 4
    assert 'error' in execute(ready) and not activity['posts']


@pytest.mark.parametrize('action,base',[('investigate',8030),('disposition',8030),('risk',8157)])
def test_base_signature(activity,action,base):
    activity['roots']['Organizations']['QualityESigTxns'] = [base]
    assert 'plan_id' not in prepare(activity,action)
    assert not activity['posts']


def test_routes():
    from agent.llm_client import register_tools
    from agent.tool_routing import select_tools
    tools = asyncio.run(register_tools())
    for prompt in ('质量活动调查','风险评估','CompleteActivityDisposition','ReprocessActivity'):
        names = {item['function']['name'] for item in select_tools(tools,[dict(role='user',content=prompt)])}
        assert {'prepare_quality_process_object','prepare_quality_lifecycle_action'}<=names
