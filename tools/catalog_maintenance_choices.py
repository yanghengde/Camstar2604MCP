"""Empty-form reference queries for maintenance services without an instance selector."""
import json
from typing import Literal, get_args

from tools import catalog_context_choices, modeling_maintenance as native
from tools.modeling_details import raw_json, _has_next_link

Service = Literal['ApplicationMaint', 'BillMaint', 'Maintenance', 'NamedDataObjectMaint',
                  'ObjectGroupMaint', 'ProcessListMaint', 'RevisionedObjectMaint', 'SPCControlMaint',
                  'SubentityMaintenance', 'UIPersonalizationMaint', 'UIProviderComponentMaint',
                  'UserCodeMaint', 'UserCodeWithWMMaint']
COMMON = ('WhereUsedConfig', 'ChangePackageToAssign')
FIELDS = dict.fromkeys(get_args(Service), COMMON)
FIELDS['BillMaint'] = ('ObjectChanges.BillType', 'ObjectChanges.DefaultProductType') + COMMON
FIELDS['ProcessListMaint'] = ('ObjectChanges.Workstation', 'ObjectChanges.WorkstationGroup') + COMMON
CHANGES = {'BillMaint': 'BillEntity', 'ProcessListMaint': 'ProcessListEntity'}
PREFIX = '#/components/schemas/'


def scope(group):
    return dict(selection_enabled=True, allowed_expressions=list(FIELDS[group]),
                selection_scope=dict(maintenance=True, selection_values_expression=FIELDS[group][0],
                                     fields={}, columns=['Name', 'InstanceId']))


async def contract(group, schema_name=''):
    method, suffix = native.ROUTES['selection_values']
    path = f'/api/{group}{suffix}'
    op, schemas = await native.read_operation_contract(group, method, path)
    try:
        root = native.request_body_schema(op, schemas, method, path)
        param, = op['parameters']
        if (op['requestBody']['content']['application/json']['schema'].get('$ref') != PREFIX + group
                or root.get('required') or '200' not in op['responses']
                or param['name'] != 'selectionValuesExpression' or param['in'] != 'query'
                or param['schema']['type'] != 'string'):
            raise ValueError
        ref = schemas['NamedObjectRef']['properties']
        if any(ref[k]['type'] != 'string' for k in ('name', 'instanceId')):
            raise ValueError
        for expression in FIELDS[group]:
            props = root['properties']
            if '.' in expression:
                if props['objectChanges']['$ref'] != PREFIX + CHANGES[group]:
                    raise ValueError
                props = schemas[CHANGES[group]]['properties']
            key = expression.split('.')[-1]
            if props[key[0].lower() + key[1:]]['$ref'] != PREFIX + 'NamedObjectRef':
                raise ValueError
        return dict(method=method, path=path, parameters=op['parameters'], write_enabled=False,
                    schema=schemas[schema_name] if schema_name else root)
    except (TypeError, KeyError, AttributeError, ValueError):
        raise ValueError('无法确认维护表单或选择值引用契约。') from None


def unique(pairs):
    result = dict(pairs)
    if len({k.casefold() for k, _ in pairs}) != len(pairs):
        raise ValueError
    return result


async def query(group, expression, fields, maintenance, concrete_entity, offset):
    if (not maintenance or expression not in FIELDS[group] or fields not in (None, {})
            or concrete_entity is not None or type(offset) is not int or offset):
        raise ValueError('仅支持 maintenance=true、空表单与 allowed_expressions 中的单个字段。')
    route = await contract(group)
    raw = await native.request(route['method'], route['path'], body={},
                               params={'selectionValuesExpression': expression}, response_formatter=raw_json)
    try:
        data = json.loads(raw, object_pairs_hook=unique)
        result = catalog_context_choices.project(data, expression)
        for part in expression.split('.'):
            data = data[part]
            if _has_next_link(data):
                result['complete'] = False
        return raw_json(result)
    except (TypeError, KeyError, AttributeError, ValueError):
        raise ValueError('维护候选查询失败或响应身份不完整。') from None
