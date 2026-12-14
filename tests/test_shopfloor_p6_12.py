import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from tools import quality as q
from scripts import audit_shopfloor_swagger as audit

KEY = '000000000000abcd'


@pytest.mark.parametrize('service,field', q.TXN_SELECTION.items())
def test_fixed_selection(monkeypatch, service, field):
    assert audit.SELECTION[service] == 'get_quality_transaction_candidates'
    response = {field: dict(RecordCount='1', RowCount=1, SelectionValuesEx=[
        dict(InstanceID=KEY.upper(), Name='A', Password='hidden')])}
    send = AsyncMock(return_value=json.dumps(dict(data=response)))
    monkeypatch.setattr(q, 'request', send)
    ref = {'NCRTxn':'nonconformanceReport','UpdateEventDetails':'qualityObject'}.get(service)
    args = ('X', KEY) if ref else ()
    out = json.loads(asyncio.run(q.get_quality_transaction_candidates(service, *args)))
    assert out['complete'] and not out['ready_for_execution']
    assert out['candidates'] == [dict(name='A', instance_id=KEY)]
    send.assert_awaited_once()
    assert send.await_args.args == ('POST', '/api/'+service+'/RequestSelectionValues')
    assert send.await_args.kwargs['params'] == dict(selectionValuesExpression=field)
    assert send.await_args.kwargs['body'] == ({ref:dict(name='X',instanceId=KEY)} if ref else {})


@pytest.mark.parametrize('args', [('NCRTxn',), ('UpdateEventDetails','A','bad'),
                                  ('QualityTxn','A',KEY), ('Other',)])
def test_invalid_input(monkeypatch, args):
    send = AsyncMock()
    monkeypatch.setattr(q, 'request', send)
    assert not json.loads(asyncio.run(q.get_quality_transaction_candidates(*args)))['complete']
    send.assert_not_awaited()


@pytest.mark.parametrize('patch', [dict(RecordCount=2),dict(RowCount=None),dict(ErrorCode=1),
                                    {'@odata.nextLink':'more'},dict(SelectionValuesEx=[{}]),
                                    dict(SelectionValuesEx=[dict(Name='X',InstanceID=KEY,InstanceId='0'*16)]),
                                    dict(RecordCount=2,RowCount=2,SelectionValuesEx=[dict(Name='X',InstanceID=KEY)]*2)])
def test_incomplete_selection(patch):
    table = dict(RecordCount=1, RowCount=1, SelectionValuesEx=[dict(Name='X',InstanceID=KEY)])
    with pytest.raises(ValueError):
        q.transaction_candidates(json.dumps(dict(QualityObject=table|patch)), 'QualityObject')
