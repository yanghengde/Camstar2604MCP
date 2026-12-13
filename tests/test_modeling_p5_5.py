import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from scripts import validate_modeling_p5_4 as baseline, validate_modeling_p5_5 as review
from tools import catalog_modeling as catalog, catalog_reads as reads, process_context

ID = '00000000000000ab'
CASES = [(base, child) for base, children in reads.IDENTITY_TYPES.items() for child in children]


def run(coro):
    return json.loads(asyncio.run(coro))


@pytest.fixture
def http(monkeypatch):
    request = AsyncMock()
    for module in (catalog, process_context):
        monkeypatch.setattr(module, 'request', request)

    async def contract(group, method, path):
        ref = 'RevisionedObjectRef' if group in reads.IDENTITY_VERSIONED else 'NamedObjectRef'
        schema = {'type': 'object', 'properties': {'objectToChange': {'$ref': '#/components/schemas/' + ref}}}
        op = {'parameters': [{'in': 'query', 'name': 'selectionValuesExpression'}]}
        if method == 'POST':
            op['requestBody'] = {'content': {'application/json': {'schema': schema}}}
        return op, {}

    monkeypatch.setattr(catalog.native, 'read_operation_contract', contract)
    return request


@pytest.mark.parametrize('base,child', CASES)
def test_selected_routes_and_projection(http, base, child):
    expected = dict(InstanceID=ID, Name="A'B")
    if base == 'MaintenanceReqs':
        expected['Revision'] = 'A'
    row = dict(expected, Password='private', Description='private', ConnectionString='private')
    http.side_effect = [json.dumps({'value': [row]}), json.dumps(row), '1', json.dumps(
        {'ObjectToChange': {'SelectionValuesEx': [row], 'Token': 'private'}})]
    args = dict(entity=base, concrete_entity=child)
    page = run(catalog.list_catalog_items(**args, name=expected['Name'], revision=expected.get('Revision')))
    detail = run(catalog.get_catalog_item(**args, instance_id=ID))
    count = run(catalog.count_catalog_items(**args))
    values = run(catalog.request_catalog_selection_values(**args, selection_values_expression='ObjectToChange'))
    assert page['rows'] == [expected] and page['source'] == 'Modeling/' + child
    assert detail['entity'] == child and detail['data'] == expected and detail['complete']
    assert count == 1 and values == {'ObjectToChange': {'SelectionValuesEx': [expected]}}
    assert 'private' not in str((page, detail, values))
    path = '/api/' + child
    assert [c.args for c in http.await_args_list] == [
        ('GET', path), ('GET', path + '/' + ID), ('GET', path + '/$count'), ('POST', path + '/RequestSelectionValues')]
    for call in http.await_args_list[:2]:
        assert call.kwargs['params']['$select'] == ','.join(expected)
    assert "Name eq 'A''B'" in http.await_args_list[0].kwargs['params']['$filter']
    assert http.await_args.kwargs['body'] == {}


@pytest.mark.parametrize('base,child', CASES)
def test_denial_never_retargets(http, base, child):
    http.return_value = '❌ HTTP 400 Error\n{"ErrorCode":"13369354","Message":"private"}'
    result = run(catalog.get_catalog_item(base, concrete_entity=child, instance_id=ID))
    assert result['error_code'] == 'permission_denied' and result['native_error_code'] == '13369354'
    assert 'private' not in str(result) and 'concrete_entities' not in result
    http.assert_awaited_once()
    assert http.await_args.args == ('GET', '/api/' + child + '/' + ID)


@pytest.mark.parametrize('base', reads.IDENTITY_TYPES)
def test_contract_scope(http, base):
    for action in review.ACTIONS:
        contract = run(catalog.get_catalog_contract(base, action))
        assert contract['concrete_entities'] == list(reads.IDENTITY_TYPES[base])
        assert not reads.children(base, action, True)
    for action in ('create', 'update', 'delete', 'revise'):
        assert not reads.children(base, action)
    http.assert_not_awaited()


def test_invalid_queries_blocked(http):
    args = dict(entity='DataTransports', concrete_entity='SMTPTransports')
    for coro in (
        catalog.list_catalog_items(**args, revision='A'),
        catalog.count_catalog_items('DataTransports', concrete_entity='DateReqs'),
        catalog.get_catalog_item(**args, instance_id=ID, include_details=True),
        catalog.get_catalog_item(**args, instance_id=ID, detail_fields=['Password']),
        catalog.get_catalog_item(**args, instance_id=ID, view='where_used'),
        catalog.get_catalog_item('MaintenanceReqs', concrete_entity='DateReqs', name='A'),
        catalog.request_catalog_selection_values(**args, selection_values_expression='Password'),
        catalog.request_catalog_selection_values(**args, selection_values_expression='ObjectToChange', fields={'name': 'A'}),
        catalog.request_catalog_selection_values(**args, selection_values_expression='ObjectToChange', maintenance=True),
    ):
        assert 'error' in run(coro)
    http.assert_not_awaited()


def test_lookup_requires_exact_version(http):
    row = dict(Name='A', Revision='1', InstanceID=ID)
    http.side_effect = [json.dumps({'value': [row]}), json.dumps(dict(row, Revision='2'))]
    result = run(catalog.get_catalog_item('MaintenanceReqs', concrete_entity='DateReqs', name='A', revision='1'))
    assert 'error' in result and 'data' not in result
    assert http.await_count == 2


def test_review_inventory():
    assert reads.IDENTITY_TYPES == {'MaintenanceReqs': baseline.MAINTENANCE_TYPES,
                                    'DataTransports': baseline.TRANSPORT_TYPES}
    rows = review.audit.load_rows('modeling-p5-5-review.csv')
    assert len(rows) == 28
    assert {(r['基类'], r['具体类型'], r['操作']) for r in rows} == {
        (base, child, action) for base, child in CASES for action in review.ACTIONS}
