import asyncio
import json
from pathlib import Path

import pytest

from tests.test_shopfloor_p6_29 import (target,printer,site,data_env,draft_env,submission_env,update_env,
    triage_env,EVENT,OTHER,DETAIL,MID,TX,CID,result,execute,x,p,labels)

DOC=json.loads((Path(__file__).parents[1]/'docs/shopfloor-p6-35-contract.json').read_bytes())
FACTORY='e'*16


@pytest.fixture
def original(target,monkeypatch):
    s=target
    s['original'].update(TxnType=8345,TxnTypeName='PrintPELabel')
    s.update(labels=[s['original']],factory=dict(FactoryId=FACTORY,IsFrozen=False,ReprintReasonRequired=False,
        ChangeCount=1,PrinterLabelDefinitionName='L',Revision='1',PrintQueueName='Q'),
        tags=[dict(LabelHistoryDetailId=OTHER,HistoryId=EVENT,TxnId=TX,ChangeCount=1,
                   TagName='serial',TagValue='sensitive-value')])
    s['reply'].update(Factory=dict(InstanceId=FACTORY),HistoryId=dict(InstanceId=EVENT))
    old=x.q.sql_rows

    async def sql(query,maximum):
        if 'JOIN CurrentStatus cs ON cs.FactoryId' in query:
            assert CID in query and EVENT in query and MID in query
            return [s['factory'].copy()]
        if 'FROM LabelHistoryDetail' in query:
            assert DETAIL in query
            return s['tags']
        return await old(query,maximum)

    async def schema(service):
        assert service=='ReprintLabel'
        return DOC[service],DOC

    monkeypatch.setattr(x.q,'sql_rows',sql)
    monkeypatch.setattr(x,'native_contract',schema)
    return s


def prepare(**kw):
    args=dict(label_definition='L',label_revision='1',print_queue='Q',container_instance_id=CID,label_history_id=DETAIL)
    return result(x.prepare_quality_lifecycle_action('reprint_production_label','E',EVENT,'Org','Damaged',**(args|kw)))


def test_cycle(original):
    context=result(x.get_production_event_label_context('E',EVENT,'Org',CID))
    assert context.get('label_history_id')==DETAIL,context
    assert 'sensitive-value' not in str(context)
    ready=prepare()
    assert ready.get('state')=='ready',ready
    assert not original['posts']
    snap=result(p.get_quality_transaction_plan(ready['plan_id']))['snapshot']
    assert 'sensitive-value' not in str(snap)
    assert 'runtime:container:id:'+CID in p.resource_sets(snap)[1]
    assert 'physical_print' in p.confirmation_summary(ready['plan_id'],ready['plan_digest'])
    assert execute(ready)['state']=='unknown'
    assert 'error' in execute(ready)
    [(service,body)]=original['posts']
    assert service=='ReprintLabel'
    assert set(body)=={'labelCount','comments','labelHistorySummary','printQueue','selectedHistoryMainline'}
    assert body['labelHistorySummary']['instanceId']==DETAIL and body['selectedHistoryMainline']['instanceId']==MID
    assert body['labelCount']==1 and body['printQueue']['instanceId']==OTHER


@pytest.mark.parametrize('case',['wrong','duplicate','reason','tags','reversed','factory','echo','count','container','queue','frozen'])
def test_guard(original,case):
    if case=='wrong':original['original']['TxnType']=8174
    if case=='duplicate':original['labels']*=2
    if case=='reason':original['factory']['ReprintReasonRequired']=True
    if case=='tags':original['tags'][0]['HistoryId']=OTHER
    if case=='reversed':original['original']['ReversalStatus']=2
    if case=='factory':original['reply']['Factory']=dict(InstanceId=OTHER)
    if case=='echo':original['reply']['HistoryId']=dict(InstanceId=OTHER)
    if case=='count':original['reply']['LabelCount']=2
    if case=='container':original['original']['ContainerId']=OTHER
    if case=='queue':original['queue']['OutputToFile']=True
    if case=='frozen':original['factory']['IsFrozen']=True
    assert prepare().get('state')!='ready'
    assert not original['posts']


def test_changed_tags(original):
    ready=prepare()
    assert ready.get('state')=='ready',ready
    original['tags'][0]['TagValue']='changed'
    execute(ready)
    assert not original['posts']


