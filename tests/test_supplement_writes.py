import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from tools import catalog_modeling as c, electronics_transactions as es, electronics_inventory as inv
from tools import production_reporting as p, production_station as station, shopfloor_relocation as relocation

CID, RID, DEST = 'a'*16, 'b'*16, 'c'*16


def run(coro):
    return json.loads(asyncio.run(coro))


def modeling(monkeypatch, entity):
    model = c.catalog_reads.SUPPLEMENT_FORMS[entity][2]
    schema = dict(type='object', required=['name'], properties={k:{'type':'string'} for k in ('name','description','notes')})
    path = Path('tmp/full-swagger/Modeling-'+entity+'.json')
    doc = json.loads(path.read_bytes()) if path.exists() else None

    async def contract(group, method, route):
        assert group == entity
        if doc:
            return doc['paths'][route][method.lower()], doc['components']['schemas']
        op = {'responses':{'200':{}}, 'requestBody':{'content':{'application/json':{
            'schema':{'$ref':'#/components/schemas/'+model}}}}}
        return op, {model:schema}

    monkeypatch.setattr(c.native, 'read_operation_contract', contract)
    send = AsyncMock(return_value='{"success":true}')
    monkeypatch.setattr(c,'request',send)
    fetch = AsyncMock()
    monkeypatch.setattr(c.ReadContext,'get', fetch)
    return send, fetch


ROW = dict(InstanceID=CID, Name='X', IsFrozen=False, InstanceLocked=False, Description='demo', Notes='old')


@pytest.mark.parametrize('entity', sorted(c.basic.ENTITIES))
def test_create_update_and_readback(monkeypatch, entity):
    send, fetch = modeling(monkeypatch, entity)
    fetch.side_effect = [{'value':[]}, {'value':[ROW]}, ROW, ROW, ROW, dict(ROW,Notes='new')]
    for action in ('create','update'):
        info = run(c.get_catalog_contract(entity,action))
        assert info['confirmation_required'] and info['write_enabled']
    send.assert_not_awaited()
    created = run(c.create_catalog_item(entity, {'name':'X','description':'demo'}))
    assert created['submission_state']=='acknowledged' and created['instance_id']==CID, created
    assert send.await_args.args == ('POST','/api/'+entity)
    updated = run(c.update_catalog_item(entity,CID,'X',{'notes':'new'}))
    assert updated['submission_state']=='acknowledged' and updated['field_checks']['Notes'], updated
    assert send.await_args.args == ('PUT','/api/'+entity+'/'+CID)
    assert send.await_args.kwargs['body'] == dict(name='X',notes='new')
    assert send.await_count == 2


def test_modeling_guards(monkeypatch):
    send, fetch = modeling(monkeypatch,'Feeders')
    fetch.side_effect = [{'value':[ROW]},dict(ROW,IsFrozen=True),dict(ROW,InstanceLocked=True),
                         dict(ROW,Name='wrong'),ROW,ROW]
    assert 'error' in run(c.create_catalog_item('Feeders',{'name':'X'}))
    for fields in [{'name':'new'}, {'password':'no'}, {'notes':''}, *[{'notes':'new'}]*3]:
        assert 'error' in run(c.update_catalog_item('Feeders',CID,'X',fields))
    send.assert_not_awaited()
    out = run(c.update_catalog_item('Feeders',CID,'X',{'notes':'new'}))
    assert out['submission_state']=='unknown' and out['readback_required']
    assert send.await_count == 1


@pytest.mark.parametrize('service', sorted(es.INVENTORY))
def test_plan_and_verify(monkeypatch,tmp_path,service):
    monkeypatch.setattr(p, 'PLAN_DB', tmp_path/'plans.db')
    async def resolve(ctx, entity, name):
        return dict(name=name,instanceId=DEST if name=='D' else RID), dict(IsFrozen=False,InstanceLocked=False)
    monkeypatch.setattr(relocation,'resolve',resolve)
    monkeypatch.setattr(relocation.lifecycle,'persistent_state',AsyncMock(return_value={
        'ContainerName':'PCB','Status':1,'CurrentHoldCount':0}))
    monkeypatch.setattr(p,'container_state',AsyncMock(return_value=({'Qty':1},CID)))
    fields = {k:(dict(name='PCB',instanceId=CID) if k in ('container','isContainer')
                 else dict(name='D' if k=='isToInventoryLocation' else 'R')) for k in inv.FIELDS[service].split()}
    send = AsyncMock(return_value='{}')
    monkeypatch.setattr(p,'request',send)
    version = 1
    async def sql(query):
        after = send.await_count > 0
        dest = DEST if service=='isTransferInventory' else None
        if 'FROM HistoryMainline' in query:
            return [dict(HistoryMainlineId=RID,TxnId=DEST,TxnTypeName=service,TxnServiceName=service,
                         Comments=send.await_args.kwargs['body']['comments'],isFailed=0,ReversalStatus=1,ContainerId=CID)]
        if 'FROM A_ContainerFeederHistory' in query:
            return [dict(NewFeederId=RID,OldFeederId=None)]
        if 'FROM isManageMaterialQueueHistory' in query:
            return [dict(isMaterialQueueId=RID)]
        if 'FROM isManageInventoryHistory' in query:
            return [dict(isInventoryLocationId=RID,isToInventoryLocationId=dest)]
        if 'ResourceDef' in query:
            return [dict(BoundFeeder=RID if after else '-',BoundContainer=CID if after else '-',
                         Links=int(after),FeederVersion=version)]
        if 'FROM isMaterialQueueDetails' in query:
            if (service=='isUnloadMaterialQueue') != after:
                return [dict(isMaterialQueueId=RID,isMaterialQueueDetailsId=CID,IsFrozen=False,isConsumedQty=0)]
            return []
        if 'FROM isMaterialQueue ' in query:
            return [dict(isActive=True,isIsKit=False,ChangeCount=version)]
        loc = dest if after else RID
        if 'FROM isInventoryDetails' in query:
            return [dict(isInventoryLocationId=loc,isInventoryDetailsId=CID,IsFrozen=False)] if loc else []
        assert 'FROM Container' in query
        return [dict(LocationId=loc or '-',DetailId=CID if loc else '-',ChangeCount=version)]
    monkeypatch.setattr(p,'query_rows',sql)
    assert 'error' in run(es.prepare_electronics_transaction(service,dict(fields,execute=True)))
    plan = run(es.prepare_electronics_transaction(service,fields))
    assert plan.get('state')=='ready', plan
    args = plan['plan_id'],plan['plan_digest']
    assert service in p.confirmation_summary(*args)
    version = 2
    assert not run(station.execute_production_station_transition(*args))['submitted']
    send.assert_not_awaited()
    version = 1
    result = run(station.execute_production_station_transition(*args))
    assert result['submitted'] and result['state']=='unknown',result
    assert send.await_args.args==('POST','/api/'+service)
    assert send.await_args.kwargs['body']==plan['request']
    assert not run(station.execute_production_station_transition(*args))['submitted']
    assert send.await_count==1
    with p.db_connect() as db:
        snap = json.loads(db.execute('SELECT payload FROM plans WHERE id=?',(args[0],)).fetchone()[0])['snapshot']
    from tools.production_verification import verify_production_transaction
    verified = run(verify_production_transaction(*args))
    assert verified.get('state') == 'history_committed', verified
    assert send.await_count == 1
    snap['dependencies']['targets'][next(iter(snap['dependencies']['targets']))] = 'd'*16
    with pytest.raises(ValueError):
        asyncio.run(es.receipt(snap))
