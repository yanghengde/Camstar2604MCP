"""Factory master-data tools using named Modeling entity sets and their Swagger contracts."""
import json
from pathlib import Path
import re
from typing import Literal, get_args
from urllib.parse import quote

from core.http_client import request
from core.modeling_requirements import supplied, write_requirements
from core.modeling_payload import normalize_modeling_payload
from tools import mcp
from tools.modeling_details import _has_next_link, raw_json
from tools.process_context import ReadContext
from tools.resources import _list_configuration, reference


FactoryEntity = Literal[
    'Enterprises', 'Factories', 'WorkCenters', 'Organizations', 'PhysicalLocations',
    'MfgCalendars', 'Shifts', 'ResourceGroups', 'ResourceTypes', 'ResourceFamilies',
    'ResourceStatusModels', 'ResourceStatusCodes', 'ResStatusCodeGroups',
    'ResourceStatusReasons', 'ResStatusReasonGroups', 'ResourceLayouts',
]
FactoryHierarchyLevel = Literal['Area', 'Cell', 'Equipment']
FACTORY_LEVEL_MAP = {'Area': 1, 'Cell': 2, 'Equipment': 3}
FACTORY_LEVEL_NAMES = {1: 'Area', 2: 'Cell', 3: 'Equipment'}
ContractOperation = Literal['create', 'update', 'delete', 'count', 'selection_values']
OPERATIONS = {
    'create': ('POST', ''),
    'update': ('PUT', '/{key}'),
    'delete': ('DELETE', '/{key}'),
    'count': ('GET', '/$count'),
    'selection_values': ('POST', '/RequestSelectionValues'),
}
RESOURCE_GROUP_SWAGGER = (
    Path(__file__).resolve().parents[1] / 'Swagger' / 'extensions' / 'Modeling-ResourceGroups.json'
)
INSTANCE_ID = re.compile(r'[0-9a-fA-F]{16}')
DETAIL_EXPAND_PROPERTIES = {
    'ResourceStatusModels': ('Details', 'ResourceStatusDiagram'),
}


async def _resolve_with_subentities(entity, ref):
    expand_props = DETAIL_EXPAND_PROPERTIES.get(entity)
    ctx = ReadContext(3 if expand_props else 2)
    data = await ctx.resolve(entity, ref, revisioned=False)
    if expand_props and data.get('InstanceID'):
        expanded = await ctx.get(
            entity,
            data['InstanceID'],
            params={'$expand': ','.join(expand_props)},
        )
        merged = dict(data)
        for prop in expand_props:
            if prop in expanded and expanded[prop] is not None:
                merged[prop] = expanded[prop]
            next_key = f'{prop}@odata.nextLink'
            if next_key in expanded:
                merged[next_key] = expanded[next_key]
        if '@odata.nextLink' in expanded:
            merged['@odata.nextLink'] = expanded['@odata.nextLink']
        return merged
    return data


def _entity_path(entity, *, allow_internal=False):
    if not allow_internal and entity not in get_args(FactoryEntity):
        raise ValueError('实体不在工厂建模工具支持范围内。')
    return f'/api/{entity}'


def _check_instance_id(instance_id):
    if not isinstance(instance_id, str) or not INSTANCE_ID.fullmatch(instance_id):
        raise ValueError('请使用查询取得的实际 16 位 InstanceID。')


async def _contract(entity, operation, *, allow_internal=False):
    base = _entity_path(entity, allow_internal=allow_internal)
    method, suffix = OPERATIONS[operation]
    path = base + suffix
    if entity == 'ResourceGroups':
        raw = RESOURCE_GROUP_SWAGGER.read_text(encoding='utf-8')
        source = 'bundled'
    else:
        raw = await request('GET', f'/swagger/{entity}/swagger.json', response_formatter=raw_json)
        source = 'live'
    try:
        doc = json.loads(raw)
        endpoint = doc['paths'][path][method.lower()]
        if not isinstance(endpoint, dict):
            raise TypeError
    except (ValueError, KeyError, TypeError):
        raise ValueError(f'{entity} 的 Swagger 无法确认 {method} {path}。') from None
    return method, path, endpoint, doc.get('components', {}).get('schemas', {}), source


