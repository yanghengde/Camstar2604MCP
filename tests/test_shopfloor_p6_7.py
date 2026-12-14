import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from tests.test_shopfloor_p6_6 import env, run, echo, CID, PID, REASON, FID, BATCH, STEP
from tools import shopfloor_inventory as inv, shopfloor_relocation as r, production_reporting as p
from tools import component_corrections, component_issue_plans as issues, production_station, production_verification
from agent.llm_client import register_tools
from agent.tool_routing import select_tools

DOC = json.loads((Path(__file__).parents[1]/'docs/shopfloor-p6-7-contract.json').read_text())


async def schema(service):
    return DOC[service][service], DOC[service]


@pytest.fixture
def material_env(monkeypatch,tmp_path):
    monkeypatch.setattr(issues,'PLAN_DB',tmp_path/'issue.db')
    ref=dict(Name='C',InstanceID=CID)
    product=dict(Name='P',Revision='1',InstanceID=PID)
    status=dict(Container=ref,Status=1,InProcess=True,MfgOrder=ref,Spec=product,Operation=ref,Step=ref)
    row=dict(IssueControl=5,Product=product,BOMLineItem=dict(ref,Parent=ref),UOM=ref,
             QtyRequired=2,NetQtyRequired=2,QtyIssued=0,ActualQtyIssued=0,RemovalHistoryDetails=[],
             Qty2Required=0,NetQty2Required=0,Qty2Issued=0,ActualQty2Issued=0,ValidateQtyDifference=False)
    for name,data in [('get_container_details',dict(ContainerStatusDetails=status)),
                      ('get_component_requirement',dict(ParentContainer=ref,IssueDetails=row)),
                      ('get_component_issue_history',{}),('get_container_history',{})]:
        monkeypatch.setattr(issues,name,AsyncMock(return_value=json.dumps(dict(complete=True,status='matched',data=data))))
    async def request(*args,body,**kwargs):
        return json.dumps(dict(echo(body),UseMaterialFromBatch=False,ProcessESignatures=True,
                               ESigRequirement=None,AdditionalESigReqs=[]))
    network=AsyncMock(side_effect=request)
    monkeypatch.setattr(issues,'request',network)
    return network


@pytest.mark.parametrize('variant',['ComponentIssueR2','BatchDispense'])
def test_issue_variant(material_env, monkeypatch, variant):
    network = material_env
    monkeypatch.setattr(component_corrections,'native_contract',schema)
    monkeypatch.setattr(p,'ensure_no_unresolved_throughput',lambda *a,**k:None)
    args = {}
    if variant=='BatchDispense':
        args = dict(batch_name='B',batch_instance_id=BATCH)
        monkeypatch.setattr(r.lifecycle,'persistent_state',AsyncMock(return_value=dict(ContainerName='B',
            ContainerId=BATCH,CDOTypeId=7939,Status=1,CurrentHoldCount=0,ProductionComplete=False)))
    plan = run(issues.prepare_component_issue('C','P','1',2,
                                              variant=variant,**args))
    assert plan.get('state')=='ready',plan
    assert variant in issues.confirmation_summary(plan['plan_id'],plan['plan_digest'])
    ids=plan['plan_id'],plan['plan_digest']
    assert run(issues.issue_components(*ids))['state']=='unknown'
    assert not run(issues.issue_components(*ids))['submitted']
    assert [c.args[1] for c in network.call_args_list]==['/api/'+variant]*3
    from tools import component_issue_receipts as receipts
    with issues.db_connect() as db:
        payload=json.loads(db.execute('SELECT payload FROM plans').fetchone()[0])
    main=dict(HistoryMainlineId=STEP,TxnId=FID,ContainerId=CID,Comments=payload['marker'],
              TxnTypeName=variant,SpecId=PID,OperationId=CID,ReversalStatus=1)
    detail=dict(IssueHistoryDetailId=BATCH,ComponentIssueHistoryId=PID,TxnId=FID,IntegrationTxnId=STEP,
                HistoryId=CID,ProductMaterialListItemId=CID,ProductId=PID,UOMId=CID,IssueControl=5,
                ActualQtyIssued=2,ActualQty2Issued=0,QtyRequired=2,Qty2Required=0)
    header=dict(ComponentIssueHistoryId=PID,HistoryMainlineId=STEP,IntegrationTxnId=STEP,HistoryId=CID)
    actual=dict(IssueActualsHistoryId=REASON,IssueHistoryDetailId=BATCH,TxnId=FID,HistoryId=CID,
                ToContainerId=CID,ProductId=PID,Qty=2,Qty2=0,FromContainerId=None,FromLot=None,
                FromStockPoint=None,FromBatchId=None)
    def reads():
        return AsyncMock(side_effect=[json.dumps([row]) for row in (main,detail,header,actual)])
    monkeypatch.setattr(receipts,'request',reads())
    proof=asyncio.run(receipts.receipt(payload))
    assert proof['verified_success'],proof.get('error')
    actual['FromBatchId']=BATCH
    monkeypatch.setattr(receipts,'request',reads())
    assert not asyncio.run(receipts.receipt(payload))['verified_success']


