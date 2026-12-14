import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agent.llm_client import register_tools
from agent.tool_routing import select_tools
from scripts.audit_shopfloor_swagger import PARTS
from scripts.component_issue_fault_harness import echo
from tests.test_repair_jobs import RID, ORDER, RULE, STATUS, key, run
from tools import collection_submission, get_tool_func, part_requests as parts
from tools import resource_execution as plans, resource_operations as r

DOC = json.loads((Path(__file__).parents[1]/'docs/shopfloor-p6-14-contract.json').read_bytes())
MAT = key(15)


def prepare(action='acknowledge', **overrides):
    args = dict(request_order_name='PR1',request_order_id=ORDER)
    if action=='create':
        args = dict(request_type=1,numbering_rule_name='Rule')
    if action in ('create','update','assign'):
        args.update(material_name='Filter',material_revision='A',quantity=2)
    if action=='cancel':
        args.update(comments='No longer needed')
    return run(r.prepare_resource_part_request(action,'Press',RID,**(args|overrides)))


@pytest.fixture
def env(monkeypatch,tmp_path):
    monkeypatch.setattr(plans,'PLAN_DB',tmp_path/'res.db')
    monkeypatch.setattr(collection_submission,'PLAN_DB',tmp_path/'col.db')
    monkeypatch.setattr(r,'read_resource',AsyncMock(return_value=dict(InstanceID=RID,Name='Press',IsFrozen=False)))
    monkeypatch.setattr(r,'operational',AsyncMock(return_value=dict(ResourceId=RID,ProductionStatusId=STATUS,
                                                                  IsFrozen=False,ChildCount=0)))
    objects = dict(Products=dict(Name='Filter',InstanceID=MAT,Revision='A',Status=1,IsFrozen=False),
                   NumberingRules=dict(Name='Rule',InstanceID=RULE,IsFrozen=False))
    monkeypatch.setattr(r.ReadContext,'resolve',AsyncMock(side_effect=lambda g,*a,**k:objects[g]))
    order = dict(PartRequestOrderName='PR1',PartRequestOrderId=ORDER,ResourceId=RID,RequestStatus='Initial',
                 RequestType='1',JobId=None,IsFrozen=False,IsDone=False,ChangeCount=1,
                 RequireAcknowledgeEmail=False,LastIntegrationTxnId=key(10))
    line = dict(PartRequestOrderMaterialPartId=key(11),PartRequestOrderId=ORDER,MaterialPartId=MAT,
                RequestPartQty=3,AssignPartQty=0,ChangeCount=1,IsFrozen=False)
    factory = dict(ResourceId=RID,FactoryId=key(12),ChangeCount=1,PartRequestEmailGroupId=None)
    history, header = {}, {}
    state = dict(order=order,line=line,history=history,header=header,writes=[],preview={},factory=factory,parts=[])
    async def query(sql):
        for table, row in [('ResourceDef',factory),('A_PartRequestOrder',order),
                           ('A_PartRequestOrderMaterialPart',line),('A_PartTxnHistory',history)]:
            if 'FROM '+table+' ' in sql:
                return [row.copy()]
        assert 'FROM A_PartRequestOrderPart ' in sql
        return state['parts']
    async def contract(service):
        return DOC[service][service],DOC[service]
    async def preview(method,path,body,params,**kwargs):
        assert params['execute']=='false' and path.startswith('/api/PartRequest')
        data = dict(RequestStatus='Initial',RequestStatusExpected='Initial, Ready',ServiceDetails=[],
                    RequestOrderParts=[],Job=None,JobOrder=None,EmailGroup=None,DataCollectionDef=None,
                    ProcessESignatures=True,AdditionalESigReqs=[],ESigRequirement=None)
        return json.dumps(data|echo(body)|state['preview'])
    async def submit(method,url,json,**kwargs):
        service = url.split('/')[-1]
        assert method=='POST' and kwargs['params']=={'execute':'true'}
        state['writes'].append(service)
        detail = json.get('serviceDetails',[{}])[0]
        line.update(ChangeCount=2,RequestPartQty=detail.get('requestPartQty',3),AssignPartQty=detail.get('assignPartQty',0))
        order.update(RequestStatus='Next',ChangeCount=2,LastIntegrationTxnId=key(16))
        common = dict(HistoryId=key(17),HistoryMainlineId=key(18),TxnId=key(19))
        header.update(common,ResourceId=RID,Comments=json['comments'],TxnServiceName=service,
                      TxnTypeName=service,ReversalStatus=1)
        history.update(common,PartTxnHistoryId=key(20),IntegrationTxnId=key(16),RequestOrderId=ORDER,
                       RequestOrderName='PR1',RequestStatus='Next',RequestType=1,JobId=None,
                       FromRequestStatus=None if service=='PartRequest' else 'Initial',
                       IsDone=False,RequireAcknowledgeEmail=False)
        return SimpleNamespace(status_code=200,text='{}',json=lambda:{})
    monkeypatch.setattr(r,'query_rows',query)
    monkeypatch.setattr(r,'history_headers',AsyncMock(return_value=[header]))
    monkeypatch.setattr(parts,'native_contract',contract)
    monkeypatch.setattr(r,'request',preview)
    monkeypatch.setattr(plans,'get_client',lambda:SimpleNamespace(request=submit))
    return state


