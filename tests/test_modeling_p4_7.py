import asyncio
from datetime import datetime
import json
from unittest.mock import AsyncMock
from uuid import UUID

import httpx
import pytest

from core import http_client
from scripts import validate_modeling_p4_7 as audit
from tools import modeling_maintenance as native


@pytest.mark.parametrize('status', [200, 400, 503, None])
def test_event_evidence_single_request(monkeypatch, status):
    headers = {'Authorization': 'secret'}
    monkeypatch.setattr(http_client, 'get_headers', lambda: headers)
    request_id = 'af1f10d7-5089-4703-86ee-f01fa18930d7'
    client = AsyncMock()
    if status is None:
        client.request.side_effect = httpx.ReadTimeout('timeout')
    else:
        client.request.return_value = httpx.Response(
            status, json={'ObjectToChange': None}, headers={
                'X-Request-ID': request_id, 'X-Correlation-ID': 'unsafe-secret', 'Set-Cookie': 'secret'})
    monkeypatch.setattr(http_client, 'get_client', lambda: client)
    service = native.MaintenanceService('ProductMaint', 'Products', 'item', True)
    monkeypatch.setattr(native, '_contract', AsyncMock(return_value=({}, {}, {})))
    monkeypatch.setattr(native, 'normalize_modeling_payload', lambda name, fields, *a, **kw: fields)
    row = dict(Name='Test', Revision='B', InstanceID='00000000000000ab')
    monkeypatch.setattr(native.ReadContext, 'resolve', AsyncMock(return_value=row))
    result = json.loads(asyncio.run(native.perform_event(
        service, 'Load', None, None, row['InstanceID'], 'Test', 'auto', 'B')))
    evidence = result['request_evidence']
    client.request.assert_awaited_once()
    assert UUID(evidence['client_request_id']).version == 4
    assert client.request.await_args.kwargs['headers']['X-Request-ID'] == evidence['client_request_id']
    assert headers == {'Authorization': 'secret'}
    assert datetime.fromisoformat(evidence['started_utc']) <= datetime.fromisoformat(evidence['finished_utc'])
    assert 'secret' not in json.dumps(evidence)
    assert 'Load' in result['note'] and result['target_echo'] == 'missing'
    assert result['readback_required'] and not result['effect_verified']
    assert result['submission_state'] == ('acknowledged' if status == 200 else 'unknown')
    if status is not None:
        assert evidence['http_status'] == status and evidence['response_ids'] == {'x-request-id': request_id}
    else:
        assert 'http_status' not in evidence and 'response_ids' not in evidence


def test_normal_get_unchanged(monkeypatch):
    client = AsyncMock()
    client.request.return_value = httpx.Response(200, json={})
    monkeypatch.setattr(http_client, 'get_client', lambda: client)
    asyncio.run(http_client.request('GET', '/api/Products', bound_headers={}))
    assert client.request.await_args.kwargs['headers'] == {}


@pytest.mark.parametrize('ids', [[], ['first'], ['first', 'second']])
def test_proximity_never_proves_binding(ids):
    attempts = [dict(key_format='odata', client_time='2026-12-13T19:14:04+08:00')]
    rows = [dict(at_utc='2026-12-13T11:14:03.963+00:00', txn_id=k) for k in ids]
    rows.append(dict(at_utc='2026-12-13T11:14:06.001+00:00', txn_id='outside'))
    result, = audit.windows(attempts, rows)
    assert result['nearby_txn_ids'] == ids and result['request_attribution'] == 'unverified'


def test_unstable_history_rejected(monkeypatch):
    monkeypatch.setattr(audit, 'snapshot', AsyncMock(side_effect=[[{'txn_id': 'a'}], [{'txn_id': 'b'}]]))
    monkeypatch.setattr(audit.baseline, 'check_timer', AsyncMock(return_value={}))
    monkeypatch.setattr(audit, 'log_count', AsyncMock(return_value=0))
    with pytest.raises(ValueError, match='changed'):
        asyncio.run(audit.review())


def test_audit_identity_and_sql_scope(monkeypatch):
    row = dict(ObjectRevisionOrParent='B', ObjectInstanceId='0' * 16, TxnName='ProcessTimerMaint',
               ObjectTypeName='ProcessTimer', TxnId='1' * 16, ModelingAuditTrailHeaderId='2' * 16)
    with pytest.raises(ValueError, match='target'):
        audit.validate([row])
    with pytest.raises(ValueError, match='truncated'):
        audit.validate([row] * 31)
    send = AsyncMock()
    monkeypatch.setattr(audit, 'query_rows', send)
    with pytest.raises(ValueError):
        asyncio.run(audit.counts('ProcessedTxnGUID', 'TxnId', {"x'"}))
    with pytest.raises(ValueError):
        asyncio.run(audit.log_count('unrelated'))
    send.assert_not_awaited()
