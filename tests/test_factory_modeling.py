import asyncio
import json
from unittest.mock import AsyncMock

from agent.tool_routing import select_tools
from core.tool_catalog import TOOL_POLICIES
from tools import factory_modeling as fm, get_tool_func, process_context
from tools.tool_discovery import load_tool_group


ID = '00000000000000ab'


def run(coro):
    return json.loads(asyncio.run(coro))


def test_factory_modeling_registry_and_agent_routing():
    from agent.llm_client import register_tools

    names = {
        'list_factory_modeling_objects', 'get_factory_modeling_object',
        'get_factory_modeling_contract', 'count_factory_modeling_objects',
        'request_factory_modeling_selection_values', 'create_factory_modeling_object',
        'update_factory_modeling_object', 'delete_factory_modeling_object',
    }
    tools = run(load_tool_group('resource', include_writes=True))['tools']
    assert names <= set(tools)
    registered = asyncio.run(register_tools())
    assert names <= {tool['function']['name'] for tool in registered}
    assert all(get_tool_func(name) is getattr(fm, name) for name in names)
    for action in ('create', 'update', 'delete'):
        policy = TOOL_POLICIES[f'{action}_factory_modeling_object']
        assert policy.effect == action and policy.always_confirm
    descriptors = [{'function': {'name': name}} for name in names]
    selected = select_tools(descriptors, [{'role': 'user', 'content': '查询工作中心'}])
    assert {'list_factory_modeling_objects', 'get_factory_modeling_object'} <= {
        tool['function']['name'] for tool in selected
    }


def test_resource_group_contract_count_and_selection(monkeypatch):
    http = AsyncMock(side_effect=['3', '{"value":["R1"]}', '{"value":["R2"]}'])
    monkeypatch.setattr(fm, 'request', http)
    contract = run(fm.get_factory_modeling_contract('ResourceGroups'))
    assert contract['source'] == 'bundled' and 'entries' in contract['schema']['properties']
    assert run(fm.count_factory_modeling_objects('ResourceGroups')) == 3
    assert http.call_args.args == ('GET', '/api/ResourceGroups/$count')
    assert run(fm.request_factory_modeling_selection_values(
        'ResourceGroups', 'Entries', {'Name': 'G1'},
    )) == {'value': ['R1']}
    assert http.call_args.args == ('POST', '/api/ResourceGroups/RequestSelectionValues')
    assert http.call_args.kwargs['body'] == {'name': 'G1'}
    assert http.call_args.kwargs['params'] == {'selectionValuesExpression': 'Entries'}
    assert run(fm.request_factory_modeling_selection_values('ResourceGroups', 'Entries')) == {'value': ['R2']}
    assert http.call_args.args == ('POST', '/api/ResourceGroups/RequestSelectionValues')
    assert http.call_args.kwargs['body'] == {}
    assert http.call_args.kwargs['params'] == {'selectionValuesExpression': 'Entries'}


def test_res_status_groups_included_in_factory_modeling(monkeypatch):
    swagger_stub = {
        'paths': {
            '/api/ResStatusCodeGroups/$count': {'get': {'responses': {'200': {'description': 'ok'}}}},
            '/api/ResStatusReasonGroups/$count': {'get': {'responses': {'200': {'description': 'ok'}}}},
        },
        'components': {'schemas': {}},
    }
    http = AsyncMock(side_effect=[
        json.dumps(swagger_stub), '2',
        json.dumps(swagger_stub), '4',
    ])
    monkeypatch.setattr(fm, 'request', http)
    assert run(fm.count_factory_modeling_objects('ResStatusCodeGroups')) == 2
    assert run(fm.count_factory_modeling_objects('ResStatusReasonGroups')) == 4
    assert [call.args for call in http.call_args_list] == [
        ('GET', '/swagger/ResStatusCodeGroups/swagger.json'),
        ('GET', '/api/ResStatusCodeGroups/$count'),
        ('GET', '/swagger/ResStatusReasonGroups/swagger.json'),
        ('GET', '/api/ResStatusReasonGroups/$count'),
    ]


