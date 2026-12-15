import asyncio
import json
from contextlib import nullcontext
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from core import signature_channel
from tests.test_shopfloor_p6_18 import ACTOR,OTHER,business,ledger,r,run
from tests.test_quality_event_triage import echo
from tools import collection_submission,shopfloor_exchange as ex,shopfloor_review as review

DOC=json.loads((Path(__file__).parents[1]/'docs/shopfloor-p6-37-contract.json').read_bytes())
OID,TX,MID,GID,EID,DID=[f'{i:016x}' for i in range(310,316)]
URL='https://example.invalid/notify'
TARGET=[OID,URL,'Hub','Ops']


@pytest.fixture
def site(business,monkeypatch,tmp_path):
    s=dict(writes=[],loads=[],reply={},tasks=[],existing=[],linked=[],history=[],
           model=dict(ObjectInstanceId=OID,ObjectName='Unit',ChangeCount=1,IsFrozen=False,CDOTypeId=2270),
           head=dict(ExportImportHeaderId=12,ExportImportName='Set',ExportImportType=3,Status=2,
                     ExportImportUserId=ACTOR,TotalObjectCount=1,TrackableObjectName=None),
           item=dict(ImportContentsId=1,ObjectInstanceId=OID,ObjectTypeName='UOM',ObjectTypeId=2270,
                     ObjectName='Unit',ObjectRevision=None,ObjectIsROR=False,ObjectAlreadyExists=False,
                     ObjectIsModified=False,ContentDigest='a'*64),
           cfg=dict(SignalRConfigurationId=OID,SignalRConfigurationName='Site',ChangeCount=1,
                    HubName='Hub',ServerURL=URL,IsFrozen=False))

    async def query(sql):
        if 'FROM ExportImportHeader WHERE ExportImportName LIKE' in sql:return [s['head'].copy()]
        if 'FROM ExportImportHeader' in sql:return deepcopy(s['tasks'])
        if 'FROM ImportContents' in sql:return [s['item'].copy()]
        if 'FROM ImportHeaderData WHERE ImportSetHeaderId' in sql:return s['linked']
        if 'FROM ImportHeaderData' in sql:return [dict(ImportSetHeaderId=12,ImportIfExists=False,ImportActionIfModified=1)]
        if 'FROM ExportImportDetail' in sql:return [s['item'].copy()]
        if 'FROM ExportImportQueue' in sql or 'FROM ModelingInstanceLock' in sql:return []
        if 'FROM SignalRConfiguration' in sql:return [s['cfg'].copy()]
        if 'FROM UOM WHERE' in sql:return s['existing'] if ' OR ' in sql else [s['model'].copy()]
        if 'FROM HistoryMainline' in sql:return s['history']
        raise AssertionError(sql)

    async def contract(service):
        return DOC[service][service],DOC[service]

    async def load(method,path,body,params,**kw):
        if body['event']==dict(eventName='GetImportContents'):
            assert path=='/api/Import/PerformEvent' and body['inputData']==dict(importSetName='Set',exportImportName='Task')
            return json.dumps(dict(ImportSetName='Set',Employee=dict(InstanceId=ACTOR),User=dict(InstanceId=ACTOR),
                ImportContents=[dict(ObjectInstanceId=OID,ObjectName='Unit',ObjectTypeName='UOM',ObjectType=2270,
                ObjectAlreadyExists=False,ObjectIsModified=s.get('changed',False),IsROR=False)]))
        assert path.endswith('/PerformEvent') and body['event']==dict(eventName='Load')
        assert kw['bound_headers']=={'Authorization':'secret'} and kw['require_stable_session']
        service=path.split('/')[-2]
        s['loads'].append(service)
        d=dict(echo(body['inputData']),Employee=dict(InstanceId=ACTOR),User=dict(InstanceId=ACTOR),
               ExportImportType=1 if service=='Export' else 2,ProcessESignatures=True,
               ESigRequirement=None,ESigDetails=[],AdditionalESigReqs=[],DataCollectionDef=None,EmailGroup=None)
        return json.dumps(d|s['reply'])

    async def post(method,url,**kw):
        assert kw['headers']=={'Authorization':'secret'} and not kw['follow_redirects']
        assert kw['params']['execute']=='true'
        s['writes'].append((url.split('/')[-1],kw['json']))
        reply=dict(Employee=dict(InstanceId=ACTOR),User=dict(InstanceId=ACTOR),CompletionMsg='private',
                   Comments=kw['json']['comments'])
        return SimpleNamespace(status_code=200,text=json.dumps(reply))

    monkeypatch.setenv('CAMSTAR_EXPORT_LOCATION',r'C:\Local\Exports')
    monkeypatch.setenv('CAMSTAR_SIGNALR_TARGETS',json.dumps([TARGET]))
    monkeypatch.setattr(collection_submission,'PLAN_DB',tmp_path/'collection.db')
    monkeypatch.setattr(r,'query_rows',query)
    monkeypatch.setattr(r,'request',load)
    monkeypatch.setattr(ex,'native_contract',contract)
    monkeypatch.setattr(ex,'verified_channel',nullcontext)
    monkeypatch.setattr(signature_channel,'verified_channel',nullcontext)
    monkeypatch.setattr(ex.auth,'capture_headers',lambda service:{'Authorization':'secret'})
    monkeypatch.setattr(ledger,'get_client',lambda:SimpleNamespace(request=post))
    return s