def _body_schema(endpoint, schemas):
    try:
        schema = endpoint['requestBody']['content']['application/json']['schema']
        if '$ref' in schema:
            ref = schema['$ref']
            if not ref.startswith('#/components/schemas/'):
                raise KeyError(ref)
            schema = schemas[ref.rsplit('/', 1)[1]]
        if schema.get('type') != 'object' or not isinstance(schema.get('properties'), dict):
            raise TypeError
    except (KeyError, TypeError, AttributeError):
        raise ValueError('Swagger 未提供可校验的 JSON 写入对象。') from None
    return schema


def _payload(entity, fields, endpoint, schemas, *, create=False):
    schema = _body_schema(endpoint, schemas)
    changes = normalize_modeling_payload(entity, fields, schema, schemas, strict=True)
    if create:
        required = set(schema.get('required', ()))
        missing = required - supplied(changes)
        if missing:
            raise ValueError('缺少创建必填字段 ' + ', '.join(sorted(missing)))
        if entity == 'ResourceStatusCodes' and changes.get('availability') not in (1, 2):
            raise ValueError('availability 须为 1（可用）或 2（不可用）。')
        if not any(key.casefold() == 'name' for key in changes):
            raise ValueError('创建须提供 name。')
    return changes


def _error(exc):
    return raw_json({'error': str(exc)})


@mcp.tool
async def list_factory_modeling_objects(
    entity: FactoryEntity, name: str = '', offset: int = 0, limit: int = 20,
) -> str:
    """查询工厂、企业、工作中心、组织、位置、日历、班次及资源分类等 Modeling 主数据。name 为精确筛选。"""
    try:
        _entity_path(entity)
    except ValueError as exc:
        return _error(exc)
    return await _list_configuration(entity, 'rows', name, offset, limit)


@mcp.tool
async def get_factory_modeling_object(
    entity: FactoryEntity, name: str = '', instance_id: str | None = None,
    view: Literal['details', 'shift_window', 'where_used', 'change_package_impact', 'full', 'related', 'deep'] = 'details',
    shift_start: str = '', shift_end: str = '',
) -> str:
    """只读工厂建模详情。change_package_impact 统计变更包明细与锁记录。where_used 按字段统计直接引用行，资源组反查用 get_resource_group_details。MfgCalendars 的 shift_window 视图需要同一 UTC 偏移的 ISO 时间 shift_start、shift_end，按开始时间左闭右开筛选，另列跨界排班、重叠和关联工厂。"""
    if view in ("full", "related", "deep"):
        from tools.detail_views import read_view
        return await read_view(get_factory_modeling_object, locals())
    try:
        _entity_path(entity)
        if instance_id is not None:
            _check_instance_id(instance_id)
        if view == 'change_package_impact':
            from tools import catalog_write_checks
            if shift_start or shift_end:
                raise ValueError('变更包预查不接受班次窗口。')
            return raw_json(await catalog_write_checks.package_impact(
                entity, lambda: get_factory_modeling_object(entity, name, instance_id)))
        if view == 'where_used':
            from tools import modeling_usage
            if entity not in modeling_usage.FACTORY:
                raise ValueError('资源组反查使用 get_resource_group_details(view="where_used")。')
            if shift_start or shift_end:
                raise ValueError('反查不接受班次窗口。')
            return raw_json(await modeling_usage.inspect(entity, name, instance_id))
        if view == 'shift_window' and entity == 'MfgCalendars':
            from tools.calendar_window import inspect_window
            return raw_json(await inspect_window(reference(name, instance_id), shift_start, shift_end))
        if view != 'details' or shift_start or shift_end:
            raise ValueError('班次窗口参数仅用于 MfgCalendars 的 shift_window 视图。')
        data = await _resolve_with_subentities(entity, reference(name, instance_id))
        return raw_json({'source': f'Modeling/{entity}', 'data': data, 'complete': not _has_next_link(data)})
    except ValueError as exc:
        return _error(exc)


@mcp.tool
async def get_factory_modeling_contract(
    entity: FactoryEntity, operation: ContractOperation = 'create', schema_name: str = '',
) -> str:
    """查询实体操作的 Swagger 路径及请求字段。schema_name 可查看字段所引用的本地组件 schema。"""
    try:
        method, path, endpoint, schemas, source = await _contract(entity, operation)
        result = {'method': method, 'path': path, 'source': source, 'parameters': endpoint.get('parameters', [])}
        if schema_name:
            if schema_name not in schemas:
                raise ValueError('契约中找不到该组件 schema。')
            result['schema'] = schemas[schema_name]
        elif 'requestBody' in endpoint:
            result['schema'] = _body_schema(endpoint, schemas)
            if operation == 'create' and entity in ('ResourceStatusCodes', 'ResourceStatusModels'):
                result['write_requirements'] = write_requirements(result['schema'], schemas, operation, factory=True)
        return raw_json(result)
    except (ValueError, OSError) as exc:
        return _error(exc)


