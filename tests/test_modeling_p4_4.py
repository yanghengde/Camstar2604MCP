import asyncio
import hashlib
import json
from unittest.mock import AsyncMock

import pytest

from scripts import validate_modeling_p4_4 as review
from tools import catalog_modeling as catalog


@pytest.mark.parametrize('fault', [None, 'recreated', 'wrong_ror', 'duration', 'package', 'partial'])
def test_read_only_recheck(monkeypatch, fault):
    ids = {'A': 'a', 'B': 'b'}
    monkeypatch.setattr(review, 'FINGERPRINTS', {k: hashlib.sha256(v.encode()).hexdigest() for k, v in ids.items()})
    if fault == 'recreated':
        ids['B'] = 'c'
    rows = {rev: dict(Name=review.NAME, InstanceID=key, Revision=rev, IsRevOfRcd=rev == 'A',
                      IsFrozen=False, InstanceLocked=False, TimerType=1, MinTime=1 if rev == 'A' else 2,
                      Description=f'P4-4 isolated MCP validation {rev}') for rev, key in ids.items()}
    if fault == 'duration':
        rows['A']['MinTime'] = True
    page = dict(complete=True, has_more=fault == 'partial',
                rows=[dict(row, TimerType=None, MinTime=None) for row in rows.values()])
    monkeypatch.setattr(catalog, 'list_catalog_items', AsyncMock(return_value=json.dumps(page)))

    async def get(entity, name, revision, instance_id=None, view='details'):
        if view == 'details':
            return json.dumps(dict(data=rows[revision], complete=True))
        assert view == 'change_package_impact' and instance_id == ids[revision]
        return json.dumps(dict(complete=True, target=rows[revision], status='no_findings_in_scope',
                               counts=dict(PackageRows=int(fault == 'package'), LockRows=0)))

    monkeypatch.setattr(catalog, 'get_catalog_item', get)
    current = rows['B' if fault == 'wrong_ror' else 'A']
    monkeypatch.setattr(catalog.ReadContext, 'resolve', AsyncMock(return_value=current))
    if fault:
        with pytest.raises(ValueError):
            asyncio.run(review.check_timer())
    else:
        assert asyncio.run(review.check_timer())['B']['MinTime'] == 2


@pytest.mark.parametrize('field', ['minTime', 'maxTime', 'minWarningTime', 'maxWarningTime'])
def test_timer_duration_mismatch_requires_readback(monkeypatch, field):
    request = AsyncMock(return_value='{}')
    monkeypatch.setattr(catalog, 'request', request)
    key = field[0].upper() + field[1:]
    row = {'InstanceID': '002081800000004d', 'Name': review.NAME, key: 1}
    monkeypatch.setattr(catalog, '_read_update_record', AsyncMock(return_value=row))
    result = json.loads(asyncio.run(catalog._submit(
        review.ENTITY, 'PATCH', '/api/ProcessTimers', {'name': review.NAME, field: 2}, name=review.NAME)))
    assert result['field_checks'][key] is False and result['readback_required']
    request.assert_awaited_once()
