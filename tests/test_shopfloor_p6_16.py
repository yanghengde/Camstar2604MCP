import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agent.llm_client import register_tools
from agent.tool_routing import select_tools
from scripts.component_issue_fault_harness import echo
from scripts.audit_shopfloor_swagger import PART_LIFECYCLE, FULFILMENT
from tests.test_repair_jobs import RID, ORDER, key, run
from tests.test_shopfloor_p6_14 import env, MAT
from tools import part_lifecycle as parts, resource_operations as r, resource_execution as plans, get_tool_func

DOC = json.loads((Path(__file__).parents[1]/'docs/shopfloor-p6-16-contract.json').read_bytes())
PID, FID, SID = key(30),key(12),key(32)


def prepare(action,**overrides):
    args = dict(part_name='Filter-01',material_name='Filter',material_revision='A',quantity=3)
    if action=='create':
        args['factory_name']='Plant'
    else:
        args['part_id']=PID
    if action in parts.FULFIL:
        args.update(request_order_name='PR1',request_order_id=ORDER)
        return run(r.prepare_resource_part_request(action,'Press',RID,**(args|overrides)))
    if action=='scrap':
        args.update(comments='damaged',quantity=1)
    if action=='setup':
        args['quantity']=4
    return run(r.prepare_part_lifecycle(action,**(args|overrides)))


def ready(action):
    plan = prepare(action)
    assert plan.get('state')=='ready',plan
    return plan['plan_id'],plan['plan_digest']


@pytest.fixture
def stock(env,monkeypatch):
    env['line'].update(AssignPartQty=3)
    status = dict(ResourceId=PID,ProductionStatusId=SID,ProductId=MAT,FactoryId=FID,PartQty=3,ChangeCount=1,
                  PartDecommissioned=False,PartExpiryDate=None,InProcess=False,Availability=1,
                  PhysicalLocationId=None,PhysicalPositionId=None)
    env.update(stock=status,links=[],exists=True,detail={})
    old_resolve,old_operational,old_query = r.ReadContext.resolve,r.operational,r.query_rows
    async def resolve(self,entity,*a,**kw):
        if entity=='Parts':
            return dict(Name='Filter-01',InstanceID=PID,IsFrozen=False)
        if entity=='Factories':
            return dict(Name='Plant',InstanceID=FID,IsFrozen=False)
        return await old_resolve(entity,*a,**kw)
    async def operational(obj):
        if obj['InstanceID']!=PID:
            return await old_operational(obj)
        return dict(ResourceId=PID,IsFrozen=False,ChildCount=0,ProductionStatusId=SID,ProductId=MAT,
                    StatusChangeCount=status['ChangeCount'],MfgOrderId=None,ActiveMfgOrderId=None)
    async def query(sql):
        if 'WHERE ResourceName=' in sql:
            return [dict(ResourceId=PID,ResourceName='Filter-01')] if env['exists'] else []
        if 'JOIN ProductionStatus' in sql:return [status.copy()]
        if 'LEFT JOIN A_PartRequestOrder' in sql:
            return env.get('reservations',[])
        if 'FROM A_ResourcePart ' in sql:return list(env['links'])
        if 'FROM A_PartTxnHistoryDetail ' in sql:return [env['detail'].copy()]
        if 'FROM ResourceStatusHistory ' in sql:return [env['history'].copy()]
        return await old_query(sql)
    async def contract(service):
        return DOC[service][service],DOC[service]
    async def preview(method,path,body,params,**kwargs):
        assert params['execute']=='false'
        data = dict(RequestStatus=env['order']['RequestStatus'],RequestStatusExpected='Initial,Issued',
                    RequestOrderParts=[],Job=None,JobOrder=None,EmailGroup=None,DataCollectionDef=None,
                    ProcessESignatures=True,AdditionalESigReqs=[],ESigRequirement=None,RequestOrder=None,ServiceDetails=[])
        return json.dumps(data|echo(body)|env['preview'])
    async def submit(method,url,json,**kw):
        assert kw['params']=={'execute':'true'}
        service=url.split('/')[-1]
        env['writes'].append(service)
        common=dict(HistoryId=key(40),HistoryMainlineId=key(41),TxnId=key(42))
        fulfil = service in parts.FULFIL.values()
        env['header'].update(common,ResourceId=RID if fulfil else PID,TxnTypeName=service,TxnServiceName=service,
                             Comments=json['comments'],ReversalStatus=1,TxnParentTypeName=None)
        hist=env['history']
        hist.update(common,PartTxnHistoryId=key(43),JobId=None,PartDecommissioned=False,RequireAcknowledgeEmail=False,
                    RequestOrderId=None,ScrapQty=0)
        if fulfil:
            order=env['order']
            done=service=='PartRequestComplete'
            new='Closed' if done else 'Issued'
            integration=key(46 if done else 45)
            hist.update(RequestOrderId=ORDER,RequestOrderName='PR1',RequestType=1,RequestStatus=new,
                        FromRequestStatus=order['RequestStatus'],IntegrationTxnId=integration,IsDone=done)
            order.update(RequestStatus=new,LastIntegrationTxnId=integration,IsDone=done,ChangeCount=order['ChangeCount']+1)
            if not done:
                assert json['serviceDetails'][0]['part']['instanceId']==PID and not json['autoComplete']
                line=dict(PartId=PID,MaterialPartId=MAT,PartQty=3,IsFrozen=False,ChangeCount=1)
                env['parts'].append(dict(line,PartRequestOrderId=ORDER,PartRequestOrderPartId=key(47)))
                env['links'].append(dict(line,ResourceId=RID))
                env['detail'].update(common,**line,PartTxnHistoryDetailId=key(48),PartTxnHistoryId=key(43))
        elif service=='PartCreate':
            assert json['partDetails']['name']=='Filter-01'
            env['exists']=True
        elif service=='PartSetup':
            hist.update(ResourceStatusHistoryId=key(51),OldPartQty=3,PartQty=4,ProductId=MAT,OldProductId=MAT)
            status.update(PartQty=json['partQty'],ChangeCount=2)
        else:
            hist.update(ScrapQty=json['scrapQty'])
            status.update(PartQty=3-json['scrapQty'],ChangeCount=2)
        return SimpleNamespace(status_code=200,text='{}',json=lambda:{})
    monkeypatch.setattr(r.ReadContext,'resolve',resolve)
    monkeypatch.setattr(r,'operational',operational)
    monkeypatch.setattr(r,'query_rows',query)
    monkeypatch.setattr(r,'request',preview)
    monkeypatch.setattr(parts,'native_contract',contract)
    monkeypatch.setattr(plans,'get_client',lambda:SimpleNamespace(request=submit))
    return env


