import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from agent.tool_routing import select_tools
from core import maintenance_catalog as scope
from scripts import validate_modeling_p3_4 as audit
from tools import catalog_modeling as catalog, modeling_maintenance as native


def run(coro):
    return json.loads(asyncio.run(coro))


@pytest.fixture
def http(monkeypatch):
    schema = {'type': 'object', 'properties': {'objectToChange': {'$ref': '#/components/schemas/NamedObjectRef'}}}
    op = {'requestBody': {'content': {'application/json': {'schema': schema}}},
          'parameters': [{'name': 'selectionValuesExpression', 'in': 'query'}]}
    contract = AsyncMock(return_value=(op, {}))
    post = AsyncMock(return_value=json.dumps({'ObjectToChange': {
        'SelectionValuesEx': [{'Name': 'A', 'Password': 'hidden'}], 'RecordCount': 1}, 'Secret': 'hidden'}))
    monkeypatch.setattr(native, 'read_operation_contract', contract)
    monkeypatch.setattr(catalog, 'request', post)
    monkeypatch.setattr(native, 'request', AsyncMock(side_effect=AssertionError('unexpected native request')))
    return contract, post, schema


@pytest.mark.parametrize('service', sorted(scope.SELECTION_TYPES))
def test_selection(service, http):
    contract, post, schema = http
    schema['properties']['objectToChange']['$ref'] = '#/components/schemas/' + scope.SELECTION_TYPES[service]
    result = run(catalog.request_catalog_selection_values(service, 'ObjectToChange', maintenance=True))
    assert result == {'ObjectToChange': {'SelectionValuesEx': [{'Name': 'A'}], 'RecordCount': 1}}
    path = f'/api/{service}/RequestSelectionValues'
    contract.assert_awaited_once_with(service, 'POST', path)
    assert post.await_count == 1 and post.await_args.args == ('POST', path)
    assert post.await_args.kwargs['body'] == {}
    assert post.await_args.kwargs['params'] == {'selectionValuesExpression': 'ObjectToChange'}


@pytest.mark.parametrize('g,expression,fields,maintenance', [
    ('FactoryMaint', 'ObjectToChange', {}, False),
    ('FactoryMaint', 'ObjectChanges', None, True),
    ('FactoryMaint', 'ObjectToChange', {'user': 'x'}, True),
    ('SubentityMaintenance', 'ObjectToChange', None, True),
    ('V4_Security', 'ObjectToChange', None, True),
    ('BillMaint', 'ObjectToChange', None, True),
])
def test_context_and_contract_only_rejected_locally(g, expression, fields, maintenance, http):
    assert 'error' in run(catalog.request_catalog_selection_values(g, expression, fields, maintenance))
    http[0].assert_not_awaited()
    http[1].assert_not_awaited()


def test_drift_and_errors_are_not_empty_choices(http):
    contract, post, schema = http
    def call():
        return run(catalog.request_catalog_selection_values('FactoryMaint', 'ObjectToChange', maintenance=True))
    schema['required'] = ['extra']
    assert 'error' in call()
    post.assert_not_awaited()
    del schema['required']
    post.return_value = '❌ HTTP 400 Error\nRequest secret'
    result = call()
    assert 'error' in result and 'secret' not in str(result) and 'ObjectToChange' not in result


@pytest.mark.parametrize('g', ['FactoryMaint', 'Maintenance', 'V4_ServiceSecurity', 'ProcessListMaint'])
def test_contract_only_has_no_write_path(g, http):
    result = run(catalog.get_catalog_contract(g, 'advanced_event', maintenance=True, keyed=False))
    assert result['path'] == f'/api/{g}/AdvancedPerformEvent'
    assert not result['write_enabled'] and result['selection_enabled'] == (g in scope.SELECTION_TYPES)
    odata = run(catalog.get_catalog_contract(g, 'perform_event', maintenance=True, key_format='odata'))
    assert odata['path'] == f'/api/{g}({{key}})/PerformEvent'
    assert 'error' in run(catalog.perform_catalog_maintenance_event(g, 'Save'))
    assert 'error' in run(catalog.update_catalog_maintenance(g, '1' * 16, 'A', {'description': 'x'}))
    assert http[0].await_count == 2
    http[1].assert_not_awaited()


def test_reports_and_routing():
    rows = audit.p3.load_rows('modeling-p3-4-review.csv')
    events = audit.p3.load_rows('modeling-p3-4-events.csv')
    assert len(rows) == 642 and len(events) == 115
    assert sum(int(r['声明服务数']) for r in events) == 6137
    assert not scope.REVIEW_SERVICES.intersection(catalog.EntityService.values())
    assert not scope.REVIEW_SERVICES.intersection(catalog.EntityService)
    assert len(scope.SELECTION_TYPES) == 88
    expected = {(r['分组'], r['归一化操作'], r['判定']) for r in audit.p3.load_rows('modeling-p3-operations.csv')
                if r['分组'] in scope.REVIEW_SERVICES}
    assert {(r['分组'], r['归一化操作'], r['判定']) for r in rows} == expected
    assert {r['分组'] for r in rows if r['判定'] == '原生入口'} == scope.SELECTION_TYPES.keys()
    names = {'get_catalog_contract', 'request_catalog_selection_values'}
    tools = [{'function': {'name': n}} for n in names]
    selected = select_tools(tools, [{'role': 'user', 'content': 'FactoryMaint 选择值'}])
    assert names <= {t['function']['name'] for t in selected}
