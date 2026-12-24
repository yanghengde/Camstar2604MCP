"""Allowlisted projections for catalog entities, including connection definitions."""
import json
from pathlib import Path
from typing import Literal
import re

from core.response import MAX_RESPONSE_LENGTH
from core.catalog_reads import PROJECTED, VERSIONED
from tools.catalog_changes import UPDATABLE
from tools.modeling_details import _has_next_link
from tools.process_context import ReadContext
from tools.production_reporting import identifier

# Explicitly reviewed read routes. No lookup by untrusted type name or implicit fan-out.
SUBTYPES = json.loads((Path(__file__).resolve().parents[1] / 'core' / 'catalog_subtypes.json').read_text(encoding='utf8'))
MAINTENANCE_BASES = {'JobControls', 'ProcessObjectTemplates', 'ProductionProcesses'}
# These two bases have restricted Load access. Only an explicit child selection
# can use the identity projection, never a retry after a denied base request.
IDENTITY_TYPES = {
    'MaintenanceReqs': ('DateReqs', 'RecurringDateReqs', 'ThruputReqs'),
    'DataTransports': ('FTPTransports', 'MSMQTransports', 'SMTPTransports', 'WebServiceTransports'),
}
IDENTITY_CHILDREN = frozenset(child for group in IDENTITY_TYPES.values() for child in group)
ES_READ_BASES = {
    'ES_NDOses': ('Computers', 'FeederSlots', 'Params', 'ProductConversionPlans', 'TDAReasons', 'TDAs'),
    'ES_RDOses': ('FeederPlans',),
}
ESReadBase = Literal['ES_NDOses', 'ES_RDOses']
# Reviewed independently of the live audit. Refreshing Swagger cannot enable new entities.
SUPPLEMENT_FORMS = json.loads((Path(__file__).resolve().parents[1] / 'core' / 'catalog_supplement.json').read_bytes())
SUPPLEMENT = frozenset(g for g in SUPPLEMENT_FORMS if not g.endswith('Maint'))
SUPPLEMENT_VERSIONED = frozenset(g for g in SUPPLEMENT if SUPPLEMENT_FORMS[g][0] == 'RevisionedObjectRef')
SupplementForm = Literal[tuple(sorted(SUPPLEMENT_FORMS))]
SupplementEntity = Literal[tuple(sorted(SUPPLEMENT))]
IDENTITY_VERSIONED = VERSIONED | set(IDENTITY_TYPES['MaintenanceReqs']) | SUPPLEMENT_VERSIONED
SERVICE_LABELS = {
    'DataTransports': 'Data Transport Maintenance',
    'MaintenanceReqs': 'Maintenance Req Maint',
    'RolePermissionses': 'Role Permissions Maint',
}


class ReadIssue(ValueError):
    def __init__(self, issue):
        super().__init__(issue['error'])
        self.issue = issue


def children(entity, action, maintenance=False):
    if action not in ('list', 'get', 'count', 'selection_values'):
        return []
    if maintenance and (action != 'selection_values' or entity not in MAINTENANCE_BASES):
        return []
    types = ES_READ_BASES.get(entity, IDENTITY_TYPES.get(entity, SUBTYPES.get(entity, ())))
    return [name for name in types if not (action == 'get' and name == 'BOMs')]


def read_entity(entity, concrete, action, maintenance=False):
    if concrete is None:
        return entity
    if entity in SUPPLEMENT:
        raise ValueError("扩展目录不接受子类分派。")
    if action == 'get' and concrete == 'BOMs' and concrete in SUBTYPES.get(entity, ()):
        raise ValueError('标准 BOM 详情使用 get_bom_details。')
    if concrete not in children(entity, action, maintenance):
        raise ValueError('concrete_entity 必须是当前基类和操作已开放的具体实体。')
    return concrete


def problem(entity, action, message, maintenance=False):
    if isinstance(message, ReadIssue):
        return message.issue
    text = str(message)
    classified = (entity in SERVICE_LABELS or entity in IDENTITY_CHILDREN
                  or entity in ('BusinessProcessSpecs', 'BusinessProcessWorkflows'))
    if classified and re.match(r'❌ HTTP 401\b', text):
        return dict(complete=False, error_code='authentication_required',
                    error=f'{entity} HTTP 401，请核实登录会话和认证配置。')
    native = classified and re.search(r"""['"]ErrorCode['"]\s*:\s*['"]?13369354\b""", text)
    if (native or '权限不足' in text or 'not authorized to perform the service' in text.lower()
            or re.match(r'❌ HTTP 403\b', text)):
        issue = dict(complete=False, error_code='permission_denied',
                     error=f'{entity} 服务权限不足，请核对当前账号的读取权限。')
        if native:
            issue['native_error_code'] = '13369354'
            if entity in SERVICE_LABELS and SERVICE_LABELS[entity] in text:
                issue['service_label'] = SERVICE_LABELS[entity]
        return issue
    choices = children(entity, action, maintenance)
    if choices and ('2424886' in text or 'non-persistent field' in text.lower()):
        return dict(complete=False, error_code='2424886',
                    error=f'{entity} 非持久化字段不可查询（2424886）。请指定 concrete_entity，结果仅限所选类型。',
                    concrete_entities=choices)
    return None