def cycle(action):
    pair=ready(action)
    assert 'Filter-01' in plans.confirmation_summary(*pair)
    assert run(plans.execute_resource_change(*pair))['state']=='unknown'
    assert not run(plans.execute_resource_change(*pair))['submitted']
    result=run(plans.reconcile_resource_change(*pair))
    assert result['verified_success'] and result['part_id']==PID,result


@pytest.mark.parametrize('action',parts.SERVICES)
def test_lifecycle(stock,action):
    stock['exists']=action!='create'
    cycle(action)
    assert stock['writes']==[parts.SERVICES[action]]


def test_issue_then_complete(stock):
    assert 'error' in prepare('complete')
    cycle('issue')
    assert run(r.get_resource_part_request('Press',RID,ORDER,include_physical=True))['physical'][0]['PartId']==PID
    assert 'error' in prepare('issue')
    assert 'error' in prepare('scrap')
    cycle('complete')
    assert stock['writes']==['PartRequestIssue','PartRequestComplete']
    assert 'error' in prepare('complete')


@pytest.mark.parametrize('action,patch',[('create',{}),('scrap',dict(quantity=3)),('scrap',dict(comments=' ')),
    ('setup',dict(quantity=3)),('setup',dict(quantity=True)),('issue',dict(quantity=1)),
    ('issue',dict(request_type=2)),('issue',dict(part_id=RID)),('issue',dict(request_order_name='X'))])
def test_invalid(stock,action,patch):
    assert 'error' in prepare(action,**patch)
    assert not stock['writes']


@pytest.mark.parametrize('section,patch',[('line',dict(AssignPartQty=1)),('stock',dict(FactoryId=RID)),
    ('stock',dict(PartDecommissioned=True)),('stock',dict(ProductId=PID)),('preview',dict(RequestStatusExpected='Closed')),
    ('preview',dict(EmailGroup={'Name':'mail'})),('preview',dict(AutoComplete=True)),('preview',dict(ESigRequirement='sign'))])
def test_issue_rejected(stock,section,patch):
    stock[section].update(patch)
    assert 'error' in prepare('issue')
    assert not stock['writes']


@pytest.mark.parametrize('action',['issue','setup','scrap'])
def test_already_reserved(stock,action):
    stock['reservations']=[dict(PartRequestOrderId=key(73),PartId=PID,IsDone=False)]
    assert 'error' in prepare(action)
    assert not stock['writes']


def test_stale(stock):
    pair=ready('issue')
    stock['stock']['ChangeCount']+=1
    assert not run(plans.execute_resource_change(*pair))['submitted']
    assert not stock['writes']


@pytest.mark.parametrize('action,section,patch',[('issue','detail',dict(PartId=RID)),('issue','order',dict(IsDone=True)),
    ('scrap','header',dict(ReversalStatus=2)),('scrap','history',dict(ScrapQty=2)),('setup','stock',dict(PartQty=7))])
def test_uncertain(stock,action,section,patch):
    pair=ready(action)
    run(plans.execute_resource_change(*pair))
    stock[section].update(patch)
    assert not run(plans.reconcile_resource_change(*pair))['verified_success']
    assert not run(plans.execute_resource_change(*pair))['submitted']
    assert len(stock['writes'])==1


def test_routing():
    assert PART_LIFECYCLE=={v:k for k,v in parts.SERVICES.items()}
    assert FULFILMENT=={v:k for k,v in parts.FULFIL.items()}
    registry=asyncio.run(register_tools())
    for prompt,name in [('零件报废','prepare_part_lifecycle'),('备件领用','prepare_resource_part_request')]:
        assert callable(get_tool_func(name))
        assert name in {t['function']['name'] for t in select_tools(registry,[dict(role='user',content=prompt)])}
