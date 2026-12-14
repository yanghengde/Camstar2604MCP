import asyncio
import copy
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from tests.test_quality_event_data import env as data_env, draft_env, submission_env, update_env, triage_env
from tests.test_quality_event_drafts import result,execute,TOKEN
from tests.test_quality_event_triage import EVENT,ORG,OWNER,ROLE,PRIORITY,SPEC,OTHER,DETAIL,echo
from tests.test_production_records import CONTEXT,CID,EMP,STEP
from agent.llm_client import register_tools
from agent.tool_routing import select_tools
from tools import quality_lifecycle_extensions as x, quality_plans as p, get_tool_func
from tools import production_records as reject, production_reporting as prod, production_verification as verify
from tools import container_changes, component_corrections, quality_spc_annotations

DOC=json.loads((Path(__file__).parents[1]/'docs/shopfloor-p6-11-contract.json').read_text())
ARGS={'category':dict(new_category=4),'process':dict(template_name='T',template_revision='1'),
      'resolve_car':dict(resolution_code_name='Resolved',close_description='Verified'),
      'decision':dict(tree_name='Tree',result='R',answers=[dict(question='Q',response='A')]),
      'report':dict(agency_name='Agency',report_type_name='Type',report_number='R1',submission_required=False)}


async def schema(service):
    return DOC[service][service],DOC[service]


@pytest.fixture
def site(data_env,monkeypatch):
    s=data_env
    s['extra']['EventDataId']=None
    s.update(posts=[],mask=255,approval=False,report_list=[],notify=False,timeout=False,
             options=[dict(Name='Close',Value='9',Label='Close')],history=[],template_status=1)
    s['maps'][0]['Category']=4
    s['details'][0]['ToCategory']=4
    old_sql=x.q.sql_rows
    async def sql(query,maximum):
        if 'FROM QualityObject WHERE' in query:
            return [dict(Id=EVENT,Category=s['event']['Category'],Status=1,Organization=ORG,
                         Owner=OWNER,Role=ROLE,PriorityLevel=PRIORITY,TriageComplete=True)]
        if ' FROM CAPA WHERE ' in query:return s.get('duplicate_car',[])
        if 'FROM RecordDecisionTreeHistory' in query:return []
        if 'FROM RegulatoryReport WHERE RegulatoryAgencyId' in query:return s.get('duplicate_report',[])
        if 'FROM RegulatoryAgency WHERE' in query:
            return [dict(RegulatoryAgencyId=OTHER,DecisionTreePageFlowId=None)]
        if 'FROM HistoryMainline WHERE' in query:return s['history']
        if 'FROM RegulatoryReport WHERE' in query:return s['report_list']
        return await old_sql(query,maximum)
    monkeypatch.setattr(x.q,'sql_rows',sql)
    async def inquiry(*args):
        return dict(QualityObjectInquiryDetail=dict(Category=s['event']['Category'],Status=1,Organization={'InstanceId':ORG}))
    monkeypatch.setattr(x.q,'object_details',inquiry)
    async def options(method,path,**kw):
        assert path=='/api/ResolveCAR/RequestSelectionValues'
        return json.dumps(dict(ResolutionAction=dict(RowCount=len(s['options']),RecordCount=len(s['options']),
                                                    SelectionValuesEx=s['options'])))
    monkeypatch.setattr(x.q,'request',options)
    old_asset=x.triage.asset
    async def asset(kind,**kw):
        if kind=='quality_resolution':
            return dict(entity='QualityResolutionCodes',Name='Resolved',InstanceID=SPEC,ChangeCount=1)
        return await old_asset(kind,**kw)
    monkeypatch.setattr(x.triage,'asset',asset)
    async def notify(org):
        return dict(smtp_configured=s['notify'],entries=[1])
    monkeypatch.setattr(x.life.creation,'notification_policy',notify)
    async def resolve(self,entity,ref,revisioned=True):
        return dict(ref,InstanceID=OTHER,Status=s['template_status'],IsFrozen=False)
    monkeypatch.setattr(x.ReadContext,'resolve',resolve)
    monkeypatch.setattr(x,'native_contract',schema)
    async def load(method,path,**kw):
        assert path.endswith('/PerformEvent') and path.split('/')[2] in x.NAMES
        d=echo(kw['body']['inputData'])
        assert kw['body']['event']=={'eventName':'Load'} and kw['bound_headers']['Authorization']==TOKEN
        d.update(AvailableActions=s['mask'],Employee={'InstanceId':OWNER},User={'InstanceId':OWNER},
            IgnoreProcessModel=False,ProcessESignatures=True,ESigRequirement=None,AdditionalESigReqs=[],
            QualityESigDetail=None,ESigDetails=[],ParametricData=None,DataCollectionDef=None,
            ApprovalRequired=s['approval'],ApprovalSheetMap=None,ApprovalSheetTemplate=None,ApprovalSheetStatus=None,
            RegulatoryReportDetails=s['report_list'])
        d['QualityObjectDetail']=dict(Category=s['event']['Category'],Status=1,Organization={'InstanceId':ORG},
            Owner={'InstanceId':OWNER},Role={'InstanceId':ROLE},PriorityLevel={'InstanceId':PRIORITY},
            ProcessModel=None,TriageComplete=True,IsCARRequiredToClose=False,UserHasRole=True,UserIsOwner=True,
            IsApprovalRequired=False,CompletionApprovalSheet=None,CompletionApprovalStatus=None,EntryForApproval=None)
        return json.dumps(d)
    monkeypatch.setattr(x,'request',load)
    async def post(method,url,**kw):
        assert kw['headers']['Authorization']==TOKEN and kw['params']=={'execute':'true'}
        s['posts'].append((url.split('/')[-1],kw['json']))
        if s['timeout']:raise TimeoutError(TOKEN)
        return SimpleNamespace(status_code=200,text=TOKEN)
    monkeypatch.setattr(s['client'],'request',AsyncMock(side_effect=post))
    return s