@mcp.tool
async def count_factory_modeling_objects(entity: FactoryEntity) -> str:
    """通过 Modeling 的 $count 读取实体总数。"""
    try:
        method, path, _, _, _ = await _contract(entity, 'count')
        return await request(method, path, response_formatter=raw_json)
    except (ValueError, OSError) as exc:
        return _error(exc)


@mcp.tool
async def request_factory_modeling_selection_values(
    entity: FactoryEntity, selection_values_expression: str | None = None, fields: dict | None = None,
) -> str:
    """查询 Modeling 原生选择值。fields 为可选表单上下文；未传且契约声明请求体时默认发送 {}，按该实体的选择值契约校验。"""
    try:
        method, path, endpoint, schemas, _ = await _contract(entity, 'selection_values')
        if fields is not None:
            body = _payload(entity, fields, endpoint, schemas)
        elif 'requestBody' in endpoint:
            body = {}
        else:
            body = None
        params = None
        if selection_values_expression is not None:
            if not any(p.get('in') == 'query' and p.get('name') == 'selectionValuesExpression'
                       for p in endpoint.get('parameters', [])):
                raise ValueError('当前契约未声明 selectionValuesExpression 参数。')
            params = {'selectionValuesExpression': selection_values_expression}
        return await request(method, path, params=params, body=body, response_formatter=raw_json)
    except (ValueError, KeyError, TypeError, OSError) as exc:
        return _error(exc)


async def _find_by_name(entity, name):
    data = await ReadContext(1).get(entity, params={
        '$filter': "Name eq '" + name.replace("'", "''") + "'", '$top': 2,
    })
    rows = data.get('value')
    if _has_next_link(data) or not isinstance(rows, list) or any(
        not isinstance(row, dict) or row.get('Name') != name for row in rows
    ):
        raise ValueError('同名检查的返回结果无法核实。')
    return rows


def _matches_fields(actual, requested):
    if isinstance(requested, dict):
        if not isinstance(actual, dict):
            return False
        lookup = {key.casefold(): value for key, value in actual.items()}
        return all(key.casefold() in lookup and _matches_fields(lookup[key.casefold()], value)
                   for key, value in requested.items())
    if isinstance(requested, list):
        return (isinstance(actual, list) and len(actual) == len(requested)
                and all(_matches_fields(a, b) for a, b in zip(actual, requested)))
    return type(actual) is type(requested) and actual == requested


async def _verify_write(entity, operation, instance_id, name, body):
    if operation == 'delete':
        raw = await request('GET', f'/api/{entity}/{instance_id}', response_formatter=raw_json)
        return instance_id, raw.startswith('❌ HTTP 404 Error\n')
    if operation == 'create':
        rows = await _find_by_name(entity, name)
        if len(rows) != 1:
            return instance_id, False
        instance_id = rows[0].get('InstanceID')
        _check_instance_id(instance_id)
    current = await _resolve_with_subentities(entity, {'InstanceID': instance_id, 'Name': name})
    return instance_id, not _has_next_link(current) and _matches_fields(current, body)