def plan(action,**kw):
    args=dict(comments='review',allow_external_effects=True)
    if action=='broadcast':
        args.update(configuration_id=OID,configuration_name='Site',group_name='Ops',message='Test')
        return run(r.prepare_signalr_broadcast(**(args|kw)))
    args.update(action=action,task_name='Task',object_type='UOM',object_id=OID,object_name='Unit')
    if action=='import':
        args.update(import_set_name='Set',import_set_id=12)
    return run(r.prepare_model_transfer(**(args|kw)))


@pytest.mark.parametrize('action,service',[('export','Export'),('import','Import'),('broadcast','BroadcastMessageTxn')])
def test_cycle(site,action,service):
    ready=plan(action)
    assert ready.get('state')=='ready',ready
    ids=ready['plan_id'],ready['plan_digest']
    assert not site['writes'] and site['loads']==[service]
    summary=ledger.confirmation_summary(*ids)
    assert 'secret' not in summary and service in summary
    result=run(ledger.execute_resource_change(*ids))
    assert result.get('state')=='unknown' and 'private' not in str(result),result
    assert 'error' in run(ledger.execute_resource_change(*ids))
    assert not run(ledger.reconcile_resource_change(*ids))['verified_success']
    [(called,body)]=site['writes']
    assert called==service
    if action=='broadcast':
        assert body['message']=='Test' and body['groupName']=='Ops'
        site['history']=[dict(HistoryMainlineId=MID,TxnType=8955,TxnTypeName=service,EmployeeId=ACTOR,ReversalStatus=1)]
    else:
        site['tasks']=[dict(ExportImportHeaderId=13,ExportImportUserId=ACTOR,TotalObjectCount=1,Status=1,
            ExportImportType=1 if action=='export' else 2,TargetSystemCount=0,GenerateExportFile=False)]
        if action=='import':
            assert not body['importIfExists'] and body['importActionIfModified']==1
        else:
            assert not body['generateExportFile'] and body['details'][0]['objectInstanceId']==OID
    result=run(ledger.reconcile_resource_change(*ids))
    assert result.get('verified_success') and result['request_only'],result
    assert len(site['writes'])==1


@pytest.mark.parametrize('case',['exists','used','owner','modified','wrong','duplicate','wildcard','wrong_type','sign','target','url','consent'])
def test_block(site,case):
    action='import'
    args={}
    if case=='exists':site['existing']=[{}]
    if case=='used':site['linked']=[{}]
    if case=='owner':site['head']['ExportImportUserId']=OTHER
    if case=='modified':site['item']['ObjectIsModified']=True
    if case=='wrong':site['reply']['ImportIfExists']=True
    if case=='duplicate':site['tasks']=[{}]
    if case=='wildcard':args['import_set_name']='S_t'
    if case=='wrong_type':site['item']['ObjectTypeId']=1250
    if case in ('sign','target','url'):action='broadcast'
    if case=='sign':site['reply']['ESigRequirement']={'Name':'Sign'}
    if case=='target':args['group_name']='Unknown'
    if case=='url':site['cfg']['ServerURL']='https://example.invalid/other'
    if case=='consent':args['allow_external_effects']=False
    assert 'error' in plan(action,**args)
    assert not site['writes']


