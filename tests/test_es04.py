import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from tools import electronics_transactions as es, electronics_extension as ext
from tools import production_reporting as p, production_station as station, shopfloor_relocation as relocation

C = dict(name='PCB', instanceId='a'*16)
S = dict(name='Source', instanceId='b'*16)
R = dict(name='Station')
P = dict(name='Product', revision='1')
H = dict(instanceId='c'*16)
D = dict(instanceId='d'*16)
REF = 'e'*16
EXAMPLES = {
    'ES_MaterialRequestAcknowledge': dict(resource=R, serviceDetails=[dict(
        isMaterialRequestStatusDetailsID=H['instanceId'], product=P, qtyRequested=4, receivedQty=2)]),
    'ES_VerifyPanelPCB': dict(eS_PanelContainer=C, eS_PCBNumbers=[1], eS_PerformMove=False, eS_PerformMoveIn=False),
    'ES_ComponentReplace': dict(container=C, eS_Product=dict(name='New',revision='1'), serviceDetails=[dict(
        issueActualHistory=H, product=P, referenceDesignator='R1',
        removalDetail=dict(qtyRemoved=1, replaceQtyIssued=1, removalReason=R))]),
    'ES_ParentChildIssue': dict(container=C, resource=R, eS_ChildIssues=[dict(eS_PCBNumber=1)],
        eS_ParentIssueActualDetails=[dict(fromContainer=S, product=P, qtyIssued=1)], eS_PerformMove=False),
    'ES_DefectNoFaultFound': dict(container=C, resource=R,
        serviceDetails=[dict(isCurrentDefects=D, isOldHistDetail=H, reasonCode=R)]),
    'ES_BulkStart': dict(mfgOrder=R, product=P, workflow=P, owner=R, startReason=R, uom=R,
                         qty=2, eS_SerialNumbers=['A','B']),
    'ES_BoardToTestIdTxn': dict(container=C, resource=R, eS_TestId='test1', eS_TestProgram='program'),
    'ES_MultiBoardToTestIdTxn': dict(resource=R, serviceDetails=[
        dict(container=C, eS_TestId='test1', executeMove=False), dict(container=S, eS_TestId='test2', executeMove=False)]),
    'ES_AddressAssign': dict(container=C, eS_MACAddressPool=R, eS_MACAddressQty=1, ignoreAlreadyAssigned=False),
    'ES_ConfirmInstructionTxn': dict(containers=[C], instructionID='Ins-1', product=P),
    'ES_MultiContainerChangeQty': dict(serviceDetails=[dict(container=C, reasonCode=R,
        changeQtyType=2, qtyMultiplier=-1, qty=1)], eS_CloseParent=False),
    'ES_Moves': dict(containers=[C,S],resource=R,eS_PerformMove=True),
    'ES_Suspend': dict(container=C,resource=R),
    'ES_Suspends': dict(containers=[C,S],resource=R),
    'ES_PassThrough': dict(container=C,resource=R),
    'ES_PassThroughs': dict(containers=[C,S],resource=R),
}


def run(call):
    return json.loads(asyncio.run(call))


