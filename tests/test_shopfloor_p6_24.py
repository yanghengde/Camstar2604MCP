import asyncio
import copy
import json
from types import SimpleNamespace

import pytest

from agent.llm_client import register_tools
from agent.tool_routing import select_tools
from scripts.audit_shopfloor_swagger import PACKAGE_MAINTENANCE
from tests.test_quality_event_triage import echo
from tests.test_shopfloor_p6_21 import (package,business,r,ledger,run,plan_ids,get_tool_func,
    OID,ACTOR,WF,SRC,DST,OTHER,MID,TXN,DOCS,prepare as single)
from tools import package_maintenance as pm

DOC = json.loads((DOCS/'shopfloor-p6-24-contract.json').read_bytes())
ITEMS = [dict(object_name='Inspect',object_id='a'*16,object_type='Operation'),
         dict(object_name='Unit',object_id='b'*16,object_type='UOM')]


def member(i):
    obj = ITEMS[i]
    return dict(CPModelingInstanceId=('c' if i==0 else 'd')*16,ParentId=OID,ObjectInstanceId=obj['object_id'],
                ObjectName=obj['object_name'],ObjectType=pm.TYPES[obj['object_type']],ObjectTypeName=obj['object_type'],
                IsReference=False,IsROR=False,Sequence=i+1,ChangeCount=1,Revision=None,CDOTypeId=8506)


@pytest.fixture
def site(package,monkeypatch):
    s = package
    s.update(exists=True,locked=False,items=[],first=SRC,extra={},attrs=dict(ChangePackageId=OID,
        CDOTypeId=8477,ECOECN='Old',OwnerRoleId=None,ReasonId=None,PriorityId=None,PackageTypeId=None,
        PackageCreationTemplateId=None,RecommendedDeploymentDate=None))
    old = r.query_rows

    async def query(sql):
        if 'WHERE p.Name=' in sql:
            return [dict(s['package'],CDOTypeId=8477,Revision='A')]
        if 'FROM Employee ' in sql:
            return [dict(EmployeeId=ACTOR,EmployeeName='Owner',ChangeCount=1,IsFrozen=False)]
        if 'FROM ChangePackage WHERE Name=' in sql:
            return [dict(ChangePackageId=OID,Name='Package')] if s['exists'] else []
        if 'JOIN BusinessProcessWorkflowBase ' in sql:
            return [dict(BusinessProcessWorkflowId=WF,FirstStepId=s['first'],
                         BusinessProcessWorkflowName='Release',BaseVersion=1)]
        if 'FROM ChangePackage WHERE ChangePackageId=' in sql and 'ECOECN' in sql:
            return [s['attrs'].copy()]
        if 'FROM CPModelingInstance WHERE ParentId=' in sql and not sql.startswith('SELECT 1 AS Blocked'):
            return copy.deepcopy(s['items'])
        if 'FROM CPModelingInstance WHERE ObjectInstanceId=' in sql:
            return [item.copy() for item in s['items'] if item['ObjectInstanceId'] in sql]+s.get('links',[])
        if 'FROM ModelingInstanceLock WHERE ParentId=' in sql:
            return [{}] if s['locked'] else []
        for obj in ITEMS:
            if 'FROM '+obj['object_type']+' WHERE' in sql:
                return [dict(ObjectName=obj['object_name'],ObjectInstanceId=obj['object_id'],
                             CDOTypeId=pm.TYPES[obj['object_type']],IsFrozen=False,ChangeCount=s.get('version',1))]
        if 'History WHERE ParentId=' in sql:
            return [s['detail'].copy()]
        return await old(sql)

    async def preview(method,path,body,params,**kw):
        assert params['execute']=='false'
        data = echo(body)
        data.setdefault('Workflow',dict(InstanceId=WF))
        data.update(Employee=dict(InstanceId=ACTOR),EmailGroup=None,DataCollectionDef=None,
            ESigRequirement=None,AdditionalESigReqs=[],ProcessESignatures=True,IsUpdateChangePkg=True,
            IsPackageOwner=True,HasSpecApprovals=False,UseContentCollaborators=False,OwnerRole=None,
            PackageType=None,Reason=None,Priority=None,PackageCreationTemplate=None,PreReqChangePkgs=[],
            RecommendedDeploymentDate=None)
        return json.dumps(data|s['preview']|s['extra'])

    async def submit(method,url,json,**kw):
        assert method=='POST' and kw['params']=={'execute':'true'}
        service=url.split('/')[-1]
        action = PACKAGE_MAINTENANCE[service]
        s['writes'].append(service)
        s['header'].update(HistoryMainlineId=MID,HistoryId=OID,TxnId=TXN,EmployeeId=ACTOR,Comments=json['comments'],
                           TxnTypeName=service,TxnServiceName=service,TxnParentTypeName=None,ReversalStatus=1)
        s['detail'].update(HistoryId=OID,TxnId=TXN,ParentId=MID,ChangePackageName='Package',OwnerId=ACTOR,
                           AssignChangePkgContentHistorId=OTHER,StartChangePkgHistoryId=OTHER,UpdateChangePkgHistoryId=OTHER)
        s['package']['ChangeCount']=2
        if action in ('create','update'):
            s['exists']=True
            s['attrs']['ECOECN']=s['detail']['ECOECN']=json['ecoecn']
        elif action=='add_batch':
            s['items']=[member(0),member(1)]
        elif action=='add':
            s['items'].append(member(0))
        else:
            s['items'].remove(member(0))
        return SimpleNamespace(status_code=200,text='{}',json=lambda:{})

    async def contract(service):
        return DOC[service][service],DOC[service]

    monkeypatch.setattr(r,'query_rows',query)
    monkeypatch.setattr(r,'request',preview)
    monkeypatch.setattr(pm,'native_contract',contract)
    monkeypatch.setattr(ledger,'get_client',lambda:SimpleNamespace(request=submit))
    return s


