import asyncio
import json
from contextlib import nullcontext
from copy import deepcopy
from pathlib import Path

import pytest

from core import signature_channel
from tests.test_shopfloor_p6_18 import business,ledger,r,run,ACTOR,MID,TXN
from tests.test_quality_event_triage import echo
from tools import rpt_limits as rpt,collection_submission,quality_spc_history as spc

DOC=json.loads((Path(__file__).parents[1]/'docs/shopfloor-p6-34-contract.json').read_bytes())
F,P,W,S,Q,L,H1,H2=[f'{i:016x}' for i in range(101,109)]
KEY=dict(FactoryId=F,ProductId=P,WorkflowId=W,StepId=S)
ARGS=dict(factory_name='Site',factory_id=F,product_id=P,workflow_id=W,step_id=S,queue_id=Q,
          limit_id=L,month='202612',comments='Refresh',allow_queue_consumption=True)


@pytest.fixture
def site(business,monkeypatch,tmp_path):
    s=business
    s.update(factory=dict(FactoryId=F,FactoryName='Site',IsFrozen=False,RemainingProcessTimeEnabled=True,
        LastRPTMonthly='202612',CurrentMonth='202612',RPTMinLimitNumberLots='2',RPTMaxLimitNumberLots='10'),
        queue=[dict(KEY,RPTControlLimitsToUpdateId=Q,RPTUpdateOccurrencePattern=2,ChangeCount=1)],
        limits=[dict(KEY,RPTControlLimitsId=L,ChangeCount=2,LowerLimit=1,MeanRPT=10,UpperLimit=20)],
        rows=[dict(HistoryMainlineId=h,TxnDate='2026-12-1'+str(i),ContainerName='C'+str(i),
                   Normalized=10+i,RemainingProcessTime=10+i,SampleCount=2,
                   LowerLimit='8.38',MeanRPT='10.50',UpperLimit='12.62') for i,h in [(1,H1),(0,H2)]],
        reply={},previews=[])

    async def query(sql):
        if 'FROM Factory WHERE' in sql:return [s['factory'].copy()]
        if 'FROM RPTControlLimitsToUpdate' in sql:return deepcopy(s['queue'])
        if 'FROM RPTControlLimits WHERE' in sql:return deepcopy(s['limits'])
        if sql.startswith('WITH recent'):
            assert 'TOP (10)' in sql and 'STDEV(Accepted)' in sql and 'BETWEEN 1 AND 20' in sql
            return deepcopy(s['rows'])
        if 'FROM HistoryMainline WHERE' in sql:return [s['header']] if s['header'] else []
        raise AssertionError(sql)

    async def contract(service):
        assert service==rpt.SERVICE
        return DOC[service],DOC

    async def preview(method,path,body,params,**kw):
        assert params['execute']=='false' and kw['require_stable_session']
        assert kw['bound_headers']=={'Authorization':'private'}
        assert path=='/api/RPTControlLimitsUpdate'
        s['previews'].append(body)
        data=echo(body)
        data['RPTUpdateOccurrencePattern']=data.pop('RptUpdateOccurrencePattern')
        return json.dumps(dict(data,Employee=dict(InstanceId=ACTOR),User=dict(InstanceId=ACTOR),
            RPTControlLimitsToUpdate=[dict(InstanceId=Q)],TxnDate='2026-12-15T10:00:00',
            ProcessESignatures=True,ESigRequirement=None,AdditionalESigReqs=[],ESigDetails=[],
            EmailGroup=None,DataCollectionDef=None)|s['reply'])

    monkeypatch.setattr(collection_submission,'PLAN_DB',tmp_path/'collection.db')
    monkeypatch.setattr(r,'query_rows',query)
    monkeypatch.setattr(rpt,'native_contract',contract)
    monkeypatch.setattr(rpt,'verified_channel',nullcontext)
    monkeypatch.setattr(signature_channel,'verified_channel',nullcontext)
    monkeypatch.setattr(rpt.auth,'capture_headers',lambda service:{'Authorization':'private'})
    monkeypatch.setattr(r,'request',preview)
    return s


def plan(**kw):
    return run(r.prepare_rpt_control_limits_update(**(ARGS|kw)))


