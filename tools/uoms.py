"""UOM master data, verified against the archived Modeling UOM Swagger."""
import json
import re
from typing import Literal
from urllib.parse import quote

from tools import mcp
from core.http_client import request
from core.modeling_payload import build_update_payload
from tools.modeling_details import raw_json, _has_next_link


DIRECT_UOM_REFERENCES = {
    'containers': ('Container', ('UOMId', 'UOM2Id')),
    'manufacturing_orders': ('MfgOrder', ('UOMId', 'UOM2Id')),
    'conversions': ('isUOMConversion', ('FromUOMId', 'ToUOMId')),
}
EXTENDED_UOM_REFERENCES = {
    **DIRECT_UOM_REFERENCES,
    'products': ('Product', ('StdStartUOMId', 'StdStartUOM2Id', 'UOM2Id')),
    'bom_materials': ('BOMMaterialListItem', ('UOMId', 'UOM2Id')),
    'resource_bom_materials': ('A_ResourceBOMMaterialListItem', ('UOMId', 'UOM2Id')),
    'product_materials': ('ProductMaterialListItem', ('UOMId', 'UOM2Id')),
    'order_materials': ('MfgOrderMaterialListItem', ('UOMId', 'UOM2Id')),
    'container_materials': ('ContainerMaterialListItem', ('UOMId', 'UOM2Id')),
    'recipe_materials': ('RecipeMaterialListItem', ('UOMId', 'UOM2Id')),
    'data_points': ('DataPoint', ('UOMId',)),
    'sample_data_points': ('SampleDataPoint', ('UOMId',)),
    'resources': ('ResourceDef', ('UOMId',)),
    'maintenance_requirements': ('MaintenanceReq', ('UOMId', 'UOM2Id')),
    'manufacturing_lots': ('MfgLot', ('UOMId',)),
    'sales_orders': ('SalesOrder', ('UOM2Id',)),
}


