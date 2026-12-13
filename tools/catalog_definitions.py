"""Create-only fields and readback for constants, computations and portal categories."""
from decimal import Decimal
import json
import re
from typing import Literal, get_args

Definition = Literal['UserConstants', 'Computations', 'PortalMessageCategories']
ENTITIES = frozenset(get_args(Definition))
PORTAL = 'PortalMessageCategories'
MAP = 'categoryNotificationMap'
TYPES = {1: 'Integer', 2: 'Float', 3: 'Fixed', 4: 'String', 6: 'Timestamp', 7: 'Boolean', 9: 'Decimal'}
NOTIFICATIONS = {1: 'QualityRecOwnershipAssignment', 6: 'QualityRecordApprovalAssignment',
                 9: 'QualityRecResolutionApproved', 10: 'QualityRecResolutionRejected',
                 34: 'QualityRecPendingAssignment'}
ENUMS = {
    'UserConstants': {'DataType': TYPES, 'VariableUsage': {1: 'General', 2: 'WIPMessage',
                                                          3: 'AlarmMessage', 4: 'InstructionText'}},
    'Computations': {'ResultDataType': TYPES, 'RoundingRule': {1: 'RoundDown', 2: 'RoundUp', 3: 'RoundToNearest'}},
    PORTAL: {'CategoryNotificationMap.NotificationTypes': NOTIFICATIONS},
}
FIELDS = {
    'UserConstants': dict(dataType='integer', variableExpression='string', variableUsage='integer',
                          unresolvedValue='string'),
    'Computations': dict(computationExpression='string', resultName='string', resultDataType='integer',
                         decimalScale='integer', roundingRule='integer', displayLimits='boolean',
                         lowerLimit='string', upperLimit='string'),
    PORTAL: dict(yellowMinRange='integer', yellowMaxRange='integer', categoryNotificationMap='array'),
}
REQUIRED = {'UserConstants': {'dataType', 'variableExpression'},
            'Computations': {'resultDataType', 'resultName', 'computationExpression'},
            PORTAL: set(FIELDS[PORTAL])}
ROW_FIELDS = {'messageCategoryLabel', 'notificationTypes', 'sequence', 'displayInMessageCenter', 'displayInConcierge'}


def contract(entity, schema, fields, schemas):
    props = schema['properties']
    required = REQUIRED[entity] | {'name'}
    if (required - set(fields) or any(props[k].get('type') != FIELDS[entity].get(k, 'string') for k in fields)
            or (entity == PORTAL and props[MAP].get('items', {}).get('$ref') != '#/components/schemas/CategoryNotificationMapChanges')):
        return '现场定义字段类型或必填字段发生变化。'
    if entity == PORTAL:
        row = schemas.get('CategoryNotificationMapChanges', {})
        child = row.get('properties', {})
        ref = schemas.get('NamedObjectRef', {})
        label = child.get('messageCategoryLabel', {})
        types = child.get('notificationTypes', {})
        if (set(row.get('required', ())) - {'messageCategoryLabel', 'notificationTypes', 'notificationTypes-Expanded'}
                or label.get('$ref') != '#/components/schemas/NamedObjectRef'
                or label.get('readOnly') or types.get('readOnly') or types.get('type') != 'array'
                or types.get('items', {}).get('type') != 'integer'
                or set(ref.get('required', ())) - {'name', 'instanceId'}
                or any(ref.get('properties', {}).get(k, {}).get('type') != 'string'
                       or ref['properties'][k].get('readOnly') for k in ('name', 'instanceId'))):
            return '通知映射或标签引用契约发生变化。'
    return ''


def describe(entity):
    result = {'required_fields': sorted(REQUIRED[entity] | {'name'}), 'selection_values': ENUMS[entity]}
    if entity == PORTAL:
        result.update(mapping_fields=sorted(ROW_FIELDS), mapping_required=['messageCategoryLabel', 'notificationTypes'],
                      label_entity='MessageCategoryLabels', label_reference='name, optional instanceId')
    else:
        result['expression_evaluated'] = False
    return result


def validate(entity, body):
    if REQUIRED[entity] - body.keys():
        raise ValueError('缺少定义必填字段。')
    for key, value in body.items():
        if key not in FIELDS[entity]:
            continue
        if value is None or (isinstance(value, str) and ('\x00' in value or
                (key in REQUIRED[entity] and not value.strip()))):
            raise ValueError(key + ' 值无效。')
        if type(value) is int and not 0 <= value <= 2147483647:
            raise ValueError(key + ' 须为非负 int32。')
        allowed = ENUMS[entity].get(key[0].upper() + key[1:])
        if allowed and (type(value) is not int or value not in allowed):
            raise ValueError(key + ' 不在已核实的候选范围内。')
    if entity == 'Computations':
        if body['resultDataType'] not in (1, 2, 3, 9) and body.keys() & {
                'decimalScale', 'roundingRule', 'lowerLimit', 'upperLimit', 'displayLimits'}:
            raise ValueError('仅数值结果开放舍入和上下限。')
        limits = [body[k] for k in ('lowerLimit', 'upperLimit') if k in body]
        if any(not re.fullmatch(r'[+-]?[0-9]+(?:\.[0-9]+)?', v) for v in limits):
            raise ValueError('上下限仅接受十进制数值字符串。')
        if len(limits) == 2 and Decimal(limits[0]) > Decimal(limits[1]):
            raise ValueError('下限不能超过上限。')
    if entity == PORTAL:
        if body['yellowMinRange'] > body['yellowMaxRange']:
            raise ValueError('黄色区间最小值不能超过最大值。')
        validate_rows(body[MAP])