async def _write(entity, operation, fields=None, instance_id=None, expected_name=None, *, allow_internal=False):
    try:
        method, path, endpoint, schemas, _ = await _contract(entity, operation, allow_internal=allow_internal)
        body = None
        if operation != 'delete':
            if not isinstance(fields, dict) or not fields:
                raise ValueError('请提供明确的写入字段。')
            body = _payload(entity, fields, endpoint, schemas, create=operation == 'create')
        if entity == 'ResourceStatusModels' and operation == 'create' and body.get('initStatusCodes') is not None:
            from tools.catalog_modeling import _resolve_catalog_reference
            await _resolve_catalog_reference(ReadContext(), 'ResStatusCodeGroups', body['initStatusCodes'])
        names = [value for key, value in (body or {}).items() if key.casefold() == 'name']
        new_name = names[0] if names else None
        if names and (not isinstance(new_name, str) or not new_name.strip()
                      or new_name != new_name.strip() or '\x00' in new_name):
            raise ValueError('name 须为非空字符串，且首尾不能包含空白字符。')
        if operation != 'create':
            _check_instance_id(instance_id)
            if not expected_name or not expected_name.strip():
                raise ValueError('请提供用于核验目标的当前名称 expected_name。')
            before = await ReadContext(1).resolve(
                entity, {'InstanceID': instance_id, 'Name': expected_name}, revisioned=False,
            )
            if before.get('IsFrozen') is True or before.get('InstanceLocked') is True:
                raise ValueError('对象已冻结或锁定。')
            path = path.replace('{key}', quote(instance_id, safe=''))
        if new_name is not None and new_name != expected_name and await _find_by_name(entity, new_name):
            raise ValueError('目标名称已存在。')
    except (ValueError, KeyError, TypeError, OSError) as exc:
        return raw_json({'submission_state': 'not_submitted', 'error': str(exc)})

    response = await request(method, path, body=body, response_formatter=raw_json)
    result = {
        'method': method, 'entity': entity, 'instance_id': instance_id,
        'name': new_name or expected_name, 'write_response': response, 'verified': False,
    }
    try:
        decoded = json.loads(response)
    except (ValueError, TypeError):
        decoded = None
    acknowledged = response.startswith('✅') or (
        isinstance(decoded, dict) and not (decoded.get('error') or decoded.get('ErrorCode'))
    )
    result['submission_state'] = 'acknowledged' if acknowledged else 'unconfirmed'
    if acknowledged:
        try:
            result['instance_id'], result['verified'] = await _verify_write(
                entity, operation, instance_id, result['name'], body,
            )
        except ValueError as exc:
            result['verification_error'] = str(exc)
    if not result['verified']:
        result['message'] = '写入结果尚未回读核实。请先查询当前状态再决定是否需要另行提交。'
    return raw_json(result)


@mcp.tool
async def create_factory_modeling_object(entity: FactoryEntity, fields: dict) -> str:
    """按 Swagger 契约新建工厂建模主数据。fields 需包含 name 及该实体必填字段。"""
    return await _write(entity, 'create', fields=fields)


@mcp.tool
async def update_factory_modeling_object(
    entity: FactoryEntity, instance_id: str, expected_name: str, fields: dict,
) -> str:
    """按实际 InstanceID 和当前名称核对目标后更新主数据。fields 只传明确要改的字段。"""
    return await _write(entity, 'update', fields=fields, instance_id=instance_id, expected_name=expected_name)


@mcp.tool
async def delete_factory_modeling_object(entity: FactoryEntity, instance_id: str, expected_name: str) -> str:
    """删除指定的工厂建模主数据。使用列表或详情返回的 InstanceID 和当前名称核对目标。"""
    return await _write(entity, 'delete', instance_id=instance_id, expected_name=expected_name)


async def _resolve_unique(entity: str, name: str) -> dict:
    rows = await _find_by_name(entity, name)
    if len(rows) != 1:
        raise ValueError(f'{entity} 中未找到唯一名称「{name}」（匹配 {len(rows)} 条）。')
    return rows[0]


def _ref_name(val) -> str:
    if isinstance(val, dict):
        return str(val.get('Name') or val.get('name') or '').strip()
    return str(val or '').strip()


def _node_factory_name(obj: dict | None) -> str:
    if not isinstance(obj, dict):
        return ''
    return _ref_name(obj.get('ResolvedFactory')) or _ref_name(obj.get('Factory'))


async def _resolve_resource_detail(name: str) -> dict:
    """Resolve full Resource fields (FactoryLevel, Factory, ResolvedFactory, ParentResource)."""
    return await ReadContext(2).resolve('Resources', {'Name': name}, revisioned=False)


def _validate_hierarchy_parent(level: FactoryHierarchyLevel, parent_obj: dict | None, parent_name: str) -> None:
    if level == 'Area':
        if parent_name:
            raise ValueError('Area（Level=1）直接挂载在 Factory 下，不能指定 parent_name。')
        return
    if level == 'Cell':
        if not parent_name:
            raise ValueError('Cell（Level=2）必须指定所属上级 Area 的 parent_name。')
        if not isinstance(parent_obj, dict) or parent_obj.get('FactoryLevel') != 1:
            raise ValueError('Cell（Level=2）的上级节点必须是 Area（FactoryLevel=1）。')
        return
    if level == 'Equipment':
        if not parent_name:
            raise ValueError('Equipment（Level=3）必须指定所属上级 Cell 的 parent_name。')
        if not isinstance(parent_obj, dict) or parent_obj.get('FactoryLevel') != 2:
            raise ValueError('Equipment（Level=3）的上级节点必须是 Cell（FactoryLevel=2）。')


