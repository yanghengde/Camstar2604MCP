import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from scripts import validate_modeling_p5_4 as audit
from tools import catalog_modeling as catalog, catalog_reads as reads, process_context

ID = '00000000000000ab'


def denied(entity):
    return '❌ HTTP 400 Error\nResponse: ' + json.dumps({
        'ErrorCode': '13369354', 'Message': 'private ' + reads.SERVICE_LABELS[entity]})


@pytest.mark.parametrize('entity', reads.SERVICE_LABELS)
@pytest.mark.parametrize('status,expected', [(401, 'authentication_required'), (403, 'permission_denied'),
                                             (400, 'permission_denied')])
def test_detail_failure(monkeypatch, entity, status, expected):
    raw = denied(entity) if status == 400 else f'❌ HTTP {status} Error\nprivate'
    call = AsyncMock(return_value=raw)
    monkeypatch.setattr(process_context, 'request', call)
    result = json.loads(asyncio.run(catalog.get_catalog_item(entity, instance_id=ID)))
    assert result['error_code'] == expected and not result['complete']
    assert 'private' not in str(result)
    if status == 400:
        assert result['native_error_code'] == '13369354'
        assert result['service_label'] == reads.SERVICE_LABELS[entity]
    else:
        assert 'native_error_code' not in result and 'service_label' not in result
    call.assert_awaited_once()


def test_role_write_evidence(monkeypatch):
    entity = 'RolePermissionses'
    write = AsyncMock()
    monkeypatch.setattr(catalog, 'request', write)
    monkeypatch.setattr(catalog, '_contract', AsyncMock(return_value=('DELETE', '/api/RolePermissionses/{key}', {}, {})))
    monkeypatch.setattr(process_context, 'request', AsyncMock(return_value=denied(entity)))
    options = dict(name='private', instance_id=ID)
    probe = json.loads(asyncio.run(catalog.get_catalog_contract(entity, 'delete', preflight=options)))
    actual = json.loads(asyncio.run(catalog.delete_catalog_item(entity, ID, 'private')))
    for result in [probe['preflight'], actual]:
        assert result['native_error_code'] == '13369354' and result['submission_state'] == 'not_submitted'
        assert result['service_label'] == 'Role Permissions Maint' and 'private' not in str(result)
    write.assert_not_awaited()


@pytest.mark.parametrize('case,expected', [('empty', 'no_sample'), ('bad_id', 'unverified'),
    ('different', 'unverified'), ('denied', 'permission_denied'), ('good', 'identity_verified')])
def test_audit(monkeypatch, case, expected):
    async def get(method, route, *, params, request_evidence, response_formatter):
        assert method == 'GET'
        entity = route.split('/')[2]
        fields = 'InstanceID,Name' + (',Revision' if entity == 'MaintenanceReqs' else '')
        assert params['$select'] == fields
        row = dict(Name='private', InstanceID=ID, Revision='A')
        request_evidence.update(http_status=200)
        if route == '/api/' + entity:
            assert params['$top'] == 1
            if case == 'bad_id':
                row['InstanceID'] = '0' * 16
            return json.dumps({'value': [] if case == 'empty' else [row]})
        assert route == '/api/' + entity + '/' + ID
        if case == 'denied':
            request_evidence.update(http_status=400)
            return denied(entity)
        if case == 'different':
            row['Name'] = 'Other'
        return json.dumps(row)

    monkeypatch.setattr(audit, 'request', get)
    rows = asyncio.run(audit.review())
    assert len(rows) == (3 if case in ('bad_id', 'empty') else 6)
    assert sum(r[4] == expected for r in rows) == 3
    assert ID not in str(rows) and 'private' not in str(rows)


def test_derived_audit_only_reads_concrete_identities(monkeypatch):
    calls = []

    async def get(method, route, *, params, request_evidence, response_formatter):
        assert method == 'GET'
        entity = route.split('/')[2]
        calls.append(route)
        row = dict(InstanceID=ID, Name='private')
        if entity in catalog.MAINTENANCE_REQUIREMENTS:
            row['Revision'] = 'A'
        assert params['$select'] == ','.join(row)
        request_evidence.update(http_status=200)
        if route.endswith('/' + ID):
            return json.dumps(row)
        assert params['$top'] == 1
        return json.dumps({'value': [row]})

    monkeypatch.setattr(audit, 'request', get)
    results = asyncio.run(audit.review(derived=True))
    expected = catalog.MAINTENANCE_REQUIREMENTS | {'FTPTransports', 'MSMQTransports', 'SMTPTransports', 'WebServiceTransports'}
    assert len(calls) == len(results) == 14
    assert {r[0] for r in results if r[4] == 'identity_verified'} == expected
    assert ID not in str(results) and 'private' not in str(results)
