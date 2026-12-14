import json
from contextlib import nullcontext
from copy import deepcopy
from pathlib import Path

import pytest

from core import signature_channel
from tests.test_quality_event_triage import echo
from tests.test_shopfloor_p6_18 import ACTOR
from tests.test_shopfloor_p6_25 import package,business,r,ledger,run,OID,WF,SRC,DST,PATH,OTHER
from tools import package_deployment as pd, collection_submission

DOC=json.loads((Path(__file__).parents[1]/'docs/shopfloor-p6-33-contract.json').read_bytes())
T,D,H,I=[f'{n:016x}' for n in range(801,805)]
ARGS=dict(deploy=dict(workflow_id=WF,workflow_revision='A',step_id=SRC,path_id=PATH,to_step_id=DST,target_system_id=T),
          reprocess=dict(target_system_id=T,deployment_id=D,header_id=H,detail_ids=[I]),
          activate=dict(source_system_name='Site',package_import_name='Original',import_name='Import',import_set_name='Set'))


@pytest.fixture
def site(package,monkeypatch,tmp_path):
    s=package
    s.update(deps=[],acts=[],reply={},previews=[],history=[],details=[])
    s['meta'].update(s['package'],CDOTypeId=8477,CPExportStatus=0,CPImportStatus=0,SourceSystemName=None,
                     HasFile='0',FileName=None,OwnerName='Owner')
    old=r.query_rows

    async def query(sql):
        if 'SELECT 1 AS Blocked' in sql:return await old(sql)
        if 'FROM ChangePackageTarget t JOIN' in sql:
            return [dict(ChangePackageTargetId=OTHER,ParentId=OID,TargetSystemId=T,TargetSystemName='Site',
                         SystemName='Site',IsFrozen=False)]
        if 'FROM ChangePackageTarget ' in sql:return [dict(TargetSystemId=T,TargetSystemName='Site')]
        if 'FROM TargetSystem ' in sql:return [dict(IsSourceSystem=False)]
        if 'FROM ApprovalSheet WHERE' in sql:return []
        if 'FROM CPDeployment ' in sql:return deepcopy(s['deps'])
        if 'FROM CPActivation WHERE ImportName' in sql:return []
        if 'FROM CPActivation ' in sql:return deepcopy(s['acts'])
        if 'FROM TargetDeploymentHeader ' in sql:return [deepcopy(s['head'])]
        if 'FROM TargetDeployment WHERE Export' in sql:return [dict(TargetDeploymentId=I)]
        if 'FROM TargetDeployment ' in sql:return deepcopy(s['details'])
        if 'FROM ExportImportTarget ' in sql:
            return [dict(TargetSystemId=T,TrackableObjectId=OID,ExportImportName='XML',Status=2,ExportImportType=1)]
        if 'FROM ExportImportHeader WHERE ExportImportName IN' in sql:return []
        if 'FROM ExportImportHeader ' in sql:
            return [dict(TrackableObjectName='Package',ExportSiteName='Site',Status=2,ExportImportType=2)]
        if 'FROM HistoryMainline ' in sql:return [s['header']] if 'TxnType' in s['header'] else []
        if 'FROM DeployToTargets ' in sql:return [dict(TargetSystemId=T)]
        if 'SELECT TOP 2 s.WorkflowStepId' in sql:return [dict(WorkflowStepId=DST)]
        if 'History WHERE' in sql:return s['history']
        return await old(sql)

    async def contract(service):
        return DOC[service][service],DOC[service]

    async def preview(method,path,body,params,**kw):
        if path.endswith('/PerformEvent'):
            assert body['event']==dict(eventName='Load') and 'execute' not in params
            return json.dumps(dict(Employee=dict(InstanceId=ACTOR),User=dict(InstanceId=ACTOR),
                ChangePackage=dict(InstanceId=OID),ModelingImportFile=s.get('file','C:/Processing/Data.xml'),
                PreReqsActivatedFlag=True))
        assert params['execute']=='false' and kw['require_stable_session']
        assert kw['bound_headers']=={'Authorization':'secret'}
        s['previews'].append(path)
        return json.dumps(dict(echo(body),Employee=dict(InstanceId=ACTOR),User=dict(InstanceId=ACTOR),
            ChangePackageHeader=dict(ChangePackage=dict(InstanceId=OID)),ProcessESignatures=True,
            ESigRequirement=None,AdditionalESigReqs=[],ESigDetails=[],EmailGroup=None,DataCollectionDef=None,
            IsApprovalRequired=False,IsRouteRequired=False,IsCollaborator=False,ModelingImportFile=s.get('file','C:/Processing/Data.xml'),
            PreReqsActivatedFlag=True)|s['reply'])

    monkeypatch.setattr(collection_submission,'PLAN_DB',tmp_path/'collection.db')
    monkeypatch.setattr(r,'query_rows',query)
    monkeypatch.setattr(pd,'native_contract',contract)
    monkeypatch.setattr(pd,'verified_channel',nullcontext)
    monkeypatch.setattr(signature_channel,'verified_channel',nullcontext)
    monkeypatch.setattr(pd.auth,'capture_headers',lambda service:{'Authorization':'secret'})
    monkeypatch.setattr(r,'request',preview)
    return s


