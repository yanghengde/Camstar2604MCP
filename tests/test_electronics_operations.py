import asyncio
import json
from copy import deepcopy
from unittest.mock import AsyncMock

import pytest

from tools import electronics_operations as ops, electronics_transactions as es
from tools import production_reporting as p, production_station as station, shopfloor_relocation as relocation
from tools.production_verification import verify_production_transaction

A,B,C,D,E,F,G,H = [f'{i:016x}' for i in range(1,9)]
LINE = dict(product=dict(name='P',revision='1'),isUOM=dict(name='EA'),qtyRequested=5)
GUID = 'BDE4B634-153E-4A31-A453-EEA85FE80532'
DEFECT = dict(isGUID=GUID, isDefectReason=dict(name='Minor'), isInspectNote='note', isStatus=0)
HOST = dict(name='PCB',instanceId=A)
EXAMPLES = {
    ops.review.ADD: dict(container=HOST,serviceDetails=[DEFECT]),
    ops.review.EDIT: dict(container=HOST,isTransactionType='Update',serviceDetails=[dict(
        DEFECT,isCurrentDefects=dict(instanceId=B),isOldHistDetail=dict(instanceId=C))]),
    ops.review.DETACH: dict(resource=dict(name='Feeder'),currentContainer=HOST),
    ops.review.RELEASE: dict(container=HOST),
    ops.review.START: dict(isSelectedOrder=A,resourceStatusCode=dict(name='Started')),
    ops.ACCEPT: dict(isMaterialRequestStatusName='REQ-1',isMaterialRequestState=1),
    ops.ASSIGN: dict(isSelectedScheduledOrder=dict(instanceId=A), lineAssignment=dict(name='Line')),
    ops.REOPEN: dict(container=dict(name='PCB',instanceId=A), serviceDetails=[
        dict(isOldHistDetail=dict(instanceId=C), isGUID=GUID)]),
    ops.COMMENT: dict(isSelectedScheduledOrder=dict(instanceId=A),isComments='Ready',isClearComments=False),
    ops.SEQUENCE: dict(serviceDetails=[dict(isOrderInstanceID=A,sequence=2),dict(isOrderInstanceID=B,sequence=1)]),
    ops.REQUEST: dict(isMaterialQueue=dict(name='Q'),serviceDetails=[LINE]),
    ops.RECEIVE: dict(isMaterialQueue=dict(name='Q'),serviceDetails=[
        dict(LINE, isMaterialRequestStatusDetailsID=H, receivedQty=2)]),
    ops.REPAIR: dict(container=dict(name='PCB',instanceId=A), serviceDetails=[dict(
        isCurrentDefects=dict(instanceId=B), isOldHistDetail=dict(instanceId=C), isRepairNotes='fixed',
        isRepairActionDetails=[dict(isRepairAction=dict(name='Clean'))])])
}


def run(call):
    return json.loads(asyncio.run(call))