def validate_rows(rows):
    if not rows:
        raise ValueError('必须提供通知映射。')
    labels, sequences, types = set(), set(), set()
    for row in rows:
        if not isinstance(row, dict) or row.keys() - ROW_FIELDS:
            raise ValueError('通知映射只接受标签、通知类型、顺序及显示开关。')
        ref = row.get('messageCategoryLabel')
        if not isinstance(ref, dict) or ref.keys() - {'name', 'instanceId'}:
            raise ValueError('须提供消息分类标签名称，可同时指定实例 ID。')
        name = ref.get('name')
        if not isinstance(name, str) or not name.strip() or name.strip() != name or name.casefold() in labels:
            raise ValueError('消息分类标签为空或重复。')
        labels.add(name.casefold())
        codes = row.get('notificationTypes')
        if (not isinstance(codes, list) or not codes or any(type(v) is not int or v not in NOTIFICATIONS for v in codes)
                or len(set(codes)) != len(codes) or types.intersection(codes)):
            raise ValueError('通知类型为空、重复或未核实。')
        types.update(codes)
        if 'sequence' in row:
            seq = row['sequence']
            if type(seq) is not int or not 0 <= seq <= 2147483647 or seq in sequences:
                raise ValueError('显示顺序须为不重复的非负 int32。')
            sequences.add(seq)
        if any(type(row[k]) is not bool for k in ('displayInConcierge', 'displayInMessageCenter') if k in row):
            raise ValueError('显示开关须为布尔值。')


async def bind_labels(body):
    from tools import catalog_reads as reads
    seen = set()
    for row in body[MAP]:
        ref = row['messageCategoryLabel']
        key = reads.instance(ref['instanceId']) if 'instanceId' in ref else None
        result = await reads.detail('MessageCategoryLabels', ref['name'], None, key)
        actual = result['data']['InstanceID']
        if not result['complete'] or actual.casefold() in seen:
            raise ValueError('消息分类标签无法唯一核实。')
        seen.add(actual.casefold())
        ref['instanceId'] = actual


async def readback(entity, body, name):
    from tools import catalog_reads as reads
    from tools.modeling_details import _has_next_link
    from tools.process_context import ReadContext
    ctx = ReadContext(2)
    found = await reads.page(ctx, entity, {'Name': name}, 0, 1)
    if not found['complete'] or len(found['rows']) != 1:
        raise ValueError('无法唯一匹配新记录。')
    identity = found['rows'][0]
    columns = ['InstanceID'] + [k[0].upper() + k[1:] for k in body if k != MAP]
    params = {'$select': ','.join(columns)}
    if entity == PORTAL:
        params['$expand'] = 'CategoryNotificationMap'
    record = await reads.read(ctx, entity, params, identity['InstanceID'])
    if _has_next_link(record):
        raise ValueError('回读不完整。')
    actual = reads.project(record, columns, identity)
    if entity == PORTAL:
        actual['CategoryNotificationMap'] = record['CategoryNotificationMap']
    return identity, actual


def enum_result(entity, expression, raw):
    from tools.modeling_details import _has_next_link
    from tools import catalog_reads as reads
    try:
        data = json.loads(raw)
        node = data['ObjectChanges']
        if _has_next_link(data) or any(k.casefold() in ('error', 'errorcode') for k in data):
            raise ValueError
        for key in expression.split('.'):
            if any(k.casefold() in ('error', 'errorcode') for k in node):
                raise ValueError
            node = node[key]
            if isinstance(node, list):
                node, = node
        rows = node['SelectionValuesEx']
        if (not isinstance(rows, list) or any(k.casefold() in ('error', 'errorcode') for k in node)
                or any(type(node[k]) is not int or node[k] != len(rows) for k in ('RowCount', 'RecordCount'))):
            raise ValueError
        allowed = ENUMS[entity][expression]
        values = []
        for row in rows:
            if not isinstance(row, dict) or any(k.casefold() in ('error', 'errorcode') for k in row):
                raise ValueError
            value = row['Value']
            if not isinstance(value, str) or not value.isascii() or not value.isdecimal() or allowed[int(value)] != row['Name']:
                raise ValueError
            values.append({'Value': int(value), 'Name': row['Name']})
        if len(values) != len({v['Value'] for v in values}):
            raise ValueError
        return {'expression': expression, 'values': values, 'complete': True}
    except (ValueError, TypeError, KeyError, AttributeError):
        raise reads.read_error(entity, str(raw)) from None