def prepare(action,**kw):
    return result(x.prepare_quality_lifecycle_action(action,'E',EVENT,'Org','Reviewed',**(ARGS[action]|kw)))


@pytest.mark.parametrize('action',list(ARGS))
def test_cycle(site,action):
    if action=='resolve_car':site['event']['Category']=2
    ready=prepare(action)
    assert ready.get('state')=='ready',ready
    assert ready['confirmation_required']
    ids=ready['plan_id'],ready['plan_digest']
    service,typ,_=x.SERVICES[action]
    assert service in p.confirmation_summary(*ids)
    body=ready['request_preview']['body']
    if action=='resolve_car':assert body['resolutionAction']==9
    if action=='decision':assert body['serviceDetails']==[dict(sequence=1,question='Q',response='A')]
    if action=='report':assert 'submissionDate' not in body['regulatoryReportDetails'][0]
    assert execute(ready)['state']=='unknown'
    assert 'error' in execute(ready) and site['posts']==[(service,body)]
    site['history']=[dict(HistoryMainlineId=OTHER,HistoryId=EVENT,TxnId=DETAIL,TxnType=typ,
                           TxnTypeName=service,Comments=body['comments'],ReversalStatus=1)]
    proof=result(p.inspect_quality_transaction(*ids))
    assert proof.get('history_candidates')==site['history'] and not proof['verified_success'],proof
    assert TOKEN.encode() not in p.PLAN_DB.read_bytes()


@pytest.mark.parametrize('action',list(ARGS))
def test_missing_permission(site,action):
    if action=='resolve_car':site['event']['Category']=2
    site['mask']=1
    assert 'error' in prepare(action) and not site['posts']


def test_car_guards(site):
    assert 'error' in prepare('resolve_car')
    site['event']['Category']=2
    site['approval']=True
    assert 'error' in prepare('resolve_car')
    site['approval']=False
    site['options'][0]['Name']='AttachToCAPA'
    assert 'error' in prepare('resolve_car')
    assert not site['posts']


def test_invalid(site):
    assert 'error' in prepare('category',new_category=1)
    assert 'error' in prepare('category',new_category=2)
    assert 'error' in prepare('decision',answers=[])
    assert 'error' in prepare('report',tree_name='T')
    site['report_list']=[{}]
    assert 'error' in prepare('report')
    site['report_list']=[]
    site['notify']=True
    assert 'error' in prepare('process')
    assert not site['posts']


def test_stale(site):
    ready=prepare('process')
    site['template_status']=0
    assert 'error' in execute(ready) and not site['posts']


def test_timeout(site):
    site['timeout']=True
    ready=prepare('decision')
    assert execute(ready)['state']=='unknown'
    assert 'error' in execute(ready)
    assert len(site['posts'])==1 and TOKEN.encode() not in p.PLAN_DB.read_bytes()


def test_registry():
    tools=asyncio.run(register_tools())
    name='prepare_quality_lifecycle_action'
    assert get_tool_func(name) is getattr(x,name)
    for prompt in ('变更事件类别','解决CAR','法规报告','决策树'):
        assert name in {t['function']['name'] for t in select_tools(tools,[dict(role='user',content=prompt)])}


