import asyncio
import json
from pathlib import Path

import pytest

from agent.llm_client import register_tools
from agent.tool_routing import select_tools
from scripts.component_issue_fault_harness import echo
from tools import shopfloor_relocation as r, production_reporting as p, component_issue_plans
from tools import production_station as station, production_verification as verification, get_tool_func

DOC=json.loads((Path(__file__).resolve().parents[1]/'docs/shopfloor-p6-6-contract.json').read_text())
CID, STEP, DEST, FID, LOC, LV, PID, UNIT, ORDER, OWNER, REASON, RECIPE, WF, BATCH = [f'{i:016x}' for i in range(1,15)]
ROUTE=dict(workflow_name='W',workflow_revision='A',step_name='Next')
BARGS=dict(container_name='B',mfgorder_name='MO',product_name='P',product_revision='1',
           master_recipe_name='Recipe',master_recipe_revision='1',level_name='Level',uom_name='EA',
           owner_name='Owner',start_reason_name='Normal',qty=2)


def run(coro):
    return json.loads(asyncio.run(coro))


def prepare(service,**kwargs):
    if service=='BatchStart':
        return run(r.prepare_batch_start(**(BARGS|kwargs)))
    if service=='Serialize':
        return run(r.prepare_container_serialization('C',CID,'Level',kwargs.get('names',['S1','S2'])))
    args=dict(action={v:k for k,v in r.MOVES.items()}[service],container_name='C',
              container_instance_id=CID,factory_name='F',location_name='Bay')
    if service!='InventoryTransfer':
        args.update(ROUTE)
    if service=='TransferRework':
        args['rework_reason_name']='Bad'
    return run(r.prepare_container_relocation(**(args|kwargs)))


@pytest.fixture
def env(monkeypatch,tmp_path):
    monkeypatch.setattr(p,'PLAN_DB',tmp_path/'plans.db')
    monkeypatch.setattr(component_issue_plans,'ensure_no_unresolved_material',lambda cid:None)
    for name in ('ensure_no_unresolved_collection','ensure_no_unresolved_quality'):
        monkeypatch.setattr(p,name,lambda cid:None)
    state=dict(writes=[],names={},history=[],children=[],started=1,preview={},previews=[])
    row=dict(ContainerId=CID,ContainerName='C',Status=1,CDOTypeId=1040,ChangeCount=1,
             CurrentHoldCount=0,ChildCount=0,ParentContainerId=None,CarrierId=None,isCarrier=False,
             isTrackedCarrierId=None,IssuedToContainerId=None,SamplingLotId=None,ActivityWorkflowStatusId=None,
             InProcess=False,InRework=False,WorkflowStepId=STEP,Qty=2,Qty2=0,UOMId=UNIT,UOM2Id=None,ProductionComplete=False)
    state['row']=row
    refs={'Factories':FID,'ContainerLevels':LV,'UOMs':UNIT,'Products':PID,'Owners':OWNER,
          'MfgOrders':ORDER,'StartReasons':REASON,'MasterRecipes':RECIPE,'ReworkReasons':REASON}
    product=dict(Name='P',Revision='1',InstanceID=PID)
    async def resolve(self,entity,ref,revisioned=True):
        data=dict(ref,InstanceID=refs[entity],Status=1,AllowMove=True,IsFrozen=False)
        if entity=='MfgOrders':
            data['Product']=product
        return data
    async def get(self,entity,key,params):
        assert entity=='Factories' and key==FID
        return dict(Name='F',InstanceID=FID,Locations=[dict(Name='Bay',InstanceID=LOC)])
    monkeypatch.setattr(r.ReadContext,'resolve',resolve)
    monkeypatch.setattr(r.ReadContext,'get',get)
    async def destination(ctx,name,rev,step,sid):
        assert (name,rev,step,sid)==('W','A','Next',STEP)
        return dict(workflow=dict(name='W',revision='A',instanceId=WF,useROR=False),
                    step=dict(WorkflowStepName=step,WorkflowStepId=DEST))
    async def persistent(cid):
        assert cid==CID
        return row.copy()
    monkeypatch.setattr(r.lifecycle,'destination',destination)
    monkeypatch.setattr(r.lifecycle,'persistent_state',persistent)
    async def status(name,cid):
        return dict(Status=1,Qty=2,Product=product,UOM=dict(InstanceID=UNIT,Name='EA'),
                    ContainerLevel=dict(InstanceID=LV,Name='Level'),MfgOrder=dict(InstanceID=ORDER),
                    Owner=dict(InstanceID=OWNER),Step=dict(InstanceID=row['WorkflowStepId']),
                    Factory=dict(InstanceID=FID),Location=dict(InstanceID=LOC if state['writes'] else STEP)),cid
    monkeypatch.setattr(p,'container_state',status)
    async def sql(query):
        if 'FROM MfgOrder' in query:
            return [dict(MfgOrderId=ORDER,MfgOrderName='MO',Qty=3,QtyStarted=state['started'],
                         ProductionCompleteDateGMT=None,UOMId=UNIT)]
        if 'FROM HistoryMainline' in query:
            return state['history']
        if 'WHERE ParentContainerId' in query:
            return state['children']
        if 'WHERE ContainerName=' in query:
            return [v for k,v in state['names'].items() if "N'"+k+"'" in query]
        raise AssertionError(query)
    monkeypatch.setattr(p,'query_rows',sql)
    async def schema(service):
        schemas=DOC[service]['schemas']
        return schemas[service],schemas
    monkeypatch.setattr(r,'native_contract',schema)
    async def preview(service,body,params):
        assert service!='BatchStart' and params['execute']=='false'
        state['previews'].append(service)
        return dict(echo(body),ProcessESignatures=True,ESigRequirement=None,AdditionalESigReqs=[])|state['preview']
    monkeypatch.setattr(r,'native',preview)
    async def request(method,path,body,params,**kw):
        assert method=='POST' and params=={'execute':'true'} and not kw.get('retry_read_only')
        service=path.split('/')[-1]
        state['writes'].append(service)
        row['ChangeCount']+=1
        if service=='BatchStart':
            state['names']['B']=dict(ContainerName='B',ContainerId=BATCH)
        elif service=='Serialize':
            row['ChildCount']=2
            state['children']=[dict(ContainerName=n,ContainerId=f'{i:016x}',Status=1,Qty=1,UOMId=UNIT,ParentContainerId=CID)
                               for i,n in enumerate(['S1','S2'],20)]
        elif service!='InventoryTransfer':
            row.update(WorkflowStepId=DEST,InRework=service=='TransferRework')
        state['history']=[dict(ContainerId=BATCH if service=='BatchStart' else CID,ContainerName='B' if service=='BatchStart' else 'C',
            HistoryId=PID,HistoryMainlineId=UNIT,TxnId=WF,TxnTypeName=service,TxnServiceName=service,TxnParentTypeName=None,
            WorkflowStepId=STEP,StepPass=1,ReversalStatus=1,Comments=body['comments'])]
        return '{}'
    monkeypatch.setattr(p,'request',request)
    return state


