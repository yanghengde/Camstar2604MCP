import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from tools import electronics_transactions as es, production_reporting as p, production_station as station
from tools import get_tool_func, tool_discovery, shopfloor_relocation as relocation
from agent.llm_client import register_tools

CID = 'a' * 16
RID = 'b' * 16
C = dict(name='PCB', instanceId=CID)
R = dict(name='R')
P = dict(name='P', revision='A')
EXAMPLES = {
    'ES_PanelPCBStart': dict(containerName='Panel', qty=1, level=R, owner=R, startReason=R, mfgOrder=R,
        product=P, workflow=P, eS_SerialNumbers=[dict(eS_PCBNumber=1, eS_PanelSerialNumber='Panel', eS_PCBSerialNumber='PCB')]),
    'ES_ComponentIssue': dict(containers=[C], resource=R, processMaterialConsumption=True),
    'ES_AutoComponentIssue': dict(container=C, resource=R, serviceDetails=[dict(product=P, qtyRequired=1)]),
    'ES_Move': dict(container=C, resource=R, eS_PerformMove=True),
    'ES_MaterialRequest': dict(resource=R, serviceDetails=[dict(product=P, qtyRequested=2)]),
    'ES_CompleteFAI': dict(container=C, componentInspected=1),
    'ES_MultiContainerDefect': dict(serviceDetails=[dict(container=C, defectDetails=[dict(reasonCode=R)])]),
}


def run(call):
    return json.loads(asyncio.run(call))


def test_registration():
    assert len(es.catalog()['digests']) == len(es.catalog()['selections']) == 26
    assert es.EXECUTABLE == EXAMPLES.keys() | es.EXTENDED == es.FIELDS.keys()
    name = 'prepare_electronics_transaction'
    assert name in {t['function']['name'] for t in asyncio.run(register_tools())}
    assert get_tool_func(name) is es.prepare_electronics_transaction


@pytest.mark.parametrize('service', es.catalog()['digests'])
def test_context(service):
    out = asyncio.run(es.context(service, None, None, False, None, EXAMPLES.get(service), False, None, 0, None, True))
    assert out['contract']['source'] == 'snapshot'
    assert out['route']['primary_bound'] == (service in es.EXECUTABLE)
    assert out['selection_field'] and not out['submitted']


@pytest.mark.parametrize('service', EXAMPLES)
def test_plan(service, tmp_path, monkeypatch):
    monkeypatch.setattr(p, 'PLAN_DB', tmp_path / 'plans.db')
    monkeypatch.setattr(relocation, 'available', AsyncMock())
    monkeypatch.setattr(relocation, 'resolve', AsyncMock(return_value=(
        {'instanceId': RID}, {'Product': {'Name':'P','Revision':'A'}})))
    monkeypatch.setattr(relocation.lifecycle, 'persistent_state', AsyncMock(return_value={
        'ContainerName': 'PCB', 'Status': 1, 'CurrentHoldCount': 0}))
    monkeypatch.setattr(p, 'container_state', AsyncMock(return_value=({'Qty': 1}, CID)))
    request = AsyncMock(return_value='{}')
    monkeypatch.setattr(p, 'request', request)
    plan = run(es.prepare_electronics_transaction(service, EXAMPLES[service]))
    assert plan.get('state') == 'ready', plan
    assert not request.called
    args = plan['plan_id'], plan['plan_digest']
    assert service in p.confirmation_summary(*args)
    result = run(station.execute_production_station_transition(*args))
    assert result.get('submitted') and result['state'] == 'unknown', result
    assert request.call_args.args == ('POST', '/api/' + service)
    assert request.call_args.kwargs['body'] == plan['request']
    assert not run(station.execute_production_station_transition(*args))['submitted']
    assert request.await_count == 1


def test_blocked():
    for service, body in [('ES_Move', dict(EXAMPLES['ES_Move'], eS_PerformMove=False)),
                          ('ES_CompoundTxn', {}), ('ES_MaterialRequest', dict(resource=R, serviceDetails=[])),
                          ('ES_ComponentIssue', dict(EXAMPLES['ES_ComponentIssue'], containers=[C,C])),
                          ('ES_PanelPCBStart', dict(EXAMPLES['ES_PanelPCBStart'], qty=2))]:
        assert not run(es.prepare_electronics_transaction(service, body))['submitted']
    out = run(tool_discovery.get_shopfloor_transaction_context('ES_Move', offline=True, request_draft={'password':'x'}))
    assert 'error' in out


def test_query_routes(monkeypatch):
    from tools import queries
    request = AsyncMock(return_value='{}')
    monkeypatch.setattr(queries, 'request_query', request)
    for service in ('ES_CurrentDefectRepairInquiry','ES_Inquiry','ES_MfgOrderInquiry',
                    'ES_OnlineQuery','ES_RecipePlanInquiry','ES_ResourceSNInquiry'):
        asyncio.run(queries.execute_query_inquiry(service))
        assert request.call_args.args == ('POST', '/api/' + service)
        asyncio.run(queries.request_query_selection_values(service, 'Factory'))
        assert request.call_args.args == ('POST', '/api/' + service + '/RequestSelectionValues')


def test_candidates(monkeypatch):
    from tools import shopfloor_request
    from pathlib import Path
    import os
    folder = os.getenv('ES03_SWAGGER_DIR')
    if not folder:
        pytest.skip('requires exported Swagger files')
    for service, selection in es.catalog()['selections'].items():
        doc = json.loads((Path(folder) / (service+'.json')).read_bytes())
        field = selection[0]
        request = AsyncMock(return_value=json.dumps({field:dict(SelectionValuesEx=[],RecordCount=0,RowCount=0)}))
        monkeypatch.setattr(shopfloor_request, 'request', request)
        result = asyncio.run(shopfloor_request.candidates(service, doc, selection=selection))
        assert result['total'] == 0
        assert request.call_args.args == ('POST', '/api/'+service+'/RequestSelectionValues')


def test_history(monkeypatch):
    marker = 'MCP-PROD:' + 'a'*32
    snap = dict(receipt_marker=marker, body={'comments':marker}, service='ES_Move', states={CID:{}}, references={})
    row = dict(HistoryMainlineId=RID, TxnId=RID, ContainerId=CID, Comments=marker, TxnTypeName='ES_Move',
               TxnServiceName='ES_Move', TxnParentTypeName=None, isFailed=False, ReversalStatus=1)
    monkeypatch.setattr(p, 'query_rows', AsyncMock(return_value=[row]))
    assert asyncio.run(es.receipt(snap))['verified']
    row['isFailed'] = True
    with pytest.raises(ValueError):
        asyncio.run(es.receipt(snap))


def test_complete_batch_inventory():
    import csv
    from pathlib import Path
    folder = Path(__file__).resolve().parents[1] / 'docs'
    with (folder/'es-batches.csv').open(encoding='utf-8-sig') as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == len({r['服务'] for r in rows}) == 81
    for batch, count, total in [('ES-01',26,172),('ES-02',23,157),('ES-03',32,174)]:
        selected = [r for r in rows if r['批次'] == batch]
        assert len(selected) == count
        assert sum(int(r['归一操作数']) for r in selected) == total
        assert all(len(r['已读取操作'].split(' | ')) == int(r['归一操作数']) for r in selected)
    with (folder/'es-03-routes.csv').open(encoding='utf-8-sig') as stream:
        routes = list(csv.DictReader(stream))
    assert {r['服务'] for r in routes if r['计划入口']} == es.EXECUTABLE
    assert len(routes) == 174
