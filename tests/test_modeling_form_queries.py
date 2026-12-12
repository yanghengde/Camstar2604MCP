"""P1-1 offline checks against the archived Swagger and the two live response layouts."""
import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from scripts.audit_modeling_p0 import FILES, ROOT
from tools import catalog_modeling as catalog, collection_modeling as collection


def run(coro):
    return json.loads(asyncio.run(coro))


@pytest.fixture
def http(monkeypatch):
    async def swagger(method, path, **kwargs):
        assert method == 'GET'
        group = path.split('/')[2]
        return (ROOT / 'Swagger' / FILES[group]).read_text(encoding='utf-8-sig')

    monkeypatch.setattr(catalog.native, 'request', swagger)
    mock = AsyncMock()
    monkeypatch.setattr(catalog, 'request', mock)
    return mock


@pytest.mark.parametrize('entity', sorted(set(FILES) - {'MfgLines'}))
def test_read_only_queries(http, entity):
    http.return_value = '0'
    assert run(catalog.count_catalog_items(entity)) == 0
    assert http.call_args.args == ('GET', f'/api/{entity}/$count')
    field = {'UOMs': 'WIPMsgDefMgr', 'Resources': 'Factory'}.get(entity, 'SPCChartDefGroup')
    selection = {'SelectionValuesEx': [], 'RecordCount': 0, 'RowCount': 0}
    for expression, expected, fields in [
        ('ObjectToChange', {'ObjectToChange': selection}, None),
        (field, {'ObjectChanges': {field: selection}}, {'Name': 'test'}),
    ]:
        http.return_value = json.dumps(expected)
        assert run(catalog.request_catalog_selection_values(entity, expression, fields)) == expected
        assert http.call_args.args == ('POST', f'/api/{entity}/RequestSelectionValues')
        assert http.call_args.kwargs['params'] == {'selectionValuesExpression': expression}
        assert http.call_args.kwargs['body'] == ({} if fields is None else {'name': 'test'})

    http.reset_mock()
    assert entity not in catalog.EntityService
    assert entity not in catalog.WRITABLE_CATALOG_ENTITIES
    for operation in ('create', 'update', 'delete', 'revise', 'list', 'get'):
        with pytest.raises(ValueError):
            catalog._route(entity, operation)
    assert 'error' in run(catalog.request_catalog_selection_values(entity, 'ObjectToChange', maintenance=True))
    http.assert_not_awaited()


@pytest.mark.parametrize('expression', [None, '', ' ', 'Factory,Name', 'Factory/Name', 'UnknownField'])
def test_invalid_selection(http, expression):
    assert 'error' in run(catalog.request_catalog_selection_values('Resources', expression))
    http.assert_not_awaited()


def test_invalid_context_and_missing_contract(http, monkeypatch):
    assert 'error' in run(catalog.request_catalog_selection_values('Resources', 'Factory', {'unlisted': 1}))
    monkeypatch.setattr(catalog.native, 'request', AsyncMock(return_value='{}'))
    assert 'error' in run(catalog.count_catalog_items('UOMs'))
    assert 'error' in run(catalog.request_catalog_selection_values('Resources', 'Factory'))
    http.assert_not_awaited()


@pytest.mark.parametrize('raw', ['-1', 'true', '1.2', '[]', '{}', 'null', '', '❌ HTTP 403 Error\nResponse: private',
                                 '❌ Request timed out', '{"ErrorCode":400}', '{"ObjectToChange":{}}'])
def test_bad_responses_do_not_become_empty_success(http, raw):
    http.return_value = raw
    for result in (run(catalog.count_catalog_items('UOMs')),
                   run(catalog.request_catalog_selection_values('UOMs', 'ObjectToChange'))):
        assert 'error' in result and 'private' not in result['error']


def test_numeric_text(http):
    http.return_value = '"123"'
    assert run(catalog.count_catalog_items('Resources')) == 123


def test_base_list_only(monkeypatch):
    read = AsyncMock(return_value={'value': [{'Name': 'A'}, {'Name': 'B'}]})
    monkeypatch.setattr(collection.ReadContext, 'get', read)
    page = run(collection.list_data_collections('base', "a'b", 2, 1))
    assert page == {'rows': [{'Name': 'A'}], 'complete': False, 'has_more': True, 'next_offset': 3}
    assert read.call_args.args == ('DataCollectionDefs',)
    params = read.call_args.kwargs['params']
    assert params['$top'] == 2 and params['$skip'] == 2 and params['$filter'] == "contains(Name,'a''b')"
    assert 'base' not in collection.ENTITIES
    run(collection.list_data_collections())
    assert read.call_args.args == ('UserDataCollectionDefs',)
    read.return_value = {'value': [{'Name': 'A'}], '@odata.nextLink': 'next'}
    assert run(collection.list_data_collections('base', offset=3))['next_offset'] == 4
    read.return_value = {'value': [], '@odata.nextLink': 'next'}
    assert 'error' in run(collection.list_data_collections('base'))
