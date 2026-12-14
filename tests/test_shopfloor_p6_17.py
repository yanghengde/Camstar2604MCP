import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agent.llm_client import register_tools
from agent.tool_routing import select_tools
from scripts.component_issue_fault_harness import echo
from tests.test_repair_jobs import RID, STATUS, key, run
from tools import resource_extensions as ext, resource_operations as r, resource_execution as plans, get_tool_func

DOC = json.loads((Path(__file__).parents[1]/'docs/shopfloor-p6-17-contract.json').read_bytes())
CLS,REQ,PROD,SECOND,LINK,SETUP = map(key,range(21,27))
CLASS_ARGS = dict(maintenance_class_name='Press class',maintenance_class_id=CLS,
                  maintenance_req_name='Monthly',maintenance_req_revision='A')
HV_ARGS = dict(resource_name='Press',resource_instance_id=RID,device_id=1,mc_id=2,slot=3,sub_slot=0,
               component_id='C1',component_name='Chip',lot_no='Lot1',product_name='Chip',product_revision='A')


def hv(**changes):
    return run(r.prepare_resource_hv_setup(**(HV_ARGS|changes)))


def activate(**changes):
    return run(r.prepare_resource_class_activation(**(CLASS_ARGS|dict(activated=True,resource_ids=[RID,SECOND])|changes)))


def ids(result):
    assert result.get('state')=='ready', result
    return result['plan_id'],result['plan_digest']


@pytest.fixture
def env(tmp_path,monkeypatch):
    monkeypatch.setattr(plans,'PLAN_DB',tmp_path/'res.db')
    objects = {k:dict(Name=n,InstanceID=i,IsFrozen=False,Status=1,Revision='A')
               for k,n,i in [('MaintenanceClasses','Press class',CLS),('DateReqs','Monthly',REQ),('Products','Chip',PROD)]}
    monkeypatch.setattr(r.ReadContext,'resolve',AsyncMock(side_effect=lambda g,*a,**k:objects[g]))
    monkeypatch.setattr(r,'read_resource',AsyncMock(return_value=dict(Name='Press',InstanceID=RID,IsFrozen=False)))
    monkeypatch.setattr(r,'operational',AsyncMock(return_value=dict(ResourceId=RID,ProductionStatusId=STATUS,
                                                                  IsFrozen=False,ChildCount=0,ResourceChangeCount=1)))
    state = dict(config=dict(ResourceId=RID,UseHVTraceability=True,HVSetupId=None,ChangeCount=1),
                 members=[dict(ResourceId=i,ResourceName=n,MaintenanceClassId=CLS,IsFrozen=False,ParentResourceId=None,
                               ProductionStatusId=key(50+j),ChangeCount=1,ChildCount=0,DirectCount=0)
                          for j,(i,n) in enumerate([(RID,'Press'),(SECOND,'Press2')])],
                 assigned=[],statuses=[],history=[],detail=[],writes=[],preview={},header=[],lost=False)
    async def query(sql):
        if 'FROM HVResourceSetupHistory' in sql:return state['history']
        if 'FROM HVSetupHistoryDetail' in sql:return state['detail']
        if 'FROM ResourceDef r WHERE r.MaintenanceClassId' in sql:return state['members']
        if 'FROM ResourceDef WHERE ResourceId' in sql:return [state['config']]
        if 'FROM AssignedMaintReq' in sql:return state['assigned']
        if 'FROM MaintenanceStatus' in sql:return state['statuses']
        raise AssertionError(sql)
    async def contract(service):
        return DOC[service][service], DOC[service]
    async def preview(method,path,body,params,**kw):
        assert params['execute']=='false' and params['$expand']=='ServiceDetails'
        data=dict(echo(body),ProcessESignatures=True,AdditionalESigReqs=[],ESigRequirement=None,
                  DataCollectionDef=None,EmailGroup=None,CurrentSetup=None,ProductChanges=None)
        if path.endswith(ext.CLASS):
            data['ServiceDetails'][0]['ResourceCount']=2
        return json.dumps(data|state['preview'])
    async def submit(method,url,json,**kw):
        assert method=='POST' and kw['params']=={'execute':'true'}
        service=url.split('/')[-1]
        state['writes'].append(service)
        if service==ext.CLASS:
            if json['serviceDetails'][0]['activated']:
                state['assigned']=[dict(AssignedMaintReqId=LINK,ParentId=CLS,MaintenanceReqId=REQ,
                                         ActivationDateGMT='2026-12-14',ChangeCount=1,IsFrozen=False)]
                state['statuses']=[dict(ResourceId=i,MaintenanceStatusId=key(80+j),JobId=None,
                                       AssignedMaintReqId=LINK,ChangeCount=1) for j,i in enumerate([RID,SECOND])]
            else:
                state['assigned']=[];state['statuses']=[]
        else:
            assert service==ext.HV
            common=dict(HistoryMainlineId=key(31),HistoryId=key(32),TxnId=key(33))
            state['header'].append(dict(common,ResourceId=RID,TxnTypeName=service,TxnServiceName=service,
                                        TxnParentTypeName=None,ReversalStatus=1,Comments=json['comments']))
            state['history']=[dict(common,HVResourceSetupHistoryId=SETUP,DeviceId=1,McId=2,ResourceId=RID,PriorSetupId=None)]
            state['detail']=[dict(common,HVSetupHistoryDetailId=key(34),ParentId=SETUP,CompId='C1',CompName='Chip',
                                  Slot=3,SubSlot=0,ProductId=PROD,LotNo='Lot1')]
            state['config']['HVSetupId']=SETUP
        if state['lost']:raise TimeoutError('lost response')
        return SimpleNamespace(status_code=200,text='{}',json=lambda:dict(value='Maintenance Class Activation completed successfully'))
    monkeypatch.setattr(r,'request',preview)
    monkeypatch.setattr(r,'query_rows',query)
    monkeypatch.setattr(r,'history_headers',AsyncMock(return_value=state['header']))
    monkeypatch.setattr(ext,'native_contract',contract)
    monkeypatch.setattr(plans,'get_client',lambda:SimpleNamespace(request=submit))
    return state


