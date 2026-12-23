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
EXAMPLES = {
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
        return dict(name=name, instanceId={'P':C,'Q':D,'EA':E,'Clean':F}[name]), {}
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
                         ContainerId=A if service==ops.REPAIR else None,
                         Comments=post.await_args.kwargs['body']['comments'],isFailed=0,ReversalStatus=1)]
        if 'FROM isPreactorScheduledOrders' in query:
            first = A in query
            seq = 1 if first else 2
            if after and service==ops.SEQUENCE:
                seq=3-seq
            return [dict(ChangeCount=version+int(after),isPreactorScheduleId=C,MfgOrderId=D if first else E,
                         LineAssignmentId=F,Sequence=seq,StatusId=G,MfgOrderName='O',
                         Comments='Ready' if after else 'old')] if not mismatch else []
        if 'FROM isMaterialQueue ' in query:
            return [dict(ChangeCount=version)]
        if 'SELECT TOP 1 d.isMaterialRequestStatusDetaiId' in query:
            return []
        if 'FROM isMaterialRequestStatusDetails' in query and 'SELECT TOP 2 isMaterialRequestStatusDetaiId' in query:
            return [dict(isMaterialRequestStatusDetaiId=H)]
        if 'FROM isMaterialRequest' in query:
            received = 2 if service==ops.RECEIVE and after else 0
            return [dict(ChangeCount=version, isMaterialRequestStatusId=G, isMaterialQueueId=D,
                         ProductId=A if mismatch else C,isUOMId=E,QtyRequested=5,ReceivedQty=received,RemainingQty=5-received)]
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


def test_invalid_operations():
    assert set(EXAMPLES)==es.OPERATIONS
    invalid = deepcopy(EXAMPLES)
    invalid[ops.COMMENT]['isClearComments']=True
    invalid[ops.SEQUENCE]['serviceDetails'][1]['isOrderInstanceID']=A
    invalid[ops.REPAIR]['serviceDetails'][0]['isRepairActionDetails']=[]
    invalid[ops.REQUEST]['serviceDetails'][0]['qtyRequested']=0
    invalid[ops.RECEIVE]['serviceDetails'][0]['receivedQty']=6
    for service,fields in invalid.items():
        with pytest.raises(ValueError):
            es.validate(service,fields)