@mcp.tool
async def list_factory_hierarchy(enterprise_name: str = '', factory_name: str = '', limit: int = 200) -> str:
    """查询 Opcenter 原生工厂层级树（Enterprise -> Factory -> Area[1] -> Cell[2] -> Equipment[3]）。"""
    try:
        cap = max(1, min(int(limit or 200), 500))
        ctx = ReadContext(max(60, cap * 2 + 60))
        ent_params = {'$top': cap, '$select': 'InstanceID,Name,Description'}
        if enterprise_name.strip():
            ent_params['$filter'] = "Name eq '" + enterprise_name.strip().replace("'", "''") + "'"
        fac_params = {'$top': cap, '$select': 'InstanceID,Name,Description,Enterprise,MfgCalendar,Organization,FactoryLevelIndex'}
        if factory_name.strip():
            fac_params['$filter'] = "Name eq '" + factory_name.strip().replace("'", "''") + "'"
        # Camstar OData collection queries miss inherited ResolvedFactory and leave nav refs null.
        res_params = {'$top': cap, '$select': 'InstanceID,Name'}

        ent_data = await ctx.get('Enterprises', params=ent_params)
        fac_data = await ctx.get('Factories', params=fac_params)
        res_data = await ctx.get('Resources', params=res_params)

        enterprises = ent_data.get('value') or []
        raw_factories = fac_data.get('value') or []
        factories: list[dict] = []
        for f in raw_factories:
            if f.get('InstanceID'):
                try:
                    factories.append(
                        await ctx.resolve('Factories', {'InstanceID': f['InstanceID'], 'Name': f.get('Name', '')}, revisioned=False),
                    )
                    continue
                except ValueError:
                    pass
            factories.append(f)
        if enterprise_name.strip() and not factory_name.strip():
            ent_target = enterprise_name.strip()
            factories = [f for f in factories if _ref_name(f.get('Enterprise')) == ent_target]
        allowed_factories = {str(f.get('Name') or '').strip() for f in factories if str(f.get('Name') or '').strip()}

        raw_nodes_list = res_data.get('value') or []
        resolved_resources: list[dict] = []
        for n in raw_nodes_list:
            if n.get('InstanceID'):
                try:
                    resolved_resources.append(
                        await ctx.resolve('Resources', {'InstanceID': n['InstanceID'], 'Name': n.get('Name', '')}, revisioned=False),
                    )
                    continue
                except ValueError:
                    pass
            resolved_resources.append(n)

        hierarchy_resources = [n for n in resolved_resources if n.get('FactoryLevel') in FACTORY_LEVEL_NAMES]

        nodes_by_name: dict[str, dict] = {}
        nodes: list[dict] = []
        for n in hierarchy_resources:
            lvl = n.get('FactoryLevel')
            item = {
                'instance_id': n.get('InstanceID') or '',
                'name': n.get('Name') or '',
                'description': n.get('Description') or '',
                'factory': _node_factory_name(n),
                'parent': _ref_name(n.get('ParentResource')),
                'factory_level': lvl,
                'level_name': FACTORY_LEVEL_NAMES.get(lvl, str(lvl)),
                'factory_level_index': n.get('FactoryLevelIndex'),
                'children': [],
            }
            if item['name']:
                nodes_by_name[item['name']] = item
            nodes.append(item)

        # Inherit factory by walking parent chain if a node's ResolvedFactory/Factory was empty.
        for item in nodes:
            if item['factory']:
                continue
            cur = item
            seen: set[str] = set()
            while cur['parent'] and cur['parent'] in nodes_by_name and cur['parent'] not in seen:
                seen.add(cur['name'])
                cur = nodes_by_name[cur['parent']]
                if cur['factory']:
                    item['factory'] = cur['factory']
                    break

        if enterprise_name.strip() or factory_name.strip():
            nodes = [n for n in nodes if n['factory'] in allowed_factories]
            nodes_by_name = {n['name']: n for n in nodes if n['name']}

        roots_by_factory: dict[str, list[dict]] = {}
        for item in nodes:
            pname = item['parent']
            if pname and pname in nodes_by_name:
                nodes_by_name[pname]['children'].append(item)
            else:
                roots_by_factory.setdefault(item['factory'], []).append(item)

        fac_by_ent: dict[str, list[dict]] = {}
        for f in factories:
            fname = str(f.get('Name') or '').strip()
            ent_ref = _ref_name(f.get('Enterprise')) or '(Unassigned)'
            fac_by_ent.setdefault(ent_ref, []).append({
                'instance_id': f.get('InstanceID') or '',
                'name': fname,
                'mfg_calendar': _ref_name(f.get('MfgCalendar')),
                'organization': _ref_name(f.get('Organization')),
                'children': roots_by_factory.get(fname, []),
            })

        tree = [
            {
                'instance_id': e.get('InstanceID') or '',
                'name': e.get('Name') or '',
                'factories': fac_by_ent.get(str(e.get('Name') or '').strip(), []),
            }
            for e in enterprises
        ]
        complete = not (_has_next_link(ent_data) or _has_next_link(fac_data) or _has_next_link(res_data))
        return raw_json({
            'source': 'Modeling/FactoryHierarchy',
            'level_enum': FACTORY_LEVEL_MAP,
            'enterprises': enterprises,
            'factories': factories,
            'nodes': [{k: v for k, v in n.items() if k != 'children'} for n in nodes],
            'tree': tree,
            'complete': complete,
        })
    except (ValueError, KeyError, TypeError, OSError) as exc:
        return _error(exc)


