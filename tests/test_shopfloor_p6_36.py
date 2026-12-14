import asyncio
import json
from contextlib import nullcontext
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest

from core import signature_channel
from tests.test_shopfloor_p6_18 import ACTOR,OTHER,business,ledger,r,run
from tests.test_quality_event_triage import echo
from tools import collection_submission,export_import_control as ctrl

DOC=json.loads((Path(__file__).parents[1]/'docs/shopfloor-p6-36-contract.json').read_bytes())
STAMP='2026-12-15T01:00:00Z'


@pytest.fixture
def job(business,monkeypatch,tmp_path):
    s=dict(header=dict(ExportImportHeaderId='15',ExportImportType=1,ExportImportName='A',Status=1,
        ProcessedObjectCount=0,TotalObjectCount=1,TargetSystemCount=0,TrackableObjectName=None,
        ProcessStartDateGMT=STAMP,LastUpdateDateGMT=STAMP),
        owner=dict(ExportImportUserId=ACTOR,GenerateExportFile=False,ExportDateGMT=STAMP,HasDocument=0),
        worker=dict(ExportImportQueueId=1,RequestAction=1,CreationDate=STAMP,LockDigest='a'*64),
        queue=[dict(RequestAction=1,CreationDate=STAMP,HasLock=1)],
        items=[dict(ExportImportDetailId=1,ExportImportSequence=1,ObjectName='M',Status=0)],
        previews=[],writes=[],reply={},response={},contract=deepcopy(DOC))

    async def query(sql):
        if 'FROM ExportImportHeader' in sql:
            if 'ExportImportUserId' in sql:return [s['owner'].copy()]
            assert 'AND ExportImportHeaderId=' not in sql
            return [s['header'].copy()]*s.get('matches',1)
        assert 'ExportImportHeaderId=15' in sql
        if 'FROM ExportImportQueue' in sql:
            if 'HASHBYTES' in sql:
                assert 'varchar(100),LockGUID' in sql
                return [s['worker'].copy()]
            assert 'NULLIF(LTRIM(RTRIM(LockGUID))' in sql
            return deepcopy(s['queue'])
        if 'FROM ExportImportTarget' in sql:return s.get('targets',[])
        if 'GROUP BY Status' in sql:return []
        if 'FROM ExportImportDetail' in sql:return deepcopy(s['items'])
        if 'FROM ExportImportLog' in sql:return s.get('successes',[])
        raise AssertionError(sql)

    def reply(inputs):
        return dict(echo(inputs),Employee=dict(InstanceId=ACTOR),User=dict(InstanceId=ACTOR))

    async def request(method,path,**kw):
        if method=='GET':
            assert path=='/swagger/ExportImportController/swagger.json'
            return json.dumps(s['contract'])
        assert path==ctrl.BASE+'/PerformEvent' and kw['body']['event']=={'eventName':'Load'}
        assert kw['require_stable_session'] and kw['bound_headers']=={'Authorization':'secret'}
        s['previews'].append(path)
        return json.dumps(reply(kw['body']['inputData'])|s['reply'])

    async def post(method,url,**kw):
        assert method=='POST' and url.endswith(ctrl.BASE+'/Execute/AdvancedPerformEvent')
        assert kw['headers']=={'Authorization':'secret'} and not kw['follow_redirects']
        body=kw['json']
        s['writes'].append(body)
        if s.get('timeout'):raise TimeoutError()
        d=reply(body['beforeEventData'])|dict(CompletionMsg='native-private')|s['response']
        return SimpleNamespace(status_code=s.get('http',200),text=json.dumps(d))

    monkeypatch.setattr(collection_submission,'PLAN_DB',tmp_path/'collection.db')
    monkeypatch.setattr(r,'query_rows',query)
    monkeypatch.setattr(r,'request',request)
    monkeypatch.setattr(ctrl,'verified_channel',nullcontext)
    monkeypatch.setattr(signature_channel,'verified_channel',nullcontext)
    monkeypatch.setattr(ctrl.auth,'capture_headers',lambda service:{'Authorization':'secret'})
    monkeypatch.setattr(ledger,'get_client',lambda:SimpleNamespace(request=post))
    return s


def setup(s,action,kind='export'):
    s['header'].update(Status={'stop':1,'resume':4,'restart':3}[action],ExportImportType=1 if kind=='export' else 2)
    if action!='stop':s['queue'].clear()


def prepare(action='stop',kind='export',**kw):
    args=dict(action=action,task_name='A',task_type=kind,header_id=15,expected_update_gmt=STAMP,
              comments='Review',allow_async_control=True)
    return run(r.prepare_export_import_control(**(args|kw)))


def plan(*args):
    ready=prepare(*args)
    assert ready.get('state')=='ready',ready
    assert ready['confirmation_required']
    return ready['plan_id'],ready['plan_digest']