RESTRICTED = {
    'DataTransports', 'SMTPTransports', 'WebServiceTransports', 'TargetSystems', 'EmailGroups',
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
    **{g: ('EntryType',) for g in PROJECTED if g.endswith('Groups') and g not in RESTRICTED},
}


def fields(entity, detail=False):
    if entity not in PROJECTED:
        from tools.catalog_delete_dependencies import ENTITIES
        if entity in ENTITIES:
            return ('InstanceID', 'Name', 'IsFrozen', 'InstanceLocked') if detail else ('InstanceID', 'Name')
        raise ValueError('不支持的只读目录。')
    selected = ('InstanceID', 'Name')
    if entity in VERSIONED:
        selected += ('Revision', 'IsRevOfRcd')
    if detail:
        selected += ('IsFrozen', 'InstanceLocked')
        if entity not in RESTRICTED or entity == 'EmailGroups':
            selected += ('Description',)
        if entity in UPDATABLE and (entity not in RESTRICTED or entity == 'EmailGroups'):
            selected += ('Notes',)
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
        if entity not in IDENTITY_VERSIONED or not revision.strip():
            raise ValueError('仅版本化目录可按非空版本筛选。')
        result['Revision'] = revision.strip()
    return result


async def read(ctx, entity, params, key=None):
    try:
        return await ctx.get(entity, key, params=params)
    except (ValueError, TypeError, OSError) as exc:
        raise read_error(entity, str(exc)) from None


def read_error(entity, message):
    # Never echo an upstream error body, URL or connection details.
    if (entity in SERVICE_LABELS or entity in IDENTITY_CHILDREN) and (issue := problem(entity, 'get', message)):
        return ReadIssue(issue)
    status = re.match(r'❌ HTTP (\d{3})\b', message)
    if status and status[1] == '400':
        if 'not authorized to perform the service' in message.lower():
            return ValueError(f'{entity} HTTP 400 服务权限不足。')
        if 'Non-persistent field' in message and '2424886' in message:
            return ValueError(f'{entity} HTTP 400 服务不支持非持久化字段查询（2424886）。')
    code = f' HTTP {status[1]}' if status else ''
    return ValueError(f'{entity} 读取失败{code}，请核实对象可用性与权限。')


def check_selection(entity, expression, context, schema):
    props = schema.get('properties', {})
    field = next((v for k, v in props.items() if k.casefold() == expression.casefold()), {})
    if field.get('$ref') not in ('#/components/schemas/NamedObjectRef', '#/components/schemas/RevisionedObjectRef'):
        raise ValueError('只读目录仅支持契约声明的对象引用字段，例如 ObjectToChange。')
    allowed = {'name', 'instanceid'}
    if entity in VERSIONED or entity in ('SampleDataPoints', 'SampleTests', 'SamplingPlans'):
        allowed.add('revision')
    for k, v in context.items():
        if not isinstance(k, str) or k.casefold() not in allowed or not isinstance(v, str) or not v.strip():
            raise ValueError('只读表单上下文仅支持名称、实例 ID 及版本化对象的版本。')
        if k.casefold() == 'instanceid':
            instance(v)


def selection_result(data, expression):
    """Keep the Camstar envelope and identity columns, discarding unrelated returned fields."""
    invalid = ValueError('选择值响应缺少有效记录或数量不一致。')
    def valid(obj):
        return isinstance(obj, dict) and not any(k.casefold() in ('error', 'errorcode') for k in obj)

    if not valid(data):
        raise invalid
    direct = expression.casefold() == 'objecttochange'
    parent = data if direct else data.get('ObjectChanges')
    if not valid(parent):
        raise invalid
    keys = [k for k in parent if k.casefold() == expression.casefold()]
    if len(keys) != 1 or not valid(parent[keys[0]]):
        raise invalid
    selection = parent[keys[0]]
    rows = selection.get('SelectionValuesEx')
    if not isinstance(rows, list):
        raise invalid
    result = {}
    for key in ('RecordCount', 'RowCount'):
        if key in selection:
            n = selection[key]
            if type(n) is not int or n < len(rows) or (key == 'RowCount' and n != len(rows)):
                raise invalid
            result[key] = n
    projected = []
    for row in rows:
        if not valid(row) or not isinstance(row.get('Name'), str) or not row['Name'].strip():
            raise invalid
        item = {k: row[k] for k in ('Name', 'InstanceId', 'InstanceID', 'Revision', 'RevOfRcd', 'IsFrozen') if k in row}
        if any(isinstance(v, (dict, list)) for v in item.values()):
            raise invalid
        for key in ('InstanceId', 'InstanceID'):
            if key in item:
                instance(item[key])
        projected.append(item)
    result['SelectionValuesEx'] = projected
    envelope = {keys[0]: result}
    return envelope if direct else {'ObjectChanges': envelope}