def test_resource_group_write_and_verify(monkeypatch):
    http = AsyncMock(side_effect=[
        '✅ POST succeeded (HTTP 200, empty body).',
        '✅ PUT succeeded (HTTP 200, empty body).',
        '✅ DELETE succeeded (HTTP 200, empty body).',
        '❌ HTTP 404 Error\n',
    ])
    group = {'InstanceID': ID, 'Name': 'G1', 'Description': 'new'}
    reads = AsyncMock(side_effect=map(json.dumps, [
        {'value': []}, {'value': [group]}, group, group, group, group,
    ]))
    monkeypatch.setattr(fm, 'request', http)
    monkeypatch.setattr(process_context, 'request', reads)

    assert run(fm.create_factory_modeling_object('ResourceGroups', {'name': 'G1'}))['verified']
    assert run(fm.update_factory_modeling_object(
        'ResourceGroups', ID, 'G1', {'description': 'new'},
    ))['verified']
    assert run(fm.delete_factory_modeling_object('ResourceGroups', ID, 'G1'))['verified']
    path = f'/api/ResourceGroups/{ID}'
    assert [call.args for call in http.call_args_list] == [
        ('POST', '/api/ResourceGroups'), ('PUT', path), ('DELETE', path), ('GET', path),
    ]
    assert http.call_args_list[1].kwargs['body'] == {'description': 'new'}


def test_live_contract_and_safe_failures(monkeypatch):
    declared = {
        'paths': {'/api/Factories': {'post': {'requestBody': {'content': {
            'application/json': {'schema': {'$ref': '#/components/schemas/FactoryEntity'}},
        }}}}},
        'components': {'schemas': {'FactoryEntity': {
            'type': 'object', 'properties': {'name': {'type': 'string'}}, 'required': ['name'],
        }}},
    }
    http = AsyncMock(side_effect=[json.dumps(declared), '❌ HTTP 503 Error'])
    reads = AsyncMock(return_value='{"value":[]}')
    monkeypatch.setattr(fm, 'request', http)
    monkeypatch.setattr(process_context, 'request', reads)
    result = run(fm.create_factory_modeling_object('Factories', {'name': 'F1'}))
    assert not result['verified']
    assert [call.args for call in http.call_args_list] == [
        ('GET', '/swagger/Factories/swagger.json'), ('POST', '/api/Factories'),
    ]
    assert reads.await_count == 1

    http.reset_mock(side_effect=True)
    http.return_value = '{}'
    result = run(fm.delete_factory_modeling_object('Factories', ID, 'F1'))
    assert result['submission_state'] == 'not_submitted'
    http.assert_awaited_once()

    http.reset_mock()
    result = run(fm.create_factory_modeling_object('ResourceGroups', {'name': 'G1', 'instanceID': ID}))
    assert result['submission_state'] == 'not_submitted'
    http.assert_not_awaited()


RES_SWAGGER = {
    'paths': {
        '/api/Resources': {'post': {'requestBody': {'content': {'application/json': {'schema': {'$ref': '#/components/schemas/ResourceEntity'}}}}}},
        '/api/Resources/{key}': {'put': {'requestBody': {'content': {'application/json': {'schema': {'$ref': '#/components/schemas/ResourceEntity'}}}}}},
    },
    'components': {'schemas': {
        'ResourceEntity': {
            'type': 'object',
            'properties': {
                'name': {'type': 'string'},
                'factory': {'$ref': '#/components/schemas/NamedObjectRef'},
                'parentResource': {'$ref': '#/components/schemas/NamedObjectRef'},
                'factoryLevel': {'type': 'integer'},
                'factoryLevelIndex': {'type': 'integer'},
                'description': {'type': 'string'},
            },
            'required': ['name'],
        },
        'NamedObjectRef': {'type': 'object', 'properties': {'name': {'type': 'string'}}},
    }},
}


