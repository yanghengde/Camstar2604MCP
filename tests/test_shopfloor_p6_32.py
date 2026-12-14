import asyncio
import json
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent.llm_client import register_tools
from agent.tool_routing import select_tools
from core import signature_channel
from tests.test_shopfloor_p6_18 import run,ledger,r
from tests.test_quality_event_triage import echo
from tools import get_tool_func,mfg_operation as op

DOC=json.loads((Path(__file__).parents[1]/'docs/shopfloor-p6-32-contract.json').read_bytes())
ORDER,RES,STEP,CID,ACTOR,PRODUCT,FACTORY,OLD,NEW,TX,MID=[f'{n:016x}' for n in range(810,821)]


def plan(**kw):
    args=dict(mfg_order_name='O',mfg_order_id=ORDER,resource_name='R',resource_id=RES,
              workflow_step_id=STEP,container_id=CID,comments='Ready')
    return run(r.prepare_mfg_operation_comment(**(args|kw)))


@pytest.fixture
def env(tmp_path,monkeypatch):
    s=dict(row=dict(MfgOrderId=ORDER,MfgOrderName='O',OrderVersion=1,ExternallyControlled=False,
        ProductionCompleteDateGMT=None,OrderFrozen=False,ProductId=PRODUCT,BillOfProcessId=None,
        BillOfProcessBaseId=None,ProductRevision='A',ProductStatus=1,ProductFrozen=False,ProductBOP=None,
        ProductBOPBase=None,ContainerId=CID,ContainerName='C',Status=1,CurrentHoldCount=0,ProductionComplete=False,
        CurrentStatusId=MID,InProcess=True,InRework=False,SpecId=TX,FactoryId=FACTORY,WorkflowStepId=STEP,
        WorkflowStepName='Check',WorkflowId=OLD,StepFrozen=False,SpecRevision='A',SpecFrozen=False,SpecStatus=1,
        ResourceId=RES,ResourceName='R',ResourceFrozen=False,ProductionStatusId=NEW),
        reply={},writes=[],history=[],receipt={})
    s['old']=dict(MfgOperationHistoryId=OLD,HistoryMainlineId=MID,HistoryId=RES,TxnId=TX,CDOTypeId=8842,
        EmployeeId=ACTOR,MfgOrderId=ORDER,ResourceId=RES,WorkflowStepId=STEP,MfgOperationComments='Old',
        TxnDateGMT='2026-12-01',ReversalStatus=1,TxnType=8841,TxnTypeName='MfgOperation')

    async def contract(service):
        assert service=='MfgOperation'
        return DOC[service],DOC

    async def query(sql):
        if 'FROM Container c JOIN CurrentStatus' in sql:
            assert 'z.ActiveMfgOrderId=o.MfgOrderId' in sql and CID in sql
            return [s['row'].copy()]
        if 'FROM MfgOperationHistory h' in sql:
            return [h.copy() for h in s['history']]
        if 'FROM HistoryMainline m LEFT JOIN' in sql:
            body=s['writes'][0]
            return [dict(s['old'],Actor=ACTOR,MfgOperationHistoryId=NEW,Comments=body['comments'],
                         MfgOperationComments=body['mfgOperationComments'])|s['receipt']]
        raise AssertionError(sql)

    async def preview(method,path,**kw):
        assert path=='/api/MfgOperation' and kw['params']['execute']=='false'
        assert kw['require_stable_session'] and kw['bound_headers']['Authorization']=='test-token'
        d=echo(kw['body'])
        d.update(Employee=dict(InstanceId=ACTOR),User=dict(InstanceId=ACTOR),Factory=dict(InstanceId=FACTORY),
            Product=dict(InstanceId=PRODUCT),ESigRequirement=None,AdditionalESigReqs=[],ESigDetails=[],
            EmailGroup=None,DataCollectionDef=None,MfgProcessOverrides=None,ProcessESignatures=True)
        return json.dumps(d|s['reply'])

    async def submit(method,url,**kw):
        assert method=='POST' and url.endswith('/api/MfgOperation') and kw['params']=={'execute':'true'}
        assert kw['headers']=={'Authorization':'test-token'}
        s['writes'].append(kw['json'])
        return SimpleNamespace(status_code=200,text='{}',json=lambda:{})

    from tools import collection_submission
    monkeypatch.setattr(collection_submission,'PLAN_DB',tmp_path/'collection.db')
    monkeypatch.setattr(ledger,'PLAN_DB',tmp_path/'plans.db')
    monkeypatch.setattr(ledger,'get_client',lambda:SimpleNamespace(request=submit))
    monkeypatch.setattr(r,'query_rows',query)
    monkeypatch.setattr(r,'request',preview)
    monkeypatch.setattr(op,'native_contract',contract)
    monkeypatch.setattr(op.auth,'capture_headers',lambda service:{'Authorization':'test-token'})
    monkeypatch.setattr(op,'verified_channel',nullcontext)
    monkeypatch.setattr(signature_channel,'verified_channel',nullcontext)
    return s


