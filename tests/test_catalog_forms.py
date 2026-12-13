import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from core.catalog_reads import FORM_PROJECTIONS, VERSIONED
from tools import catalog_modeling as catalog


def run(coro):
    return json.loads(asyncio.run(coro))


@pytest.fixture
def http(monkeypatch):
    async def swagger(method, path, **kwargs):
        assert method == 'GET'
        entity = path.split('/')[2]
        assert entity in FORM_PROJECTIONS and path == f'/swagger/{entity}/swagger.json'
        ref = 'RevisionedObjectRef' if entity in VERSIONED else 'NamedObjectRef'
        props = {'name': {'type': 'string'}, 'description': {'type': 'string'},
                 'revision': {'type': 'string'}, 'password': {'type': 'string'},
                 'objectToChange': {'$ref': '#/components/schemas/' + ref},
                 'billType': {'$ref': '#/components/schemas/NamedObjectRef'}}
        schema = {'type': 'object', 'properties': props}
        selection = {'parameters': [{'name': 'selectionValuesExpression', 'in': 'query'}],
                     'requestBody': {'content': {'application/json': {'schema': schema}}}}
        return json.dumps({'paths': {f'/api/{entity}/$count': {'get': {}},
                                     f'/api/{entity}/RequestSelectionValues': {'post': selection}}})

    monkeypatch.setattr(catalog.native, 'request', swagger)
    mock = AsyncMock()
    monkeypatch.setattr(catalog, 'request', mock)
    return mock


@pytest.mark.parametrize('entity', sorted(FORM_PROJECTIONS))
def test_count_and_selection(entity, http):
    http.return_value = '0'
    assert run(catalog.count_catalog_items(entity)) == 0
    assert http.await_args.args == ('GET', f'/api/{entity}/$count')
    selection = {'RecordCount': 2, 'RowCount': 1, 'SelectionValuesEx': [
        {'Name': 'Example', 'InstanceId': '1' * 16, 'IsFrozen': False}]}
    data = json.loads(json.dumps(selection))
    data['SelectionValuesEx'][0].update(LastEditedBy='private', Password='private', Description='private')
    http.return_value = json.dumps({'ObjectToChange': data, 'Other': 'private'})
    assert run(catalog.request_catalog_selection_values(entity, 'ObjectToChange')) == {'ObjectToChange': selection}
    assert http.await_args.args == ('POST', f'/api/{entity}/RequestSelectionValues')
    assert http.await_args.kwargs['body'] == {}
    assert http.await_args.kwargs['params'] == {'selectionValuesExpression': 'ObjectToChange'}
    assert http.await_count == 2


def test_reference_field_and_context(http):
    values = {'ObjectChanges': {'BillType': {'RowCount': 0, 'RecordCount': 0, 'SelectionValuesEx': []}}}
    http.return_value = json.dumps(values)
    result = run(catalog.request_catalog_selection_values('Bills', 'BillType', {'Name': 'B', 'Revision': '2'}))
    assert result == values and http.await_args.kwargs['body'] == {'name': 'B', 'revision': '2'}


@pytest.mark.parametrize('expression,fields,maintenance', [
    (None, None, False), ('Name', None, False), ('Password', None, False),
    ('ObjectToChange', {'password': 'private'}, False), ('Unknown', None, False),
    ('ObjectToChange', {'Revision': '1'}, False), ('ObjectToChange', {'name': {}}, False),
    ('ObjectToChange', {'InstanceID': '0' * 16}, False), ('ObjectToChange', None, True),
    ('ObjectToChange/Name', None, False)])
def test_invalid_form(http, expression, fields, maintenance):
    result = run(catalog.request_catalog_selection_values('AIServers', expression, fields, maintenance))
    assert 'error' in result and 'private' not in str(result)
    http.assert_not_awaited()


@pytest.mark.parametrize('raw', ['-1', 'true', '1.0', 'null', '[]', '{"ErrorCode":1}',
                                 '❌ HTTP 400 Error private Non-persistent field 2424886'])
def test_failures_not_empty(http, raw):
    http.return_value = raw
    for result in (run(catalog.count_catalog_items('UserCodes')),
                   run(catalog.request_catalog_selection_values('UserCodes', 'ObjectToChange'))):
        assert 'error' in result and 'private' not in str(result)
        if '2424886' in raw:
            assert '2424886' in result['error']


@pytest.mark.parametrize('bad', [
    {'SelectionValuesEx': [], 'RowCount': 2}, {'SelectionValuesEx': [], 'RecordCount': False},
    {'SelectionValuesEx': [{'Name': 'X'}], 'RecordCount': 0}, {'SelectionValuesEx': [{}]},
    {'SelectionValuesEx': [{'Name': 'X', 'Revision': {'private': 1}}]},
    {'SelectionValuesEx': [], 'error': 'private'}])
def test_invalid_candidate_rows(http, bad):
    http.return_value = json.dumps({'ObjectToChange': bad})
    result = run(catalog.request_catalog_selection_values('Bills', 'ObjectToChange'))
    assert 'error' in result and 'private' not in str(result)