def test_factory_hierarchy_create_rules(monkeypatch):
    names = {'list_factory_hierarchy', 'create_factory_hierarchy_node', 'update_factory_hierarchy_node'}
    tools = run(load_tool_group('resource', include_writes=True))['tools']
    assert names <= set(tools)
    assert all(get_tool_func(n) is getattr(fm, n) for n in names)
    assert TOOL_POLICIES['list_factory_hierarchy'].effect == 'read'
    assert TOOL_POLICIES['create_factory_hierarchy_node'].always_confirm
    assert TOOL_POLICIES['update_factory_hierarchy_node'].always_confirm

    # Area: requires factory_name and forbids parent_name
    bad_area_no_fac = run(fm.create_factory_hierarchy_node('A1', 'Area'))
    assert bad_area_no_fac['submission_state'] == 'not_submitted' and 'factory_name' in bad_area_no_fac['error']
    bad_area_parent = run(fm.create_factory_hierarchy_node('A1', 'Area', 'SH01', parent_name='P1'))
    assert bad_area_parent['submission_state'] == 'not_submitted' and 'Area' in bad_area_parent['error']

    # Valid Area create sets factory and omits parentResource
    created_area = {
        'InstanceID': ID, 'Name': 'SH01-AREA-ASSY', 'Factory': {'Name': 'SH01'},
        'FactoryLevel': 1, 'Description': '装配车间',
    }
    http = AsyncMock(side_effect=[json.dumps(RES_SWAGGER), '✅ POST succeeded (HTTP 200, empty body).'])
    reads = AsyncMock(side_effect=map(json.dumps, [
        {'value': [{'InstanceID': ID, 'Name': 'SH01'}]},
        {'value': []},
        {'value': [created_area]},
        created_area,
    ]))
    monkeypatch.setattr(fm, 'request', http)
    monkeypatch.setattr(process_context, 'request', reads)
    ok_area = run(fm.create_factory_hierarchy_node('SH01-AREA-ASSY', 'Area', 'SH01', description='装配车间'))
    assert ok_area['verified'] and ok_area['factory_level'] == 1 and ok_area['hierarchy_level'] == 'Area'
    assert http.call_args_list[1].kwargs['body'] == {
        'name': 'SH01-AREA-ASSY', 'factory': {'name': 'SH01'}, 'factoryLevel': 1, 'description': '装配车间',
    }

    # Cell: requires Area(1) parent; validates optional factory_name against ResolvedFactory/Factory; omits factory
    bad_cell_no_parent = run(fm.create_factory_hierarchy_node('C1', 'Cell', 'SH01'))
    assert bad_cell_no_parent['submission_state'] == 'not_submitted' and 'Cell' in bad_cell_no_parent['error']

    cell_id = '00000000000000c1'
    area_id = '00000000000000a1'
    not_area_reads = AsyncMock(side_effect=map(json.dumps, [
        {'value': [{'InstanceID': cell_id, 'Name': 'C-EXIST'}]},
        {'InstanceID': cell_id, 'Name': 'C-EXIST', 'FactoryLevel': 2, 'ResolvedFactory': {'Name': 'SH01'}},
    ]))
    monkeypatch.setattr(process_context, 'request', not_area_reads)
    bad_cell_parent_lvl = run(fm.create_factory_hierarchy_node('C1', 'Cell', parent_name='C-EXIST'))
    assert bad_cell_parent_lvl['submission_state'] == 'not_submitted' and 'Area' in bad_cell_parent_lvl['error']

    mismatch_reads = AsyncMock(side_effect=map(json.dumps, [
        {'value': [{'InstanceID': area_id, 'Name': 'SH01-AREA-ASSY'}]},
        {'InstanceID': area_id, 'Name': 'SH01-AREA-ASSY', 'FactoryLevel': 1, 'Factory': {'Name': 'SH01'}},
    ]))
    monkeypatch.setattr(process_context, 'request', mismatch_reads)
    bad_cell_fac = run(fm.create_factory_hierarchy_node('C1', 'Cell', factory_name='SH02', parent_name='SH01-AREA-ASSY'))
    assert bad_cell_fac['submission_state'] == 'not_submitted' and 'SH01' in bad_cell_fac['error']

    created_cell = {
        'InstanceID': cell_id, 'Name': 'SH01-CELL-01', 'ParentResource': {'Name': 'SH01-AREA-ASSY'},
        'ResolvedFactory': {'Name': 'SH01'}, 'Factory': None, 'FactoryLevel': 2,
    }
    http_cell = AsyncMock(side_effect=[json.dumps(RES_SWAGGER), '✅ POST succeeded (HTTP 200, empty body).'])
    reads_cell = AsyncMock(side_effect=map(json.dumps, [
        {'value': [{'InstanceID': area_id, 'Name': 'SH01-AREA-ASSY'}]},
        {'InstanceID': area_id, 'Name': 'SH01-AREA-ASSY', 'FactoryLevel': 1, 'ResolvedFactory': {'Name': 'SH01'}},
        {'value': []},
        {'value': [created_cell]},
        created_cell,
    ]))
    monkeypatch.setattr(fm, 'request', http_cell)
    monkeypatch.setattr(process_context, 'request', reads_cell)
    ok_cell = run(fm.create_factory_hierarchy_node('SH01-CELL-01', 'Cell', parent_name='SH01-AREA-ASSY'))
    assert ok_cell['verified'] and ok_cell['factory_level'] == 2
    assert http_cell.call_args_list[1].kwargs['body'] == {
        'name': 'SH01-CELL-01', 'factoryLevel': 2, 'parentResource': {'name': 'SH01-AREA-ASSY'},
    }
    assert 'factory' not in http_cell.call_args_list[1].kwargs['body']

    # Equipment: requires Cell(2) parent (rejects missing parent & Area parent), omits factory
    bad_eq_no_parent = run(fm.create_factory_hierarchy_node('EQ-01', 'Equipment'))
    assert bad_eq_no_parent['submission_state'] == 'not_submitted' and 'Equipment' in bad_eq_no_parent['error']

    area_parent_reads = AsyncMock(side_effect=map(json.dumps, [
        {'value': [{'InstanceID': area_id, 'Name': 'SH01-AREA-ASSY'}]},
        {'InstanceID': area_id, 'Name': 'SH01-AREA-ASSY', 'FactoryLevel': 1, 'Factory': {'Name': 'SH01'}},
    ]))
    monkeypatch.setattr(process_context, 'request', area_parent_reads)
    bad_eq_area_parent = run(fm.create_factory_hierarchy_node('EQ-01', 'Equipment', parent_name='SH01-AREA-ASSY'))
    assert bad_eq_area_parent['submission_state'] == 'not_submitted' and 'Cell' in bad_eq_area_parent['error']

    eq_id = '00000000000000e1'
    created_eq = {
        'InstanceID': eq_id, 'Name': 'SH01-EQ-01', 'ParentResource': {'Name': 'SH01-CELL-01'},
        'ResolvedFactory': {'Name': 'SH01'}, 'Factory': None, 'FactoryLevel': 3,
    }
    http_eq = AsyncMock(side_effect=[json.dumps(RES_SWAGGER), '✅ POST succeeded (HTTP 200, empty body).'])
    reads_eq = AsyncMock(side_effect=map(json.dumps, [
        {'value': [{'InstanceID': cell_id, 'Name': 'SH01-CELL-01'}]},
        {'InstanceID': cell_id, 'Name': 'SH01-CELL-01', 'FactoryLevel': 2, 'ResolvedFactory': {'Name': 'SH01'}},
        {'value': []},
        {'value': [created_eq]},
        created_eq,
    ]))
    monkeypatch.setattr(fm, 'request', http_eq)
    monkeypatch.setattr(process_context, 'request', reads_eq)
    ok_eq = run(fm.create_factory_hierarchy_node('SH01-EQ-01', 'Equipment', factory_name='SH01', parent_name='SH01-CELL-01'))
    assert ok_eq['verified'] and ok_eq['factory_level'] == 3
    assert http_eq.call_args_list[1].kwargs['body'] == {
        'name': 'SH01-EQ-01', 'factoryLevel': 3, 'parentResource': {'name': 'SH01-CELL-01'},
    }
    assert 'factory' not in http_eq.call_args_list[1].kwargs['body']