@pytest.mark.parametrize('service', sorted(EXAMPLES))
def test_full_lifecycle(service, monkeypatch, tmp_path):
    monkeypatch.setattr(p,'PLAN_DB',tmp_path/'plans.db')
    async def resolve(ctx,entity,name,revision=None):
        return dict(name=name, instanceId={'P':C,'Q':D,'EA':E,'Clean':F,'Line':H,'Feeder':F}[name]), dict(IsFrozen=False,InstanceLocked=False)
    monkeypatch.setattr(relocation,'resolve',resolve)
    monkeypatch.setattr(relocation.lifecycle,'persistent_state',AsyncMock(return_value={
        'ContainerName':'PCB','Status':1,'CurrentHoldCount':0}))
    monkeypatch.setattr(p,'container_state',AsyncMock(return_value=({'Qty':1},A)))
    post = AsyncMock(return_value='{}')
    monkeypatch.setattr(p,'request',post)
    version = 1
    mismatch = False

    async def sql(query):
        after = post.await_count > 0
        if 'FROM HistoryMainline' in query:
            return [dict(TxnId=F,HistoryMainlineId=E,TxnTypeName=service,TxnServiceName=service,
                         ContainerId=A if 'container' in EXAMPLES[service] else None,
                         ResourceId=F if service==ops.review.DETACH else None,
                         Comments=post.await_args.kwargs['body']['comments'],isFailed=0,ReversalStatus=1)]
        if 'FROM MfgOrder o JOIN Factory' in query:
            return [dict(ToStatusId=H,OldStatus='Ready',ModelVersion=version)]
        if 'FROM A_ContainerFeederHistory' in query:
            return [dict(OldContainerId=B if mismatch else A,NewContainerId=None)]
        if 'CROSS JOIN ResourceDef' in query:
            return [dict(BoundFeeder='-' if after else F, BoundContainer='-' if after else A,
                         Links=int(not after),FeederVersion=version)]
        if 'FROM Container c JOIN isInventoryDetails' in query:
            return [dict(isInventoryDetailsId=B,isInventoryLocationId=C,isLocationName='Loc',
                         ChangeCount=version+int(after),isLocationCapacity=int(after))]
        if 'FROM isInventoryLocationHistory' in query:
            return [dict(isAssignment='LocationUnassigned',isContainerName='bad' if mismatch else 'PCB')]
        if 'FROM isDefectReason r' in query:
            return [dict(isDefectReasonId=E,isDefectReasonName='Minor',ChangeCount=version)]
        if 'FROM isCurrentDefects d WHERE' in query:
            return [] if service==ops.review.ADD else [dict(ContainerId=A,isCurrentDefectsId=B,isDefectHistoryDetailId=C,
                    isGUID=GUID,isStatus=0,isDefectReasonId=E,isInspectNote='original')]
        if 'FROM Container WHERE' in query:
            return [dict(ChangeCount=version)]
        if 'FROM isDefectHistoryDetail WHERE' in query:
            return [] if service==ops.review.ADD else [dict(isDefectHistoryDetailId=C)]
        if service in ops.review.DETAILS and 'FROM isDefectHistory h' in query:
            return [dict(isDefectHistoryDetailId=H,isGUID=GUID,isDefectReasonId=E,
                         isInspectNote='bad' if mismatch else 'note',isCurrentDefectsId=G)]
        if service in ops.review.DETAILS and 'FROM isCurrentDefects WHERE' in query:
            return [dict(isCurrentDefectsId=G)]
        if 'FROM isPreactorScheduledOrders' in query:
            first = A in query
            seq = 1 if first else 2
            if after and service==ops.SEQUENCE:
                seq=3-seq
            return [dict(ChangeCount=version+int(after),isPreactorScheduleId=C,MfgOrderId=D if first else E,
                         LineAssignmentId=(H if after else None) if service==ops.ASSIGN else F,Sequence=seq,StatusId=H if service==ops.review.START and after else G,MfgOrderName='O',
                         Comments='Ready' if after and service==ops.COMMENT else 'old')] if not mismatch else []
        if 'FROM isMaterialQueue ' in query:
            return [dict(ChangeCount=version)]
        if 'SELECT TOP 1 d.isMaterialRequestStatusDetaiId' in query:
            return []
        if 'FROM isMaterialRequestStatusDetails' in query and 'SELECT TOP 2 isMaterialRequestStatusDetaiId' in query:
            return [dict(isMaterialRequestStatusDetaiId=H)]
        if service == ops.ACCEPT and 'FROM isMaterialRequest' in query:
            return [dict(ChangeCount=version+int(after), HeaderVersion=1, HeaderFrozen=0, IsFrozen=0,
                         CancelRequest=0, isMaterialRequestStatusId=G, isMaterialQueueId=D,
                         isMaterialRequestStatusDetaiId=H, isMaterialRequestStatusName='REQ-1',
                         isMaterialRequestStateId=int(after), ProductId=A if mismatch else C,
                         isUOMId=E,QtyRequested=5,ReceivedQty=0,RemainingQty=5)]
        if 'FROM isMaterialRequest' in query:
            received = 2 if service==ops.RECEIVE and after else 0
            return [dict(ChangeCount=version, isMaterialRequestStatusId=G, isMaterialQueueId=D,
                         ProductId=A if mismatch else C,isUOMId=E,QtyRequested=5,ReceivedQty=received,RemainingQty=5-received)]
        if 'FROM isDefectHistoryDetail d' in query:
            assert C in query and A in query and 'NOT EXISTS' in query
            return [dict(ChangeCount=version,isGUID=GUID,isDefectReasonId=E)]
        if 'FROM isDefectHistory h' in query and service == ops.REOPEN:
            return [dict(isDefectHistoryDetailId=H,isGUID=GUID,isDefectReasonId=D if mismatch else E,
                         isCurrentDefectsId=G)]
        if 'isCurrentDefects d CROSS JOIN' in query:
            return [dict(ChangeCount=version,isGUID='guid',isDefectReasonId=E)]
        if 'FROM isDefectHistory h' in query:
            return [dict(isDefectHistoryDetailId=H,isGUID='guid',isRepairNotes='fixed',
                         isRepairActionId=B if mismatch else F)]
        assert 'FROM isCurrentDefects' in query, query
        return []
    monkeypatch.setattr(p,'query_rows',sql)
    fields = deepcopy(EXAMPLES[service])
    info=asyncio.run(es.context(service,None,None,False,None,fields,False,None,0,None,True))
    assert info['route']['primary_bound'] and set(info['plan_fields'])==fields.keys()
    assert 'error' in run(es.prepare_electronics_transaction(service,dict(fields,execute=True)))
    plan=run(es.prepare_electronics_transaction(service,fields))
    assert plan.get('state')=='ready',plan
    assert fields==EXAMPLES[service]
    if service == ops.review.DETACH:
        assert 'currentContainer' not in plan['request'] and 'newContainer' not in plan['request']
        assert plan['request']['resource']['instanceId'] == F
        assert plan['targets_before']['expected'] == HOST
    elif service == ops.review.EDIT:
        assert plan['request']['isCurrentDefectsToDelete'] == [dict(instanceId=B)]
        assert plan['request']['isOldDefectHistoryDetail'] == [dict(instanceId=C)]
    elif service == ops.review.START:
        assert plan['request']['resourceStatusCode'] == dict(name='Started', instanceId=H)
    elif service == ops.review.RELEASE:
        assert set(plan['request']) == {'container', 'comments'}
    args=plan['plan_id'],plan['plan_digest']
    assert service in p.confirmation_summary(*args)
    version=2
    assert not run(station.execute_production_station_transition(*args))['submitted']
    post.assert_not_awaited()
    version=1
    assert run(station.execute_production_station_transition(*args))['state']=='unknown'
    assert post.await_args.args==('POST','/api/'+service)
    assert post.await_args.kwargs['body']==plan['request']
    mismatch=True
    assert not run(verify_production_transaction(*args))['transaction_verified']
    assert not run(station.execute_production_station_transition(*args))['submitted']
    mismatch=False
    result=run(verify_production_transaction(*args))
    assert result.get('state')=='history_committed',result
    assert post.await_count==1


