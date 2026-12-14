import asyncio
import json
from pathlib import Path

import pytest

from tests.test_shopfloor_p6_6 import env, CID, PID, STEP, DEST, FID, REASON, echo, run
from tools import container_batch as batch, production_reporting as p, production_station as station
from tools import production_verification as verify, get_tool_func
from agent.llm_client import register_tools
from agent.tool_routing import select_tools

DOC=json.loads((Path(__file__).parents[1]/'docs/shopfloor-p6-8-contract.json').read_text())
DOC.update(json.loads((Path(__file__).parents[1]/'docs/shopfloor-p6-13-contract.json').read_text()))
DOC.update(json.loads((Path(__file__).parents[1]/'docs/shopfloor-p6-15-contract.json').read_text()))
MEMBERS=[dict(name='C',instance_id=CID),dict(name='D',instance_id=PID)]


@pytest.fixture
def group(env,monkeypatch):
    env['rows']={CID:env['row'],PID:dict(env['row'],ContainerName='D',ContainerId=PID)}
    for row in env['rows'].values():
        row['SpecId']=STEP
    async def names(name):
        return [dict(ContainerId=cid,ContainerName=name) for cid,row in env['rows'].items() if row['ContainerName']==name]
    monkeypatch.setattr(batch,'name_rows',names)
    env['history']={}
    env['omit']=None
    monkeypatch.setattr(batch,'ensure_no_unresolved_material',lambda cid:None)
    async def persistent(cid):
        return env['rows'][cid].copy()
    async def schema(service):
        return DOC[service][service],DOC[service]
    original_status = p.container_state
    async def status(name,cid):
        data, identity = await original_status(name,cid)
        return dict(data, Status=env['rows'][cid]['Status']), identity
    monkeypatch.setattr(p,'container_state',status)
    env['move']={}
    async def query(sql):
        if 'FROM MoveHistory' in sql:
            return [dict(MoveHistoryId=cid,HistoryMainlineId=h['HistoryMainlineId'],HistoryId=cid,
                         TxnId=FID,ShipmentDestinationId=REASON,MoveAllQty=True,Qty=2,Qty2=0,
                         UOMId=env['row']['UOMId'],UOM2Id=None) | env['move']
                    for cid,h in env['history'].items() if h['HistoryMainlineId'] in sql]
        cid=next(c for c in env['rows'] if c in sql)
        if 'FROM HistoryMainline' in sql:
            return [env['history'][cid]] if cid in env['history'] else []
        row=env['rows'][cid]
        return [dict(ContainerId=cid,ChangeCount=row['ChangeCount'],InQualityControl=False,
                     HoldReasonId=REASON if row['CurrentHoldCount'] else None)]
    async def resolve(self,entity,ref,revisioned=True):
        return dict(ref,InstanceID=REASON,AllowMove=True,IsFrozen=False)
    async def preview(service,body,params):
        assert params['execute']=='false'
        return dict(echo(body),ProcessESignatures=True,ESigRequirement=None,AdditionalESigReqs=[])|env['preview']
    async def request(method,path,body,params,**kwargs):
        assert method=='POST' and params=={'execute':'true'}
        service=path.split('/')[-1]
        env['writes'].append(service)
        members = body.get('containers') or [item['container'] for item in body['renameContainersInfo']]
        for i,ref in enumerate(members):
            cid=ref['instanceId']
            if cid==env['omit']:
                continue
            row=env['rows'][cid]
            if service=='RenameContainers':
                row['ContainerName']=body['renameContainersInfo'][i]['serviceDetail']['newName']
            row.update(ChangeCount=row['ChangeCount']+1,Status={'Closes':2,'Ships':3}.get(service,1),
                       CurrentHoldCount=int(service=='Holds'),WorkflowStepId=DEST if service=='MoveNonStds' else STEP)
            env['history'][cid]=dict(HistoryId=cid,HistoryMainlineId=f'{100+i:016x}',TxnId=FID,ContainerId=cid,
                ContainerName=ref['name'],Comments=body['comments'],TxnTypeName=batch.SINGLE[service],
                TxnServiceName=service,TxnParentTypeName=service,ReversalStatus=1)
        return '{}'
    monkeypatch.setattr(batch.lifecycle,'persistent_state',persistent)
    monkeypatch.setattr(batch.ReadContext,'resolve',resolve)
    monkeypatch.setattr(batch,'native_contract',schema)
    monkeypatch.setattr(batch,'native',preview)
    monkeypatch.setattr(p,'query_rows',query)
    monkeypatch.setattr(p,'request',request)
    return env