def test_route():
    from agent.llm_client import register_tools
    from agent.tool_routing import select_tools
    from tools import get_tool_func
    registry=asyncio.run(register_tools())
    for prompt in ('生产事件补印','ReprintLabel'):
        names={t['function']['name'] for t in select_tools(registry,[dict(role='user',content=prompt)])}
        for name in ('get_production_event_label_context','prepare_quality_lifecycle_action'):
            assert callable(get_tool_func(name)) and name in names


@pytest.mark.parametrize('kind,typ',[('export',1),('import',2),('import_set',3)])
def test_job(monkeypatch,kind,typ):
    from tools import resource_operations as r
    header=dict(ExportImportHeaderId='15',ExportImportType=typ,ExportImportName='A',Status='1',
                ProcessedObjectCount=1,TotalObjectCount=2,TargetSystemCount=1,TrackableObjectName='Package',
                ProcessStartDateGMT='start',LastUpdateDateGMT='update',CompletionMessage='secret')
    calls=[]

    async def query(sql):
        calls.append(sql)
        assert 'CompletionMessage' not in sql and 'ExportData' not in sql
        if 'FROM ExportImportHeader' in sql:
            assert 'ExportImportHeaderId=15' in sql
            return [header.copy()]
        assert 'ExportImportHeaderId=15' in sql
        if 'FROM ExportImportQueue' in sql:return [dict(RequestAction=1,CreationDate=None,HasLock='1',LockGUID='secret')]
        if 'FROM ExportImportLog' in sql:return [dict(Status=2,Records='5')]
        if 'FROM ExportImportDetail' in sql:return [dict(Status=2,Records='1')]
        raise AssertionError(sql)

    monkeypatch.setattr(r,'query_rows',query)
    info=result(r.get_export_import_progress('A',kind,15))
    assert info['header_status']=='InProcess' and len(calls)==8
    assert info['queue'][0]['has_lock'] and 'secret' not in str(info)
    assert info['detail_counts'][0]['records']==1 and info['log_counts'][0]['records']==5
    assert 'error' in result(r.get_export_import_progress('B',kind,15))
    assert 'error' in result(r.get_export_import_progress('A',kind,-1))


@pytest.mark.parametrize('case',['duplicate','drift','missing'])
def test_unstable_job(monkeypatch,case):
    from tools import resource_operations as r
    versions=iter([1,2])

    async def query(sql):
        if 'FROM ExportImportHeader' not in sql:return []
        item=dict(ExportImportHeaderId=12,ExportImportType=1,ExportImportName='A',Status=next(versions),
                  ProcessedObjectCount=1,TotalObjectCount=2,TargetSystemCount=1,TrackableObjectName='Package',
                  ProcessStartDateGMT='start',LastUpdateDateGMT='update')
        return [item]*{'duplicate':2,'missing':0,'drift':1}[case]

    monkeypatch.setattr(r,'query_rows',query)
    assert 'error' in result(r.get_export_import_progress('A','export'))


def test_inventory():
    import csv
    from collections import Counter
    def read(n):
        with (Path(__file__).parents[1]/'docs'/('shopfloor-'+n+'.csv')).open(encoding='utf-8-sig') as f:
            return list(csv.DictReader(f))
    baseline={v['分组']:v for v in read('p6-32-priorities') if v['分级'] not in ('已接入','P1','P2')}
    rows=read('p6-35-priorities')
    assert len(rows)==len(baseline)==63 and {v['分组'] for v in rows}==baseline.keys()
    assert Counter(v['分级'] for v in rows)==dict(已接入=1,P1=1,P2=3,P3=7,契约受限=2,变体=7,
        内部或弃用=3,框架父类=11,抽象=27,复用现有入口=1)
    for v in rows:
        assert v['Swagger SHA256']==baseline[v['分组']]['Swagger SHA256']
        assert v['P6-32 分级']==baseline[v['分组']]['分级']
        assert (v['分级']=='抽象')==(v['IsAbstract']=='True')
    assert [v['分组'] for v in rows if v['分级']=='已接入']==['ReprintLabel']


@pytest.mark.parametrize('restricted',[7308,8345,8175])
def test_signature_policy(original,monkeypatch,restricted):
    read=x.life.source
    async def guarded(*args,**kw):
        before=await read(*args,**kw)
        before['organization']['QualityESigTxns']=[restricted]
        return before
    monkeypatch.setattr(x.life,'source',guarded)
    assert prepare().get('state')!='ready'
    assert not original['posts']
