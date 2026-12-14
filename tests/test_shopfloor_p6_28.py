import json
from pathlib import Path

import pytest

from tests.test_shopfloor_p6_11 import (site,data_env,draft_env,submission_env,update_env,triage_env,EVENT,
    OWNER,OTHER,SPEC,DETAIL,TOKEN,result,execute,x,p,echo)
from tools import quality_event_labels as labels

DOC=json.loads((Path(__file__).parents[1]/'docs/shopfloor-p6-28-contract.json').read_bytes())
MID,TX='a'*16,'b'*16


@pytest.fixture
def printer(site,monkeypatch):
    s=site
    s.update(reply={},queue={},template={},original=dict(HistoryId=EVENT,HistoryMainlineId=MID,TxnId=TX,
        TxnType=8174,TxnTypeName='PrintQualityObjectLabel',ReversalStatus=1,ContainerId=None,
        LabelHistorySummaryId=DETAIL,LabelCount=1,PrinterLabelDefinitionId=SPEC,PrintQueueId=OTHER),labels=[])
    old=x.q.sql_rows

    async def sql(query,maximum):
        if 'JOIN LabelHistorySummary' in query:
            assert EVENT in query
            return s['labels']
        return await old(query,maximum)

    async def resolve(self,entity,ref,revisioned):
        if entity=='PrintQueues':
            return dict(Name='Q',InstanceID=OTHER,ChangeCount=1,IsFrozen=False,OutputToFile=False)|s['queue']
        assert entity=='PrinterLabelDefinitions'
        return dict(Name='L',Revision='1',InstanceID=SPEC,ChangeCount=1,Status=1,IsFrozen=False)|s['template']

    async def schema(service):
        return DOC[service][service],DOC[service]

    async def preview(method,path,**kw):
        assert kw['params']['execute']=='false' and kw['bound_headers']['Authorization']==TOKEN
        d=echo(kw['body'])
        d.update(Employee=dict(InstanceId=OWNER),User=dict(InstanceId=OWNER),ESigRequirement=None,
            ESigDetails=[],AdditionalESigReqs=[],DataCollectionDef=None,EmailGroup=None,Container=None,
            ProcessESignatures=True,PrinterLabelDefinition=echo(dict(instanceId=SPEC,name='L',revision='1',useROR=False)))
        return json.dumps(d|s['reply'])

    monkeypatch.setattr(x.q,'sql_rows',sql)
    monkeypatch.setattr(x,'native_contract',schema)
    monkeypatch.setattr(x.ReadContext,'resolve',resolve)
    monkeypatch.setattr(labels,'request',preview)
    return s


def prepare(reprint=False,**kw):
    args=dict(label_definition='L',label_revision='1',print_queue='Q')
    if reprint:
        args.update(label_history_id=DETAIL)
    return result(x.prepare_quality_lifecycle_action('reprint_label' if reprint else 'print_label',
                  'E',EVENT,'Org','Damaged',**(args|kw)))


@pytest.mark.parametrize('reprint',[False,True])
def test_print(printer,reprint):
    if reprint:
        printer['labels']=[printer['original']]
    ready=prepare(reprint)
    assert ready.get('state')=='ready',ready
    assert not printer['posts']
    ids=ready['plan_id'],ready['plan_digest']
    assert 'physical_print' in p.confirmation_summary(*ids)
    assert execute(ready)['state']=='unknown'
    assert 'error' in execute(ready)
    [(service,body)]=printer['posts']
    assert body['labelCount']==1 and body['qualityObject']['instanceId']==EVENT
    assert service==('ReprintQualityObjectLabel' if reprint else 'PrintQualityObjectLabel')
    if reprint:
        assert body['labelHistorySummary']['instanceId']==DETAIL and 'printerLabelDefinition' not in body
        assert body['selectedHistoryMainline']['instanceId']==MID
    else:
        assert body['printerLabelDefinition']['useROR'] is False
    checked=result(p.inspect_quality_transaction(*ids))
    assert not checked['retry_allowed'] and not checked['physical_print_verified']


@pytest.mark.parametrize('patch',[dict(HistoryId=OTHER),dict(LabelCount=2),dict(ReversalStatus=2),
    dict(PrinterLabelDefinitionId=OTHER),dict(PrintQueueId=SPEC),dict(TxnType=8175),dict(LabelHistorySummaryId=OTHER)])
def test_wrong_original(printer,patch):
    printer['labels']=[printer['original']|patch]
    assert 'error' in prepare(True)
    assert 'error' in prepare()
    assert not printer['posts']


@pytest.mark.parametrize('patch',[dict(queue=dict(OutputToFile=True)),dict(template=dict(IsFrozen=True)),
    dict(reply=dict(LabelCount=2)),dict(reply=dict(User=dict(InstanceId=OTHER))),
    dict(reply=dict(ESigRequirement={'Name':'signed'})),dict(reply=dict(PrinterLabelDefinition={}))])
def test_bad_context(printer,patch):
    printer.update(patch)
    assert 'error' in prepare()
    assert not printer['posts']


def test_changed_queue(printer):
    ready=prepare()
    printer['queue']=dict(ChangeCount=2)
    execute(ready)
    assert not printer['posts']


def test_duplicate_history(printer):
    printer['labels']=[printer['original']]*2
    assert 'error' in prepare(True)
    assert 'error' in prepare(label_history_id=DETAIL)
    assert not printer['posts']


def test_wrong_count_contract(printer,monkeypatch):
    prop=DOC['PrintQualityObjectLabel']['PrintQualityObjectLabel']['properties']['labelCount']
    monkeypatch.setitem(prop,'description','changed')
    assert 'error' in prepare()
    assert not printer['posts']


def test_priorities():
    import csv
    from collections import Counter
    path=Path(__file__).parents[1]/'docs/shopfloor-p6-28-priorities.csv'
    with path.open(encoding='utf-8-sig') as f:
        rows=list(csv.DictReader(f))
    assert len({r['分组'] for r in rows})==77
    assert Counter(r['分级'] for r in rows)=={'P1':3,'P2':4,'P3':17,'契约受限':2,'抽象':27,'待辨明':22,'已接入':2}
    assert all((r['IsAbstract']=='True')==(r['分级']=='抽象') and r['核验重点'] for r in rows)
    assert {r['分组'] for r in rows if r['分级']=='已接入'}==set(DOC)


def test_routing():
    import asyncio
    from agent.llm_client import register_tools
    from agent.tool_routing import select_tools
    from tools import get_tool_func
    tools=asyncio.run(register_tools())
    name='prepare_quality_lifecycle_action'
    assert callable(get_tool_func(name))
    for prompt in ['打印质量事件标签','质量事件补印','ReprintQualityObjectLabel']:
        selected=select_tools(tools,[dict(role='user',content=prompt)])
        [tool]=[t['function'] for t in selected if t['function']['name']==name]
        assert x.LABELS<=set(tool['parameters']['properties']['action']['enum'])