@pytest.mark.parametrize('kind',['export','import'])
@pytest.mark.parametrize('action,event',[('stop','StopProcess'),('resume','ResumeProcess'),('restart','RestartProcess')])
def test_cycle(job,kind,action,event):
    setup(job,action,kind)
    ids=plan(action,kind)
    summary=ledger.confirmation_summary(*ids)
    assert event in summary and 'secret' not in summary and not job['writes']
    result=run(ledger.execute_resource_change(*ids))
    assert result['state']=='unknown' and result['controller_ack'] and 'native-private' not in str(result)
    assert 'error' in run(ledger.execute_resource_change(*ids))
    assert 'error' in prepare(action,kind)
    assert not run(ledger.reconcile_resource_change(*ids))['verified_success']
    job['queue'].clear()
    job['header'].update(Status=4 if action=='stop' else 2,ProcessedObjectCount=0 if action=='stop' else 1,
                         LastUpdateDateGMT='2026-12-15T01:02:00Z')
    evidence=run(ledger.reconcile_resource_change(*ids))
    assert evidence['verified_success'] and evidence['request_only']
    [wire]=job['writes']
    assert set(wire)=={'beforeEventData','firstEvent'} and wire['firstEvent']==dict(eventName=event)
    assert set(wire['beforeEventData'])=={'exportImportName','exportImportType','deleteExportContent','comments'}
    assert wire['beforeEventData']['deleteExportContent'] is False


@pytest.mark.parametrize('case',['duplicate','wrong_owner','remote','target','free','second','stale','actor','contract','task','consent'])
def test_invalid(job,case):
    if case=='duplicate':job['matches']=2
    if case=='wrong_owner':job['owner']['ExportImportUserId']=OTHER
    if case=='remote':job['header']['TargetSystemCount']=1
    if case=='target':job['targets']=[{}]
    if case=='free':job['queue'][0]['HasLock']=0
    if case=='second':job['queue']*=2
    if case=='stale':job['header']['LastUpdateDateGMT']='other'
    if case=='actor':job['reply']['User']=dict(InstanceId=OTHER)
    if case=='contract':job['contract']['paths'].clear()
    if case=='task':job['reply']['ExportImportName']='B'
    assert 'error' in prepare(allow_async_control=case!='consent')
    assert not job['writes']


@pytest.mark.parametrize('case',['partial','file','log','queued','details'])
def test_unsafe_import(job,case):
    setup(job,'resume','import')
    if case=='partial':job['header'].update(ProcessedObjectCount=1,TotalObjectCount=2)
    if case=='file':job['owner']['GenerateExportFile']=True
    if case=='log':job['successes']=[{}]
    if case=='queued':job['queue'].append(dict(RequestAction=2,CreationDate=STAMP,HasLock=0))
    if case=='details':job['items'].clear()
    assert 'error' in prepare('resume','import')
    assert not job['writes']


def test_worker_change(job):
    ids=plan()
    job['worker']['LockDigest']='b'*64
    assert 'error' in run(ledger.execute_resource_change(*ids))
    assert not job['writes']


@pytest.mark.parametrize('case',['timeout','http','wrong_marker'])
def test_unknown(job,case):
    ids=plan()
    if case=='timeout':job['timeout']=True
    if case=='http':job['http']=500
    if case=='wrong_marker':job['response']['Comments']='other'
    result=run(ledger.execute_resource_change(*ids))
    assert result['state']=='unknown' and not result['retry_allowed']
    job['queue'].clear()
    job['header'].update(Status=4,LastUpdateDateGMT='2026-12-15T01:02:00Z')
    assert not run(ledger.reconcile_resource_change(*ids))['verified_success']
    assert len(job['writes'])==1


def test_route():
    from agent.llm_client import register_tools
    from agent.tool_routing import select_tools
    from tools import get_tool_func
    registry=asyncio.run(register_tools())
    for prompt in ('恢复导出任务','StopProcess','重启导入任务'):
        names={t['function']['name'] for t in select_tools(registry,[dict(role='user',content=prompt)])}
        for name in ('list_export_import_queue','get_export_import_progress','prepare_export_import_control'):
            assert callable(get_tool_func(name)) and name in names


def test_queue(monkeypatch):
    rows=[dict(ExportImportHeaderId=i,ExportImportName='job',ExportImportType=2,Status=1,
               QueueCount=1,LockedCount=1,ProcessedObjectCount=2,TotalObjectCount=4,LastUpdateDateGMT=STAMP,
               LockGUID='private') for i in (14,10,6)]

    async def query(sql):
        assert 'TOP 3' in sql and 'h.ExportImportType=2 AND h.Status=1' in sql
        return rows[2:] if 'h.ExportImportHeaderId<10' in sql else rows

    monkeypatch.setattr(r,'query_rows',query)
    first=run(r.list_export_import_queue('import','running',2))
    assert first['next_before_header_id']==10 and len(first['items'])==2
    assert 'private' not in str(first) and first['items'][0]['locked_count']==1
    second=run(r.list_export_import_queue('import','running',2,10))
    assert second['next_before_header_id'] is None and second['items'][0]['header_id']==6
    rows[0]['LockedCount']=2
    assert 'error' in run(r.list_export_import_queue('import','running',2))
    assert 'error' in run(r.list_export_import_queue('import','running',51))


def test_progress_can_continue_only_for_export(job):
    setup(job,'resume')
    job['header'].update(ProcessedObjectCount=1,TotalObjectCount=2)
    job['items'].append(dict(ExportImportDetailId=2,ExportImportSequence=2,ObjectName='N',Status=1))
    ids=plan('resume')
    job['items'][0]['ObjectName']='changed'
    assert 'error' in run(ledger.execute_resource_change(*ids))
    assert not job['writes']


def test_older_state_not_success(job):
    ids=plan()
    run(ledger.execute_resource_change(*ids))
    job['queue'].clear()
    job['header'].update(Status=4,LastUpdateDateGMT='2026-12-15T00:59:00Z')
    assert not run(ledger.reconcile_resource_change(*ids))['verified_success']
