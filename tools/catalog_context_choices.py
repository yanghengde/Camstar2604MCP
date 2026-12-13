"""Read only tested maintenance reference fields. Never load or mutate a child record."""
import json
from typing import Literal

from tools import catalog_reads, modeling_maintenance as native
from tools.modeling_details import raw_json, _has_next_link
from tools.process_context import ReadContext

Service = Literal['AssignedMaintReqMaint', 'ResourceMaintReqMaint', 'MaintClassMaintReqMaint',
                  'EmployeeRoleMaint', 'TrainingRecordMaint', 'DelegationTaskMaint',
                  'WIPMsgMaint', 'MfgCalendarUpdateCalShiftMaint']
FIELDS = {
    'AssignedMaintReqMaint': 'MaintenanceReq',
    'ResourceMaintReqMaint': 'MaintenanceReq',
    'MaintClassMaintReqMaint': 'MaintenanceReq',
    'EmployeeRoleMaint': 'Role',
    'TrainingRecordMaint': 'TrainingRequirement',
    'DelegationTaskMaint': 'ObjectChanges.DelegationReason',
    'WIPMsgMaint': 'OperationToFind',
    'MfgCalendarUpdateCalShiftMaint': 'ObjectToChange',
}
PARENTS = {'EmployeeRoleMaint': 'Employees', 'TrainingRecordMaint': 'Employees',
           'ResourceMaintReqMaint': 'Resources'}
REQUIRED = {'MaintenanceReq': {'maintenanceReq'}, 'Role': {'parentDataObject', 'role'},
            'TrainingRequirement': {'parentDataObject', 'trainingRequirement'},
            'ObjectToChange': {'shiftStart', 'shiftEnd'}}
VERSIONED = {'MaintenanceReq', 'TrainingRequirement'}


def scope(group):
    args = dict(maintenance=True, selection_values_expression=FIELDS[group], fields={})
    if group in PARENTS:
        args.update(optional_parent_entity=PARENTS[group], optional_field='parentDataObject.instanceId',
                    parent_filter_verified=False)
    return {'selection_enabled': True, 'selection_scope': args,
            'selection_note': '仅查指定字段候选。不能据此推断关联关系、父对象过滤、班次时间或写权限。'}


def check_schema(group, op, schemas, method, path):
    schema = native.request_body_schema(op, schemas, method, path)
    expression = FIELDS[group]
    invalid = ValueError('现场选择值契约发生变化，已停止查询。')
    if (set(schema.get('required', [])) != REQUIRED.get(expression, set())
            or not any(p.get('in') == 'query' and p.get('name') == 'selectionValuesExpression'
                       for p in op.get('parameters', []))):
        raise invalid
    props = schema['properties']
    if expression != 'ObjectToChange' and props['objectToChange'].get('$ref') != '#/components/schemas/SubentityRef':
        raise invalid
    if group in PARENTS and (props['parentDataObject'].get('$ref') != '#/components/schemas/NamedObjectRef'
                             or 'instanceId' not in schemas['NamedObjectRef']['properties']):
        raise invalid
    if expression.startswith('ObjectChanges.'):
        if props['objectChanges'].get('$ref') != '#/components/schemas/DelegationTaskEntity':
            raise invalid
        props = schemas['DelegationTaskEntity']['properties']
    key = expression.split('.')[-1]
    ref = 'RevisionedObjectRef' if expression in VERSIONED else 'NamedObjectRef'
    if props[key[0].lower() + key[1:]].get('$ref') != '#/components/schemas/' + ref:
        raise invalid


async def parent_body(group, fields):
    if fields in (None, {}):
        return {}
    invalid = ValueError('只接受已核实父对象的 parentDataObject.instanceId。')
    if group not in PARENTS or not isinstance(fields, dict) or set(fields) != {'parentDataObject'}:
        raise invalid
    parent = fields['parentDataObject']
    if not isinstance(parent, dict) or set(parent) != {'instanceId'}:
        raise invalid
    key = catalog_reads.instance(parent['instanceId'])
    try:
        row = await ReadContext(1).get(PARENTS[group], key, params={'$select': 'InstanceID,Name'})
    except (ValueError, OSError, TypeError):
        raise invalid from None
    if row.get('InstanceID') != key or not isinstance(row.get('Name'), str) or not row['Name'].strip():
        raise invalid
    return {'parentDataObject': {'instanceId': key}}


def project(data, expression):
    nested = expression.startswith('ObjectChanges.')
    key = expression.split('.')[-1]
    node = data['ObjectChanges'] if nested else data
    # Reject ambiguous envelopes before using the shared identity validator.
    for obj, expected in ((data, 'ObjectChanges' if nested else key), (node, key)):
        if (not isinstance(obj, dict) or any(k.casefold() in ('error', 'errorcode') for k in obj)
                or [k for k in obj if k.casefold() == expected.casefold()] != [expected]):
            raise ValueError
    page = catalog_reads.selection_result({'ObjectToChange': node[key]}, 'ObjectToChange')['ObjectToChange']
    rows = page['SelectionValuesEx']
    for i, row in enumerate(rows):
        ids = {row[k] for k in ('InstanceId', 'InstanceID') if k in row}
        if len(ids) != 1:
            raise ValueError
        item = dict(Name=row['Name'], InstanceId=ids.pop())
        if expression in VERSIONED:
            if not isinstance(row.get('Revision'), str) or not row['Revision'].strip():
                raise ValueError
            item['Revision'] = row['Revision']
        rows[i] = item
    result = {key: page}
    if nested:
        result = {'ObjectChanges': result}
    if _has_next_link(data) or page.get('RecordCount', 0) > len(rows):
        result['complete'] = False
    return result


async def query(group, expression, fields, maintenance):
    if not maintenance or expression != FIELDS[group]:
        raise ValueError('须使用 maintenance=true，选择值仅支持 ' + FIELDS[group] + '。')
    body = await parent_body(group, fields)
    method, suffix = native.ROUTES['selection_values']
    path = f'/api/{group}{suffix}'
    op, schemas = await native.read_operation_contract(group, method, path)
    try:
        check_schema(group, op, schemas, method, path)
    except (AttributeError, TypeError, KeyError, ValueError):
        raise ValueError('无法确认现场引用字段或表单契约。') from None
    raw = await native.request(method, path, params={'selectionValuesExpression': expression},
                               body=body, response_formatter=raw_json)
    try:
        return raw_json(project(json.loads(raw), expression))
    except (TypeError, KeyError, ValueError, AttributeError):
        raise catalog_reads.read_error(group, str(raw)) from None
