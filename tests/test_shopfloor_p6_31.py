import asyncio
import json
from contextlib import nullcontext
from pathlib import Path

import pytest

from tests.test_shopfloor_p6_25 import (package,business,r,ledger,run,OID,WF,SRC,DST,PATH,OTHER,
                                         register_tools,select_tools)
from tests.test_shopfloor_p6_18 import ACTOR
from tools import package_approval as pa, get_tool_func
from core import signature_channel

DOC=json.loads((Path(__file__).parents[1]/'docs/shopfloor-p6-31-contract.json').read_bytes())
SID,ENTRY,ROLE,TARGET,EMP,LIST,DECISION=[f'{n:016x}' for n in range(970,977)]
CYCLE='2026-12-15T03:01:01.0000000Z'


@pytest.fixture
def approval(package,monkeypatch):
    s=package
    s['meta'].update(CDOTypeId=8477)
    s['source'].update(AssignApprovers=True,RequiresApproval=True)
    s.update(loads=[],reply={},signed=False,target=dict(ChangePackageTargetId=OTHER,ParentId=OID,
        TargetSystemId=TARGET,TargetSystemName='Test',SystemName='Test',IsFrozen=False,ChangeCount=1,SystemVersion=1))
    s['sheet']=dict(ApprovalSheetId=SID,ApprovalSheetName='Review',ParentId=OID,Status=0,IsFrozen=False,
        ChangeCount=1,ApprovalRequired=True,ApprovalDecisionListId=LIST,LastApprovalCycle=None,LastApprovalCycleGMT=None)
    s['approver']=dict(ApprovalSheetEntryId=ENTRY,ParentId=SID,Status=0,SheetLevel=1,ApproverId=EMP,
        ApproverRoleId=ROLE,AssignedApproverId=None,SubstituteOption=1,EntryRequired=True,IsFrozen=False,
        ChangeCount=1,ApprovalDecisionId=None,DecisionType=0,ApprovedById=None,LastDecisionId=None,
        LastCompletedOnGMT=None,Comments=None,DelegationTaskId=None)
    old=r.query_rows

    async def query(sql):
        if 'FROM ChangePackageTarget t JOIN' in sql:
            return [s['target'].copy()]
        if 'FROM ChangeMgtSpecAllowableRoles' in sql:
            return s.get('allowable',[])
        if 'FROM EmployeeRole WHERE' in sql:
            return []
        if 'FROM EmployeeRole a' in sql:
            return [dict(EmployeeRoleId=OTHER,EmployeeId=EMP,RoleId=ROLE,ChangeCount=1,IsFrozen=False,
                RoleFrozen=s.get('role_frozen',False),EmployeeFrozen=False)]
        if 'FROM SignApprovalHistory' in sql:
            return [{}] if s['signed'] else []
        if 'FROM ApprovalSheetHistory' in sql:
            return []
        if 'FROM HistoryMainline' in sql:
            return [dict(s['header'],TxnType=8567 if s['writes']==['RouteApproval'] else 8566)]
        return await old(sql)

    async def rows(sql,limit):
        if 'FROM ApprovalSheet WHERE' in sql:
            return [s['sheet'].copy()]*s.get('sheet_count',1)
        if 'FROM ApprovalSheetEntry WHERE' in sql:
            return [s['approver'].copy()]
        if 'FROM ApprovalDecisionList WHERE' in sql:
            return [dict(ApprovalDecisionListId=LIST,ApprovalDecisionListName='D',IsFrozen=False,ChangeCount=1)]
        if 'FROM ApprovalDecision WHERE' in sql:
            return [dict(ApprovalDecisionId=DECISION,ApprovalDecisionListId=LIST,ApprovalDecisionName='Yes',
                         DecisionType=10,IncludeComments=False,IsFrozen=False,ChangeCount=1)]
        raise AssertionError(sql)

    async def contract(service):
        return DOC[service][service],DOC[service]

    async def load(method,path,body,params,**kw):
        assert path in ('/api/RouteApproval/PerformEvent','/api/CancelApproval/PerformEvent')
        assert body['event']==dict(eventName='Load') and 'execute' not in params
        assert kw['bound_headers']=={'Authorization':'local'} and kw['require_stable_session']
        s['loads'].append(path)
        return json.dumps(dict(Employee=dict(InstanceId=ACTOR),User=dict(InstanceId=ACTOR),
            ChangePackageHeader=dict(ChangePackage=dict(InstanceId=OID)),TrackableObject=dict(InstanceId=OID),
            ApprovalSheet=dict(InstanceId=SID,Name='Review'),ProcessESignatures=True,ESigRequirement=None,
            AdditionalESigReqs=[],ESigDetails=[],EmailGroup=None,DataCollectionDef=None,HasSpecApprovals=True)|s['reply'])

    monkeypatch.setattr(r,'query_rows',query)
    monkeypatch.setattr(pa.sheets.q,'sql_rows',rows)
    monkeypatch.setattr(pa,'native_contract',contract)
    monkeypatch.setattr(pa,'verified_channel',nullcontext)
    monkeypatch.setattr(signature_channel,'verified_channel',nullcontext)
    monkeypatch.setattr(pa.auth,'capture_headers',lambda service:{'Authorization':'local'})
    monkeypatch.setattr(r,'request',load)
    return s