@pytest.mark.parametrize('action',['export','import','broadcast'])
def test_stale(site,action):
    ready=plan(action)
    if action=='export':site['model']['ChangeCount']+=1
    if action=='import':site['item']['ContentDigest']='b'*64
    if action=='broadcast':site['cfg']['ChangeCount']+=1
    assert 'error' in run(ledger.execute_resource_change(ready['plan_id'],ready['plan_digest']))
    assert not site['writes']


@pytest.fixture
def read(site,monkeypatch):
    s=site
    s.update(row=dict(ObjectId=OID,ObjectName='Object',LastRevTxnId=TX,FactoryId=ACTOR,
                      OriginalFactoryId=OTHER,ResourceId=OTHER),calls=[],bad=False)
    async def query(sql):
        if 'FROM Container c' in sql or 'FROM ResourceDef r' in sql:return [s['row'].copy()]
        if 'FROM HistoryMainline' in sql:return [dict(TxnId=TX,HistoryMainlineId=MID,ContainerId=OID,ResourceId=OID)]
        if 'FROM UIVirtualPage' in sql:return [dict(UIVirtualPageId=OID,UIVirtualPageName='Page',IsFrozen=False)]
        if 'FROM RoleDef' in sql:return [dict(RoleId=OTHER,RoleName='Role',IsFrozen=False)]
        if 'FROM RolePermission ' in sql:return [dict(RolePermissionId=TX)]
        if 'FROM RolePermissionModes' in sql:return [dict(Modes=3,Sequence=1)]
        if 'FROM DataCollectionDef' in sql:return [dict(SPCChartDefGroupId=GID,DataCollectionDefName='DC',
            DataCollectionDefRevision='1',UseSPCMatrix=False)]
        raise AssertionError(sql)
    async def request(method,path,body,params,**kw):
        s['calls'].append(path)
        if path.endswith('/RequestSelectionValues'):
            field=params['selectionValuesExpression']
            return json.dumps({field:dict(RecordCount=2 if s['bad'] else 1,RowCount=1,
                SelectionValuesEx=[dict(InstanceID=OTHER,Name='Yes' if field=='ApprovalDecision' else 'Role')])})
        assert body['event']['eventName'] in ('Load','GetLastTxnHistory')
        return json.dumps(dict(echo(body['inputData']),IsRemoteService=True,
                               HistoryCDOs=[dict(InstanceId=TX if s['bad'] else MID)]))
    monkeypatch.setattr(r,'query_rows',query)
    monkeypatch.setattr(r,'request',request)
    return s


@pytest.mark.parametrize('kind',['container','resource'])
def test_reversal(read,kind):
    assert not run(r.get_transaction_reversal_context(kind,OID,'Object'))['can_execute']
    read['bad']=True
    assert 'error' in run(r.get_transaction_reversal_context(kind,OID,'Object'))
    assert not read['writes']


def test_remote(read):
    assert run(r.get_remote_start_context(OID,'Object'))['factory_changed']
    assert read['calls']==['/api/RemoteStart/PerformEvent']


def test_page(read):
    assert run(r.get_page_role_permissions(OID,'Page',OTHER,'Role'))['role_candidate']
    read['bad']=True
    assert 'error' in run(r.get_page_role_permissions(OID,'Page',OTHER,'Role'))


@pytest.mark.parametrize('kind',['signature','plm'])
def test_decisions(read,kind,monkeypatch):
    from tools import package_maintenance as pm
    monkeypatch.setattr(pm,'context',AsyncMock(return_value=dict(package=dict(ChangePackageId=OID))))
    sheet=dict(ApprovalSheetId=MID,ApprovalSheetName='Sheet',Status=10,IsFrozen=False,
        entries=[dict(ApprovalSheetEntryId=EID,Status=10,IsFrozen=False)],decision_list=dict(IsFrozen=False),
        allowed_decisions=[dict(ApprovalDecisionId=OTHER,ApprovalDecisionName='Yes',IsFrozen=False)])
    monkeypatch.setattr(review.approval,'sheet_for',AsyncMock(return_value=sheet))
    data=run(r.get_change_package_context('Package',OID,decision_source=kind,approval_entry_id=EID))
    assert not data['decision_context']['approval_authorized']
    read['bad']=True
    assert 'error' in run(r.get_change_package_context('Package',OID,decision_source=kind,approval_entry_id=EID))


