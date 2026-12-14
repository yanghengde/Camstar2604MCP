import asyncio
import json
from pathlib import Path

import pytest

from tests.test_shopfloor_p6_28 import (printer,site,data_env,draft_env,submission_env,update_env,triage_env,
    EVENT,OWNER,OTHER,SPEC,DETAIL,MID,TX,TOKEN,result,execute,x,p,echo,labels)
from tests.test_shopfloor_p6_29 import target
from tests.test_shopfloor_p6_11 import ORG,ROLE,PRIORITY
from tools import object_hold as hold, production_event_labels as batch, shopfloor_protected as protected

DOC=json.loads((Path(__file__).parents[1]/'docs/shopfloor-p6-30-contract.json').read_bytes())
CID,DID='c'*16,'d'*16
ROWS=[dict(event_name='E1',event_id=EVENT,container_instance_id=CID),
      dict(event_name='E2',event_id=DETAIL,container_instance_id=DID)]


@pytest.fixture
def env(printer,monkeypatch):
    s=printer
    s.update(held=False,status_patch={},object_patch={},product=False,history_rows=[],changed=False,printed={})
    old=x.ReadContext.resolve

    async def resolve(self,entity,ref,revisioned):
        if entity in ('HoldReasons','ReleaseReasons'):
            return dict(Name=ref['Name'],InstanceID=SPEC,IsFrozen=False,ChangeCount=1)
        return await old(self,entity,ref,revisioned)

    async def sql(query,maximum):
        if 'FROM Product t ' in query or 'FROM MfgOrder WHERE' in query:
            obj=dict(ObjectId=CID,ObjectName='Item',ChangeCount=1,IsFrozen=False,HoldStatusId=TX if s['held'] else None)
            if s['product']:
                obj.update(Revision='1',CDOTypeId=1580,Status=1)
            else:
                obj.update(ExternallyControlled=False,ProductionCompleteDateGMT=None,CDOTypeId=1620)
            return [obj|s['object_patch']]
        if 'FROM HoldStatus WHERE' in query:
            return [dict(HoldStatusId=TX,ParentId=CID,ChangeCount=1,CDOTypeId=8969,OnHold=True,
                HoldReasonId=SPEC,HoldMessage='Old',OnHoldDateGMT='2026-12-01')|s['status_patch']] if s['held'] else []
        if 'FROM HoldManagementTxnHistory' in query:
            return s['history_rows']
        if 'FROM EventDisallowedTxns' in query:
            return []
        raise AssertionError(query)

    async def schema(service):
        return DOC[service][service],DOC[service]

    async def preview(method,path,**kw):
        assert kw['params']['execute']=='false' and kw['bound_headers']['Authorization']==TOKEN
        assert path in ('/api/PrintPELabels','/api/HoldManagementTxn')
        d=echo(kw['body'])
        d.update(Employee=dict(InstanceId=OWNER),User=dict(InstanceId=OWNER),ESigRequirement=None,
            ESigDetails=[],AdditionalESigReqs=[],DataCollectionDef=None,EmailGroup=None,ProcessESignatures=True)
        return json.dumps(d|s['reply'])

    async def source(a):
        eid=a['object_id']
        b=dict(event=dict(EventName=a['object_name'],EventId=eid,OrganizationId=ORG,OwnerId=OWNER,
                          ChangeCount=2 if s['changed'] and eid==DETAIL else 1),
               production=dict(container=dict(instanceId=a['container_instance_id'],name='C'+a['object_name'])))
        for k,entity,key in [('owner','Employees',OWNER),('role','Roles',ROLE),('priority','PriorityLevels',PRIORITY),
                             ('organization','Organizations',ORG)]:
            b[k]=dict(Name=k,entity=entity,InstanceID=key)
        b['organization']['QualityESigTxns']=[]
        if eid==DETAIL:
            b.update(s.get('second',{}))
        return b

    async def history(key):
        return s['printed'].get(key,[])

    async def membership(actor,organization,role):
        assert actor==OWNER
        return dict(employee=actor)

    monkeypatch.setattr(x.ReadContext,'resolve',resolve)
    monkeypatch.setattr(x.q,'sql_rows',sql)
    monkeypatch.setattr(x,'native_contract',schema)
    monkeypatch.setattr(x,'source',source)
    monkeypatch.setattr(x.auth,'membership',membership)
    monkeypatch.setattr(labels,'history',history)
    monkeypatch.setattr(protected,'request',preview)
    return s


def plan(product=False,release=False,**kw):
    args=dict(action='release' if release else 'hold',target='product' if product else 'mfg_order',
              object_name='Item',object_id=CID,reason_name='Reason',comments='Reviewed',revision='1' if product else None)
    return result(hold.prepare_object_hold(**(args|kw)))


def print_plan(rows=ROWS):
    return result(batch.prepare_production_event_labels(rows,'Org','L','1','Q','Reviewed'))