def test_refuse_overwrite_or_wrong_defect(monkeypatch):
    monkeypatch.setattr(ops, 'schedule', AsyncMock(return_value=dict(
        LineAssignmentId=F, isPreactorScheduleId=C, MfgOrderId=D)))
    with pytest.raises(ValueError):
        asyncio.run(ops.preflight(ops.ASSIGN, EXAMPLES[ops.ASSIGN], {}, set()))
    monkeypatch.setattr(ops, 'one', AsyncMock(return_value=dict(isGUID='other', isDefectReasonId=D)))
    with pytest.raises(ValueError):
        asyncio.run(ops.preflight(ops.REOPEN, EXAMPLES[ops.REOPEN], {}, set()))


def test_invalid_operations():
    assert set(EXAMPLES)==es.OPERATIONS
    invalid = deepcopy(EXAMPLES)
    invalid[ops.review.ADD]['serviceDetails'][0]['isStatus']=1
    invalid[ops.review.EDIT]['isTransactionType']='Resolve'
    invalid[ops.review.DETACH]['newContainer']=HOST
    invalid[ops.review.RELEASE]['isAssignment']='Assign'
    invalid[ops.review.START]['resourceStatusCode']['name']='Finished'
    invalid[ops.ACCEPT]['isMaterialRequestState']=2
    invalid[ops.ASSIGN]['lineAssignment']['instanceId']=A
    invalid[ops.REOPEN]['serviceDetails'][0]['isGUID']='invalid'
    invalid[ops.COMMENT]['isClearComments']=True
    invalid[ops.SEQUENCE]['serviceDetails'][1]['isOrderInstanceID']=A
    invalid[ops.REPAIR]['serviceDetails'][0]['isRepairActionDetails']=[]
    invalid[ops.REQUEST]['serviceDetails'][0]['qtyRequested']=0
    invalid[ops.RECEIVE]['serviceDetails'][0]['receivedQty']=6
    for service,fields in invalid.items():
        with pytest.raises(ValueError):
            es.validate(service,fields)