def prepare(action,**kwargs):
    a = dict(package_id=None if action=='create' else OID)
    if action in pm.CONTENT:
        a['items']=ITEMS if action=='add_batch' else ITEMS[:1]
    else:
        a['ecoecn']='EC-42'
    return run(r.prepare_change_package(action,'Package',ACTOR,WF,'A',SRC,'Reviewed',**(a|kwargs)))


@pytest.mark.parametrize('service,action',PACKAGE_MAINTENANCE.items())
def test_cycle(site,service,action):
    if action=='create':site['exists']=False
    if action=='detach':site['items']=[member(0),member(1)]
    if action=='add':site['items']=[member(1)]
    ready = prepare(action)
    assert ready.get('confirmation_required'),ready
    ids = plan_ids(ready)
    assert service in ledger.confirmation_summary(*ids)
    body = ready['request_preview']['body']
    if action=='create':
        assert body['trackableObject']=={'name':'Package'} and body['workflow']['revision']=='A'
    if action=='update':
        assert 'workflow' not in body and body['ecoecn']=='EC-42'
    if action=='add_batch':
        assert [i['objectName'] for i in body['serviceDetail']['instances']]==['Inspect','Unit']
    if action=='detach':
        assert body['serviceDetail']['changePackages']==[body['changePackage']]
    if action in ('add','detach'):
        assert body['serviceDetail']['modelingInstanceID']['instanceId']==ITEMS[0]['object_id']
    assert run(ledger.execute_resource_change(*ids))['state']=='unknown'
    assert not run(ledger.execute_resource_change(*ids))['submitted']
    if action=='create':
        assert 'error' in single()
    proof=run(ledger.reconcile_resource_change(*ids))
    assert proof['verified_success'] and proof['object_id']==OID,proof
    assert site['writes']==[service]


@pytest.mark.parametrize('action,state,args',[
    ('create',{},{}),('create',dict(exists=False,first=DST),{}),('create',{},dict(package_id=OID)),
    ('update',{},dict(ecoecn='Old')),('update',dict(items=[member(0)]),{}),
    ('update',dict(extra=dict(IsUpdateChangePkg=False)),{}),
    ('add',dict(items=[member(0)]),{}),('add',dict(locked=True),{}),
    ('add',dict(extra=dict(IsPackageOwner=False)),{}),('add',dict(extra=dict(ESigRequirement={})),{}),
    ('add',{},dict(items=[dict(ITEMS[0],object_name='Wrong')])),
    ('add',{},dict(items=[dict(ITEMS[0],object_type='Employee')])),
    ('add',{},dict(ecoecn='EC-2')),('add_batch',dict(items=[member(0)]),{}),
    ('add_batch',{},dict(items=ITEMS[:1])),('add_batch',{},dict(items=ITEMS[:1]*2)),
    ('add_batch',dict(extra=dict(ServiceDetail=dict(Instances=[]))),{}),
    ('detach',{},{}),('detach',dict(items=[member(0)],links=[{}]),{}),
    ('detach',dict(items=[dict(member(0),IsReference=True)]),{})])
def test_reject(site,action,state,args):
    site.update(state)
    assert 'error' in prepare(action,**args)
    assert not site['writes']


def test_stale(site):
    ids=plan_ids(prepare('add'))
    site['version']=2
    assert not run(ledger.execute_resource_change(*ids))['submitted']
    assert not site['writes']


@pytest.mark.parametrize('case',['extra','missing','reversal','wrong_owner','wrong_txn','other_changed'])
def test_mismatch(site,case):
    site['items']=[member(1)]
    ids=plan_ids(prepare('add'))
    run(ledger.execute_resource_change(*ids))
    if case=='extra':site['items'].append(member(0))
    if case=='missing':site['items'].pop()
    if case=='reversal':site['header']['ReversalStatus']=2
    if case=='wrong_owner':site['header']['EmployeeId']=OTHER
    if case=='wrong_txn':site['detail']['TxnId']=OTHER
    if case=='other_changed':site['items'][0]['ChangeCount']=2
    assert not run(ledger.reconcile_resource_change(*ids))['verified_success']
    assert len(site['writes'])==1


def test_context(site):
    site['items']=[member(0)]
    state=run(r.get_change_package_context('Package',OID))
    assert state['identity']['workflow_id']==WF and state['members']==site['items']
    assert not state['execution_ready'] and not site['writes']
    assert not run(r.get_change_package_context('Package',OTHER))['complete']
    site['items']*=21
    assert not run(r.get_change_package_context('Package'))['complete']


def test_routes():
    tools=asyncio.run(register_tools())
    name='prepare_change_package'
    assert get_tool_func(name) is r.prepare_change_package
    for prompt in ('创建变更包','变更包移除成员','AssignSingleCPContent'):
        assert name in {t['function']['name'] for t in select_tools(tools,[dict(role='user',content=prompt)])}