def setup_action(s,action):
    if action=='activate':
        s['meta'].update(HasFile='1',CPImportStatus=1,SourceSystemName='Site',FileName='Data.xml')
    if action=='reprocess':
        s['meta']['Status']=2
        s.update(deps=[dict(CPDeploymentId=D,ParentId=OID,TargetDeploymentHeaderId=H,
                            ChangePackageExportName='Package',ModelingInstanceExportName='XML')],
                 head=dict(TargetDeploymentHeaderId=H,ParentId=D,Status=3,Owner=None),
                 details=[dict(TargetDeploymentId=I,ParentId=H,TrackableObjectId=OID,TargetSystemId=T,
                               Status=3,ExportHeaderId=11,ExportTargetId=12,Owner=None)])


def plan(action,**kw):
    args=dict(action=action,package_name='Package',package_id=OID,comments='Review',allow_async_effects=True)
    return run(r.prepare_change_package_deployment(**(args|ARGS[action]|kw)))


@pytest.mark.parametrize('action',ARGS)
def test_cycle(site,action):
    setup_action(site,action)
    ready=plan(action)
    assert ready.get('state')=='ready',ready
    ids=ready['plan_id'],ready['plan_digest']
    body=ready['request_preview']['body']
    assert 'secret' not in ledger.confirmation_summary(*ids)
    assert not site['writes']
    attempt=run(ledger.execute_resource_change(*ids))
    assert attempt['state']=='unknown',attempt
    assert 'error' in run(ledger.execute_resource_change(*ids))
    service,typ=pd.SERVICES[action]
    assert site['writes']==[service] and site['previews']==['/api/'+service]*2
    site['header']['TxnType']=typ
    site['history']=[dict(ChangePackageName='Package')]
    if action=='activate':
        assert body['importAction']==1 and 'modelingImportFile' not in body
        site['history'][0].update(ExportImportName='Import',ImportAction=1,OverrideExecuted=False)
        site['acts']=[dict(ParentId=OID,ImportName='Import',ImportSetName='Set',ImportRequestDate='today')]
    elif action=='deploy':
        assert body['serviceDetail']['targetSystems'][0]['isTargetSelected']
        site['deps']=[dict(ParentId=OID,CPDeploymentId=D,TargetDeploymentHeaderId=None,
            ChangePackageExportName='Package',ModelingInstanceExportName='XML',ExportRequestDateGMT='today')]
    else:
        assert body['status']==4
        site['history']=[dict(ExportHeaderId=11,ExportTargetId=12,Owner='Owner',Status=4,Message=body['message'])]
        site['head']['Status']=site['details'][0]['Status']=4
    result=run(ledger.reconcile_resource_change(*ids))
    assert result['verified_success'],result
    assert site['writes']==[service]


@pytest.mark.parametrize('action',ARGS)
def test_guard(site,action):
    setup_action(site,action)
    assert 'error' in plan(action,allow_async_effects=False)
    site['reply']['ESigRequirement']={'Name':'Sign'}
    assert 'error' in plan(action)
    assert not site['writes']


def test_tracking(site):
    setup_action(site,'reprocess')
    info=run(r.get_change_package_deployment('Package',OID))
    assert info['deployments'][0]['details'][0]['Status']==3 and not site['previews']
    assert 'error' in plan('reprocess',detail_ids=[I,I])
    site['details'][0]['Status']=2
    assert 'error' in plan('reprocess')
    assert not site['previews']


def test_constraints(site):
    assert 'error' in plan('deploy',target_system_id=OTHER)
    setup_action(site,'activate')
    site['meta']['FileName']='../Data.xml'
    assert 'error' in plan('activate')
    assert not site['previews']


def test_stale_member(site):
    ready=plan('deploy')
    site['version']+=1
    assert 'error' in run(ledger.execute_resource_change(ready['plan_id'],ready['plan_digest']))
    assert not site['writes']


@pytest.mark.parametrize('file',['D:/temp/../Data.xml','//host/share/Data.xml','C:/Processing/Wrong.xml'])
def test_activation_file_rejected(site,file):
    setup_action(site,'activate')
    site['file']=file
    assert 'error' in plan('activate')
    assert not site['previews']


def test_activation_directory_is_bound(site):
    setup_action(site,'activate')
    ready=plan('activate')
    assert 'Processing' not in json.dumps(ready)
    site['file']='D:/New/Data.xml'
    assert 'error' in run(ledger.execute_resource_change(ready['plan_id'],ready['plan_digest']))
    assert not site['writes']
