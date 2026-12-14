import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from tests.test_shopfloor_p6_28 import (printer,site,data_env,draft_env,submission_env,update_env,triage_env,
    EVENT,OWNER,OTHER,SPEC,DETAIL,MID,TX,TOKEN,result,execute,x,p,echo,labels)

DOC=json.loads((Path(__file__).parents[1]/'docs/shopfloor-p6-29-contract.json').read_bytes())
CID,DID='c'*16,'d'*16


@pytest.fixture
def target(printer,monkeypatch):
    s=printer
    s['event']['Category']=3
    s['extra']['EventDataId']=DID
    s['original'].update(TxnType=7310,TxnTypeName='PrintNCRLabel',ContainerId=CID,Comments='first')
    s.update(report=dict(NonconformanceReportId=EVENT,NonconformanceReportName='N',NCRStatus=1,
        ContainerId=CID,CloseDateGMT=None,EscalatedEventId=None,ChangeCount=1),
        lots=[dict(EventId=EVENT,EventDataId=DID,EventLotId=TX,ContainerId=CID,Lot='C',IsContainer=True,
                   ContainerName='C',ChangeCount=1,Status=1)],
        creation_rows=[dict(HistoryId=EVENT,HistoryMainlineId=MID,TxnId=TX,TxnTypeName='CreateProductionEvent',ReversalStatus=1)])
    old=x.q.sql_rows

    async def sql(query,maximum):
        if 'FROM EventData e JOIN EventLot' in query:
            return s['lots']
        if 'AND TxnType=8341' in query:
            return s['creation_rows']
        return await old(query,maximum)

    async def schema(service):
        return DOC[service][service],DOC[service]

    async def preview(method,path,**kw):
        assert kw['params']['execute']=='false' and kw['bound_headers']['Authorization']==TOKEN
        d=echo(kw['body'])
        d.update(Employee=dict(InstanceId=OWNER),User=dict(InstanceId=OWNER),ESigRequirement=None,
            ESigDetails=[],AdditionalESigReqs=[],DataCollectionDef=None,EmailGroup=None,LabelCount=1,
            ProcessESignatures=True,PrinterLabelDefinition=echo(dict(instanceId=SPEC,name='L',revision='1',useROR=False)))
        return json.dumps(d|s['reply'])

    monkeypatch.setattr(x.q,'sql_rows',sql)
    monkeypatch.setattr(x.q,'ncr_snapshot',AsyncMock(side_effect=lambda *args:s['report'].copy()))
    monkeypatch.setattr(x.q,'container_identity',AsyncMock(return_value=(dict(instanceId=CID,name='C'),dict(Status=1))))
    monkeypatch.setattr(x,'native_contract',schema)
    monkeypatch.setattr(labels,'request',preview)
    return s


def prepare(service,**kw):
    args=dict(label_definition='L',label_revision='1',print_queue='Q',container_instance_id=CID)
    if service=='PrintPELabel':
        return result(x.prepare_quality_lifecycle_action('print_production_label','E',EVENT,'Org','First',**(args|kw)))
    reprint=service=='ReprintNCRLabel'
    args.update(report_id=EVENT,container_name='C',print_reason='Damaged' if reprint else 'First')
    if reprint:
        args['label_history_id']=DETAIL
    return result(p.prepare_nonconformance_report('reprint_label' if reprint else 'print_label','N',**(args|kw)))


@pytest.mark.parametrize('service',list(DOC))
def test_cycle(target,service):
    if service=='ReprintNCRLabel':
        target['labels']=[target['original']]
    ready=prepare(service)
    assert ready.get('state')=='ready',ready
    assert ready['confirmation_required'] and not target['posts']
    ids=ready['plan_id'],ready['plan_digest']
    assert 'physical_print' in p.confirmation_summary(*ids)
    assert execute(ready)['state']=='unknown'
    assert 'error' in execute(ready)
    [(name,body)]=target['posts']
    assert name==service and body['container']['instanceId']==CID
    if service=='PrintPELabel':
        assert body['productionEvent']['instanceId']==EVENT and body['labelCount']==1
        assert 'qualityObject' not in body and body['printerLabelDefinition']['revision']=='1'
    else:
        assert body['nonconformanceReport']['instanceId']==EVENT and 'printerLabelDefinition' not in body
        if service=='PrintNCRLabel':
            assert 'labelCount' not in body
        else:
            assert body['labelHistorySummary']['instanceId']==DETAIL and body['labelCount']==1
    checked=result(p.inspect_quality_transaction(*ids))
    assert not checked['retry_allowed'] and not checked['physical_print_verified']


@pytest.mark.parametrize('patch',[dict(HistoryId=OTHER),dict(ContainerId=OTHER),dict(PrintQueueId=SPEC),
    dict(ReversalStatus=2),dict(TxnType=7314),dict(LabelCount=2)])
def test_wrong_history(target,patch):
    target['labels']=[target['original']|patch]
    assert 'error' in prepare('ReprintNCRLabel')
    assert 'error' in prepare('PrintNCRLabel')


@pytest.mark.parametrize('patch',[dict(NCRStatus=2),dict(EscalatedEventId=OTHER),dict(ContainerId=OTHER)])
def test_report(target,patch):
    target['report'].update(patch)
    assert 'error' in prepare('PrintNCRLabel')


@pytest.mark.parametrize('patch',[dict(LabelCount=2),dict(PrinterLabelDefinition={}),dict(User=dict(InstanceId=OTHER)),
                                  dict(ESigRequirement=dict(Name='required'))])
def test_derived_fields(target,patch):
    target['reply']=patch
    assert 'error' in prepare('PrintNCRLabel')


def test_ncr_drift(target):
    ready=prepare('PrintNCRLabel')
    target['report']['ChangeCount']=2
    execute(ready)
    assert not target['posts']
    assert 'error' in prepare('PrintNCRLabel',failure_codes=['A'])
    assert 'error' in prepare('PrintNCRLabel',label_history_id=DETAIL)


@pytest.mark.parametrize('field',['category','container','multiple','creation'])
def test_pe(target,field):
    if field=='category':
        target['event']['Category']=1
    elif field=='container':
        target['lots'][0]['ContainerId']=OTHER
    elif field=='multiple':
        target['lots']*=2
    else:
        target['creation_rows'][0]['ReversalStatus']=2
    assert 'error' in prepare('PrintPELabel')
    assert not target['posts']


def test_routing():
    import asyncio
    from agent.llm_client import register_tools
    from agent.tool_routing import select_tools
    from tools import get_tool_func
    tools=asyncio.run(register_tools())
    for prompt,name,action in [('打印生产事件标签','prepare_quality_lifecycle_action','print_production_label'),
                               ('NCR 标签补印','prepare_nonconformance_report','reprint_label'),
                               ('PrintNCRLabel','prepare_nonconformance_report','print_label')]:
        selected=select_tools(tools,[dict(role='user',content=prompt)])
        [tool]=[t['function'] for t in selected if t['function']['name']==name]
        assert callable(get_tool_func(name))
        assert action in tool['parameters']['properties']['action']['enum']


@pytest.mark.parametrize('service',list(DOC))
def test_container_scope(target,service):
    if service=='ReprintNCRLabel':
        target['labels']=[target['original']]
    ready=prepare(service)
    snap=result(p.get_quality_transaction_plan(ready['plan_id']))['snapshot']
    assert 'runtime:container:id:'+CID in p.resource_sets(snap)[1]


def test_pe_drift(target):
    ready=prepare('PrintPELabel')
    target['lots'][0]=dict(target['lots'][0],ChangeCount=2)
    execute(ready)
    assert not target['posts']
