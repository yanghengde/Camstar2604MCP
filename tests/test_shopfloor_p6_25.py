import asyncio
import copy
import json
from pathlib import Path

import pytest

from agent.llm_client import register_tools
from agent.tool_routing import select_tools
from tests.test_shopfloor_p6_18 import (business,bp,r,ledger,prepare,plan_ids,run,OID,WF,SRC,DST,PATH,OTHER)
from tests.test_shopfloor_p6_24 import member
from tests.test_shopfloor_p6_23 import (process,flow,site,data_env,draft_env,submission_env,update_env,triage_env,
    EVENT,OWNER,ROLE,TASK,NEW,result,execute,plans,x)

DOC = json.loads((Path(__file__).parents[1]/'docs/shopfloor-p6-25-contract.json').read_bytes())


async def contract(service):
    return DOC[service][service],DOC[service]


@pytest.fixture
def package(business,monkeypatch):
    s = business
    s.update(items=[member(0)],version=1,locked=False,meta=dict(ChangePackageId=OID,
        CollaboratorDataId=None,ExportRequestDateGMT=None,ModelingImportFile=None,ExportCount=0))
    s['preview']['ChangePackageHeader'] = dict(ChangePackage=dict(InstanceId=OID))
    old = r.query_rows

    async def query(sql):
        if 'CollaboratorDataId' in sql:
            return [s['meta'].copy()]
        if sql.startswith('SELECT 1 AS Blocked') and 'FROM CPModelingInstance ' in sql:
            return [{'Blocked':1}] if s['items'] else []
        if 'FROM CPModelingInstance WHERE ParentId=' in sql:
            return copy.deepcopy(s['items'])
        if 'FROM Operation WHERE' in sql:
            return [dict(ObjectInstanceId='a'*16,ObjectName='Inspect',CDOTypeId=1550,
                         IsFrozen=False,ChangeCount=s['version'])]
        if 'FROM ModelingInstanceLock WHERE ParentId=' in sql:
            return [{}] if s['locked'] else []
        return await old(sql)

    monkeypatch.setattr(r,'query_rows',query)
    monkeypatch.setattr(bp,'native_contract',contract)
    return s


@pytest.mark.parametrize('action,service,typ',[
    ('package_standard','MoveStdChangePkg',8536),('package_nonstandard','MoveNonStdChangePkg',8564)])
def test_package_cycle(package,action,service,typ):
    if action=='package_nonstandard':
        package['source']['DefaultPathId']=OTHER
    package['detail']['CDOTypeId']=typ
    ready = prepare(action)
    assert ready.get('confirmation_required') and ready['service']==service,ready
    ids = plan_ids(ready)
    assert 'Inspect' in ledger.confirmation_summary(*ids)
    body = ready['request_preview']['body']
    if action=='package_standard':
        assert body['path']['instanceId']==PATH and 'toStep' not in body
    else:
        assert body['toStep']['instanceId']==DST and 'path' not in body
    assert run(ledger.execute_resource_change(*ids))['state']=='unknown'
    assert not run(ledger.execute_resource_change(*ids))['submitted']
    proof = run(ledger.reconcile_resource_change(*ids))
    assert proof['verified_success'],proof
    assert package['writes']==[service]


@pytest.mark.parametrize('case',['empty','locked','approval','collaboration','header','reference','duplicate',
                                 'step','reason','default','generic','signature'])
def test_package_block(package,case):
    action = 'package_standard'
    if case=='empty':package['items']=[]
    if case=='locked':package['locked']=True
    if case=='approval':package['dest']['RequiresApproval']=True
    if case=='collaboration':package['meta']['CollaboratorDataId']=OTHER
    if case=='header':package['preview']['ChangePackageHeader']['ChangePackage']['InstanceId']=OTHER
    if case=='reference':package['items'][0]['IsReference']=True
    if case=='duplicate':package['items']*=2
    if case=='step':package['preview']['ToStep']=dict(InstanceId=OTHER)
    if case=='default':action='package_nonstandard'
    if case=='generic':action='standard'
    if case=='signature':package['preview']['ESigRequirement']={}
    out = (run(r.prepare_business_process_move(action,'Package',OID,WF,'A',SRC,DST,PATH,' '))
           if case=='reason' else prepare(action))
    assert 'error' in out and not package['writes']


@pytest.mark.parametrize('case',['member','version','history','path','lock'])
def test_post_drift(package,case):
    package['detail']['CDOTypeId']=8536
    ids = plan_ids(prepare('package_standard'))
    run(ledger.execute_resource_change(*ids))
    if case=='member':package['items']=[]
    if case=='version':package['version']=2
    if case=='history':package['detail']['CDOTypeId']=8564
    if case=='path':package['detail']['PathId']=OTHER
    if case=='lock':package['locked']=True
    assert not run(ledger.reconcile_resource_change(*ids)).get('verified_success')
    assert package['writes']==['MoveStdChangePkg']


def test_pre_drift(package):
    ids = plan_ids(prepare('package_standard'))
    package['version']=2
    assert not run(ledger.execute_resource_change(*ids))['submitted']
    assert not package['writes']


@pytest.fixture
def collab(process,monkeypatch):
    process.update(stage=25,mask=512,changes=dict(AssigneeId=NEW,AssigneeOption=3),
                   reply=dict(Collaborator=dict(InstanceId=NEW),CollaboratorRole=dict(InstanceId=ROLE)))
    monkeypatch.setattr(x,'native_contract',contract)
    return process


def end():
    return result(x.prepare_quality_process_object('end_collaboration','E',EVENT,'Org',TASK,'Activity',25,'Reviewed'))


def test_end(collab):
    ctx = result(x.get_quality_process_object_context('end_collaboration','E',EVENT,'Org',TASK))
    assert ctx.get('write_supported'),ctx
    ready = end()
    assert ready.get('confirmation_required'),ready
    body = ready['request_preview']['body']
    assert 'collaborator' not in body and 'collaboratorRole' not in body
    assert execute(ready)['state']=='unknown' and 'error' in execute(ready)
    assert collab['posts']==[('EndCollaboration',body)]
    proof = result(plans.inspect_quality_transaction(ready['plan_id'],ready['plan_digest']))
    assert not proof['verified_success'] and not proof['retry_allowed']


@pytest.mark.parametrize('patch',[dict(mask=16),dict(stage=45),dict(denied=True),dict(notify=True),
    dict(changes=dict(AssigneeId=OWNER,AssigneeOption=3)),dict(changes=dict(AssigneeId=NEW,AssigneeOption=1)),
    dict(reply=dict(Collaborator=dict(InstanceId=OWNER),CollaboratorRole=dict(InstanceId=ROLE))),
    dict(reply=dict(Collaborator=dict(InstanceId=NEW),CollaboratorRole=dict(InstanceId=OTHER)))])
def test_end_block(collab,patch):
    collab.update(patch)
    assert 'plan_id' not in end() and not collab['posts']


def test_collab_drift(collab):
    ready = end()
    collab['denied']=True
    assert 'error' in execute(ready) and not collab['posts']


def test_routes():
    tools = asyncio.run(register_tools())
    for prompt in ('变更包非标准流转','MoveStdChangePkg','结束质量活动协作','EndCollaboration'):
        names = {item['function']['name'] for item in select_tools(tools,[dict(role='user',content=prompt)])}
        tool = 'prepare_quality_process_object' if prompt in ('结束质量活动协作','EndCollaboration') else 'prepare_business_process_move'
        assert tool in names
