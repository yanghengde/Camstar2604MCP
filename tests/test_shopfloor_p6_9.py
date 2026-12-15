import asyncio
import json
from pathlib import Path

import pytest

from tests.test_shopfloor_p6_6 import env, CID, PID, FID, LV, BATCH, WF, UNIT, ORDER, BARGS, run, echo
from tools import container_extensions as ext, shopfloor_relocation as r, production_reporting as p
from tools import production_station as station, production_verification as verify, get_tool_func
from agent.llm_client import register_tools
from agent.tool_routing import select_tools

DOC=json.loads((Path(__file__).parents[1]/'docs/shopfloor-p6-9-contract.json').read_text())
NAMES=['S1','S2']
DB_GROUP = {'DBStart':'hpe_exclusive','DBStartSimple':'hpe_simple_exclusive'}
DOC.update(json.loads((Path(__file__).parents[1]/'docs/shopfloor-p6-38-contract.json').read_bytes()))


def prepare(service,**kw):
    if service in p.START_SERVICES:
        args={k:v for k,v in BARGS.items() if not k.startswith('master_recipe')}
        if service in DB_GROUP:
            args['engine'] = DB_GROUP[service]
            service = 'GroupStart'
        args['action']={v:k for k,v in ext.START.items()}[service]
        if service=='UnitStart':
            args['qty']=1
        if service=='GroupStart':
            args.update(child_names=NAMES,child_level_name='Child')
        return run(ext.prepare_container_start_extension(**(args|kw)))
    if service=='Slitting':
        return run(ext.prepare_container_slitting('C',CID,'B',kw.get('qty',1)))
    return run(r.prepare_container_serialization('C',CID,'Child',NAMES,variant=service))


@pytest.fixture
def site(env,monkeypatch):
    row=env['row']
    old_resolve=r.ReadContext.resolve
    old_status=p.container_state
    old_sql=p.query_rows
    env['new']=dict(row,ContainerName='B',ContainerId=BATCH,Qty=1)
    async def resolve(self,entity,ref,revisioned=True):
        obj=await old_resolve(self,entity,ref,revisioned)
        if entity=='ContainerLevels':
            obj.update(ContainerNumberingRule=None,InstanceID=FID if ref['Name']=='Child' else LV)
        return obj
    async def get(self,entity,key,params):
        parent=dict(Name='Level',InstanceID=LV)
        child=dict(Name='Child',InstanceID=FID)
        return dict(parent,ChildLevels=[child]) if key==LV else dict(child,ParentLevels=[parent])
    async def status(name,cid):
        data,_=await old_status(name,cid)
        if cid==CID:
            data.update(Qty=row['Qty'],Qty2=row['Qty2'],UOM2=dict(Name='Other',InstanceID=WF))
        elif cid==BATCH:
            data.update(Qty=env['new']['Qty'],PlannedQty=2,PlannedProduct=data['Product'],PlannedUOM=data['UOM'])
        else:
            data.update(ContainerLevel=dict(InstanceID=FID))
        return data,cid
    async def persistent(cid):
        return (row if cid==CID else env['new']).copy()
    async def sql(query):
        if 'tempdb..##Start_' in query:
            return [dict(Busy=0)]
        if 'FROM SplitHistory' in query:
            return [dict(FromContainerId=CID,ToContainerId=env.get('target',BATCH),Qty=1)]
        return await old_sql(query)
    async def schema(service):
        return DOC[service][service],DOC[service]
    async def native(service,body,params):
        assert service not in p.START_SERVICES and params['execute']=='false'
        env['previews'].append(service)
        data=dict(echo(body),ProcessESignatures=True,ESigRequirement=None,AdditionalESigReqs=[])
        if service=='Slitting':
            assert 'toContainerDetails' not in body
            data['ToContainerDetails']=[dict(ToContainerName='B',Qty=1)]
        else:
            key='childQty2' if service=='SerializeSecondaryQty' else 'childQty'
            assert key not in body
            data[key[0].upper()+key[1:]]=1
        return data|env['preview']
    async def request(method,path,body,params,**kw):
        assert method=='POST' and params=={'execute':'true'}
        service=path.split('/')[-1]
        env['writes'].append(service)
        start=service in p.START_SERVICES
        cid=BATCH if start else CID
        if start or service=='Slitting':
            env['names']['B']=dict(ContainerName='B',ContainerId=BATCH)
        if start:
            env['new']['Qty']=body['details'].get('qty',0)
        else:
            row['ChangeCount']+=1
        if service=='Slitting':
            row['Qty']-=1
        if service in p.SERIAL_SERVICES or service=='GroupStart' or service in DB_GROUP:
            parent=env['new'] if start else row
            parent['ChildCount']=2
            dual=service=='SerializeSecondaryQty'
            env['children']=[dict(ContainerName=n,ContainerId=f'{i:016x}',Status=1,Qty=2 if dual else 1,
                Qty2=int(dual),UOM2Id=WF if dual else None,UOMId=UNIT,ParentContainerId=cid)
                for i,n in enumerate(NAMES,20)]
        env['history']=[dict(ContainerId=cid,ContainerName='B' if start else 'C',HistoryId=PID,
            HistoryMainlineId=UNIT,TxnId=WF,TxnTypeName=service,TxnServiceName=service,TxnParentTypeName=None,
            WorkflowStepId=LV,StepPass=1,ReversalStatus=1,Comments=body['comments'])]
        return '{}'
    for obj,k,v in [(r.ReadContext,'resolve',resolve),(r.ReadContext,'get',get),(p,'container_state',status),
                    (r.lifecycle,'persistent_state',persistent),(p,'query_rows',sql),(r,'native_contract',schema),
                    (r,'native',native),(p,'request',request)]:
        monkeypatch.setattr(obj,k,v)
    return env