@pytest.fixture
def defect(monkeypatch,tmp_path):
    monkeypatch.setattr(prod,'PLAN_DB',tmp_path/'prod.db')
    row=dict(CDOTypeId=1040,Status=1,CurrentHoldCount=0,ChildCount=0,InRework=False,Qty='10')
    monkeypatch.setattr(reject,'report_context',AsyncMock(return_value=(CONTEXT,row,{})))
    for name in ('ensure_no_unresolved_collection','ensure_no_unresolved_quality'):
        monkeypatch.setattr(prod,name,lambda cid:None)
    reason=dict(Name='Crack',InstanceID=EMP,IsFrozen=False)
    monkeypatch.setattr(reject.ReadContext,'resolve',AsyncMock(return_value=reason))
    monkeypatch.setattr(component_corrections,'native_contract',schema)
    monkeypatch.setattr(quality_spc_annotations,'schema_check',AsyncMock())
    state=dict(writes=[],count=1,history=[],reversed=False)
    async def native(path,body,params):
        if path=='Defect/RequestSelectionValues':
            assert params['selectionValuesExpression']=='ServiceDetails.ReasonCode'
            return dict(ServiceDetails=[dict(ReasonCode=dict(RecordCount=state['count'],RowCount=1,
                                                           SelectionValuesEx=[reason]))])
        assert path=='Defect' and params['execute']=='false'
        return dict(echo(body),ProcessESignatures=True,ESigRequirement=None,AdditionalESigReqs=[])
    async def post(method,path,body,params,**kw):
        assert path=='/api/Defect' and method=='POST' and params=={'execute':'true'}
        state['writes'].append(body)
        state['history']=[dict(HistoryMainlineId=EVENT,HistoryId=CID,TxnId=DETAIL,ContainerId=CID,
            ContainerName='C',TxnTypeName='Defect',TxnServiceName='Defect',TxnParentTypeName=None,
            Comments=body['comments'],WorkflowStepId=STEP,StepPass=1,ReversalStatus=1)]
        return '{}'
    async def sql(query):
        if 'FROM HistoryMainline' in query:return state['history']
        if 'FROM DefectHistoryDetail' in query:
            if not state['writes']:return []
            return [dict(DefectHistoryDetailId=OTHER,DefectHistoryId=SPEC,HistoryId=CID,TxnId=DETAIL,
                         ContainerId=CID,ReasonCodeId=EMP,DefectCount=3)]
        if 'FROM DefectHistory ' in query:
            return [dict(DefectHistoryId=SPEC,HistoryMainlineId=EVENT,HistoryId=CID,TxnId=DETAIL,QtyInspected=10)]
        raise AssertionError(query)
    monkeypatch.setattr(container_changes,'native',native)
    monkeypatch.setattr(prod,'request',post)
    monkeypatch.setattr(prod,'query_rows',sql)
    return state


def defect_plan():
    return result(reject.prepare_production_reject('C','2','record','Crack',CID,'10',3,variant='Defect'))


def test_defect_cycle(defect):
    ready=defect_plan()
    assert ready.get('state')=='ready',ready
    ids=ready['plan_id'],ready['plan_digest']
    assert 'Defect' in prod.confirmation_summary(*ids)
    assert result(reject.execute_production_reject(*ids))['state']=='unknown'
    assert not result(reject.execute_production_reject(*ids))['submitted']
    evidence=result(verify.verify_production_transaction(*ids))
    assert evidence['transaction_verified'],evidence
    assert len(defect['writes'])==1 and not ready['quantity_deduction']


def test_defect_truncated(defect):
    defect['count']=2
    assert 'error' in defect_plan()
    assert not defect['writes']


def test_duplicate_report(site):
    site['duplicate_report']=[dict(RegulatoryReportId=DETAIL)]
    assert 'error' in prepare('report') and not site['posts']


def test_car_identity_collision(site):
    site['event']['Category']=2
    site['duplicate_car']=[dict(CAPAId=EVENT,CAPAName='E',Category=2,Status=1,IsSubmitted=True,IsFrozen=False,
                                 ChangeCount=1,ProcessModelId=None,OrigProcessModelTemplateId=None,CloseDateGMT=None)]
    assert 'error' in prepare('resolve_car') and not site['posts']


def test_reversal(site):
    ready=prepare('decision')
    assert execute(ready)['state']=='unknown'
    service,typ,_=x.SERVICES['decision']
    site['history']=[dict(HistoryMainlineId=OTHER,HistoryId=EVENT,TxnId=DETAIL,TxnType=typ,
        TxnTypeName=service,Comments=ready['request_preview']['body']['comments'],ReversalStatus=2)]
    proof=result(p.inspect_quality_transaction(ready['plan_id'],ready['plan_digest']))
    assert 'error' in proof and len(site['posts'])==1