@pytest.mark.parametrize('service',sorted(p.RELOCATION_SERVICES))
def test_cycle(env,service):
    ready=prepare(service)
    assert ready.get('state')=='ready',ready
    body=ready['request']
    if service=='BatchStart':
        assert not env['previews'] and body['details']['autoNumber'] is False and ready['creation_count']==1
    elif service=='Serialize':
        assert ready['creation_count']==2 and body['serviceDetails'][0]['containerNames']==['S1','S2']
    else:
        assert body['moveAllQty'] and not body['close'] and body['toLocation']['parent']['instanceId']==FID
        assert ('reworkReason' in body)==(service=='TransferRework')
    ids=ready['plan_id'],ready['plan_digest']
    assert service in p.confirmation_summary(*ids)
    assert run(station.execute_production_station_transition(*ids))['state']=='unknown'
    assert not run(station.execute_production_station_transition(*ids))['submitted']
    verified=run(verification.verify_production_transaction(*ids))
    assert verified['transaction_verified'],verified
    assert env['writes']==[service]


@pytest.mark.parametrize('service,args',[
    ('BatchStart',dict(qty=3)), ('BatchStart',dict(product_revision='2')), ('BatchStart',dict(qty=True)),
    ('Serialize',dict(names=['X','x'])),('Serialize',dict(names=['X'])),
    ('TransferRework',dict(rework_reason_name=None)), ('Transfer',dict(rework_reason_name='Bad')),
    ('InventoryTransfer',ROUTE),('Transfer',dict(workflow_revision=''))])
def test_invalid(env,service,args):
    assert not prepare(service,**args)['executable'] and not env['writes']


def test_partial_serialization(env):
    plan=prepare('Serialize')
    ids=plan['plan_id'],plan['plan_digest']
    run(station.execute_production_station_transition(*ids))
    env['children'].pop()
    assert not run(verification.verify_production_transaction(*ids))['transaction_verified']
    assert not run(station.execute_production_station_transition(*ids))['submitted']


def test_changed_capacity(env):
    plan=prepare('BatchStart')
    env['started']=2
    assert not run(station.execute_production_station_transition(plan['plan_id'],plan['plan_digest']))['submitted']
    assert not env['writes']


def test_conflicting_name(env):
    env['names']['S1']={'ContainerId':ORDER}
    assert not prepare('Serialize')['executable'] and not env['previews']


def test_signature(env):
    env['preview']['ESigRequirement']={'Name':'Required'}
    assert not prepare('Transfer')['executable']


def test_agent():
    tools=asyncio.run(register_tools())
    for prompt,name in [('库存转移','prepare_container_relocation'),('容器序列化','prepare_container_serialization'),
                        ('生产批次开工','prepare_batch_start')]:
        assert get_tool_func(name) is getattr(r,name)
        assert name in {t['function']['name'] for t in select_tools(tools,[dict(role='user',content=prompt)])}