@mcp.tool
async def create_factory_hierarchy_node(
    name: str,
    level: FactoryHierarchyLevel,
    factory_name: str = '',
    parent_name: str = '',
    level_index: int | None = None,
    description: str = '',
    notes: str = '',
    resource_type_name: str = '',
    resource_family_name: str = '',
    status_model_name: str = '',
) -> str:
    """创建 Opcenter 原生工厂层级节点（Area[1] 必填 factory_name 直接挂 Factory；Cell[2] 挂 Area[1]、Equipment[3] 挂 Cell[2]，不写 factory 字段）。"""
    try:
        clean_name = (name or '').strip()
        if not clean_name:
            raise ValueError('节点名称 name 不能为空。')
        if level not in FACTORY_LEVEL_MAP:
            raise ValueError('level 仅支持 Area、Cell 或 Equipment。')
        clean_factory = (factory_name or '').strip()
        clean_parent = (parent_name or '').strip()

        fields: dict = {
            'name': clean_name,
            'factoryLevel': FACTORY_LEVEL_MAP[level],
        }
        if level == 'Area':
            _validate_hierarchy_parent(level, None, clean_parent)
            if not clean_factory:
                raise ValueError('Area（Level=1）必须指定所属工厂 factory_name。')
            await _resolve_unique('Factories', clean_factory)
            fields['factory'] = {'name': clean_factory}
        else:
            if not clean_parent:
                _validate_hierarchy_parent(level, None, clean_parent)
            parent_obj = await _resolve_resource_detail(clean_parent)
            _validate_hierarchy_parent(level, parent_obj, clean_parent)
            if clean_factory:
                parent_factory = _node_factory_name(parent_obj)
                if not parent_factory or parent_factory != clean_factory:
                    raise ValueError(
                        f'上级节点「{clean_parent}」所属工厂为「{parent_factory or "(未解析)"}」，与传入 factory_name「{clean_factory}」不一致。',
                    )
            fields['parentResource'] = {'name': clean_parent}

        if level_index is not None:
            fields['factoryLevelIndex'] = int(level_index)
        if description.strip():
            fields['description'] = description.strip()
        if notes.strip():
            fields['notes'] = notes.strip()
        if resource_type_name.strip():
            fields['resourceType'] = {'name': resource_type_name.strip()}
        if resource_family_name.strip():
            fields['resourceFamily'] = {'name': resource_family_name.strip()}
        if status_model_name.strip():
            fields['resourceStatusModel'] = {'name': status_model_name.strip()}
    except (ValueError, KeyError, TypeError, OSError) as exc:
        return raw_json({'submission_state': 'not_submitted', 'error': str(exc)})

    res = await _write('Resources', 'create', fields=fields, allow_internal=True)
    try:
        decoded = json.loads(res)
        decoded['hierarchy_level'] = level
        decoded['factory_level'] = FACTORY_LEVEL_MAP[level]
        return raw_json(decoded)
    except (ValueError, TypeError):
        return res