@pytest.fixture
def inventory(env,monkeypatch):
    monkeypatch.setattr(r,'native_contract',schema)
    orig=p.container_state
    async def status(*args):
        data,cid=await orig(*args)
        data['Operation']=dict(Name='Op',InstanceID=STEP)
        return data,cid
    monkeypatch.setattr(p,'container_state',status)
    async def resolve(self,entity,ref,revisioned=True):
        return dict(ref,InstanceID=REASON,LossReasons={'Name':'G'},ResolvedEntries=[dict(InstanceID=REASON)])
    monkeypatch.setattr(r.ReadContext,'resolve',resolve)
    monkeypatch.setattr(r.ReadContext,'get',AsyncMock(return_value=dict(InstanceID=REASON,
                        ResolvedEntries=[dict(InstanceID=REASON,Name='Loss')])))
    async def carrier(cid):
        return dict(configuration=dict(Name='K',InstanceID=FID),members=[] if env['writes'] else env['members'],
                    tracking_identity=dict(isTrackingContainerId=None))
    env['members']=[dict(ContainerId=CID)]
    monkeypatch.setattr(inv,'carrier_view',carrier)
    product=dict(Name='P',InstanceID=PID,Revision='1')
    async def load(service,seed,params):
        assert params['execute']=='false'
        data=echo(seed)
        if service=='HVComponentIssue':
            return dict(data,CurrentSetup=dict(InstanceID=STEP),CurrentSetupDetail=[dict(CompId='X',Product=product)])
        item=dict(IsHVIssue=True,IssuedToContainer=data['Container'],NetQtyIssued=2,QtyIssued=2,
                  NetQty2Issued=0,Product=product,MaterialListItemId=FID)
        for key in ('HVSetup','HVSetupDetail','HVIssueHistoryDetail','HVComponentIssueHistory'):
            item[key]=dict(InstanceID=STEP)
        return dict(data,ServiceDetails=[item] if env['issued'] else [])
    monkeypatch.setattr(inv,'native',load)
    preview=r.native
    async def checked(*args):
        data=await preview(*args)
        if args[0].startswith('Empty') and not env.get('missing_details'):
            assert 'closeWhenZero' not in args[1] and 'serviceDetails' not in args[1]
            data.update(CloseWhenZero=True,ServiceDetails=[dict(Container=data['Container'],ChangeQtyType=2,
                        ReasonCode=data['LossReason'],RecordAllQty=True,AdjustThruput=False)])
        return json.loads(json.dumps(data).replace('"Hv','"HV'))
    monkeypatch.setattr(r,'native',checked)
    return env


def create(state,action,**kw):
    if action.startswith('empty'):
        if action=='empty_carrier':
            state['row']['CarrierId']=FID
            kw.setdefault('carrier_name','K')
        return run(inv.prepare_inventory_empty(action,'C',CID,'Loss',**kw))
    state['issued']=action=='hv_remove'
    args=dict(issue_detail_id=STEP,removal_reason_name='Return') if state['issued'] else dict(resource_name='R',component_id='X')
    return run(inv.prepare_hv_component(action,'C',CID,**(args|kw)))


@pytest.mark.parametrize('action',list(inv.SERVICES))
def test_inventory(inventory,action):
    plan=create(inventory,action)
    assert plan.get('state')=='ready',plan
    ids=plan['plan_id'],plan['plan_digest']
    assert inv.SERVICES[action] in p.confirmation_summary(*ids)
    assert run(production_station.execute_production_station_transition(*ids))['state']=='unknown'
    assert not run(production_station.execute_production_station_transition(*ids))['submitted']
    if action.startswith('empty'):
        assert plan['impact']['loss_qty']==2
        inventory['row'].update(Qty=0,Status=2,CarrierId=None)
    else:
        inventory['issued']=action=='hv_issue'
    result=run(production_verification.verify_production_transaction(*ids))
    assert result['transaction_verified'],result
    assert inventory['writes']==[inv.SERVICES[action]]


def test_reject(inventory):
    inventory['members'].append(dict(ContainerId=PID))
    assert 'error' in create(inventory,'empty_carrier')
    inventory['row']['CarrierId']=None
    assert 'error' in create(inventory,'hv_remove',issue_detail_id=PID)
    assert 'error' in create(inventory,'hv_issue',component_id='wrong')
    assert 'error' in create(inventory,'empty_material',carrier_name='K')
    assert not inventory['writes']


def test_routing():
    tools=asyncio.run(register_tools())
    for prompt,name in [('清空载具','prepare_inventory_empty'),('HV组件移除','prepare_hv_component'),
                        ('批次配料','prepare_component_issue')]:
        assert name in {t['function']['name'] for t in select_tools(tools,[dict(role='user',content=prompt)])}


def test_server_details_required(inventory):
    inventory['missing_details']=True
    assert 'error' in create(inventory,'empty_material')
    assert not inventory['writes']


def test_changed_quantity(inventory):
    plan=create(inventory,'empty_material')
    inventory['row']['Qty']=3
    run(production_station.execute_production_station_transition(plan['plan_id'],plan['plan_digest']))
    assert not inventory['writes']


def test_default_unchanged(material_env):
    plan=run(issues.prepare_component_issue('C','P','1',2))
    assert plan.get('state')=='ready'
    assert 'batch' not in plan['request_preview']
    ids=plan['plan_id'],plan['plan_digest']
    assert run(issues.issue_components(*ids))['state']=='unknown'
    assert all(c.args[1]=='/api/ComponentIssue' for c in material_env.call_args_list)


def test_batch_requires_identity(material_env):
    plan=run(issues.prepare_component_issue('C','P','1',2,variant='BatchDispense'))
    assert 'error' in plan
    assert not material_env.called


def test_hv_no_signature_bypass(inventory):
    inventory['preview']['ESigRequirement']={'Name':'Required'}
    assert 'error' in create(inventory,'hv_issue')
    assert not inventory['writes']