def execute(pair):
    assert run(plans.execute_resource_change(*pair))['state']=='unknown'
    assert not run(plans.execute_resource_change(*pair))['submitted']


def test_activation_cycle(env):
    scope=run(r.get_maintenance_class_activation(**CLASS_ARGS))
    assert scope['resource_ids']==[RID,SECOND] and not scope['activated']
    for target in (True,False):
        pair=ids(activate(activated=target))
        summary=plans.confirmation_summary(*pair)
        assert RID in summary and SECOND in summary
        execute(pair)
        result=run(plans.reconcile_resource_change(*pair))
        assert result['verified_success'] and result['activated']==target,result
    assert env['writes']==[ext.CLASS,ext.CLASS]


@pytest.mark.parametrize('members',[[RID],[RID,RID],[RID,PROD],[]])
def test_scope(env,members):
    assert 'error' in activate(resource_ids=members)
    assert not env['writes']


@pytest.mark.parametrize('change',[dict(IsFrozen=True),dict(DirectCount=1),dict(ChildCount=1),dict(MaintenanceClassId=RID)])
def test_unsafe_class(env,change):
    env['members'][0].update(change)
    assert 'error' in activate()


def test_stale(env):
    pair=ids(activate())
    env['members'].pop()
    assert not run(plans.execute_resource_change(*pair))['submitted']
    assert not env['writes']


@pytest.mark.parametrize('fault',['lost','partial','job'])
def test_unknown_class(env,fault):
    env['lost']=fault=='lost'
    pair=ids(activate())
    execute(pair)
    if fault=='partial':env['statuses'].pop()
    if fault=='job':env['statuses'][0]['JobId']=RID
    assert not run(plans.reconcile_resource_change(*pair))['verified_success']
    assert 'error' in hv()


def test_hv(env):
    pair=ids(hv())
    execute(pair)
    result=run(plans.reconcile_resource_change(*pair))
    assert result['verified_success'] and result['hv_setup_id']==SETUP,result
    assert 'error' in hv()
    assert env['writes']==[ext.HV]


@pytest.mark.parametrize('patch',[dict(slot=-1),dict(mc_id=True),dict(lot_no=''),dict(component_id=' C1')])
def test_bad_hv(env,patch):
    assert 'error' in hv(**patch)


@pytest.mark.parametrize('patch',[dict(CurrentSetup={'InstanceId':RID}),dict(ESigRequirement={'Name':'Sign'}),
                                  dict(ProductChanges={'Name':'New'}),dict(ServiceDetails=[])])
def test_unsafe_preview(env,patch):
    env['preview']=patch
    assert 'error' in hv()


@pytest.mark.parametrize('table,patch',[('detail',dict(Slot=5)),('detail',dict(ProductId=RID)),
    ('detail',dict(LotNo='X')),('history',dict(PriorSetupId=RID)),('header',dict(ReversalStatus=2))])
def test_hv_unknown(env,table,patch):
    pair=ids(hv())
    execute(pair)
    env[table][0].update(patch)
    assert not run(plans.reconcile_resource_change(*pair))['verified_success']
    assert len(env['writes'])==1


def test_registration():
    registry=asyncio.run(register_tools())
    for prompt,name in [('查询维护类','get_maintenance_class_activation'),('启用维护类保养','prepare_resource_class_activation'),
                        ('HV上料','prepare_resource_hv_setup')]:
        assert get_tool_func(name) is getattr(r,name)
        assert name in {t['function']['name'] for t in select_tools(registry,[dict(role='user',content=prompt)])}


def test_deactivation_residual_status(env):
    pair=ids(activate())
    execute(pair)
    assert run(plans.reconcile_resource_change(*pair))['verified_success']
    original=env['statuses']
    pair=ids(activate(activated=False))
    execute(pair)
    env['statuses']=original
    assert not run(plans.reconcile_resource_change(*pair))['verified_success']


def test_hv_active_pointer(env):
    pair=ids(hv())
    execute(pair)
    env['config']['HVSetupId']=RID
    assert not run(plans.reconcile_resource_change(*pair))['verified_success']


def test_hv_requires_traceability(env):
    env['config']['UseHVTraceability']=False
    assert 'error' in hv()
    assert not env['writes']


def test_class_rejects_resource_override(env):
    env['preview']['ServiceDetails']=[dict(MaintenanceClass=dict(Name='Press class',InstanceId=CLS),
        Activated=True,OriginalActivated=False,IsBatchProcessing=False,ResourceCount=2,Resource=dict(InstanceId=RID))]
    assert 'error' in activate()
    assert not env['writes']