def execute(site,service):
    if service=='SerializeSecondaryQty':
        site['row'].update(Qty=4,Qty2=2,UOM2Id=WF)
    plan=prepare(service)
    assert plan.get('state')=='ready',plan
    ids=plan['plan_id'],plan['plan_digest']
    assert plan['creation_count']==(3 if service=='GroupStart' or service in DB_GROUP else 2 if service in p.SERIAL_SERVICES else 1)
    if service=='MaterialContainerStart':
        assert 'qty' not in plan['request']['details']
    assert service in p.confirmation_summary(*ids)
    assert run(station.execute_production_station_transition(*ids))['state']=='unknown'
    assert not run(station.execute_production_station_transition(*ids))['submitted']
    assert site['writes']==[service]
    if service in p.START_SERVICES:
        assert not site['previews']
    return ids


@pytest.mark.parametrize('service',sorted(p.EXTENDED_SERVICES))
def test_cycle(site,service):
    ids=execute(site,service)
    result=run(verify.verify_production_transaction(*ids))
    assert result['transaction_verified'],result


@pytest.mark.parametrize('service',['GroupStart','SerializeSecondaryQty','Slitting'])
def test_incomplete(site,service):
    ids=execute(site,service)
    if service=='GroupStart':
        site['children'].pop()
    elif service=='Slitting':
        site['target']=FID
    else:
        site['children'][0]['Qty2']=0
    result=run(verify.verify_production_transaction(*ids))
    assert not result['transaction_verified'] and not result['replay_allowed']


def test_invalid(site):
    assert 'error' in prepare('UnitStart',qty=2)
    assert 'error' in prepare('GroupStart',child_names=['B','b'])
    assert 'error' in prepare('GroupStart',qty=3)
    assert 'error' in prepare('Slitting',qty=0.5)
    assert 'error' in prepare('SerializeSecondaryQty')
    site['preview']['ChildQty']=2
    assert 'error' in prepare('SerializePrimaryQty')
    site['row'].update(Qty=3,Qty2=2,UOM2Id=WF)
    assert 'error' in prepare('SerializeSecondaryQty')
    assert not site['writes']


def test_agent():
    tools=asyncio.run(register_tools())
    for prompt,name in [('组开工','prepare_container_start_extension'),('分切','prepare_container_slitting'),
                        ('次数量序列化','prepare_container_serialization')]:
        assert callable(get_tool_func(name))
        assert name in {t['function']['name'] for t in select_tools(tools,[dict(role='user',content=prompt)])}