def test_factory_hierarchy_update_rules(monkeypatch):
    area_id = '00000000000000a1'
    cell_id = '00000000000000c1'
    eq_id = '00000000000000e1'

    # Converting an Area/resource with Factory set to Equipment under a Cell explicitly sets factory=None
    before_eq = {'InstanceID': eq_id, 'Name': 'EQ-01', 'Factory': {'Name': 'SH01'}, 'FactoryLevel': 1, 'ParentResource': None}
    after_eq = {'InstanceID': eq_id, 'Name': 'EQ-01', 'Factory': None, 'ResolvedFactory': {'Name': 'SH01'}, 'FactoryLevel': 3, 'ParentResource': {'Name': 'SH01-CELL-01'}}
    cell_parent = {'InstanceID': cell_id, 'Name': 'SH01-CELL-01', 'FactoryLevel': 2, 'ResolvedFactory': {'Name': 'SH01'}}

    http_upd_eq = AsyncMock(side_effect=[json.dumps(RES_SWAGGER), '✅ PUT succeeded (HTTP 200, empty body).'])
    reads_upd_eq = AsyncMock(side_effect=map(json.dumps, [
        before_eq,
        {'value': [{'InstanceID': cell_id, 'Name': 'SH01-CELL-01'}]},
        cell_parent,
        before_eq,
        after_eq,
    ]))
    monkeypatch.setattr(fm, 'request', http_upd_eq)
    monkeypatch.setattr(process_context, 'request', reads_upd_eq)
    ok_upd_eq = run(fm.update_factory_hierarchy_node(eq_id, 'EQ-01', level='Equipment', factory_name='SH01', parent_name='SH01-CELL-01'))
    assert ok_upd_eq['verified']
    assert http_upd_eq.call_args_list[1].kwargs['body'] == {
        'factoryLevel': 3, 'factory': None, 'parentResource': {'name': 'SH01-CELL-01'},
    }

    # Converting a Cell to Area clears parentResource=None and writes factory
    before_area = {'InstanceID': area_id, 'Name': 'A-01', 'Factory': None, 'ResolvedFactory': {'Name': 'SH01'}, 'FactoryLevel': 2, 'ParentResource': {'Name': 'OLD-AREA'}}
    after_area = {'InstanceID': area_id, 'Name': 'A-01', 'Factory': {'Name': 'SH01'}, 'FactoryLevel': 1, 'ParentResource': None}
    http_upd_area = AsyncMock(side_effect=[json.dumps(RES_SWAGGER), '✅ PUT succeeded (HTTP 200, empty body).'])
    reads_upd_area = AsyncMock(side_effect=map(json.dumps, [
        before_area,
        {'value': [{'InstanceID': ID, 'Name': 'SH01'}]},
        before_area,
        after_area,
    ]))
    monkeypatch.setattr(fm, 'request', http_upd_area)
    monkeypatch.setattr(process_context, 'request', reads_upd_area)
    ok_upd_area = run(fm.update_factory_hierarchy_node(area_id, 'A-01', level='Area', factory_name='SH01'))
    assert ok_upd_area['verified']
    assert http_upd_area.call_args_list[1].kwargs['body'] == {
        'factoryLevel': 1, 'parentResource': None, 'factory': {'name': 'SH01'},
    }

    # Updating Equipment with Area(1) parent or mismatched factory fails before PUT
    bad_parent_reads = AsyncMock(side_effect=map(json.dumps, [
        before_eq,
        {'value': [{'InstanceID': area_id, 'Name': 'SH01-AREA-ASSY'}]},
        {'InstanceID': area_id, 'Name': 'SH01-AREA-ASSY', 'FactoryLevel': 1, 'Factory': {'Name': 'SH01'}},
    ]))
    monkeypatch.setattr(process_context, 'request', bad_parent_reads)
    bad_upd = run(fm.update_factory_hierarchy_node(eq_id, 'EQ-01', level='Equipment', parent_name='SH01-AREA-ASSY'))
    assert bad_upd['submission_state'] == 'not_submitted' and 'Cell' in bad_upd['error']