def test_cycle(site):
    ready=plan()
    assert ready.get('state')=='ready',ready
    ids=ready['plan_id'],ready['plan_digest']
    body=ready['request_preview']['body']
    assert set(body)=={'factory','comments','noOfRPTCombinations','rptUpdateOccurrencePattern','isDBTxn'}
    assert body['noOfRPTCombinations']==1 and not body['isDBTxn']
    assert ready['before']['estimate']['accepted']==2
    summary=ledger.confirmation_summary(*ids)
    assert 'private' not in summary and Q in summary and '8.38' in summary
    assert not site['writes']
    attempt=run(ledger.execute_resource_change(*ids))
    assert attempt['state']=='unknown',attempt
    assert 'error' in run(ledger.execute_resource_change(*ids))
    assert site['writes']==[rpt.SERVICE] and len(site['previews'])==2
    site['header'].update(TxnType=8961,FactoryId=F)
    site['limits'][0].update(ChangeCount=3,LowerLimit=8.38,MeanRPT=10.5,UpperLimit=12.62)
    assert not run(ledger.reconcile_resource_change(*ids))['verified_success']
    site['queue'].clear()
    site['limits'][0]['UpperLimit']=20
    assert not run(ledger.reconcile_resource_change(*ids))['verified_success']
    site['limits'][0]['UpperLimit']=12.62
    result=run(ledger.reconcile_resource_change(*ids))
    assert result['verified_success'],result
    assert site['writes']==[rpt.SERVICE]


def test_browse(site):
    site['queue']*=51
    data=run(r.get_rpt_control_limits('Site',F,P,W,S))
    assert data['queue_has_more'] and len(data['queue'])==50
    assert 'error' in run(r.get_rpt_control_limits('Site',F,P))
    assert 'error' in plan()
    assert not site['previews']


@pytest.mark.parametrize('change',[dict(allow_queue_consumption=False),dict(product_id=F),
    dict(limit_id=P),dict(queue_id=W),dict(month='202601'),dict(step_id='injection')])
def test_wrong_scope(site,change):
    assert 'error' in plan(**change)
    assert not site['previews']


@pytest.mark.parametrize('key,value',[('IsDBTxn',True),('NoOfRPTCombinations',100),('RPTUpdateOccurrencePattern',1),
    ('TxnDate','2026-12-31T11:00:00'),('RPTControlLimitsToUpdate',[]),('ESigRequirement',{'Name':'Sign'})])
def test_preview_guard(site,key,value):
    site['reply'][key]=value
    assert 'error' in plan()
    assert len(site['previews'])==1 and not site['writes']


@pytest.mark.parametrize('change',['history','queue','period','actor'])
def test_stale(site,change):
    ready=plan()
    if change=='history':site['rows'][0]['Normalized']=15
    if change=='queue':site['queue']*=2
    if change=='period':site['factory']['LastRPTMonthly']='202611'
    if change=='actor':site['reply'].update(Employee=dict(InstanceId=F),User=dict(InstanceId=F))
    assert 'error' in run(ledger.execute_resource_change(ready['plan_id'],ready['plan_digest']))
    assert not site['writes']


def test_inline_disclosure(monkeypatch):
    async def present(*args):return {'state':'observed'}
    async def graph(*args):
        return dict(complete=True,state='observed',chart=dict(flags=dict(HoldConfigured=True,NotificationConfigured=False)))
    monkeypatch.setattr(spc,'model_presence',present)
    monkeypatch.setattr(spc,'persisted_presence',present)
    monkeypatch.setattr(spc,'chart_readiness',graph)
    info=run(spc.get_spc_native_readiness('Chart'))['inline_spc']
    assert info['configured']==['hold_container'] and 'set_resource_status' in info['unknown']
    assert not info['execution_enabled']


def test_registered_routing():
    from agent.llm_client import register_tools
    from agent.tool_routing import select_tools
    from tools import get_tool_func
    tools=asyncio.run(register_tools())
    for prompt in ('更新剩余加工时间控制限','RPTControlLimitsUpdate','查询 RPT 月度队列'):
        names={t['function']['name'] for t in select_tools(tools,[dict(role='user',content=prompt)])}
        for name in ('get_rpt_control_limits','prepare_rpt_control_limits_update'):
            assert callable(get_tool_func(name)) and name in names


@pytest.mark.parametrize('case',['frozen','disabled','weekly','absent','samples','duplicate','invalid','unchanged'])
def test_no_unbounded_refresh(site,case):
    if case=='frozen':site['factory']['IsFrozen']=True
    if case=='disabled':site['factory']['RemainingProcessTimeEnabled']=False
    if case=='weekly':site['queue'][0]['RPTUpdateOccurrencePattern']=1
    if case=='absent':site['limits'].clear()
    if case=='samples':site['rows'][0]['SampleCount']=1
    if case=='duplicate':site['rows'][0]['HistoryMainlineId']=H2
    if case=='invalid':site['rows'][0]['Normalized']=None
    if case=='unchanged':site['rows'][0].update(LowerLimit=1,MeanRPT=10,UpperLimit=20)
    assert 'error' in plan()
    assert not site['previews'] and not site['writes']