def identity_choices(raw):
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        raise read_error('ObjectToChange', str(raw)) from None
    page = next(iter(selection_result(data, 'ObjectToChange').values()))
    for row in page['SelectionValuesEx']:
        ids = [row[k] for k in ('InstanceId', 'InstanceID') if k in row]
        if not ids or len(set(ids)) != 1:
            raise ValueError('候选缺少唯一实例 ID。')
        name = row['Name']
        row.clear()
        row.update(Name=name, InstanceId=ids[0])
    result = {'ObjectToChange': page}
    if _has_next_link(data) or page.get('RecordCount', 0) > len(page['SelectionValuesEx']):
        result['complete'] = False
    return result


def choice_page(data, offset=0):
    """Preserve small responses and page identity columns within the normal text budget."""
    full = json.dumps(data, ensure_ascii=False, indent=2)
    if offset == 0 and len(full) <= MAX_RESPONSE_LENGTH:
        return full
    try:
        result = selection_result(data, 'ObjectToChange')
    except (ValueError, TypeError, KeyError):
        return json.dumps({'error': '无法核实候选列表。', 'complete': False}, ensure_ascii=False)
    key, values = next(iter(result.items()))
    rows = values['SelectionValuesEx']
    total = values.get('RecordCount', len(rows))
    if offset and offset >= len(rows):
        return json.dumps({'error': '候选偏移量超出当前响应。', 'complete': False}, ensure_ascii=False)
    page = [{k: v for k, v in row.items() if k in ('Name', 'InstanceId', 'InstanceID', 'Revision')}
            for row in rows[offset:offset + 100]]
    server_complete = total == len(rows) and not _has_next_link(data) and data.get('complete') is not False
    while page or not rows:
        end = offset + len(page)
        output = {key: {'SelectionValuesEx': page, 'RecordCount': total, 'RowCount': len(page)},
                  'offset': offset, 'next_offset': end if end < len(rows) else None,
                  'complete': server_complete and offset == 0 and end == total}
        text = json.dumps(output, ensure_ascii=False, separators=(',', ':'))
        if len(text) <= MAX_RESPONSE_LENGTH:
            return text
        if not page:
            break
        page.pop()
    return json.dumps({'error': '单条候选超过输出上限。', 'complete': False}, ensure_ascii=False)


async def request_choices(request, entity, expression, body_json, offset):
    direct = expression == 'ObjectToChange'
    if type(offset) is not int or offset < 0 or (offset and not direct):
        return json.dumps({'error': 'choice_offset 仅适用于 ObjectToChange，须为非负整数。'}, ensure_ascii=False)
    try:
        payload = json.loads(body_json) if body_json else None
    except json.JSONDecodeError as exc:
        return f'❌ Invalid body_json: {exc}'
    params = {'selectionValuesExpression': expression} if expression else None
    options = {'response_formatter': lambda data: choice_page(data, offset)} if direct else {}
    return await request('POST', f'/api/{entity}/RequestSelectionValues', body=payload, params=params, **options)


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


def identity_fields(entity):
    if entity not in IDENTITY_CHILDREN and entity not in SUPPLEMENT:
        raise ValueError('未开放该具体类型的身份查询。')
    return ('InstanceID', 'Name', 'Revision') if entity in IDENTITY_VERSIONED else ('InstanceID', 'Name')


async def page(ctx, entity, expected, offset, limit, *, identity_only=False):
    if type(offset) is not int or type(limit) is not int or offset < 0 or not 1 <= limit <= 100:
        raise ValueError('limit 应为 1..100，offset >= 0。')
    selected = identity_fields(entity) if identity_only else fields(entity)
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


async def detail(entity, name, revision, instance_id, *, identity_only=False, mail_check=()):
    selected = identity_fields(entity) if identity_only else fields(entity, detail=True)
    if mail_check:
        if entity != 'EMailMessages' or identity_only or set(mail_check) - {'Sender', 'Subject', 'Message'}:
            raise ValueError('不支持该回读字段。')
        selected += tuple(mail_check)
    expected = filters(entity, name, revision)
    ctx = ReadContext(2)
    if instance_id is None:
        if 'Name' not in expected or (entity in IDENTITY_VERSIONED and 'Revision' not in expected):
            raise ValueError('请提供实例 ID 或唯一名称，版本化对象须同时指定版本。')
        result = await page(ctx, entity, expected, 0, 1, identity_only=identity_only)
        if not result['complete'] or len(result['rows']) != 1:
            raise ValueError('未唯一定位目录对象，请核对名称、版本或实例 ID。')
        instance_id = result['rows'][0]['InstanceID']
    expected['InstanceID'] = instance(instance_id)
    data = await read(ctx, entity, {'$select': ','.join(selected)}, instance_id)
    return {'entity': entity, 'data': project(data, selected, expected), 'complete': not _has_next_link(data),
            'projection': '仅返回允许的基础字段，不含子表、凭据或连接配置。'}