def test_list_factory_hierarchy_resolves_without_resource_filter(monkeypatch):
    ent_id = '0000000000000001'
    fac_id = '0000000000000002'
    area_id = '00000000000000a1'
    cell_id = '00000000000000c1'
    eq_id = '00000000000000e1'
    plain_id = '00000000000000f1'

    calls = []

    async def fake_read(method, path, *, params=None, **kwargs):
        calls.append((method, path, params))
        if path == '/api/Enterprises':
            return json.dumps({'value': [{'InstanceID': ent_id, 'Name': 'RB'}]})
        if path == '/api/Factories':
            return json.dumps({'value': [{'InstanceID': fac_id, 'Name': 'SH01', 'Enterprise': None}]})
        if path == f'/api/Factories/{fac_id}':
            return json.dumps({'InstanceID': fac_id, 'Name': 'SH01', 'Enterprise': {'Name': 'RB'}})
        if path == '/api/Resources':
            return json.dumps({'value': [
                {'InstanceID': area_id, 'Name': 'SH01-AREA-01'},
                {'InstanceID': cell_id, 'Name': 'SH01-CELL-01'},
                {'InstanceID': eq_id, 'Name': 'SH01-EQ-01'},
                {'InstanceID': plain_id, 'Name': 'PLAIN-RES'},
            ]})
        details = {
            f'/api/Resources/{area_id}': {
                'InstanceID': area_id, 'Name': 'SH01-AREA-01', 'FactoryLevel': 1,
                'Factory': {'Name': 'SH01'}, 'ResolvedFactory': {'Name': 'SH01'}, 'ParentResource': None,
            },
            f'/api/Resources/{cell_id}': {
                'InstanceID': cell_id, 'Name': 'SH01-CELL-01', 'FactoryLevel': 2,
                'Factory': None, 'ResolvedFactory': {'Name': 'SH01'}, 'ParentResource': {'Name': 'SH01-AREA-01'},
            },
            f'/api/Resources/{eq_id}': {
                'InstanceID': eq_id, 'Name': 'SH01-EQ-01', 'FactoryLevel': 3,
                'Factory': None, 'ResolvedFactory': {'Name': 'SH01'}, 'ParentResource': {'Name': 'SH01-CELL-01'},
            },
            f'/api/Resources/{plain_id}': {
                'InstanceID': plain_id, 'Name': 'PLAIN-RES', 'FactoryLevel': None,
                'Factory': None, 'ResolvedFactory': None, 'ParentResource': None,
            },
        }
        return json.dumps(details[path])

    monkeypatch.setattr(process_context, 'request', fake_read)
    res = run(fm.list_factory_hierarchy(factory_name='SH01'))

    res_list_calls = [p for (_, path, p) in calls if path == '/api/Resources']
    assert len(res_list_calls) == 1
    assert '$filter' not in (res_list_calls[0] or {})
    assert [n['name'] for n in res['nodes']] == ['SH01-AREA-01', 'SH01-CELL-01', 'SH01-EQ-01']
    assert all(n['factory'] == 'SH01' for n in res['nodes'])
    tree_fac = res['tree'][0]['factories'][0]
    assert res['tree'][0]['name'] == 'RB' and tree_fac['name'] == 'SH01'
    area_node = tree_fac['children'][0]
    assert area_node['name'] == 'SH01-AREA-01' and area_node['children'][0]['name'] == 'SH01-CELL-01'
    assert area_node['children'][0]['children'][0]['name'] == 'SH01-EQ-01'


