import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from agent.llm_client import register_tools
from agent.tool_routing import select_tools
from tools import container_changes as c, container_auxiliary as aux, component_issue_plans
from tools import production_station as station, production_verification as verify
from tools import production_reporting as p

CID, ATTR, TX, HID, MID = [str(i)*16 for i in range(1,6)]
DOC = json.loads((Path(__file__).resolve().parents[1]/'docs/shopfloor-p6-4-contract.json').read_text())
ARGS = {'reopen':{}, 'rename':dict(new_name='New'),
        'update_attribute':dict(attribute_name='Color',expected_value='red',new_value='blue')}


def run(coro):
    return json.loads(asyncio.run(coro))


def plan(action, **kw):
    return run(aux.prepare_container_auxiliary_action(action,'Old',CID,**(ARGS[action]|kw)))


def wire(v):
    if isinstance(v,dict):
        return {k[0].upper()+k[1:]:wire(x) for k,x in v.items()}
    if isinstance(v,list):
        return [wire(x) for x in v]
    return v


@pytest.fixture
def env(monkeypatch,tmp_path):
    monkeypatch.setattr(p,'PLAN_DB',tmp_path/'plans.sqlite')
    monkeypatch.setattr(component_issue_plans,'ensure_no_unresolved_material',lambda cid:None)
    for name in ('ensure_no_unresolved_quality','ensure_no_unresolved_collection'):
        monkeypatch.setattr(p,name,lambda cid:None)
    state = dict(row=dict(ContainerId=CID,ContainerName='Old',Status=1,CDOTypeId=1040,
                    CurrentHoldCount=0,ChildCount=0,ParentContainerId=None,CarrierId=None,
                    isCarrier=False,isTrackedCarrierId=None,IssuedToContainerId=None,SamplingLotId=None,
                    ActivityWorkflowStatusId=None,InProcess=False,InRework=False,ChangeCount=1,
                    Qty=3,Qty2=0,UOMId=HID,UOM2Id=None,WorkflowStepId=TX,SpecId=MID),
                 value='red',calls=[],echo={},history=[],occupied=False)
    async def persistent(cid):
        assert cid==CID
        return state['row'].copy()
    async def schema(service):
        schemas=DOC[service]['schemas']
        return schemas[service],schemas
    async def query(sql):
        if 'FROM HistoryMainline' in sql:
            return state['history']
        assert "FROM Container WHERE ContainerName=N'New'" in sql
        return [dict(ContainerId=CID,ContainerName='New')] if state['occupied'] else []
    async def preview(method,path,body,params,**kw):
        assert method=='POST' and kw['base_url']==p.CAMSTAR_SHOPFLOOR_BASE_URL
        if path.endswith('/PerformEvent'):
            assert path=='/api/ContainerAttrMaint/PerformEvent' and body['event']=={'eventName':'GetAttributes'}
            row=dict(Name='Color',DataType=4,IsExpression=False,AttributeValue=state['value'],
                     Attribute=dict(Name='Color',InstanceId=ATTR,Parent={'InstanceId':CID}))
            return json.dumps(dict(Container=wire(body['inputData']['container']),
                                   ServiceDetails=[row | state.get('attr',{})]))
        assert params['execute']=='false'
        if state.get('race'):
            state['occupied']=True
        return json.dumps(dict(wire(body),ProcessESignatures=True,ESigRequirement=None,
                               AdditionalESigReqs=[])|state['echo'])
    async def submit(method,path,body,params,**kw):
        assert method=='POST' and params=={'execute':'true'}
        service=path.split('/')[-1]
        state['calls'].append(service)
        state['row'].update(ChangeCount=2,Status=1)
        if service=='ContainerRename':
            state['occupied']=True
            state['row']['ContainerName']='New'
        if service=='ContainerAttrMaint':
            state['value']='blue'
        state['history']=[dict(HistoryMainlineId=MID,HistoryId=HID,TxnId=TX,ContainerId=CID,
             ContainerName=state['row']['ContainerName'],TxnTypeName=service,TxnServiceName=service,
             TxnParentTypeName=None,WorkflowStepId=TX,StepPass=1,ReversalStatus=1,Comments=body['comments'])]
        return 'mock'
    for mod,name,fn in [(c,'persistent_state',persistent),(c,'native_contract',schema),(c,'request',preview),
                        (p,'query_rows',query),(p,'request',submit)]:
        monkeypatch.setattr(mod,name,fn)
    return state