def _name(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 128 or any(c in value for c in '\r\n\x00'):
        raise ValueError('单位名称须为1..128字符的非空字符串。')
    return value.strip()


def _object(raw):
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        raise ValueError('单位读取失败：' + str(raw)) from None
    if not isinstance(data, dict) or data.get('error') or data.get('ErrorCode'):
        raise ValueError('单位响应无效：' + str(raw))
    return data


async def _lookup(name):
    data = _object(await request('GET', '/api/UOMs', params={
        '$filter': "Name eq '" + name.replace("'", "''") + "'", '$top': 2}, response_formatter=raw_json))
    rows = data.get('value')
    if _has_next_link(data) or not isinstance(rows, list) or len(rows) > 1:
        raise ValueError('单位名称查询不完整或不唯一。')
    if any(not isinstance(row, dict) or row.get('Name') != name for row in rows):
        raise ValueError('单位名称查询身份不符。')
    return rows


async def _read(key):
    data = _object(await request('GET', '/api/UOMs/' + quote(key, safe=''), response_formatter=raw_json))
    if _has_next_link(data) or data.get('InstanceID') != key or not data.get('Name'):
        raise ValueError('单位ID或响应完整性未核实。')
    return data


def _key(key):
    if not isinstance(key, str) or not re.fullmatch(r'[0-9a-fA-F]{16}', key):
        raise ValueError('key 须为查询返回的实际16位 UOM InstanceID。')


def _payload(fields):
    return build_update_payload('UOMs', fields)


def _checks(row, changes):
    return {k: (k[0].upper() + k[1:]) in row and row[k[0].upper() + k[1:]] == v
            for k, v in changes.items()}


def _outcome(raw):
    if str(raw).startswith(('❌', 'Error')):
        return 'rejected' if re.search(r'HTTP (400|401|403|404|405|409|422)\b', str(raw)) else 'unknown'
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        return 'acknowledged' if str(raw).startswith('✅') else 'unknown'
    return 'unknown' if not isinstance(data, dict) or data.get('error') or data.get('ErrorCode') else 'acknowledged'


@mcp.tool
async def get_uom_conversion(from_uom: str, to_uom: str, configuration_parent_id: str | None = None) -> str:
    """查询明确方向的 MES 单位换算配置，返回原生系数、精度和舍入规则。可按配置所属对象的实际ID限定范围。"""
    from tools.production_reporting import query_rows

    try:
        names = _name(from_uom), _name(to_uom)
        source = await _lookup(names[0])
        target = source if names[0] == names[1] else await _lookup(names[1])
        if len(source) != 1 or len(target) != 1:
            raise ValueError('两个单位都须明确匹配一个 MES 单位。')
        from_id, to_id = source[0]['InstanceID'], target[0]['InstanceID']
        _key(from_id)
        _key(to_id)
        parent_filter = ''
        if configuration_parent_id is not None:
            _key(configuration_parent_id)
            parent_filter = f" AND ParentId='{configuration_parent_id}'"
        rows = await query_rows(
            'SELECT TOP 101 isUOMConversionId,isUOMConversionName,ParentId,FromUOMId,ToUOMId,'
            'ConversionFactor,DecimalPlaces,RoundingRule,IsFrozen FROM isUOMConversion '
            f"WHERE FromUOMId='{from_id}' AND ToUOMId='{to_id}'{parent_filter} ORDER BY isUOMConversionId"
        )
        if any(row.get('FromUOMId') != from_id or row.get('ToUOMId') != to_id
               or configuration_parent_id is not None and row.get('ParentId') != configuration_parent_id for row in rows):
            raise ValueError('换算配置的单位方向或所属对象未匹配。')
        state = ('truncated' if len(rows) > 100 else 'multiple_records' if len(rows) > 1
                 else 'single_record' if rows else 'no_matching_record')
        return raw_json({'source': 'MES isUOMConversion', 'from_uom_id': from_id, 'to_uom_id': to_id,
                         'configuration_parent_id': configuration_parent_id,
                         'configuration_state': state, 'complete': len(rows) <= 100,
                         'rows': rows[:100], 'truncated': len(rows) > 100,
                         'calculation_performed': False, 'note': '返回原生配置值，换算算法及舍入语义仍需现场核实。'})
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        return raw_json({'error': str(exc), 'complete': False})


async def _verify(out, key, changes):
    out['instance_id'] = key
    after = await _read(key)
    checks = _checks(after, changes)
    out.update(after=after, field_checks=checks, observed_matches=all(checks.values()))
    out['verified'] = out['submission_state'] == 'acknowledged' and all(checks.values())
    if not out['verified']:
        out['error'] = '提交或回读尚未验证；当前同值不能证明未知请求成功，请只读核实，勿自动重发。'


@mcp.tool
async def list_uoms(name_contains: str = '', offset: int = 0, limit: int = 20) -> str:
    """分页查询计量单位 UOM；用于创建采集点/检验指标/工单前选择真实单位。
    返回 has_more/next_offset/complete；单位名称不代表已配置自动换算。
    """
    try:
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError('offset>=0，limit=1..100。')
        params = {'$top': limit + 1, '$skip': offset, '$orderby': 'Name'}
        if name_contains:
            params['$filter'] = "contains(Name,'" + name_contains.replace("'", "''") + "')"
        data = _object(await request('GET', '/api/UOMs', params=params, response_formatter=raw_json))
        rows = data.get('value')
        if not isinstance(rows, list):
            raise ValueError('单位列表未返回。')
        more = len(rows) > limit or _has_next_link(data)
        return raw_json({'source': 'UOMs', 'rows': rows[:limit], 'has_more': bool(more),
                         'next_offset': offset + min(limit, len(rows)) if more else None,
                         'complete': offset == 0 and not more})
    except (ValueError, TypeError) as exc:
        return raw_json({'error': str(exc)})


async def _uom_usage(instance_id, *, scope='direct'):
    from tools.production_reporting import query_rows

    _key(instance_id)
    sources = {'direct': DIRECT_UOM_REFERENCES, 'extended': EXTENDED_UOM_REFERENCES}.get(scope)
    if sources is None:
        raise ValueError('usage_scope 须为 direct 或 extended。')
    counts = {}
    errors = {}
    for label, (table, columns) in sources.items():
        try:
            conditions = ' OR '.join(f"{column}='{instance_id}'" for column in columns)
            rows = await query_rows(
                f"SELECT COUNT_BIG(*) AS ReferenceCount FROM {table} WHERE {conditions}"
            )
            value = rows[0].get('ReferenceCount') if len(rows) == 1 else None
            if type(value) is int and value >= 0 or isinstance(value, str) and value.isascii() and value.isdecimal():
                counts[label] = int(value)
            else:
                raise ValueError('MES 未返回可核实的引用计数。')
        except (ValueError, TypeError, AttributeError) as exc:
            errors[label] = str(exc)
    return {'scope': scope, 'counts': counts, 'errors': errors, 'complete_for_checked_sources': not errors,
            'covers_all_mes_references': False}


@mcp.tool
async def get_uom(key: str, include_usage: bool = False, usage_scope: Literal['direct','extended'] = 'direct',
        view: Literal["raw", "full", "related", "deep"] = "raw") -> str:
    """按名称或 InstanceID 查询单位。include_usage=true 核对直接引用，usage_scope=extended 追加产品、BOM、物料清单、配方、采集、设备等对象。每项分别报告查询失败。"""
    if view in ("full", "related", "deep"):
        from tools.detail_views import read_view
        return await read_view(get_uom, locals())
    try:
        key = _name(key)
        raw = await request('GET', '/api/UOMs/' + quote(key, safe=''), response_formatter=raw_json)
        if not include_usage:
            return raw
        unit = _object(raw)
        actual = unit.get('InstanceID')
        _key(actual)
        if key.casefold() not in (actual.casefold(), str(unit.get('Name', '')).casefold()):
            raise ValueError('单位回读身份与查询不一致。')
        return raw_json({'data': unit, 'usage': await _uom_usage(actual, scope=usage_scope)})
    except ValueError as exc:
        return raw_json({'error': str(exc)})


@mcp.tool
async def create_uom(name: str, description: str | None = None, notes: str | None = None) -> str:
    """创建明确名称的计量单位，可附描述/备注。先查同名，单次POST后回读核验。
    已存在时不覆盖。仅维护单位主数据；不创建换算关系或修改已有定义的单位。
    未明确要求新增时先向用户明确所需名称；结果未知时只读核实，不重发。
    """
    out = {'operation': 'create_uom', 'submission_state': 'not_submitted', 'verified': False}
    try:
        name = _name(name)
        changes = _payload({'name': name, 'description': description, 'notes': notes})
        out['requested'] = changes
        if await _lookup(name):
            raise ValueError('单位名称已存在，未创建或覆盖；请直接引用已有单位。')
    except (ValueError, TypeError) as exc:
        return raw_json({**out, 'error': str(exc)})
    raw = await request('POST', '/api/UOMs', body=changes, response_formatter=raw_json)
    out.update(submission_state=_outcome(raw), write_response=raw)
    try:
        rows = await _lookup(name)
        if len(rows) != 1:
            raise ValueError('创建后未找到唯一单位。')
        key = rows[0].get('InstanceID')
        _key(key)
        await _verify(out, key, changes)
    except (ValueError, TypeError) as exc:
        out['error'] = str(exc) + '；请只读核实，勿自动重发。'
    return raw_json(out)


@mcp.tool
async def update_uom(key: str, expected_name: str, name: str | None = None,
                     description: str | None = None, notes: str | None = None) -> str:
    """按实际ID更新UOM名称/描述/备注；expected_name核对原名。省略保持，空字符串清空文字。
    全局主数据；重命名影响所有引用该单位的定义，不等于转换历史测量值。
    冻结/锁定/状态未知拒绝；已同值不写。一次PUT并回读，未知不重发。
    """
    out = {'operation': 'update_uom', 'submission_state': 'not_submitted', 'verified': False}
    try:
        _key(key)
        expected_name = _name(expected_name)
        changes = _payload({'name': _name(name) if name is not None else None,
                            'description': description, 'notes': notes})
        before = await _read(key)
        out.update(before=before, requested=changes)
        if before['Name'] != expected_name:
            raise ValueError('expected_name 与当前单位名称不符。')
        if all(_checks(before, changes).values()):
            return raw_json({**out, 'submission_state': 'not_needed', 'verified': True})
        if before.get('IsFrozen') is not False or before.get('InstanceLocked') is not False:
            raise ValueError('单位已冻结、被锁定或状态未知，未提交。')
        if name is not None and changes['name'] != before['Name'] and await _lookup(changes['name']):
            raise ValueError('目标单位名称已存在，未提交。')
    except (ValueError, TypeError) as exc:
        return raw_json({**out, 'error': str(exc)})
    raw = await request('PUT', '/api/UOMs/' + key, body={'name': before['Name'], **changes}, response_formatter=raw_json)
    out.update(submission_state=_outcome(raw), write_response=raw)
    try:
        await _verify(out, key, {'name': before['Name'], **changes})
    except (ValueError, TypeError) as exc:
        out['error'] = str(exc) + '；请只读核实，勿自动重发。'
    return raw_json(out)


@mcp.tool
async def delete_uom(key: str, expected_name: str) -> str:
    """删除明确的 UOM 实例。先核对身份、锁定状态及已接入的扩展引用。已知引用拦截，MES 做最终引用校验，提交后按原 ID 核对。"""
    result = {'operation': 'delete_uom', 'instance_id': key, 'submission_state': 'not_submitted', 'verified': False}
    try:
        _key(key)
        before = await _read(key)
        if before['Name'] != _name(expected_name):
            raise ValueError('expected_name 与当前单位名称不符。')
        if before.get('IsFrozen') is not False or before.get('InstanceLocked') is not False:
            raise ValueError('单位已冻结、被锁定或状态未知。')
        usage = await _uom_usage(key, scope='extended')
        result['usage'] = usage
        references = {source: count for source, count in usage['counts'].items() if count}
        if references:
            result['blocking_references'] = references
            raise ValueError('检测到单位的现有直接引用。')
        if not usage['complete_for_checked_sources']:
            raise ValueError('引用检查未完整完成，无法核对删除前的影响。')
        current = await _read(key)
        if any(current.get(field) != before.get(field) for field in ('Name', 'IsFrozen', 'InstanceLocked', 'ChangeCount')):
            raise ValueError('引用核查期间单位名称、锁定状态或版本变化，请重新读取。')
    except (ValueError, TypeError) as exc:
        return raw_json({**result, 'error': str(exc)})

    path = '/api/UOMs/' + quote(key, safe='')
    raw = await request('DELETE', path, response_formatter=raw_json)
    state = _outcome(raw)
    result.update(submission_state=state, write_response=raw)
    if state == 'acknowledged':
        after = await request('GET', path, response_formatter=raw_json)
        result['verified'] = after.startswith('❌ HTTP 404 Error\n')
    if not result['verified']:
        result['note'] = '请先核对当前单位与服务端事务，再决定是否需要另行提交。'
    return raw_json(result)