def test_resource_status_model_merges_expanded_details_and_verifies_write(monkeypatch):
    sm_id = '002081800000004d'
    sm_swagger = {
        'paths': {
            '/api/ResourceStatusModels': {
                'post': {'requestBody': {'content': {'application/json': {
                    'schema': {'$ref': '#/components/schemas/ResourceStatusModelEntity'},
                }}}},
            },
        },
        'components': {'schemas': {
            'ResourceStatusModelEntity': {
                'type': 'object',
                'required': ['name', 'initStatusCodes'],
                'properties': {
                    'name': {'type': 'string'},
                    'description': {'type': 'string'},
                    'initStatusCodes': {'$ref': '#/components/schemas/NamedObjectRef'},
                    'details': {'type': 'array', 'items': {'$ref': '#/components/schemas/StatusModelDetailChanges'}},
                },
            },
            'NamedObjectRef': {'type': 'object', 'properties': {'name': {'type': 'string'}}},
            'StatusModelDetailChanges': {
                'type': 'object',
                'required': ['status', 'toStatus'],
                'properties': {
                    'status': {'$ref': '#/components/schemas/NamedObjectRef'},
                    'toStatus': {'$ref': '#/components/schemas/NamedObjectRef'},
                },
            },
        }},
    }
    base_obj = {
        'InstanceID': sm_id,
        'Name': 'SH01-SM01',
        'Description': 'SH01 状态模型',
        'InitStatusCodes': {'Name': 'SH01-SSG01', 'CDOTypeName': 'ResourceStatusCodeGroup'},
        'Details-Expanded': [],
        'ResourceStatusDiagram-Expanded': [],
    }
    expanded_obj = {
        'InstanceID': sm_id,
        'Name': 'SH01-SM01',
        'Description': None,
        'InitStatusCodes': None,
        'Details': [
            {'Status': {'Name': 'SH01-SS01'}, 'ToStatus': {'Name': 'SH01-SS02'}},
            {'Status': {'Name': 'SH01-SS02'}, 'ToStatus': {'Name': 'SH01-SS01'}},
        ],
        'ResourceStatusDiagram': [],
    }

    async def fake_read(method, path, params=None, **kwargs):
        if path == '/api/ResStatusCodeGroups/002081800000004e':
            return json.dumps({'InstanceID': '002081800000004e', 'Name': 'SH01-SSG01'})
        if path == '/api/ResStatusCodeGroups':
            return json.dumps({'value': [{'InstanceID': '002081800000004e', 'Name': 'SH01-SSG01'}]})
        if path == '/api/ResourceStatusModels':
            if fake_read.created:
                return json.dumps({'value': [{'InstanceID': sm_id, 'Name': 'SH01-SM01'}]})
            return json.dumps({'value': []})
        if path == f'/api/ResourceStatusModels/{sm_id}':
            if params and params.get('$expand') == 'Details,ResourceStatusDiagram':
                return json.dumps(expanded_obj)
            return json.dumps(base_obj)
        raise AssertionError(f'Unexpected read: {method} {path} {params}')

    fake_read.created = False

    async def fake_http(method, path, **kwargs):
        if path == '/swagger/ResourceStatusModels/swagger.json':
            return json.dumps(sm_swagger)
        if method == 'POST' and path == '/api/ResourceStatusModels':
            fake_read.created = True
            return '✅ POST succeeded (HTTP 200, empty body).'
        raise AssertionError(f'Unexpected write: {method} {path}')

    monkeypatch.setattr(fm, 'request', fake_http)
    monkeypatch.setattr(process_context, 'request', fake_read)

    created = run(fm.create_factory_modeling_object('ResourceStatusModels', {
        'name': 'SH01-SM01',
        'description': 'SH01 状态模型',
        'initStatusCodes': {'name': 'SH01-SSG01'},
        'details': [
            {'status': {'name': 'SH01-SS01'}, 'toStatus': {'name': 'SH01-SS02'}},
            {'status': {'name': 'SH01-SS02'}, 'toStatus': {'name': 'SH01-SS01'}},
        ],
    }))
    assert created['verified'] is True

    fetched = run(fm.get_factory_modeling_object('ResourceStatusModels', name='SH01-SM01'))
    assert fetched['complete'] is True
    assert fetched['data']['InitStatusCodes']['Name'] == 'SH01-SSG01'
    assert fetched['data']['Description'] == 'SH01 状态模型'
    assert len(fetched['data']['Details']) == 2
    assert fetched['data']['Details'][0]['ToStatus']['Name'] == 'SH01-SS02'
