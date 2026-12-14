import asyncio
from collections import Counter
import json
from unittest.mock import AsyncMock

import pytest

from scripts import validate_modeling_p5_1 as review
from tools import catalog_modeling as catalog, catalog_reads as scope, process_context


def run(coro):
    return json.loads(asyncio.run(coro))


def test_scoped_routes_are_existing_read_tools():
    from agent.llm_client import register_tools
    audit = review.audit
    mapper = audit.Mapper(asyncio.run(register_tools()))
    assert set(scope.SUBTYPES) == review.EXAMPLES.keys()
    matrix = {(r['分组'], r['动作']): r for r in audit.load_rows('modeling-p4-8-coverage.csv')}
    for base, names in scope.SUBTYPES.items():
        assert names and len(names) == len(set(names)) and not set(names).intersection(scope.SUBTYPES)
        for action in review.prior.READS:
            if base == 'Bills' and action == 'get':
                assert 'BOMs' not in scope.children(base, action)
            else:
                assert review.EXAMPLES[base] in scope.children(base, action)
            for child in scope.children(base, action):
                assert mapper.accepts(audit.CATALOG[action], child)
                row = matrix[child, action]
                assert row['工具'] == audit.CATALOG[action]
                assert row['映射'] in ('业务入口', '参数匹配')
                assert row['验收分层'] not in ('查询待修复', '契约变化')
        for action in review.prior.WRITES:
            assert not scope.children(base, action)
            has_dispatch = 'concrete_entity' in mapper.tools[audit.CATALOG[action]]
            assert has_dispatch == (action in ('create', 'update', 'revise', 'delete'))
    for base in scope.MAINTENANCE_BASES:
        for child in scope.children(base, 'selection_values', True):
            assert matrix[catalog.EntityService[child], 'selection_values']['验收分层'] in ('查询通过', '空响应通过')


def test_metadata_rejects_unrelated_type(monkeypatch):
    monkeypatch.setattr(scope, 'SUBTYPES', {'Bases': ['Children']})
    xml = """<Schema><EntitySet Name="Bases" EntityType="m.BaseEntity"/>
             <EntitySet Name="Children" EntityType="m.ChildEntity"/>
             <EntityType Name="Child" BaseType="m.Middle"/><EntityType Name="Middle" BaseType="m.Base"/></Schema>"""
    review.verify_metadata(xml)
    with pytest.raises(ValueError):
        review.verify_metadata(xml.replace('BaseType="m.Base"', 'BaseType="m.Child"'))


def test_projection_and_exact_filter(monkeypatch):
    row = dict(Name="A'1", InstanceID='a' * 16, Description='private', Password='private')
    get = AsyncMock(return_value=json.dumps({'value': [row]}))
    monkeypatch.setattr(process_context, 'request', get)
    page = run(catalog.list_catalog_items('UserCodes', name="A'1", concrete_entity='CommentTypes'))
    assert page['rows'] == [{'Name': "A'1", 'InstanceID': 'a' * 16}]
    assert 'private' not in str(page)
    get.assert_awaited_once()
    assert get.await_args.args == ('GET', '/api/CommentTypes')
    assert get.await_args.kwargs['params']['$filter'] == "Name eq 'A''1'"


def test_unknown_wrong_parent_and_sensitive_views_blocked(monkeypatch):
    http = AsyncMock(side_effect=AssertionError('unexpected HTTP'))
    for module in (catalog, catalog.native, process_context):
        monkeypatch.setattr(module, 'request', http)
    for coro in (
        catalog.count_catalog_items('Bills', concrete_entity='../Other'),
        catalog.list_catalog_items('Bills', concrete_entity='TaskLists'),
        catalog.get_catalog_item('Bills', concrete_entity='BOMs'),
        catalog.get_catalog_item('Bills', concrete_entity='ERPBOMs', view='change_package_impact'),
        catalog.get_catalog_item('DataTransports', concrete_entity='SMTPTransports'),
        catalog.request_catalog_selection_values('Bills', maintenance=True, concrete_entity='ERPBOMs'),
        catalog.list_catalog_items('UserCodes', concrete_entity=''),
    ):
        assert 'error' in run(coro)
    http.assert_not_awaited()


def test_nonpersistent_is_not_an_empty_result(monkeypatch):
    error = '❌ HTTP 400 Error\nprivate Non-persistent field 2424886'
    get = AsyncMock(return_value=error)
    monkeypatch.setattr(process_context, 'request', get)
    for group in ('Bills', 'JobControls'):
        result = run(catalog.list_catalog_items(group))
        assert result['complete'] is False and result['error_code'] == '2424886'
        assert result['concrete_entities'] == scope.children(group, 'list')
        assert 'rows' not in result and 'private' not in str(result)
    assert get.await_count == 2


def test_permission_denied_no_retarget(monkeypatch):
    get = AsyncMock(return_value='❌ HTTP 400 Error\nprivate not authorized to perform the service')
    monkeypatch.setattr(process_context, 'request', get)
    result = run(catalog.get_catalog_item('DataTransports', instance_id='a' * 16))
    get.assert_awaited_once()
    assert result['error_code'] == 'permission_denied' and not result['complete']
    assert 'concrete_entities' not in result and 'private' not in str(result)


def test_native_form_selects_only_requested_service(monkeypatch):
    invoke = AsyncMock(return_value='{"ObjectToChange":{"SelectionValuesEx":[]}}')
    monkeypatch.setattr(catalog.native, 'invoke', invoke)
    result = run(catalog.request_catalog_selection_values(
        'JobControls', 'ObjectToChange', maintenance=True, concrete_entity='JobModels'))
    assert result['ObjectToChange']['SelectionValuesEx'] == []
    invoke.assert_awaited_once_with(catalog._native_service('JobModels'), 'selection_values', {},
                                    selection_values_expression='ObjectToChange')


def test_count_is_never_aggregated(monkeypatch):
    contract = AsyncMock(return_value=('GET', '/api/TaskLists/$count', {}, {}))
    http = AsyncMock(return_value='4')
    monkeypatch.setattr(catalog, '_contract', contract)
    monkeypatch.setattr(catalog, 'request', http)
    assert run(catalog.count_catalog_items('ProcessLists', concrete_entity='TaskLists')) == 4
    contract.assert_awaited_once_with('TaskLists', 'count')
    http.assert_awaited_once()


def test_contract_choices_do_not_include_standard_bom_detail(monkeypatch):
    monkeypatch.setattr(catalog, '_contract', AsyncMock(return_value=('GET', '/api/Bills/{key}', {}, {})))
    result = run(catalog.get_catalog_contract('Bills', 'get'))
    assert set(result['concrete_entities']) == {'ERPBOMs', 'ResourceBOMs'}


def test_report_matches_backlog():
    backlog = review.audit.load_rows('modeling-p4-8-issues.csv')
    results = review.audit.load_rows('modeling-p5-1-review.csv')
    assert len(results) == 54
    assert {(r['分组'], r['原操作']) for r in results} == {
        (r['分组'], r['归一化操作']) for r in backlog if r['验收分层'] == '查询待修复'}
    assert Counter(r['原结果'] for r in results) == {'非持久化字段': 39, '权限不足': 3, '取样失败': 12}
    assert all(not r['concrete_entity'] for r in results if r['原结果'] == '权限不足')
