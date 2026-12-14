import asyncio
import copy
import json
from types import SimpleNamespace

import pytest

from agent.llm_client import register_tools
from agent.tool_routing import select_tools
from scripts.audit_shopfloor_swagger import PACKAGE_BATCH
from tests.test_shopfloor_p6_21 import (package, business, r, ledger, run, plan_ids, get_tool_func,
    OID, ACTOR, WF, SRC, DST, OTHER, MID, TXN, DOCS, prepare as single)
from tools import package_status_batch as batch

DOC = json.loads((DOCS/'shopfloor-p6-22-contract.json').read_bytes())
SECOND = 'ee00000000000001'
MEMBERS = [dict(package_name='Package',package_id=OID),dict(package_name='Second',package_id=SECOND)]


@pytest.fixture
def group(package,monkeypatch):
    s = package
    s.update(headers=[],details={},batch_preview={},calls=[],second=dict(s['package'],Name='Second',
        ChangePackageId=SECOND,CurrentStatusId=OTHER,TrackableObjectCurrentStatusId=OTHER))
    query0,preview0 = r.query_rows,r.request

    async def query(sql):
        if 'FROM HistoryMainline ' in sql:
            return copy.deepcopy(s['headers'])
        if 'FROM ChangePackageStatusHistory ' in sql:
            return [copy.deepcopy(s['details'][MID if MID in sql else SECOND])]
        if SECOND in sql and 'FROM ChangePackage ' in sql:
            if 'CollaboratorDataId' in sql:
                return [dict(s['meta'],ChangePackageId=SECOND)]
            return [copy.deepcopy(s['second'])]
        return await query0(sql)

    async def preview(method,path,body,params,**kw):
        assert params['execute']=='false'
        s['calls'].append(path)
        data = json.loads(await preview0(method,path,body,params,**kw))
        if 'changePackages' in body:
            data.update(s['batch_preview'])
            if s.get('reverse'):
                data['ChangePackages'].reverse()
        return json.dumps(data)

    async def contract(service):
        models = DOC[service] if service in DOC else DOC[service+'es']
        return models[service],models

    async def submit(method,url,json,**kw):
        service = url.split('/')[-1]
        assert service in DOC and method=='POST' and kw['params']=={'execute':'true'}
        assert set(json)=={'changePackages','comments','printLabels'}
        s['writes'].append(service)
        for i,key in enumerate(('package','second')):
            row = s[key]
            oid = row['ChangePackageId']
            mid = [MID,SECOND][i]
            target = {'CloseCPStatuses':0,'VoidCPStatuses':4,'OpenCPStatuses':1}[service]
            row.update(Status=target,ChangeCount=2)
            s['headers'].append(dict(HistoryMainlineId=mid,HistoryId=oid,TxnId=TXN,EmployeeId=ACTOR,
                Comments=json['comments'],TxnTypeName=service[:-2],TxnServiceName=service,
                TxnParentTypeName=service,ReversalStatus=1))
            s['details'][mid]=dict(HistoryId=oid,TxnId=TXN,HistoryMainlineId=mid,
                                     ChangePackageStatusHistoryId=oid,ToStatus=target)
        return SimpleNamespace(status_code=200,text='{}',json=lambda:{})

    monkeypatch.setattr(r,'query_rows',query)
    monkeypatch.setattr(r,'request',preview)
    monkeypatch.setattr(batch,'native_contract',contract)
    monkeypatch.setattr(ledger,'get_client',lambda:SimpleNamespace(request=submit))
    return s


def prepare(action='close',items=MEMBERS,reason='Reviewed'):
    return run(r.prepare_change_package_status_batch(action,items,WF,'A',SRC,reason))


@pytest.mark.parametrize('service,action',PACKAGE_BATCH.items())
def test_cycle(group,service,action):
    if action=='reopen':
        group['package']['Status']=group['second']['Status']='0'
        group['preview']['LockInstances']=True
    ready = prepare(action)
    assert ready.get('confirmation_required'),ready
    ids = plan_ids(ready)
    assert all(m['package_id'] in ledger.confirmation_summary(*ids) for m in MEMBERS)
    assert ready['request_preview']['body']['changePackages']==[
        dict(name=m['package_name'],instanceId=m['package_id']) for m in MEMBERS]
    assert run(ledger.execute_resource_change(*ids))['state']=='unknown'
    assert not run(ledger.execute_resource_change(*ids))['submitted']
    assert group['writes']==[service]
    assert group['calls']==['/api/'+service[:-2]]*2+['/api/'+service]+['/api/'+service[:-2]]*2+['/api/'+service]
    proof = run(ledger.reconcile_resource_change(*ids))
    assert proof['verified_success'] and proof['verified_count']==2,proof


