import asyncio
import copy
import csv
import json
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent.llm_client import register_tools
from agent.tool_routing import select_tools
from scripts import audit_shopfloor_swagger as audit
from tests.test_shopfloor_p6_18 import (business, r, ledger, run, plan_ids, get_tool_func,
    OID, ACTOR, WF, SRC, DST, OTHER, MID, TXN)
from tools import package_status as cp

DOCS = Path(__file__).parents[1]/'docs'
DOC = json.loads((DOCS/'shopfloor-p6-21-contract.json').read_bytes())


def test_baseline():
    def read(name):
        with (DOCS/name).open(encoding='utf-8-sig') as f:
            return list(csv.DictReader(f))
    rows = read('shopfloor-p6-21-priorities.csv')
    pending = {r['分组'] for r in read('shopfloor-primary-gaps.csv')}
    baseline = {r['分组'] for r in rows}
    assert len(rows)==len(baseline)==99
    assert baseline-audit.PRIMARY.keys()==pending
    assert Counter(r['分级'] for r in rows)==dict(已接入=3,P1=6,P2=14,P3=26,待辨明=23,抽象=27)
    assert all((r['IsAbstract']=='True')==(r['分级']=='抽象') and r['核验重点'] for r in rows)
    assert {r['分组'] for r in rows if r['分级']=='已接入'}==set(DOC)==set(audit.PACKAGE_STATUS)


@pytest.fixture
def package(business,monkeypatch):
    s = business
    s['meta'] = dict(ChangePackageId=OID,CollaboratorDataId=None,ExportRequestDateGMT=None,
                     ModelingImportFile=None,ExportCount='0')
    s['preview'].update(IsApprovalRequired=False,IsRouteRequired=False,IsCollaborator=False,LockInstances=False)
    old = r.query_rows

    async def query(sql):
        if 'CollaboratorDataId' in sql:
            return [copy.deepcopy(s['meta'])]
        if 'FROM ChangePackageStatusHistory ' in sql:
            return [copy.deepcopy(s['detail'])]
        return await old(sql)

    async def contract(service):
        return DOC[service][service],DOC[service]

    async def submit(method,url,json,**kw):
        assert method=='POST' and kw['params']=={'execute':'true'}
        service = url.split('/')[-1]
        s['writes'].append(service)
        s['header'].update(HistoryMainlineId=MID,HistoryId=OID,TxnId=TXN,EmployeeId=ACTOR,Comments=json['comments'],
                           TxnTypeName=service,TxnServiceName=service,TxnParentTypeName=None,ReversalStatus=1)
        s['detail'].update(HistoryId=OID,TxnId=TXN,HistoryMainlineId=MID,ChangePackageStatusHistoryId=OTHER,
                           ToStatus=str(json['status']))
        s['package'].update(Status=str(json['status']),ChangeCount='2')
        return SimpleNamespace(status_code=200,text='{}',json=lambda:{})

    monkeypatch.setattr(r,'query_rows',query)
    monkeypatch.setattr(cp,'native_contract',contract)
    monkeypatch.setattr(ledger,'get_client',lambda:SimpleNamespace(request=submit))
    return s


def prepare(action='close',reason='Reviewed'):
    return run(r.prepare_change_package_status(action,'Package',OID,WF,'A',SRC,reason))


@pytest.mark.parametrize('action,service,target',[('reopen','OpenCPStatus',1),('close','CloseCPStatus',0),
                                                ('void','VoidCPStatus',4)])
def test_cycle(package,action,service,target):
    if action=='reopen':
        package['package']['Status']='0'
        package['preview']['LockInstances']=True
    ready = prepare(action)
    assert ready.get('confirmation_required'),ready
    ids = plan_ids(ready)
    assert OID in ledger.confirmation_summary(*ids)
    body = ready['request_preview']['body']
    assert body['status']==target and body['changePackage']==dict(instanceId=OID,name='Package')
    assert not body['printLabels'] and 'lockInstances' not in body
    assert run(ledger.execute_resource_change(*ids))['state']=='unknown'
    assert not run(ledger.execute_resource_change(*ids))['submitted']
    assert package['writes']==[service]
    proof = run(ledger.reconcile_resource_change(*ids))
    assert proof['verified_success'],proof


@pytest.mark.parametrize('section,patch',[
    ('package',dict(Status=4)),('package',dict(WorkflowStepId=DST)),('package',dict(Locklnstances=True)),
    ('meta',dict(CollaboratorDataId=OTHER)),('meta',dict(ExportCount=1)),
    ('source',dict(RequiresApproval=True)),('workflow',dict(Revision='B')),
    ('preview',dict(Employee=dict(InstanceId=OTHER))),('preview',dict(Status=4)),
    ('preview',dict(IsRouteRequired=True)),('preview',dict(LockInstances=True)),
    ('preview',dict(ESigRequirement={})),('preview',dict(IsApprovalRequired=True))])
def test_guards(package,section,patch):
    package[section].update(patch)
    assert 'error' in prepare()
    assert not package['writes']


def test_stale(package):
    assert 'error' in prepare(reason=' ')
    assert 'error' in prepare('reopen')
    ids = plan_ids(prepare())
    package['blocked'] = True
    assert not run(ledger.execute_resource_change(*ids))['submitted']
    assert not package['writes']


@pytest.mark.parametrize('section,patch',[('detail',dict(ToStatus=4)),('detail',dict(TxnId=OTHER)),
    ('header',dict(EmployeeId=OTHER)),('header',dict(ReversalStatus=2)),('package',dict(ChangeCount=1)),
    ('package',dict(WorkflowStepId=DST)),('package',dict(Status=1))])
def test_mismatch(package,section,patch):
    ids = plan_ids(prepare())
    run(ledger.execute_resource_change(*ids))
    package[section].update(patch)
    assert not run(ledger.reconcile_resource_change(*ids)).get('verified_success')


def test_routes():
    tools = asyncio.run(register_tools())
    name = 'prepare_change_package_status'
    assert get_tool_func(name) is r.prepare_change_package_status
    for text in ('关闭变更包','重开变更包','VoidCPStatus'):
        assert name in {t['function']['name'] for t in select_tools(tools,[dict(role='user',content=text)])}
