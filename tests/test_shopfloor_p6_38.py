import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

from tests.test_shopfloor_p6_9 import site, env, prepare, run, p, station, r
from tests.test_shopfloor_p6_8 import group, MEMBERS, batch
from tests.test_shopfloor_p6_34 import site as limits, business, ledger, plan
from tests.test_container_association_plans import env as association
from tests.test_container_transfer_plans import env as disassociation
from tools import container_transfer_plans as transfer
from tools import shopfloor_hpe as h, quality_contract_evidence as q

DOC = json.loads((Path(__file__).parents[1]/'docs/shopfloor-p6-38-contract.json').read_bytes())


async def schema(service):
    return DOC[service][service], DOC[service]


def setup(monkeypatch):
    old = p.query_rows
    async def sql(query):
        if 'tempdb..##' in query:
            return [dict(Busy=0)]
        if 'FROM Timer ' in query:
            return []
        return await old(query)
    monkeypatch.setattr(p, 'query_rows', sql)
    monkeypatch.setattr(h, 'native_contract', schema)
    monkeypatch.setattr(r, 'native_contract', schema)


@pytest.mark.parametrize('service,engine', [('DBStart','hpe_exclusive'),('DBStartSimple','hpe_simple_exclusive')])
def test_start(site, monkeypatch, service, engine):
    setup(monkeypatch)
    ready = prepare('GroupStart',engine=engine)
    assert ready.get('state') == 'ready', ready
    body = ready['request']
    assert body['isIndividualContainer'] is False
    assert ('childContainers' in body['details']) == (service == 'DBStart')
    if service == 'DBStartSimple':
        assert body['containerNamesStr'] == 'S1|S2'
    ids = ready['plan_id'], ready['plan_digest']
    assert service in p.confirmation_summary(*ids)
    assert run(station.execute_production_station_transition(*ids))['state'] == 'unknown'
    assert not run(station.execute_production_station_transition(*ids))['submitted']
    assert site['writes'] == [service] and not site['previews']


def test_rename(group, monkeypatch):
    setup(monkeypatch)
    ready = run(batch.prepare_container_batch('rename',MEMBERS,new_names={'D':'Z','C':'Y'},engine='hpe_exclusive'))
    assert ready.get('state') == 'ready', ready
    body = ready['request']
    assert (body['containerNamesStr'],body['newContainerNamesStr']) == ('C|D','Y|Z')
    assert body['isDBTxn'] and 'renameContainersInfo' not in body
    old = p.query_rows
    async def busy(query):
        if 'tempdb..##' in query:
            return [dict(Busy=1)]
        return await old(query)
    ids = ready['plan_id'],ready['plan_digest']
    monkeypatch.setattr(p, 'query_rows', busy)
    result = run(station.execute_production_station_transition(*ids))
    assert not result['submitted'] and 'HPE' in result['error']
    assert not group['writes']
    monkeypatch.setattr(p, 'query_rows', old)
    post = AsyncMock(return_value='{}')
    monkeypatch.setattr(p, 'request', post)
    assert run(station.execute_production_station_transition(*ids))['state'] == 'unknown'
    assert post.call_args.args == ('POST','/api/DBRenameContainers')


def test_rpt(limits, monkeypatch):
    setup(monkeypatch)
    ready = plan(engine='hpe_exclusive')
    assert ready.get('state') == 'ready', ready
    assert ready['request_preview']['body']['isDBTxn'] is True
    ids = ready['plan_id'],ready['plan_digest']
    assert 'DBRPTControlLimitsUpdate' in ledger.confirmation_summary(*ids)
    assert run(ledger.execute_resource_change(*ids))['state'] == 'unknown'
    assert limits['writes'] == ['DBRPTControlLimitsUpdate']


