import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from tools import catalog_modeling as c


def test_read_gap_reconciliation():
    from agent.llm_client import register_tools
    from scripts import validate_modeling_p5_9 as review
    mapper = review.audit.Mapper(asyncio.run(register_tools()))
    delta = set()
    for row in review.audit.load_rows('modeling-p5-6-coverage.csv'):
        group, action = row['分组'], row['动作']
        if action not in review.prev.prior.READS:
            continue
        status, name, _ = mapper.match(group, row['归一化操作'], action)
        if group in c.restricted_reads.GROUPS and action=='selection_values':
            assert status in review.audit.ENTRY and name == review.TOOL
            continue
        if group == 'SPCControls' and action in c.restricted_reads.SPC_TOOLS:
            assert name == c.restricted_reads.SPC_TOOLS[action]
            continue
        if group in (c.context_choices.FIELDS | c.maintenance_choices.FIELDS) and action == 'selection_values':
            assert (status, name) == ('原生入口', review.TOOL)
            continue
        if status != row['映射']:
            assert action == 'selection_values' and row['映射'] == '受限'
            assert status in review.audit.ENTRY and name == review.TOOL
            delta.add(group)
    assert delta == c.IDENTITY_SELECTIONS | {c.EntityService[e] for e in c.NATIVE_IDENTITY_SELECTIONS}
    assert len(delta) == 19
    for group, base in c.SELECTION_BASES.items():
        scope = c._selection_scope(group, True, 'selection_values')
        assert scope['selection_enabled'] is True
        assert 'ObjectToChange' not in scope['allowed_expressions']
        assert review.EXAMPLES[base] in scope['alternative']['concrete_entities']


@pytest.fixture
def http(monkeypatch):
    schema = {'type': 'object', 'properties': {'objectToChange': {'$ref': '#/components/schemas/NamedObjectRef'}}}
    op = {'requestBody': {'content': {'application/json': {'schema': schema}}},
          'parameters': [{'name': 'selectionValuesExpression', 'in': 'query'}]}
    get = AsyncMock(return_value=(op, {}))
    post = AsyncMock(return_value=json.dumps({'ObjectToChange': {'SelectionValuesEx': [
        {'Name': 'A', 'InstanceID': '1234567890ABCDEF', 'Revision': 'B', 'Password': 'hidden'}]}}))
    monkeypatch.setattr(c.native, 'read_operation_contract', get)
    monkeypatch.setattr(c, 'request', post)
    monkeypatch.setattr(c.native, 'request', AsyncMock(side_effect=AssertionError))
    return schema, get, post


def call(entity, maintenance=True, expression='ObjectToChange', fields=None):
    return json.loads(asyncio.run(c.request_catalog_selection_values(entity, expression, fields, maintenance)))


@pytest.mark.parametrize('entity,native', [(e, False) for e in sorted(c.IDENTITY_SELECTIONS)]
                         + [(e, True) for e in sorted(c.NATIVE_IDENTITY_SELECTIONS)])
def test_identity_only(http, entity, native):
    schema, get, post = http
    if not native:
        schema['required'] = ['name'] if entity != 'SPCConnections' else ['name', 'password', 'username', 'dsn']
    assert call(entity, native) == {'ObjectToChange': {'SelectionValuesEx': [
        {'Name': 'A', 'InstanceId': '1234567890ABCDEF'}]}}
    group = c.EntityService[entity] if native else entity
    path = f'/api/{group}/RequestSelectionValues'
    get.assert_awaited_once_with(group, 'POST', path)
    post.assert_awaited_once_with('POST', path, body={}, params={'selectionValuesExpression': 'ObjectToChange'},
                                  response_formatter=c.raw_json)


@pytest.mark.parametrize('native', [False, True])
def test_no_side_calls(http, native):
    _, get, post = http
    for entity in ('RolePermissionses', 'SPCControls'):
        assert 'error' in call(entity, native)
    for expr, body in [(None, {}), ('ObjectToChange.Name', {}), ('ObjectToChange', {'Password': 'hidden'})]:
        assert 'error' in call('SPCConnections', native, expr, body)
    get.assert_not_awaited()
    post.assert_not_awaited()


def test_context_change(http):
    schema, _, post = http
    schema['required'] = ['parent']
    assert 'error' in call('Employees')
    post.assert_not_awaited()


def test_identity_page(http):
    _, _, post = http
    post.return_value = json.dumps({'ObjectToChange': {'SelectionValuesEx': [
        {'Name': str(i), 'InstanceId': '1234567890ABCDEF'} for i in range(2)]},
        '@odata.nextLink': 'hidden'})
    result = json.loads(asyncio.run(c.request_catalog_selection_values(
        'Roles', 'ObjectToChange', maintenance=True, choice_offset=1)))
    assert result['complete'] is False and 'hidden' not in str(result)
    assert result['ObjectToChange']['SelectionValuesEx'] == [{'Name': '1', 'InstanceId': '1234567890ABCDEF'}]


@pytest.mark.parametrize('raw', ['❌ HTTP 403 hidden', '{"ObjectToChange":{"SelectionValuesEx":[{"Name":"hidden"}]}}',
                                 '{"ObjectToChange":{"SelectionValuesEx":[{"Name":"hidden","InstanceId":"1234567890ABCDEF","InstanceID":"2234567890ABCDEF"}]}}'])
def test_no_leak_or_retry(http, raw):
    _, _, post = http
    post.return_value = raw
    result = call('Roles')
    assert 'error' in result and 'hidden' not in str(result)
    post.assert_awaited_once()