@mcp.tool
async def update_factory_hierarchy_node(
    instance_id: str,
    expected_name: str,
    level: FactoryHierarchyLevel | None = None,
    factory_name: str | None = None,
    parent_name: str | None = None,
    level_index: int | None = None,
    description: str | None = None,
    notes: str | None = None,
    resource_type_name: str | None = None,
    resource_family_name: str | None = None,
    status_model_name: str | None = None,
) -> str:
    """将已有节点或设备挂载/调整到 Factory Hierarchy（Area[1] 写 Factory 并清空 ParentResource；Cell[2]/Equipment[3] 校验上级并显式置 factory=null）。"""
    try:
        _check_instance_id(instance_id)
        if not expected_name or not expected_name.strip():
            raise ValueError('请提供目标当前名称 expected_name。')
        clean_expected = expected_name.strip()
        if level is not None and level not in FACTORY_LEVEL_MAP:
            raise ValueError('level 仅支持 Area、Cell 或 Equipment。')

        before = await ReadContext(1).resolve(
            'Resources', {'InstanceID': instance_id, 'Name': clean_expected}, revisioned=False,
        )
        target_level = level if level is not None else FACTORY_LEVEL_NAMES.get(before.get('FactoryLevel'))
        if target_level is None and (factory_name is not None or parent_name is not None):
            raise ValueError('目标资源尚未设置 FactoryLevel，更新归属工厂或上级节点时请同时指定 level（Area/Cell/Equipment）。')

        fields: dict = {}
        if level is not None:
            fields['factoryLevel'] = FACTORY_LEVEL_MAP[level]

        if target_level == 'Area':
            clean_par = (parent_name or '').strip() if parent_name is not None else ''
            if clean_par:
                _validate_hierarchy_parent('Area', None, clean_par)
            if before.get('ParentResource') is not None or (parent_name is not None and clean_par == ''):
                fields['parentResource'] = None
            if factory_name is not None:
                clean_fac = factory_name.strip()
                if not clean_fac:
                    raise ValueError('Area（Level=1）的 factory_name 不能为空字符串。')
                await _resolve_unique('Factories', clean_fac)
                fields['factory'] = {'name': clean_fac}
            elif not _ref_name(before.get('Factory')):
                raise ValueError('Area（Level=1）必须指定所属工厂 factory_name。')
        elif target_level in ('Cell', 'Equipment'):
            eff_parent = parent_name.strip() if parent_name is not None else _ref_name(before.get('ParentResource'))
            if not eff_parent:
                _validate_hierarchy_parent(target_level, None, eff_parent)
            if eff_parent == clean_expected:
                raise ValueError('上级节点 parent_name 不能指向当前节点自身。')
            parent_obj = await _resolve_resource_detail(eff_parent)
            _validate_hierarchy_parent(target_level, parent_obj, eff_parent)
            if factory_name is not None and factory_name.strip():
                clean_fac = factory_name.strip()
                parent_factory = _node_factory_name(parent_obj)
                if not parent_factory or parent_factory != clean_fac:
                    raise ValueError(
                        f'上级节点「{eff_parent}」所属工厂为「{parent_factory or "(未解析)"}」，与传入 factory_name「{clean_fac}」不一致。',
                    )
            if level in ('Cell', 'Equipment') or before.get('Factory') is not None or factory_name is not None:
                fields['factory'] = None
            if parent_name is not None:
                fields['parentResource'] = {'name': eff_parent}

        if level_index is not None:
            fields['factoryLevelIndex'] = int(level_index)
        if description is not None:
            fields['description'] = description.strip()
        if notes is not None:
            fields['notes'] = notes.strip()
        if resource_type_name is not None:
            fields['resourceType'] = {'name': resource_type_name.strip()} if resource_type_name.strip() else None
        if resource_family_name is not None:
            fields['resourceFamily'] = {'name': resource_family_name.strip()} if resource_family_name.strip() else None
        if status_model_name is not None:
            fields['resourceStatusModel'] = {'name': status_model_name.strip()} if status_model_name.strip() else None
        if not fields:
            raise ValueError('请至少提供一项要更新的层级或属性字段。')
    except (ValueError, KeyError, TypeError, OSError) as exc:
        return raw_json({'submission_state': 'not_submitted', 'error': str(exc)})

    return await _write(
        'Resources',
        'update',
        fields=fields,
        instance_id=instance_id,
        expected_name=clean_expected,
        allow_internal=True,
    )