@pytest.mark.parametrize('action',ARGS)
def test_single_attempt_and_evidence(env,action):
    if action=='reopen':
        env['row']['Status']=2
    prepared=plan(action)
    assert prepared.get('state')=='ready',prepared
    assert not env['calls']
    body=prepared['request']
    if action=='reopen':
        assert body['includeChildren'] is False and 'status' not in body
    if action=='rename':
        assert body['serviceDetail']==dict(container=body['container'],newName='New')
    if action=='update_attribute':
        detail=body['serviceDetails'][0]
        assert detail['attributeValue_Before']=='red' and detail['attributeValue']=='blue'
        assert detail['attribute']['instanceId']==ATTR and detail['isExpression'] is False
    ids=prepared['plan_id'],prepared['plan_digest']
    assert run(station.execute_production_station_transition(*ids))['state']=='unknown'
    assert not run(station.execute_production_station_transition(*ids))['submitted']
    assert env['calls']==[c.SERVICES[action]]
    assert run(verify.verify_production_transaction(*ids))['transaction_verified']


@pytest.mark.parametrize('change',[dict(ChildCount=1),dict(CurrentHoldCount=1),dict(InProcess=True),
                                  dict(Status=3),dict(SamplingLotId=TX),dict(ContainerName='Other')])
def test_wrong_scope(env,change):
    env['row'].update(change)
    assert not plan('rename')['executable']


@pytest.mark.parametrize('attr',[{'IsExpression':True},{'DataType':1},{'AttributeValue':'changed'},
                                 {'Attribute':{'InstanceId':ATTR,'Parent':{'InstanceId':TX},'Name':'Color'}}])
def test_bad_attribute(env,attr):
    env['attr']=attr
    assert not plan('update_attribute')['executable']


def test_rejections(env):
    assert not plan('reopen')['executable']
    assert not plan('rename',new_name='old')['executable']
    assert not plan('rename',attribute_name='extra')['executable']
    env['echo']={'AdditionalESigReqs':[{}]}
    assert not plan('rename')['executable']
    env.update(echo={},race=True)
    assert not plan('rename')['executable']
    assert not env['calls']


def test_changed_before_execution(env):
    ready=plan('update_attribute')
    env['value']='changed'
    result=run(station.execute_production_station_transition(ready['plan_id'],ready['plan_digest']))
    assert not result['submitted'] and not env['calls']


def test_current_value_is_scoped(env,monkeypatch):
    monkeypatch.setattr(p,'container_state',AsyncMock(return_value=({},CID)))
    def read(**args):
        return run(aux.get_container_auxiliary_history('Old','current_attribute',CID,**args))
    assert 'error' in read()
    assert read(attribute_name='Color')['rows'][0]['value']=='red'
    assert 'error' in read(attribute_name='Other')
    assert not env['calls']


def test_unknown_keeps_claim(env):
    ready=plan('rename')
    ids=ready['plan_id'],ready['plan_digest']
    run(station.execute_production_station_transition(*ids))
    env['history'][0]['Comments']='other'
    assert not run(verify.verify_production_transaction(*ids))['transaction_verified']
    assert run(p.get_container_throughput_plan(ready['plan_id']))['state']=='unknown'


def test_routing():
    tools=asyncio.run(register_tools())
    for prompt in ['重开容器','容器改名','修改容器属性']:
        found=select_tools(tools,[dict(role='user',content=prompt)])
        assert 'prepare_container_auxiliary_action' in {t['function']['name'] for t in found}
    assert DOC['ContainerAttrMaint']['GetAttributes']
    assert not {'serviceDetail','serviceDetails','attributeValue'} & set(DOC['ChgContainerAttribute']['root_fields'])