def prepare(action='hold',members=MEMBERS,**kwargs):
    args=dict(workflow_name='W',workflow_revision='A',step_name='Next') if action=='nonstandard_move' else dict(reason_name='R')
    if action=='rename':args=dict(new_names={'C':'C2','D':'D2'})
    if action=='ship':args=dict(shipment_destination='Dock')
    return run(batch.prepare_container_batch(action,members,**(args|kwargs)))


def plan_ids(plan):
    assert plan.get('state')=='ready',plan
    return plan['plan_id'],plan['plan_digest']


@pytest.mark.parametrize('action',list(batch.SERVICES))
def test_cycle(group,action):
    for row in group['rows'].values():
        if action=='reopen':row['Status']=2
        if action=='ship':row['ProductionComplete']=True
    if action=='release':
        for row in group['rows'].values():
            row['CurrentHoldCount']=1
    ids=plan_ids(prepare(action))
    summary=p.confirmation_summary(*ids)
    assert CID in summary and PID in summary
    assert run(station.execute_production_station_transition(*ids))['state']=='unknown'
    assert not run(station.execute_production_station_transition(*ids))['submitted']
    result=run(verify.verify_production_transaction(*ids))
    assert result['transaction_verified'],result
    assert len(result['receipt']['members'])==2
    assert group['writes']==[batch.SERVICES[action]]


def test_partial(group):
    group['omit']=PID
    ids=plan_ids(prepare())
    run(station.execute_production_station_transition(*ids))
    result=run(verify.verify_production_transaction(*ids))
    assert not result['transaction_verified'] and not result['replay_allowed']
    assert [r['verified'] for r in result['receipt']['members']]==[True,False]
    for cid in (CID,PID):
        with pytest.raises(ValueError):
            p.ensure_no_unresolved_throughput(cid)
    assert not run(station.execute_production_station_transition(*ids))['submitted']
    assert group['writes']==['Holds']


def test_reversal(group):
    ids=plan_ids(prepare())
    run(station.execute_production_station_transition(*ids))
    group['history'][CID]['ReversalStatus']=2
    assert not run(verify.verify_production_transaction(*ids))['transaction_verified']


def test_stale(group):
    ids=plan_ids(prepare())
    group['rows'][PID]['ChangeCount']+=1
    assert not run(station.execute_production_station_transition(*ids))['submitted']
    assert not group['writes']


def test_invalid(group):
    for members in ([],MEMBERS[:1],MEMBERS*5,[MEMBERS[0]]*2,[MEMBERS[0],dict(name='c',instance_id=PID)]):
        assert 'error' in prepare(members=members)
    assert 'error' in prepare('release')
    assert 'error' in prepare('close',step_name='Next')
    group['preview']['Containers']=[]
    assert 'error' in prepare()
    group['preview']={'ProcessIndividualESignatures':False}
    assert 'error' in prepare()
    assert not group['writes']


def test_agent():
    tools=asyncio.run(register_tools())
    name='prepare_container_batch'
    assert get_tool_func(name) is batch.prepare_container_batch
    for prompt in ('批量冻结','批量解冻','批量关闭','批量重开','批量发运','批量非标准移站'):
        assert name in {t['function']['name'] for t in select_tools(tools,[dict(role='user',content=prompt)])}