@pytest.mark.parametrize('operation', ['Associate','Disassociate'])
def test_family(monkeypatch, operation):
    setup(monkeypatch)
    refs = [dict(name=n,instanceId=f'{i:016x}') for i,n in enumerate('ABC',1)]
    snap = dict(operation=operation, body=dict(container=refs[0],childContainers=refs[1:]),
                children=[dict(child=dict(id=r['instanceId'],family=[])) for r in refs[1:]])
    out = asyncio.run(h.family(snap))
    assert out['db_service'] == 'DB'+operation
    assert out['body']['containerNamesStr'] == 'B|C'
    assert out['body'].get('disassociateAll', False) is False
    monkeypatch.setattr(p, 'query_rows', AsyncMock(return_value=[dict(TimerId='x')]))
    with pytest.raises(ValueError):
        asyncio.run(h.family(snap))


@pytest.mark.parametrize('names', [[],['X','x'],['A|B'],[' X'],['A\nB']])
def test_delimiters(names):
    with pytest.raises(ValueError):
        h.joined(names)


@pytest.mark.parametrize('busy', [[],[dict(Busy=1)],[dict(Busy=0)]])
def test_close(monkeypatch,busy):
    setup(monkeypatch)
    monkeypatch.setattr(p, 'query_rows', AsyncMock(return_value=busy))
    body = dict(container=dict(name='C',instanceId='1'*16),changeStatusReason=dict(name='R',instanceId='2'*16),
                comments='marker', printLabels=False)
    if busy == [dict(Busy=0)]:
        asyncio.run(h.guard('DBClose',body))
    else:
        with pytest.raises(ValueError):
            asyncio.run(h.guard('DBClose',body))


@pytest.mark.parametrize('service', ['ModifyProcessObject','UpdateEventChecklist'])
def test_quality(monkeypatch, service):
    monkeypatch.setattr(q,'native_contract',schema)
    response = Mock(content=b"""<Schema xmlns="edm">
      <EntityType Name="ModifyProcessObject"><Property Name="ProcessObjectDetails" Type="shopfloor.NamedSubentityRef"/></EntityType>
      <EntityType Name="UpdateEventChecklist"><NavigationProperty Name="ExecuteChecklist" Type="shopfloor.ExecuteChecklist"/></EntityType>
      <EntityType Name="ExecuteChecklist"><NavigationProperty Name="ServiceDetails" Type="Collection(shopfloor.ExecuteChecklistDetail)"/></EntityType>
    </Schema>""")
    monkeypatch.setattr(q,'get_headers',dict)
    monkeypatch.setattr(q,'get_client',lambda: Mock(get=AsyncMock(return_value=response)))
    result = asyncio.run(q.evidence(service))
    assert not result['write_supported']
    assert all(f['edm_type'] for f in result['fields'])
    assert result['fields'][0]['swagger_present'] == (service=='ModifyProcessObject')


@pytest.mark.parametrize('operation', ['association','disassociation'])
def test_transfer_route(monkeypatch, request, operation):
    setup(monkeypatch)
    data, preview, submit = request.getfixturevalue(operation)
    parent, child = '1'*16, '2'*16
    data['parent']['id'] = parent
    link = data['relationships'][0]
    link['child']['id'] = child
    link['child']['family'] = []
    if operation == 'association':
        data['level_rules']['checks'][0]['child_id'] = child
    else:
        link['parent_before'] = parent
    body = data['request_preview']['body']
    body['container']['instanceId'] = parent
    body['childContainers'][0]['instanceId'] = child
    preview.return_value = json.dumps(data)
    prepare_fn = getattr(transfer,'prepare_container_'+operation)
    execute_fn = getattr(transfer,'execute_container_'+operation)
    ready = run(prepare_fn('P',['C'],engine='hpe_exclusive'))
    assert ready.get('state') == 'ready', ready
    ids = ready['plan_id'],ready['plan_digest']
    service = 'DBAssociate' if operation == 'association' else 'DBDisassociate'
    assert service in transfer.confirmation_summary(*ids)
    assert run(execute_fn(*ids))['state'] == 'unknown'
    assert submit.call_args.args == ('POST','/api/'+service)
    assert submit.call_args.kwargs['body']['containerNamesStr'] == 'C'
    assert not run(execute_fn(*ids))['submitted']
    assert submit.await_count == 1