def ids(action):
    plan = prepare(action)
    assert plan.get('state')=='ready',plan
    body = plan['request_preview']['body']
    assert body['autoComplete'] is False and body['requireAcknowledgeEmail'] is False
    return plan['plan_id'],plan['plan_digest']


@pytest.mark.parametrize('action',parts.SERVICES)
def test_cycle(env,action):
    pair = ids(action)
    assert 'Press' in plans.confirmation_summary(*pair)
    assert run(plans.execute_resource_change(*pair))['state']=='unknown'
    assert not run(plans.execute_resource_change(*pair))['submitted']
    result = run(plans.reconcile_resource_change(*pair))
    assert result.get('verified_success') and result['request_order_id']==ORDER,result
    assert env['writes']==[parts.SERVICES[action]]
    assert run(r.get_resource_part_request('Press',RID,ORDER))['complete']


@pytest.mark.parametrize('action,params',[
    ('create',dict(request_type=None)),('create',dict(request_order_id=ORDER)),
    ('update',dict(quantity=3)),('update',dict(quantity=True)),('assign',dict(quantity=4)),
    ('acknowledge',dict(quantity=1)),('cancel',dict(comments=' ')),('cancel_acknowledge',dict(request_order_name='X'))])
def test_input(env,action,params):
    assert 'error' in prepare(action,**params)
    assert not env['writes']


@pytest.mark.parametrize('patch',[dict(AutoComplete=True),dict(EmailGroup=dict(Name='mail')),
    dict(RequireAcknowledgeEmail=True),dict(RequestStatusExpected='Ready'),dict(RequestStatus='Changed'),
    dict(ESigRequirement={'Name':'sign'}),dict(RequestOrderParts=[{}]),dict(Job={'Name':'job'})])
def test_preview(env,patch):
    env['preview']=patch
    assert 'error' in prepare('assign')
    assert not env['writes']


@pytest.mark.parametrize('key,patch',[('order',dict(ResourceId=MAT)),('order',dict(IsDone=True)),
    ('order',dict(JobId=MAT)),('order',dict(RequireAcknowledgeEmail=True)),('line',dict(AssignPartQty=1)),
    ('line',dict(MaterialPartId=RID)),('factory',dict(PartRequestEmailGroupId=MAT))])
def test_scope(env,key,patch):
    env[key].update(patch)
    assert 'error' in prepare('update')


def test_stale(env):
    pair=ids('update')
    env['line']['ChangeCount']+=1
    assert not run(plans.execute_resource_change(*pair))['submitted']
    assert not env['writes']


@pytest.mark.parametrize('key,patch',[('header',dict(ReversalStatus=2)),('history',dict(FromRequestStatus='Other')),
    ('order',dict(LastIntegrationTxnId=RID)),('line',dict(AssignPartQty=0)),('line',dict(ChangeCount=1)),('history',dict(RequestOrderId=RID))])
def test_uncertain(env,key,patch):
    pair=ids('assign')
    run(plans.execute_resource_change(*pair))
    env[key].update(patch)
    assert not run(plans.reconcile_resource_change(*pair))['verified_success']
    assert 'error' in prepare('create')
    assert len(env['writes'])==1


def test_routing():
    assert PARTS=={v:k for k,v in parts.SERVICES.items()}
    registry=asyncio.run(register_tools())
    for name,prompt in [('prepare_resource_part_request','准备零件申请'),('get_resource_part_request','查询维修备件申请')]:
        assert get_tool_func(name) is getattr(r,name)
        assert name in {t['function']['name'] for t in select_tools(registry,[dict(role='user',content=prompt)])}


def test_order_changes_during_preview(env,monkeypatch):
    original = r.guarded_preview
    async def change(*args, **kwargs):
        reply = await original(*args,**kwargs)
        env['order']['ChangeCount'] += 1
        return reply
    monkeypatch.setattr(r,'guarded_preview',change)
    assert 'error' in prepare('update')
    assert not env['writes']


def test_associated_physical_part(env):
    env['parts'].append(dict(PartRequestOrderPartId=RID))
    assert not run(r.get_resource_part_request('Press',RID,ORDER))['complete']
    assert 'error' in prepare('cancel')


def test_assignment_preview_quantity(env):
    env['preview']['ServiceDetails']=[dict(AssignPartQty=3,MaterialPart=dict(
        Name='Filter',Revision='A',InstanceId=MAT,UseROR=False))]
    assert 'error' in prepare('assign')
