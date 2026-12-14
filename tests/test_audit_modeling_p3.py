import asyncio
import json

import httpx
import pytest

from scripts import audit_modeling_p3 as p3


@pytest.fixture(scope='module')
def mapper():
    from agent.llm_client import register_tools
    return p3.Mapper(asyncio.run(register_tools()))


def test_index_only_get_and_explicit_error(mapper):
    calls = []

    def serve(request):
        calls.append((request.method, request.url.path))
        if request.url.path.endswith('html'):
            index = json.dumps({'urls': [{'name': 'Parts'}, {'name': 'Denied'}]})
            return httpx.Response(200, text=f"var configObject = JSON.parse('{index}');")
        if 'Denied' in request.url.path:
            return httpx.Response(403, text='sensitive')
        return httpx.Response(200, json={'paths': {
            '/api/Parts/{key}': {'get': {}, 'parameters': []},
            '/api/Parts({key})': {'get': {}}}, 'servers': [{'url': 'sensitive'}]})

    async def collect():
        async with httpx.AsyncClient(transport=httpx.MockTransport(serve), base_url='https://example.test/') as client:
            return await p3.collect(client)
    data = asyncio.run(collect())
    assert len(calls) == 3 and all(m == 'GET' for m, _ in calls)
    assert 'sensitive' not in json.dumps(data)
    result, groups, matrix, todo = p3.evaluate(data, mapper, {'get_catalog_item'})
    assert result['errors'] == {'Denied': '403'} and result['contracts'] == 1
    assert result['normalized_operations'] == 1 and len(groups) == len(matrix) == 2
    assert all(row[-1] == 'get_catalog_item' for row in matrix)
    assert not todo


@pytest.mark.parametrize('group,method,suffix,status,tool', [
    ('Resources', 'DELETE', '/{key}', '受限', ''),
    ('DataCollectionDefs', 'PATCH', '', '参数匹配', 'revise_catalog_item'),
    ('Shifts', 'GET', '', '参数匹配', 'list_factory_modeling_objects'),
    ('SampleTests', 'GET', '/{key}', '业务入口', 'get_quality_reference_details'),
    ('SampleTests', 'PATCH', '', '业务入口', 'prepare_inspection_definition'),
    ('ComponentDefectReasons', 'GET', '', '业务入口', 'list_production_reasons'),
    ('AssignedMaintReqMaint', 'PUT', '/{key}', '原生入口', 'update_catalog_maintenance'),
    ('SpecMaint', 'POST', '({key})/AdvancedPerformEvent', '原生入口', 'perform_spec_maintenance_advanced_event'),
    ('PartMaint', 'POST', '/PerformEvent', '原生入口', 'perform_catalog_maintenance_event'),
    ('ActionCategoryMaint', 'POST', '/RequestSelectionValues', '原生入口', 'request_catalog_selection_values'),
    ('ActionCategoryMaint', 'POST', '/PerformEvent', '原生入口', 'perform_catalog_maintenance_event'),
    ('Employees', 'POST', '/RequestSelectionValues', '参数匹配', 'request_catalog_selection_values'),
    ('SiteMaint', 'POST', '/RequestSelectionValues', '原生入口', 'request_catalog_selection_values'),
    ('RolePermissionses', 'POST', '/RequestSelectionValues', '参数匹配', 'request_catalog_selection_values'),
    ('SPCControls', 'GET', '', '业务入口', 'list_quality_references'),
    ('Download', 'GET', '/{documentName}/{revision}', '业务入口', 'download_document_file'),
    ('Download', 'GET', '/Service/{serviceName}/{documentName}', '业务入口', 'download_document_file'),
    ('Download', 'GET', '/{documentName}', '业务入口', 'download_document_file'),
    ('Upload', 'POST', '', '业务入口', 'stage_modeling_file'),
    ('NumberingRules', 'GET', '/$count', '业务入口', 'get_numbering_rules_count'),
    ('ReworkReasonGroups', 'DELETE', '/{key}', '参数匹配', 'delete_catalog_item'),
    ('NoSuchEntity', 'GET', '', '未见映射', ''),
])
def test_action_mapping(mapper, group, method, suffix, status, tool):
    path = '/api/' + group + suffix
    action = p3.action_of(group, method, path)
    op = method + ' ' + path.replace('({key})', '/{key}')
    actual, names, _ = mapper.match(group, op, action)
    assert actual == status and (names.split() or [''])[0] == tool


def test_missing_registration_does_not_count(mapper, monkeypatch):
    monkeypatch.delitem(mapper.tools, 'get_resource_details')
    data = {'checked_at': 'test', 'groups': {'Resources': {'operations': [['GET', '/api/Resources/{key}', '']]}}}
    result, _, _, todo = p3.evaluate(data, mapper, set())
    assert result['normalized_status'] == {'待核实': 1} and len(todo) == 1


def test_misrouted_contract_rejected():
    with pytest.raises(ValueError):
        p3.parse('Parts', b'{"paths":{"/api/Other":{"get":{}}}}')


def test_service_shape_without_maint_suffix(mapper):
    data = {'checked_at': 'test', 'groups': {'Maintenance': {'operations': [
        ['POST', '/api/Maintenance/PerformEvent', ''],
        ['PUT', '/api/Maintenance/{key}', '']]}}}
    summary, _, matrix, todo = p3.evaluate(data, mapper, set())
    assert summary['families']['维护服务']['normalized'] == 2
    assert not todo
    assert {(row[5], row[7], row[8]) for row in matrix} == {
        ('event', '原生入口', 'perform_catalog_maintenance_event'),
        ('native_update', '原生入口', 'update_catalog_maintenance')}


def test_published_matrix_balances():
    summary = json.loads((p3.DOCS / 'modeling-p3-summary.json').read_text(encoding='utf-8'))
    groups, operations, review = [p3.load_rows(f'modeling-p3-{name}.csv')
                                  for name in ('groups', 'operations', 'review')]
    assert len(groups) == summary['groups']
    assert len(operations) == summary['raw_operations']
    assert len(review) == summary['review_rows']
    assert len({(r['分组'], r['HTTP'], r['原始路径']) for r in operations}) == len(operations)
    keys = {(r['分组'], r['归一化操作'], r['判定']) for r in operations}
    assert len(keys) == summary['normalized_operations'] == sum(int(r['归一操作']) for r in groups)
    assert {(r['分组'], r['归一化操作'], r['判定']) for r in review} == {
        k for k in keys if k[2] in p3.OTHER}
    assert all(bool(r['工具']) == (r['判定'] in p3.ENTRY) for r in operations)


def test_p3_2_review_matches_normalized_operations():
    from scripts.validate_modeling_p3_2 import included

    def key(row):
        return tuple(row[k] for k in ('分组', '归一化操作', '动作', '判定', '工具'))

    expected = {key(row) for row in p3.load_rows('modeling-p3-operations.csv')
                if included(row['分组'], row['动作'])}
    report = p3.load_rows('modeling-p3-2-review.csv')
    assert len(report) == len(expected) == 158
    assert {key(row) for row in report} == expected
    assert all(row['抽查结果'] for row in report)