@pytest.mark.parametrize('items',[[],MEMBERS[:1],MEMBERS*6,[MEMBERS[0],dict(MEMBERS[1],package_id=OID)],
    [MEMBERS[0],dict(MEMBERS[1],package_name='PACKAGE')],[MEMBERS[0],dict(MEMBERS[1],status=0)]])
def test_members(group,items):
    assert 'error' in prepare(items=items)
    assert not group['calls'] and not group['writes']


@pytest.mark.parametrize('section,patch',[('second',dict(OwnerId=OTHER)),('second',dict(Status=4)),
    ('second',dict(WorkflowStepId=DST)),('second',dict(Locklnstances=True)),
    ('preview',dict(IsApprovalRequired=True)),('batch_preview',dict(ESigRequirement={})),
    ('batch_preview',dict(ChangePackages=[])),('batch_preview',dict(Employee=dict(InstanceId=OTHER)))])
def test_guards(group,section,patch):
    group[section].update(patch)
    assert 'error' in prepare()
    assert not group['writes']


def test_stale(group):
    assert 'error' in prepare(reason=' ')
    group['reverse']=True
    assert 'error' in prepare()
    group['reverse']=False
    ids = plan_ids(prepare())
    group['second']['ChangeCount']=2
    assert not run(ledger.execute_resource_change(*ids))['submitted']
    assert not group['writes']


def test_partial_and_recheck(group):
    ids = plan_ids(prepare())
    run(ledger.execute_resource_change(*ids))
    header = group['headers'].pop()
    proof = run(ledger.reconcile_resource_change(*ids))
    assert proof['state']=='unknown' and proof['verified_count']==1 and not proof['retry_allowed']
    assert proof['members'][1]['package_id']==SECOND and not proof['members'][1]['verified']
    group['preview']['LockInstances']=True
    assert 'error' in single('reopen')
    group['headers'].append(header)
    assert run(ledger.reconcile_resource_change(*ids))['verified_success']
    assert len(group['writes'])==1


def test_shared_lock(group):
    ids = plan_ids(prepare())
    run(ledger.execute_resource_change(*ids))
    group['preview']['LockInstances']=True
    assert 'error' in single('reopen')
    assert 'error' in prepare('reopen')
    assert run(ledger.reconcile_resource_change(*ids))['verified_success']
    assert 'plan_id' in single('reopen')


@pytest.mark.parametrize('case',['wrong_parent','wrong_target','duplicate','extra','reversed','drift','wrong_txn','duplicate_detail','mixed_txn'])
def test_mismatch(group,case):
    ids = plan_ids(prepare())
    run(ledger.execute_resource_change(*ids))
    row = group['headers'][1]
    if case=='wrong_parent':row['TxnParentTypeName']='VoidCPStatuses'
    if case=='duplicate_detail':group['details'][SECOND]['ChangePackageStatusHistoryId']=OID
    if case=='mixed_txn':row['TxnId']=group['details'][SECOND]['TxnId']=OTHER
    if case=='wrong_target':group['details'][SECOND]['ToStatus']=4
    if case=='wrong_txn':group['details'][SECOND]['TxnId']=OTHER
    if case=='duplicate':group['headers'].append(row.copy())
    if case=='extra':group['headers'].append(dict(row,HistoryId=OTHER,HistoryMainlineId=OTHER))
    if case=='reversed':row['ReversalStatus']=2
    if case=='drift':group['second']['WorkflowStepId']=DST
    result = run(ledger.reconcile_resource_change(*ids))
    assert not result['verified_success'] and result['state']=='unknown'
    assert not run(ledger.execute_resource_change(*ids))['submitted']
    assert len(group['writes'])==1


def test_batch_root_history(group):
    ids = plan_ids(prepare())
    run(ledger.execute_resource_change(*ids))
    for h in group['headers']:
        h.update(TxnTypeName='CloseCPStatuses',TxnParentTypeName=None)
    assert run(ledger.reconcile_resource_change(*ids))['verified_success']


def test_routes():
    tools = asyncio.run(register_tools())
    name = 'prepare_change_package_status_batch'
    assert get_tool_func(name) is r.prepare_change_package_status_batch
    for text in ('批量关闭变更包','批量重开变更包','VoidCPStatuses'):
        assert name in {t['function']['name'] for t in select_tools(tools,[dict(role='user',content=text)])}