def test_spc(read,monkeypatch):
    group=dict(InstanceId=GID,ResolvedEntries=[dict(InstanceId=DID,Name='X')])
    monkeypatch.setattr(r.ReadContext,'get',AsyncMock(return_value=group))
    monkeypatch.setattr(review.charts,'read_chart',AsyncMock(return_value=dict(flags=dict(HoldConfigured=True))))
    data=run(r.get_inline_spc_context(DID,OID,'Object'))
    assert data['charts'][0]['flags']['HoldConfigured'] and not data['execution_enabled']
    group['ResolvedEntries']*=2
    assert 'error' in run(r.get_inline_spc_context(DID,OID,'Object'))


def test_import_native_disagreement(site):
    site['changed']=True
    assert 'error' in plan('import')
    assert not site['loads'] and not site['writes']


def test_unknown_job_blocks_controller(site):
    ready=plan('export')
    run(ledger.execute_resource_change(ready['plan_id'],ready['plan_digest']))
    with ledger.db_connect() as db,pytest.raises(ValueError):
        ledger.pending(db,dict(kind='export_control',environments=ledger.environments(),
                               resources=['export-import-name:task']))
    assert len(site['writes'])==1


def test_controller_context(site,monkeypatch):
    from tools import export_import_control as control,export_import_progress as jobs
    data=dict(header=dict(ExportImportHeaderId=8,Status=1,LastUpdateDateGMT='now'),
              queue=[],detail_counts=[],log_counts=[])
    monkeypatch.setattr(jobs,'progress',AsyncMock(side_effect=lambda *args:deepcopy(data)))
    monkeypatch.setattr(control,'source',AsyncMock(return_value=dict(task=dict(data,worker='private'))))
    info=run(r.get_export_import_progress('Task','export',8,include_control_context=True))
    assert info['control']['candidate']=='stop' and not info['control']['authorized']
    assert 'private' not in str(info)
    monkeypatch.setattr(control,'source',AsyncMock(side_effect=ValueError('private')))
    blocked=run(r.get_export_import_progress('Task','export',8,include_control_context=True))
    assert blocked['control']['candidate'] is None and 'private' not in str(blocked)


def test_disabled_locations(site,monkeypatch):
    monkeypatch.delenv('CAMSTAR_SIGNALR_TARGETS')
    monkeypatch.delenv('CAMSTAR_EXPORT_LOCATION')
    for task in ('export','broadcast'):
        assert 'error' in plan(task)
    assert not site['loads'] and not site['writes']


def test_routing():
    from agent.llm_client import register_tools
    from agent.tool_routing import select_tools
    from tools import get_tool_func
    registry=asyncio.run(register_tools())
    for prompt,tool in [('生产容器冲销','get_transaction_reversal_context'),('跨站开工','get_remote_start_context'),
            ('SignalR广播','prepare_signalr_broadcast'),('建模对象导入','prepare_model_transfer'),
            ('门户角色权限','get_page_role_permissions'),('InlineSPCTxn','get_inline_spc_context'),
            ('SignatureApproval','get_change_package_context')]:
        names={t['function']['name'] for t in select_tools(registry,[dict(role='user',content=prompt)])}
        assert callable(get_tool_func(tool)) and tool in names


def test_no_endpoint_inflation():
    import csv
    docs=Path(__file__).parents[1]/'docs'
    def rows(file):
        with (docs/file).open(encoding='utf-8-sig') as stream:
            return list(csv.DictReader(stream))
    services={i['分组'] for i in rows('shopfloor-p6-35-priorities.csv') if i['分级'].startswith('P')}
    tracked={(i['分组'],i['类别']) for i in rows('shopfloor-operations-review.csv')
             if i['分组'] in services and i['代表入口及执行链']}
    assert len(services)==11 and {n for n,k in tracked}==services
    assert {n for n,k in tracked if k=='主事务'}=={'Export','Import','BroadcastMessageTxn'}
    assert {n for n,k in tracked if k=='候选值'}=={
        'AssignPermissions','SignatureApproval','PLMApprovePackage','InlineSPCTxn',
        'ExportImportController','ResourceTxnRev','RemoteStart','ContainerTxnRev'}
    assert ('ExportImportController','带键高级事件') in tracked
