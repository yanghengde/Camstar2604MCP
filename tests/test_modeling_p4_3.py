import asyncio
from copy import deepcopy
import json
from unittest.mock import AsyncMock

import pytest

from core.modeling_requirements import write_requirements
from scripts import validate_modeling_p4_3 as review
from tools import catalog_modeling as catalog, factory_modeling as factory

ID = '002081800000004e'
SOURCE = {'InstanceID': '002081800000004d', 'Name': 'P43', 'Revision': 'A', 'IsRevOfRcd': True}


def test_review_covers_backlog():
    cases = list(review.cases())
    assert len(set(cases)) == len(cases) == 59
    assert {g for g, op in cases if op == 'create'} == review.EXAMPLES.keys()
    assert {g for g, op in cases if op == 'revise'} == review.EXAMPLES.keys() & catalog.REVISIONED
    rows = review.audit.load_rows('modeling-p4-3-review.csv')
    assert [(r['分组'], r['操作']) for r in rows] == cases
    assert all(int(r['顶层缺项拦截']) >= 2 for r in rows)


def test_requirements_separate_credentials_and_revision():
    guide = write_requirements({'required': ['name', 'password', 'user']}, {}, 'create', secret=True)
    assert guide['arguments'] == ['password_secret'] and guide['required_fields'] == ['name', 'user']
    schema = {'required': ['name', 'revision', 'tasks', 'tasks-Expanded'],
              'properties': {'tasks': {'items': {'$ref': '#/components/schemas/Task'}}}}
    guide = write_requirements(schema, {'Task': {'required': ['sequence']}}, 'revise', ['tasks'])
    assert guide['required_fields'] == []
    assert guide['choose_one_per_collection'] == {'tasks': 'tasks-Expanded'}
    assert guide['nested_required'] == {'tasks': ['sequence']}
    assert guide['managed_fields'] == ['name', 'revision', 'isRevOfRcd']


def test_timer_review_rejects_blank_and_missing_fields():
    schema = {'required': ['name', 'revision', 'timerType'], 'type': 'object',
              'properties': {'name': {'type': 'string'}, 'revision': {'type': 'string'},
                             'timerType': {'type': 'integer'}}}
    endpoint = {'requestBody': {'content': {'application/json': {'schema': schema}}}}
    contract = ('POST', '/api/ProcessTimers', endpoint, {})
    guide, top, nested = review.validate('ProcessTimers', 'create', contract)
    assert guide['required_fields'] == ['name', 'revision', 'timerType']
    assert (top, nested) == (3, 0)
    with pytest.raises(ValueError, match='revision'):
        catalog._body('ProcessTimers', dict(name='P43', revision=' ', timerType=1),
                      contract, require_fields=True)


def test_invalid_availability():
    schema = {'required': ['name', 'availability'], 'type': 'object',
              'properties': {'name': {'type': 'string'}, 'availability': {'type': 'integer'}}}
    endpoint = {'requestBody': {'content': {'application/json': {'schema': schema}}}}
    with pytest.raises(ValueError, match='availability'):
        factory._payload('ResourceStatusCodes', dict(name='P43', availability=3), endpoint, {}, create=True)