@pytest.fixture
def env(monkeypatch,tmp_path):
    monkeypatch.setattr(p,'PLAN_DB',tmp_path/'plans.db')
    monkeypatch.setattr(relocation,'available',AsyncMock())
    async def resolve(ctx,entity,name,revision):
        return dict(instanceId='9'*16 if name=='New' else REF),dict(Product=dict(Name='Product',Revision='1'))
    monkeypatch.setattr(relocation,'resolve',resolve)
    monkeypatch.setattr(p,'container_state',AsyncMock(return_value=(
        dict(Product=dict(Name='Product',Revision='1')),C['instanceId'])))
    async def state(cid):
        return dict(ContainerName='PCB' if cid == C['instanceId'] else 'Source', Status=1,
                    CurrentHoldCount=0, Qty=5, UOMId=REF, UOM2Id=None, WorkflowStepId=REF)
    monkeypatch.setattr(relocation.lifecycle,'persistent_state',state)
    async def query(sql):
        if 'isMaterialRequestStatusDetails' in sql:
            return [dict(isMaterialRequestStatusId=D['instanceId'],ResourceId=REF,ProductId=REF,QtyRequested=4,ReceivedQty=0,RemainingQty=4,isUOMId=REF)]
        if 'ParentContainerId=' in sql:
            return [dict(ContainerId='f'*16,ES_PCBNumber=1)]
        if 'IssueActualsHistory' in sql:
            return [dict(ProductId=REF,ReferenceDesignator='R1',Qty=1)]
        if 'isCurrentDefects' in sql:
            return [dict(ChangeCount=1)]
        if 'FROM MfgOrder' in sql:
            return [dict(Qty=10,QtyStarted=1,UOMId=REF)]
        if 'FROM ES_AddressPool' in sql:
            return [dict(ChangeCount=1,Qty=3)]
        if 'AvailableQty' in sql:
            return [dict(AvailableQty=2)]
        return []
    monkeypatch.setattr(p,'query_rows',query)
    request = AsyncMock(return_value='{}')
    monkeypatch.setattr(p,'request',request)
    return request


@pytest.mark.parametrize('service',EXAMPLES)
def test_single_use(service,env):
    plan = run(es.prepare_electronics_transaction(service,EXAMPLES[service]))
    assert plan.get('state') == 'ready', plan
    assert not env.called
    args = plan['plan_id'],plan['plan_digest']
    assert service in p.confirmation_summary(*args)
    outcome = run(station.execute_production_station_transition(*args))
    assert outcome.get('state') == 'unknown', outcome
    assert env.call_args.args == ('POST','/api/'+service)
    assert env.call_args.kwargs['body'] == plan['request']
    assert not run(station.execute_production_station_transition(*args))['submitted']
    assert env.await_count == 1


def test_scope(env):
    assert es.EXTENDED == EXAMPLES.keys()
    assert len(es.GUIDANCE) == 3
    for service in es.GUIDANCE:
        info = asyncio.run(es.context(service,None,None,False,None,None,False,None,0,None,True))
        assert not info['route']['primary_bound'] and info['limitation']
        assert not run(es.prepare_electronics_transaction(service,{}))['submitted']
    assert not env.called


@pytest.mark.parametrize('service', EXAMPLES)
def test_missing_or_extra_fields(service,env):
    body = EXAMPLES[service]
    for fields in ({},dict(body,execute=True),dict(body,**{next(iter(body)):None})):
        assert run(es.prepare_electronics_transaction(service,fields)).get('submitted') is False
    assert not env.called


@pytest.mark.parametrize('service,change',[
    ('ES_VerifyPanelPCB',dict(eS_PerformMove=True)),
    ('ES_VerifyPanelPCB',dict(eS_PCBNumbers=[1,1])),
    ('ES_AddressAssign',dict(ignoreAlreadyAssigned=True)),
    ('ES_BulkStart',dict(eS_SerialNumbers=['a','A'])),
    ('ES_Suspends',dict(containers=[C,C])),
    ('ES_Moves',dict(eS_PerformMove=False)),
    ('ES_MultiContainerChangeQty',dict(eS_CloseParent=True)),
    ('ES_ParentChildIssue',dict(eS_PerformMove=True)),
    ('ES_MaterialRequestAcknowledge',dict(serviceDetails=[dict(
        isMaterialRequestStatusDetailsID=H['instanceId'], product=P, qtyRequested=4, receivedQty=5)])),
])
def test_rejected_fields(service,change,env):
    assert not run(es.prepare_electronics_transaction(service,dict(EXAMPLES[service],**change)))['submitted']
    assert not env.called


def test_stale_binding(env,monkeypatch):
    service='ES_BoardToTestIdTxn'
    plan = run(es.prepare_electronics_transaction(service, EXAMPLES[service]))
    monkeypatch.setattr(p,'query_rows',AsyncMock(return_value=[{'ContainerId':C['instanceId']}]))
    assert not run(station.execute_production_station_transition(plan['plan_id'],plan['plan_digest']))['submitted']
    assert not env.called


