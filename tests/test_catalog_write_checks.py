import asyncio
import json
from unittest.mock import AsyncMock
from typing import get_args

import pytest

from agent.tool_routing import select_tools
from scripts import audit_modeling_p3 as audit
from tools import catalog_modeling as c, catalog_write_checks as checks, modeling_maintenance as native

ID = '00000000000000ab'
NEW = '00000000000000cd'


def run(coro):
    return json.loads(asyncio.run(coro))


@pytest.mark.parametrize('create', [True, False])
@pytest.mark.parametrize('fault', ['', 'wrong_ror', 'lost', 'wrong_id', 'wrong_revision'])
def test_verify_revision_after_single_submission(monkeypatch, create, fault):
    current = {'Name': 'P', 'InstanceID': ID, 'Revision': 'A', 'IsRevOfRcd': True}
    source = dict(current, IsRevOfRcd=create)
    after = dict(current, InstanceID=NEW, Revision='B', IsRevOfRcd=False) if create else current
    if fault == 'wrong_id':
        after = dict(after, InstanceID=ID if create else NEW)
    monkeypatch.setattr(c, '_target', AsyncMock(return_value=source))
    monkeypatch.setattr(c, '_contract', AsyncMock(return_value=(
        'PATCH' if create else 'PUT', '/api/Products' if create else '/api/Products/{key}', {}, {})))
    monkeypatch.setattr(c, '_body', lambda g, payload, contract, **kw: payload)
    monkeypatch.setattr(c, '_check_catalog_references', AsyncMock())
    monkeypatch.setattr(c, '_find', AsyncMock(return_value=[]))
    monkeypatch.setattr(c, '_read_update_record', AsyncMock(return_value=after))
    http = AsyncMock(return_value='{"ok":true}')
    if fault == 'lost':
        http.side_effect = OSError('timeout')
    monkeypatch.setattr(c, 'request', http)
    ror = AsyncMock(return_value=dict(current, InstanceID=NEW if fault == 'wrong_ror' else ID,
                                      Revision='C' if fault == 'wrong_revision' else 'A'))
    monkeypatch.setattr(c.ReadContext, 'resolve', ror)
    result = run(c.revise_catalog_item('Products', 'create_revision' if create else 'set_current', 'P',
                                       'B' if create else 'A', ID, 'A', {'productType': {'name': 'T'}} if create else None))
    http.assert_awaited_once()
    assert http.await_args.args[0] == ('PATCH' if create else 'PUT')
    if fault:
        assert result['submission_state'] == 'unknown' and result['readback_required']
        assert not result['revision_verified']
    else:
        assert result['revision_verified'] and result['current_revision'] == 'A'
        assert ror.await_args.args[1] == {'Name': 'P', 'UseROR': True}


def test_no_unknown_action_switch(monkeypatch):
    target = AsyncMock(return_value={'IsRevOfRcd': None})
    monkeypatch.setattr(c, '_target', target)
    for action in ('other', 'set_current'):
        result = run(c.revise_catalog_item('Products', action, 'P', 'A', ID, 'A'))
        assert result['submission_state'] == 'not_submitted'
    target.assert_awaited_once()


@pytest.mark.parametrize('reply', ['{"ok":true}', '❌ timeout', '{"error":"denied"}', OSError('timeout')])
def test_existing_package_update_is_never_verified_by_receipt(monkeypatch, reply):
    service = native.MaintenanceService('ProductMaint', 'Products', 'item', True)
    ref = {'InstanceID': ID, 'Name': 'P', 'Revision': 'A'}
    monkeypatch.setattr(native.ReadContext, 'resolve', AsyncMock(return_value=ref))
    monkeypatch.setattr(native, '_contract', AsyncMock(return_value=({}, {}, {})))
    monkeypatch.setattr(native, 'normalize_modeling_payload', lambda g, body, *a, **kw: body)
    read = AsyncMock(side_effect=[{'PackageRows': 0, 'LockRows': 0}, {'PackageRows': 1, 'LockRows': 1}])
    monkeypatch.setattr(checks, 'package_counts', read)
    http = AsyncMock(side_effect=[reply])
    monkeypatch.setattr(native, 'request', http)
    result = run(native.update(service, ID, 'P', {'changePackageToAssign': {'name': 'Package'}}, 'path', 'A'))
    http.assert_awaited_once()
    assert result['readback_required'] and not result['effect_verified']
    if reply == '{"ok":true}':
        assert result['submission_state'] == 'acknowledged'
        assert result['package_after']['PackageRows'] == 1 and result['package_before']['PackageRows'] == 0
    else:
        assert result['submission_state'] == 'unknown' and 'package_after' not in result


def test_coverage_and_discovery():
    rows = audit.load_rows('modeling-p3-6-maintenance.csv')
    assert len(rows) == 299
    assert {r['目标实体'] for r in rows if r['复制替代入口']} == checks.COPYABLE
    assert {r['实体'] for r in audit.load_rows('modeling-p3-6-copy.csv')} == checks.COPYABLE
    legacy = {r['目标实体'] for r in rows if r['版本入口'] == 'revise_catalog_item'}
    electronics = {r['entity'] for r in audit.load_rows('es-01-routes.csv') if r['operation'] == 'revise'}
    assert electronics == {'ES_BOMs', 'ES_ProductionBOMs', 'ES_NPIJobs'}
    second = {r['entity'] for r in audit.load_rows('es-02-routes.csv') if r['tool'] == 'revise_catalog_item'}
    assert second == c.es.FILES
    assert legacy | electronics | second == set(get_args(c.RevisionEntity))
    tools = [{'function': {'name': n}} for n in ['get_catalog_item', 'create_catalog_item']]
    for prompt, expected in [('复制职业到新名称', True), ('预览职业复制字段', False)]:
        selected = select_tools(tools, [{'role': 'user', 'content': prompt}])
        assert ('create_catalog_item' in [t['function']['name'] for t in selected]) == expected


def test_package_guard_requires_target_and_readable_evidence(monkeypatch):
    service = native.MaintenanceService('ProductMaint', 'Products', 'item', True)
    ref = {'InstanceID': ID, 'Name': 'P', 'Revision': 'A'}
    monkeypatch.setattr(native.ReadContext, 'resolve', AsyncMock(return_value=ref))
    monkeypatch.setattr(native, '_contract', AsyncMock(return_value=({}, {}, {})))
    monkeypatch.setattr(native, 'normalize_modeling_payload', lambda g, body, *a, **kw: body)
    query = AsyncMock(side_effect=ValueError('private'))
    monkeypatch.setattr(checks, 'query_rows', query)
    http = AsyncMock()
    monkeypatch.setattr(native, 'request', http)
    for action, body, kwargs in [
        ('perform_event', {'event': {'eventName': 'AssignChangePackage'}}, {}),
        ('advanced_event', {'secondEvent': {'eventName': 'RemoveChangePackages'}},
         {'instance_id': ID, 'expected_name': 'P', 'expected_revision': 'A'}),
    ]:
        result = run(native.invoke(service, action, body, **kwargs))
        assert result['submission_state'] == 'not_submitted' and 'private' not in str(result)
    query.assert_awaited_once()
    http.assert_not_awaited()
