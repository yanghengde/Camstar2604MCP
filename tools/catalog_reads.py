"""Allowlisted projections for read-only catalog entities, including connection definitions."""
import re

from core.catalog_reads import READ_ENTITIES, VERSIONED
from tools.modeling_details import _has_next_link
from tools.process_context import ReadContext
from tools.production_reporting import identifier

RESTRICTED = {
    'AIServers', 'FTPTransports', 'MSMQTransports', 'SetSessionFilterTags', 'V4_SystemSecurityGroups',
    'ExternalPermissions', 'ModelingESigReqs', 'OperatorLogs', 'SignalRConfigurations', 'isImages',
}
EXTRA = {
    'PriorityCodes': ('RelativePriority',),
    'Computations': ('DecimalScale', 'DisplayLimits', 'IsLimitOverrideAllowed', 'ResultDataType'),
    'ActivityTmpltDisps': ('AutoExecute', 'ReconcileQuantity', 'DisplayConformingQuantity'),
    'MessageCategoryLabels': ('LabelID', 'CategoryID', 'LabelValue'),
    'UserLabels': ('LabelID', 'CategoryID', 'LabelValue'),
    'SummaryTableDefs': ('IsEnabled', 'IsView', 'LastRunSuccess'),
    'MaintenanceReqs': ('EnforceChecklistSequence',),
    'UserConstants': ('DataType', 'VariableUsage'),
    'TextVariables': ('VariableUsage',),
    **{g: ('EntryType',) for g in READ_ENTITIES if g.endswith('Groups') and g not in RESTRICTED},
}


def fields(entity, detail=False):
    if entity not in READ_ENTITIES:
        raise ValueError('不支持的只读目录。')
    selected = ('InstanceID', 'Name')
    if entity in VERSIONED:
        selected += ('Revision', 'IsRevOfRcd')
    if detail:
        selected += ('IsFrozen', 'InstanceLocked')
        if entity not in RESTRICTED:
            selected += ('Description',)
        selected += EXTRA.get(entity, ())
    return selected


def instance(value):
    if value == '0' * 16:
        raise ValueError('请使用实际实例 ID。')
    return identifier(value)


def filters(entity, name, revision):
    result = {}
    if name.strip():
        result['Name'] = name.strip()
    if revision is not None:
        if entity not in VERSIONED or not revision.strip():
            raise ValueError('仅版本化目录可按非空版本筛选。')
        result['Revision'] = revision.strip()
    return result


async def read(ctx, entity, params, key=None):
    try:
        return await ctx.get(entity, key, params=params)
    except (ValueError, TypeError, OSError) as exc:
        # The upstream error may contain an unprojected object or connection information.
        message = str(exc)
        status = re.match(r'❌ HTTP (\d{3})\b', message)
        if status and status[1] == '400':
            if 'not authorized to perform the service' in message.lower():
                raise ValueError(f'{entity} HTTP 400 服务权限不足。') from None
            if 'Non-persistent field' in message and '2424886' in message:
                raise ValueError(f'{entity} HTTP 400 服务不支持非持久化字段查询（2424886）。') from None
        code = f' HTTP {status[1]}' if status else ''
        raise ValueError(f'{entity} 读取失败{code}，请核实对象可用性与权限。') from None


def project(row, selected, expected):
    if not isinstance(row, dict) or not all(k in row for k in selected):
        raise ValueError('响应缺少所请求字段。')
    instance(row['InstanceID'])
    for key in ('Name', 'Revision'):
        if key in selected and (not isinstance(row[key], str) or not row[key].strip()):
            raise ValueError('目录身份字段为空。')
    if any(row[k] != v for k, v in expected.items()):
        raise ValueError('返回身份与指定条件不一致。')
    if any(isinstance(row[k], (dict, list)) for k in selected):
        raise ValueError('目录字段不是标量。')
    return {k: row[k] for k in selected}


async def page(ctx, entity, expected, offset, limit):
    if type(offset) is not int or type(limit) is not int or offset < 0 or not 1 <= limit <= 100:
        raise ValueError('limit 应为 1..100，offset >= 0。')
    selected = fields(entity)
    params = {'$select': ','.join(selected), '$orderby': 'Name,InstanceID', '$top': limit + 1, '$skip': offset}
    if expected:
        params['$filter'] = ' and '.join(k + " eq '" + v.replace("'", "''") + "'" for k, v in expected.items())
    data = await read(ctx, entity, params)
    rows = data.get('value')
    if not isinstance(rows, list) or len(rows) > limit + 1:
        raise ValueError('未返回有效的分页列表。')
    records = [project(row, selected, expected) for row in rows]
    if len({row['InstanceID'].lower() for row in records}) != len(records):
        raise ValueError('列表包含重复实例。')
    more = len(records) > limit or _has_next_link(data)
    if more and not records:
        raise ValueError('服务返回空页且仍有后续页。')
    return {'source': 'Modeling/' + entity, 'rows': records[:limit], 'limit': limit, 'offset': offset,
            'has_more': more, 'next_offset': offset + min(limit, len(records)) if more else None,
            'complete': not more and offset == 0, 'warnings': []}


async def detail(entity, name, revision, instance_id):
    selected = fields(entity, detail=True)
    expected = filters(entity, name, revision)
    ctx = ReadContext(2)
    if instance_id is None:
        if 'Name' not in expected or (entity in VERSIONED and 'Revision' not in expected):
            raise ValueError('请提供实例 ID 或唯一名称，版本化对象须同时指定版本。')
        result = await page(ctx, entity, expected, 0, 1)
        if not result['complete'] or len(result['rows']) != 1:
            raise ValueError('未唯一定位目录对象，请核对名称、版本或实例 ID。')
        instance_id = result['rows'][0]['InstanceID']
    expected['InstanceID'] = instance(instance_id)
    data = await read(ctx, entity, {'$select': ','.join(selected)}, instance_id)
    return {'entity': entity, 'data': project(data, selected, expected), 'complete': not _has_next_link(data),
            'projection': '仅返回允许的基础字段，不含子表、凭据或连接配置。'}