@pytest.mark.parametrize('service', EXAMPLES)
def test_detail_receipt(service,env,monkeypatch):
    body = EXAMPLES[service]
    snap = asyncio.run(es.snapshot(dict(service=service,fields=body,_receipt_marker='MCP-PROD:'+'1'*32)))
    def root(key):
        return dict(TxnId=REF,ContainerId=key)
    roots = [root(k) for k in snap['states']] or [root(None)]
    if service == 'ES_BulkStart':
        roots = [root(C['instanceId']),root(S['instanceId'])]
    async def rows(sql):
        if 'isMaterialRequestStatusDetails' in sql:
            return [dict(snap['dependencies']['request_line'],ReceivedQty=2,RemainingQty=2)]
        if 'ES_BoardToTestId' in sql:
            return [dict(ES_TestId='test1' if C['instanceId'] in sql else 'test2',ES_TestProgram='program')]
        if 'ES_AddressAssignHistoryDetail' in sql:
            return [dict(Total=1)]
        if 'ES_ConfirmInstructionHistory' in sql:
            return [dict(InstructionID='Ins-1',EmployeeId=REF,ProductId=REF,WorkflowStepId=REF)]
        if 'RemoveHistoryDetail' in sql:
            return [dict(QtyRemoved=1)]
        if 'IssueActualsHistory' in sql:
            return [dict(ProductId='9'*16 if service == 'ES_ComponentReplace' else REF,Qty=1,FromContainerId=S['instanceId'],ReferenceDesignator='R1')]
        if 'FROM Container' in sql:
            return [dict(ContainerName='A' if C['instanceId'] in sql else 'B',ProductId=REF,MfgOrderId=REF)]
        return []
    monkeypatch.setattr(p,'query_rows',rows)
    async def state(key):
        row = dict(snap['states'][key]['persistent'])
        if service == 'ES_VerifyPanelPCB':
            row['InProcess'] = False
            snap['states'][key]['persistent']['InProcess'] = False
        elif service == 'ES_MultiContainerChangeQty':
            row['Qty'] = 4
        elif service in ('ES_Suspend','ES_Suspends'):
            row['Status'] = 2
        else:
            row['WorkflowStepId'] = 'd'*16
        return row
    monkeypatch.setattr(relocation.lifecycle,'persistent_state',state)
    assert asyncio.run(ext.receipt(snap,roots))['verified']


def test_partial_batch_history(env,monkeypatch):
    snap = asyncio.run(es.snapshot(dict(service='ES_Moves',fields=EXAMPLES['ES_Moves'],_receipt_marker='MCP-PROD:'+'1'*32)))
    row=dict(HistoryMainlineId=REF,TxnId=REF,ContainerId=C['instanceId'],ResourceId=REF,
             Comments=snap['body']['comments'],TxnTypeName='ES_Moves',TxnServiceName='ES_Moves',
             TxnParentTypeName=None,isFailed=False,ReversalStatus=1)
    monkeypatch.setattr(p,'query_rows',AsyncMock(return_value=[row]))
    with pytest.raises(ValueError,match='主历史未覆盖'):
        asyncio.run(es.receipt(snap))


@pytest.mark.parametrize('delta',[{'isMaterialRequestStatusId':REF},{'QtyRequested':5},{'RemainingQty':4}])
def test_acknowledgement_conflict(env,monkeypatch,delta):
    service = 'ES_MaterialRequestAcknowledge'
    snap = asyncio.run(es.snapshot(dict(service=service, fields=EXAMPLES[service], _receipt_marker='MCP-PROD:'+'1'*32)))
    after = dict(snap['dependencies']['request_line'], ReceivedQty=2, RemainingQty=2)
    after.update(delta)
    monkeypatch.setattr(p,'query_rows',AsyncMock(return_value=[after]))
    with pytest.raises(ValueError,match='收料明细'):
        asyncio.run(ext.receipt(snap,[dict(TxnId=REF,ContainerId=None)]))