@pytest.mark.parametrize('entity,operation', list(review.cases()))
def test_business_readback(monkeypatch, entity, operation):
    body = dict(deepcopy(review.EXAMPLES[entity]), name='P43')
    if entity in catalog.REVISIONED:
        body['revision'] = 'B'
    if operation == 'revise':
        body['isRevOfRcd'] = False
    after = {('UOM' if k == 'uom' else k[0].upper() + k[1:]): deepcopy(v) for k, v in body.items()}
    after['InstanceID'] = ID
    if entity in review.FACTORY:
        assert factory._matches_fields(after, body)
        after.pop('Availability' if entity == 'ResourceStatusCodes' else 'InitStatusCodes')
        assert not factory._matches_fields(after, body)
        return
    write = AsyncMock(return_value='{}')
    monkeypatch.setattr(catalog, 'request', write)
    monkeypatch.setattr(catalog.spc, 'submit_with_password', write)
    for func in ('_read_update_record', '_expand_catalog_details', '_read_spc_connection'):
        monkeypatch.setattr(catalog, func, AsyncMock(return_value=after))
    alias = 'P43_SAMPLE' if entity in ('SPCConnections', 'Sites') else None
    raw = asyncio.run(catalog._submit(entity, 'PATCH' if operation == 'revise' else 'POST',
                                      '/api/' + entity, body, name='P43', revision=body.get('revision'),
                                      password_secret=alias))
    write.assert_awaited_once()
    result = json.loads(raw)
    assert not result.get('readback_required'), result
    assert {k.casefold() for k in body} <= {k.casefold() for k in result['field_checks']}
    if alias:
        assert not result['credential_readback_verified']
    if operation == 'revise':
        monkeypatch.setattr(catalog.ReadContext, 'resolve', AsyncMock(return_value=SOURCE))
        verified = asyncio.run(catalog.write_checks.revision_result(
            raw, entity, 'create_revision', SOURCE, 'P43', 'B'))
        assert verified['revision_verified']


@pytest.mark.parametrize('entity,expected', [
    ('MasterRecipes', ['ProcessLists', 'Specs']), ('TrainingRequirements', ['Employees']),
    ('Parts', ['Products']),
])
def test_reference_checks(monkeypatch, entity, expected):
    payload = deepcopy(review.EXAMPLES[entity])
    if entity != 'Parts':
        key = 'trainers' if entity == 'TrainingRequirements' else 'eProcedureDetails'
        payload[key + '-Expanded'] = [{'value': payload.pop(key)[0], 'listItemAction': 'add'}]
    resolve = AsyncMock(return_value={'instanceId': ID})
    monkeypatch.setattr(catalog, '_resolve_catalog_reference', resolve)
    asyncio.run(catalog._check_catalog_references(entity, payload))
    assert [call.args[1] for call in resolve.await_args_list] == expected


def test_frozen_product(monkeypatch):
    monkeypatch.setattr(catalog.ReadContext, 'resolve', AsyncMock(return_value={'IsFrozen': True}))
    with pytest.raises(ValueError, match='冻结'):
        asyncio.run(catalog._check_catalog_references('Parts', deepcopy(review.EXAMPLES['Parts'])))


@pytest.mark.parametrize('fault', ['timeout', 'missing', 'paged', 'mismatch'])
def test_incomplete_revision_never_retried(monkeypatch, fault):
    after = dict(SOURCE, Revision='B', InstanceID=ID, IsRevOfRcd=False, ExecutionMode=1)
    if fault != 'missing':
        after['Tasks'] = [{'Name': 'Other' if fault == 'mismatch' else 'Task'}]
    if fault == 'paged':
        after['Tasks@odata.nextLink'] = 'more'
    write = AsyncMock(return_value='{}', side_effect=OSError() if fault == 'timeout' else None)
    monkeypatch.setattr(catalog, 'request', write)
    monkeypatch.setattr(catalog, '_read_update_record', AsyncMock(return_value=after))
    monkeypatch.setattr(catalog, '_expand_catalog_details', AsyncMock(return_value=after))
    body = dict(name='P43', revision='B', isRevOfRcd=False, executionMode=1,
                tasks=[{'name': 'Task'}])
    raw = asyncio.run(catalog._submit('RecipeLists', 'PATCH', '/api/RecipeLists', body, name='P43', revision='B'))
    result = asyncio.run(catalog.write_checks.revision_result(
        raw, 'RecipeLists', 'create_revision', SOURCE, 'P43', 'B'))
    assert not result['revision_verified'] and result['submission_state'] == 'unknown'
    write.assert_awaited_once()


def test_package_change_during_read(monkeypatch):
    counts = AsyncMock(side_effect=[dict(PackageRows=0, LockRows=0), dict(PackageRows=1, LockRows=0)])
    monkeypatch.setattr(catalog.write_checks, 'package_counts', counts)
    detail = AsyncMock(return_value=json.dumps({'complete': True, 'data': SOURCE}))
    result = asyncio.run(catalog.write_checks.package_impact('RecipeLists', detail))
    assert result['status'] == 'unknown' and not result['complete']