def test_cycle(env):
    ready=plan()
    assert ready.get('state')=='ready',ready
    ids=ready['plan_id'],ready['plan_digest']
    assert ready['confirmation_required'] and not env['writes']
    summary=ledger.confirmation_summary(*ids)
    assert 'Ready' in summary and ORDER in summary and 'test-token' not in summary
    attempt=run(ledger.execute_resource_change(*ids))
    assert attempt['state']=='unknown',attempt
    [body]=env['writes']
    assert not body['clearComments'] and body['trackableObject']['instanceId']==RES
    assert body['mfgOperationComments']=='Ready' and 'container' not in body
    assert 'error' in run(ledger.execute_resource_change(*ids))
    check=run(ledger.reconcile_resource_change(*ids))
    assert check['verified_success'] and check['history_id']==NEW,check


def test_history(env):
    env['history']=[env['old'],dict(env['old'],MfgOperationHistoryId=TX)]
    page=run(r.get_mfg_operation_comments(ORDER,RES,STEP,1))
    assert page['latest_history_id']==OLD and page['has_more'] and len(page['items'])==1
    assert 'error' in plan()
    assert 'error' in plan(expected_history_id=OLD,comments='Old')
    assert 'error' in plan(expected_history_id=NEW)
    ready=plan(expected_history_id=OLD)
    env['history'][0]=dict(env['old'],MfgOperationHistoryId=NEW)
    run(ledger.execute_resource_change(ready['plan_id'],ready['plan_digest']))
    assert not env['writes']


@pytest.mark.parametrize('patch',[dict(ResourceId=OLD),dict(MfgOrderId=OLD),dict(WorkflowStepId=OLD),
    dict(ProductionComplete=True),dict(ProductStatus=0),dict(InProcess=False),dict(ResourceFrozen=True),
    dict(ExternallyControlled=True),dict(CurrentHoldCount=1),dict(BillOfProcessId=TX)])
def test_source(env,patch):
    env['row'].update(patch)
    assert 'error' in plan()


@pytest.mark.parametrize('patch',[dict(ClearComments=True),dict(Employee=dict(InstanceId=OLD)),
    dict(Product=dict(InstanceId=OLD)),dict(ESigRequirement=dict(Name='Required')),dict(MfgOperationComments='Other')])
def test_preview(env,patch):
    env['reply']=patch
    assert 'error' in plan()


@pytest.mark.parametrize('patch',[dict(Actor=OLD),dict(HistoryId=ORDER),dict(MfgOrderId=CID),
    dict(MfgOperationComments='Other'),dict(ReversalStatus=2),dict(TxnType=8133)])
def test_mismatch(env,patch):
    ready=plan()
    ids=ready['plan_id'],ready['plan_digest']
    run(ledger.execute_resource_change(*ids))
    env['receipt']=patch
    assert not run(ledger.reconcile_resource_change(*ids))['verified_success']
    assert 'error' in run(ledger.execute_resource_change(*ids))
    assert len(env['writes'])==1


def test_routes():
    tools=asyncio.run(register_tools())
    for prompt in ['查询生产准备备注','MfgOperation','追加工单工序备注']:
        selected=select_tools(tools,[dict(role='user',content=prompt)])
        for name in ('get_mfg_operation_comments','prepare_mfg_operation_comment'):
            assert callable(get_tool_func(name)) and name in {t['function']['name'] for t in selected}


def test_grading():
    import csv
    from collections import Counter
    def read(name):
        with (Path(__file__).parents[1]/'docs'/name).open(encoding='utf-8-sig') as stream:
            return list(csv.DictReader(stream))
    rows=read('shopfloor-p6-32-priorities.csv')
    baseline={r['分组'] for r in read('shopfloor-p6-28-priorities.csv')
              if r['分级'] not in ('已接入','P1','P2')}
    assert len(rows)==len(baseline)==68 and {r['分组'] for r in rows}==baseline
    assert Counter(r['分级'] for r in rows)==dict(已接入=1,P1=1,P2=3,P3=11,契约受限=2,复用现有入口=2,
                                              变体=7,内部或弃用=3,框架父类=11,抽象=27)
    assert {r['分组'] for r in rows if r['分级']=='已接入'}=={'MfgOperation'}
    assert all((r['分级']=='抽象')==(r['IsAbstract']=='True') and len(r['Swagger SHA256'])==64
               and (r['分级']!='框架父类' or r['标准直接子类']) for r in rows)


def test_no_partial_history(env):
    env['history']=[env['old'],env['old']]
    assert 'error' in plan(expected_history_id=OLD)
    env['history']=[dict(env['old'],MfgOrderId=CID)]
    assert 'error' in run(r.get_mfg_operation_comments(ORDER,RES,STEP))
    assert 'error' in run(r.get_mfg_operation_comments(ORDER,RES,STEP,51))


def test_switched_order(env):
    ready=plan()
    env['row']['MfgOrderId']=OLD
    result=run(ledger.execute_resource_change(ready['plan_id'],ready['plan_digest']))
    assert not result['submitted'] and not env['writes']
