import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from scripts import validate_modeling_p4_5 as review
from tools import catalog_modeling as catalog, catalog_write_checks as checks, modeling_maintenance as native

ROW = dict(Name='P45', InstanceID='00000000000000ab', Revision='B',
           IsRevOfRcd=False, InstanceLocked=False, IsFrozen=False)


@pytest.mark.parametrize('field', ['IsFrozen', 'InstanceLocked', 'IsRevOfRcd', None])
def test_lifecycle_drift(monkeypatch, field):
    changed = {**ROW, field: True} if field else ROW
    reads = AsyncMock(side_effect=[json.dumps(dict(complete=True, data=row)) for row in (ROW, changed)])
    monkeypatch.setattr(checks, 'package_counts', AsyncMock(return_value=dict(PackageRows=0, LockRows=0)))
    result = asyncio.run(checks.package_impact('ProcessTimers', reads))
    if field:
        assert result['status'] == 'unknown' and 'lifecycle_state' not in result
    else:
        assert result['complete'] and result['lifecycle_state'] == dict(
            IsFrozen=False, InstanceLocked=False, IsRevOfRcd=False)


@pytest.mark.parametrize('event', list(review.EVENTS))
@pytest.mark.parametrize('key_format', ['path', 'odata'])
def test_no_timer_event_submission(monkeypatch, event, key_format):
    http = AsyncMock()
    monkeypatch.setattr(native, 'request', http)
    raw = asyncio.run(catalog.perform_catalog_maintenance_event(
        'ProcessTimers', event, fields=review.EVENTS[event], key_format=key_format,
        instance_id=ROW['InstanceID'], expected_name='P45', expected_revision='B'))
    assert json.loads(raw)['submission_state'] == 'not_submitted'
    http.assert_not_awaited()


def test_declared_events_do_not_enable_writes(monkeypatch):
    schema = {'type': 'object'}
    op = {'requestBody': {'content': {'application/json': {'schema': schema}}}}
    doc = {'info': {'description': 'Freeze; UnFreeze; Save; RemoveChangePackages; AssignChangePackage'},
           'paths': {'/api/ProcessTimerMaint/{key}/PerformEvent': {'post': op}}}
    http = AsyncMock(return_value=json.dumps(doc))
    monkeypatch.setattr(native, 'request', http)
    raw = asyncio.run(catalog.get_catalog_contract('ProcessTimers', 'perform_event', maintenance=True))
    result = json.loads(raw)
    assert not result['write_enabled']
    assert set(result['declared_lifecycle_events']) == set(review.EVENTS)
    assert http.await_args.args[0] == 'GET'


def test_explicit_target_offline(monkeypatch):
    bodies = []
    def normalize(service, body, *args, **kwargs):
        bodies.append(body)
        return body
    monkeypatch.setattr(native, 'normalize_modeling_payload', normalize)
    events = review.check_payloads({'declared_lifecycle_events': list(review.EVENTS)}, {}, {}, ROW)
    assert events == list(review.EVENTS)
    for body in bodies:
        assert body['data']['objectToChange'] == dict(name='P45', revision='B', instanceId=ROW['InstanceID'], useROR=False)
        with pytest.raises(ValueError):
            native._check_target(body, dict(ROW, Revision='A'))
    assert bodies[2]['data']['changePackageToAssign'] == bodies[3]['data']['changePackagesToRemove'][0]