def plan(action='route',**kw):
    args=dict(action=action,package_name='Package',package_id=OID,workflow_id=WF,workflow_revision='A',
        step_id=SRC,path_id=PATH,to_step_id=DST,target_system_id=TARGET,approval_sheet_id=SID,
        comments='Review',allow_notifications=True,approval_cycle_gmt=CYCLE if action=='cancel' else None)
    return run(r.prepare_change_package_approval(**(args|kw)))


def routed(s):
    s['sheet'].update(Status=10,LastApprovalCycleGMT=CYCLE)
    s['approver']['Status']=10


@pytest.mark.parametrize('action,service',[('route','RouteApproval'),('cancel','CancelApproval')])
def test_cycle(approval,action,service):
    if action=='cancel':
        routed(approval)
    ready=plan(action)
    assert ready.get('state')=='ready',ready
    ids=ready['plan_id'],ready['plan_digest']
    assert ready['confirmation_required'] and not approval['writes']
    assert set(ready['request_preview']['body'])=={'trackableObject','approvalSheet','comments'}
    summary=ledger.confirmation_summary(*ids)
    assert EMP in summary and DST in summary and 'local' not in summary
    attempt=run(ledger.execute_resource_change(*ids))
    assert attempt['state']=='unknown',attempt
    assert 'error' in run(ledger.execute_resource_change(*ids))
    assert approval['writes']==[service] and len(approval['loads'])==2
    approval['sheet']['Status']=10 if action=='route' else 0
    check=run(ledger.reconcile_resource_change(*ids))
    assert check.get('sheet_matches') and check['step_matches'],check
    assert not check['verified_success'] and not check['retry_allowed'] and not check['cycle_history_matches']


@pytest.mark.parametrize('patch',[dict(ApprovedById=EMP),dict(ApprovalDecisionId=DECISION),dict(DecisionType=10),
    dict(DelegationTaskId=OTHER),dict(SubstituteOption=2),dict(AssignedApproverId=OTHER),dict(IsFrozen=True)])
def test_no_clear(approval,patch):
    approval['approver'].update(patch)
    assert 'error' in plan()
    assert not approval['loads']


@pytest.mark.parametrize('patch',[dict(Employee=dict(InstanceId=OTHER)),dict(HasSpecApprovals=False),
    dict(ESigRequirement=dict(Name='required')),dict(ApprovalSheet=dict(InstanceId=OTHER,Name='Review'))])
def test_load_guard(approval,patch):
    approval['reply']=patch
    assert 'error' in plan()
    assert not approval['writes']


def test_guard(approval):
    assert 'error' in plan(allow_notifications=False)
    assert 'error' in plan(target_system_id=OTHER)
    assert 'error' in plan(to_step_id=OTHER)
    assert 'error' in plan('cancel')
    approval['signed']=True
    assert 'error' in plan()
    approval.update(signed=False,sheet_count=2)
    assert 'error' in plan()
    approval.update(sheet_count=1)
    routed(approval)
    assert 'error' in plan('cancel',approval_cycle_gmt='old')
    assert 'error' in plan()
    assert not approval['loads']


@pytest.mark.parametrize('key,patch',[('approver',dict(ApproverId=OTHER)),('target',dict(SystemVersion=2)),
    ('source',dict(ResetApprovals=True)),('path',dict(ToStepId=OTHER))])
def test_drift(approval,key,patch):
    ready=plan()
    approval[key].update(patch)
    run(ledger.execute_resource_change(ready['plan_id'],ready['plan_digest']))
    assert not approval['writes']


def test_routes():
    tools=asyncio.run(register_tools())
    name='prepare_change_package_approval'
    assert callable(get_tool_func(name))
    for prompt in ['变更包审批路由','撤销变更包审批','CancelApproval']:
        assert name in {t['function']['name'] for t in select_tools(tools,[dict(role='user',content=prompt)])}


def test_participants(approval):
    approval['allowable']=[dict(AllowableRolesId=ROLE)]
    assert 'error' in plan()
    approval.update(allowable=[],role_frozen=True)
    assert 'error' in plan()
    assert not approval['loads']


def test_package_context(approval,monkeypatch):
    from tools import package_maintenance
    async def context(name,key):
        return dict(package=approval['package'])
    monkeypatch.setattr(package_maintenance,'context',context)
    report=run(r.get_change_package_context('Package',OID,include_approval=True))
    assert report['approval']['sheet']['ApprovalSheetId']==SID
    assert report['approval']['path']['ToStepId']==DST
    assert report['approval']['target']['TargetSystemId']==TARGET
    assert not approval['loads']