@pytest.mark.parametrize('product',[True,False])
@pytest.mark.parametrize('release',[True,False])
def test_hold(env,product,release):
    env.update(product=product,held=release)
    ready=plan(product,release)
    assert ready.get('state')=='ready',ready
    assert ready['confirmation_required'] and not env['posts']
    ids=ready['plan_id'],ready['plan_digest']
    assert 'held_before' in p.confirmation_summary(*ids)
    assert execute(ready)['state']=='unknown'
    assert 'error' in execute(ready)
    [(service,body)]=env['posts']
    assert service=='HoldManagementTxn' and body['holdAction']==(2 if release else 1)
    assert body['onHoldObjectType']==(3 if product else 2)
    assert ('releaseReason' if release else 'holdReason') in body
    assert 'onHold' not in body
    if product:
        assert body['product']==dict(instanceId=CID,name='Item',revision='1',useROR=False)
    env['held']=not release
    env['status_patch']=dict(HoldMessage='Reviewed')
    obj='Product' if product else 'MfgOrder'
    verb='Release' if release else 'Hold'
    env['history_rows']=[{obj+('ReleasedId' if release else 'Id'):CID,verb+'ReasonId':SPEC,verb+'Message':'Reviewed'}]
    check=result(p.inspect_quality_transaction(*ids))
    assert check['unique_detail_match'] and check['state_matches'] and not check['verified_success']
    assert check['current']['held']==(not release) and not check['retry_allowed']


def test_hold_cycle_guard(env):
    assert 'error' in plan(release=True)
    assert 'error' in plan(revision='1')
    env['held']=True
    assert 'error' in plan()
    env['status_patch']=dict(ParentId=DID)
    assert 'error' in plan(release=True)
    env.update(product=True,held=False)
    assert 'error' in plan(True,revision=None)
    assert 'error' in plan(True,revision='2')


@pytest.mark.parametrize('patch',[dict(IsFrozen=True),dict(ExternallyControlled=True),
    dict(ProductionCompleteDateGMT='done'),dict(HoldStatusId=TX),dict(CDOTypeId=1580)])
def test_wrong_order(env,patch):
    env['object_patch']=patch
    assert 'error' in plan()


def test_recheck(env):
    ready=plan()
    env['held']=True
    execute(ready)
    assert not env['posts']


def test_batch(env):
    ready=print_plan()
    assert ready.get('state')=='ready',ready
    ids=ready['plan_id'],ready['plan_digest']
    snap=result(p.get_quality_transaction_plan(ready['plan_id']))['snapshot']
    reads,writes=p.resource_sets(snap)
    for row in ROWS:
        assert 'runtime:quality-event:id:'+row['event_id'] in writes
        assert 'runtime:container:id:'+row['container_instance_id'] in writes
    assert execute(ready)['state']=='unknown'
    assert 'error' in execute(ready)
    [(name,body)]=env['posts']
    assert name=='PrintPELabels' and body['labelCount']==1
    assert [r['productionEvent']['instanceId'] for r in body['serviceDetails']]==[EVENT,DETAIL]
    env['printed'][EVENT]=[dict(HistoryMainlineId=MID,TxnId=TX,LabelHistorySummaryId=SPEC,Comments=body['comments'],HistoryId=EVENT,ContainerId=CID,TxnType=8345,
        TxnTypeName='PrintPELabel',ReversalStatus=1,PrinterLabelDefinitionId=SPEC,PrintQueueId=OTHER,LabelCount=1)]
    env['printed'][DETAIL]=[dict(env['printed'][EVENT][0],HistoryId=DETAIL,ContainerId=DID,LabelCount=None)]
    checked=result(p.inspect_quality_transaction(*ids))
    assert [m['unique_match'] for m in checked['members']]==[True,False]
    assert not checked['retry_allowed'] and not checked['physical_print_verified']


@pytest.mark.parametrize('rows',[ROWS[:1],ROWS*5,[ROWS[0],ROWS[0]],
    [ROWS[0],ROWS[1]|dict(container_instance_id=CID)],[ROWS[0],ROWS[1]|dict(event_name='e1')]])
def test_batch_inputs(env,rows):
    assert 'error' in print_plan(rows)


@pytest.mark.parametrize('patch',[dict(ServiceDetails=[]),dict(LabelCount=2),dict(User=dict(InstanceId=OTHER)),
    dict(ESigRequirement=dict(Name='required'))])
def test_preview(env,patch):
    env['reply']=patch
    assert 'error' in print_plan()
    assert not env['posts']


def test_batch_drift(env):
    ready=print_plan()
    env['changed']=True
    execute(ready)
    assert not env['posts']
    env['printed'][DETAIL]=[{}]
    assert 'error' in print_plan()


def test_registration():
    from agent.llm_client import register_tools
    from agent.tool_routing import select_tools
    from tools import get_tool_func
    tools=asyncio.run(register_tools())
    for prompt,name in [('生产事件批量标签打印','prepare_production_event_labels'),('解除工单挂起','prepare_object_hold'),
                        ('产品版本挂起','prepare_object_hold')]:
        assert callable(get_tool_func(name))
        found=select_tools(tools,[dict(role='user',content=prompt)])
        assert name in {t['function']['name'] for t in found}


@pytest.mark.parametrize('changes',[dict(role=dict(InstanceID=DID)),dict(organization=dict(QualityESigTxns=[8348]))])
def test_batch_role_and_signature(env,changes):
    env['second']=changes
    assert 'error' in print_plan()
    assert not env['posts']


def test_batch_real_source(target):
    assert 'error' in print_plan([dict(event_name='E',event_id=EVENT,container_instance_id=CID),
                                 dict(event_name='E2',event_id=DETAIL,container_instance_id=DID)])
    assert not target['posts']
