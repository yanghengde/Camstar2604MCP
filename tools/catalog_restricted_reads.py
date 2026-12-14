"""Explicit native reads for nonpersistent SPC and constrained selection forms."""
import json
import re
from typing import Literal, get_args

from tools import catalog_reads as reads, catalog_security_events as security
from tools import catalog_context_choices as choices, modeling_maintenance as native
from tools.catalog_maintenance_choices import unique
from tools.modeling_details import raw_json, _has_next_link

SPC = 'SPCControls'
Service = Literal['V4_InstanceSecurity', 'V4_ObjectTypeSecurity', 'V4_Security', 'V4_ServiceSecurity',
                  'RolePermissionsMaint', 'RolePermissionses', 'SPCControls']
GROUPS = frozenset(get_args(Service))
ORDINARY = {SPC, 'RolePermissionses'}
PREFIX = '#/components/schemas/'
SPC_TOOLS = dict(get='get_quality_reference_details', list='list_quality_references', count='count_catalog_items')


def failure(group, raw):
    result = dict(source=group, complete=False, supported=False, error='未取得可信的原生查询结果。')
    codes = re.findall(r'''(?i)['"]ErrorCode['"]\s*:\s*['"]?(\d+)\b''', raw)
    if set(codes) == {'2424886'}:
        result.update(mes_error_code='2424886', error='现场不支持该非持久化查询。')
    elif set(codes) == {'13369354'}:
        result.update(mes_error_code='13369354', error='当前会话未获维护服务授权。')
    return result


async def spc(action, *, key=None, offset=0, limit=20, name=''):
    suffix = {'get':'/{key}', 'list':'', 'count':'/$count'}[action]
    path = '/api/SPCControls'+suffix
    try:
        if action == 'get':
            reads.instance(key)
        if (type(offset) is not int or type(limit) is not int or offset < 0 or not 1 <= limit <= 100
                or not isinstance(name, str) or (name and (not name.isprintable() or name.strip()!=name))):
            raise ValueError
        op, _ = await native.read_operation_contract(SPC, 'GET', path)
        schema = op['responses']['200']['content']['application/json']['schema']
        params = op.get('parameters', [])
        if action == 'get':
            p, = params
            if (p['name'] != 'key' or p['in'] != 'path' or p['required'] is not True
                    or p['schema']['type'] != 'string' or schema['$ref'] != PREFIX+'SPCControlEntity'):
                raise ValueError
        elif params or schema['type'] != 'array' or schema['items']['$ref'] != PREFIX+'SPCControlEntity':
            raise ValueError
        query = {} if action == 'count' else {'$select':'InstanceID,Name'}
        if action == 'list':
            query.update({'$skip':offset, '$top':limit+1, '$orderby':'Name,InstanceID'})
            if name:
                query['$filter'] = "contains(Name,'"+name.replace("'","''")+"')"
        raw = await native.request('GET', path.format(key=key), params=query, response_formatter=raw_json)
        data = json.loads(raw, object_pairs_hook=unique)
        def valid(obj):
            return isinstance(obj,dict) and not any(k.casefold() in ('error','errorcode') for k in obj)
        out = dict(source=SPC, supported=True, complete=True, native_query=True)
        def identity(row):
            if not valid(row):
                raise ValueError
            return reads.project(row, ('InstanceID','Name'), {})
        if action == 'count':
            if type(data) is not int or data < 0:
                raise ValueError
            return dict(out, count=data)
        if not valid(data):
            raise ValueError
        if action == 'get':
            item = identity(data)
            if item['InstanceID'] != key or (name and item['Name'] != name) or _has_next_link(data):
                raise ValueError
            return dict(out, data=item)
        rows = data['value']
        if not isinstance(rows, list) or len(rows)>limit+1:
            raise ValueError
        items = [identity(row) for row in rows]
        more = len(items)>limit or _has_next_link(data)
        if (len({i['InstanceID'].casefold() for i in items}) != len(items) or (more and not items)
                or any(name.casefold() not in i['Name'].casefold() for i in items)):
            raise ValueError
        out.update(rows=items[:limit], complete=not more and not offset, has_more=more,
                   next_offset=offset+min(len(items), limit) if more else None)
        return out
    except (ValueError, KeyError, TypeError, AttributeError, OSError):
        return failure(SPC, raw if 'raw' in locals() and isinstance(raw,str) else '')


def scope(group):
    if group in security.V4:
        fields, expressions = {}, ['MaintenanceLevel', 'Factory']
    elif group == security.PERMISSIONS:
        fields = {'objectToChange':{'name':'string','instanceId':'16位实例ID'}, 'permissionType':'int32'}
        expressions = ['PermissionType']
    else:
        fields, expressions = {'name':'string'}, ['ObjectToChange']
    return dict(selection_enabled=True, allowed_expressions=expressions, write_enabled=False,
                selection_scope=dict(maintenance=group not in ORDINARY, fields=fields,
                                     selection_values_expression=expressions[0]))


async def contract(group, maintenance, schema_name=''):
    if maintenance != (group not in ORDINARY):
        raise ValueError('请核对维护服务名和 maintenance 参数。')
    path = '/api/'+group+'/RequestSelectionValues'
    op, schemas = await native.read_operation_contract(group, 'POST', path)
    try:
        root = native.request_body_schema(op, schemas, 'POST', path)
        model = {'RolePermissionses':'RolePermissionsEntity', SPC:'SPCControlEntity'}.get(group,group)
        param, = op['parameters']
        info = scope(group)
        if ('200' not in op['responses'] or param['name']!='selectionValuesExpression'
                or param['in']!='query' or param['schema']['type']!='string'
                or op['requestBody']['content']['application/json']['schema']['$ref'] != PREFIX+model
                or set(root.get('required', [])) != set(info['selection_scope']['fields'])):
            raise ValueError
        props = root['properties']
        if group in ORDINARY:
            if props['name']['type']!='string' or props['name'].get('readOnly'):
                raise ValueError
        else:
            prop = props['maintenanceLevel' if group in security.V4 else 'permissionType']
            if prop['type']!='integer' or prop['format']!='int32' or prop.get('readOnly'):
                raise ValueError
        ref = props['factory' if group in security.V4 else 'objectToChange']
        if ref.get('readOnly') or ref['$ref'] != PREFIX+'NamedObjectRef':
            raise ValueError
        return dict(method='POST', path=path, parameters=op['parameters'],
                    schema=schemas[schema_name] if schema_name else root, **info)
    except (KeyError, ValueError, TypeError, AttributeError):
        raise ValueError('原生候选契约变化，未提交。') from None


def enum(data, expression):
    page = data[expression]
    rows = page['SelectionValuesEx']
    if not isinstance(rows,list) or _has_next_link(data) or _has_next_link(page):
        raise ValueError
    for obj in (data, page, *rows):
        if not isinstance(obj,dict) or any(k.casefold() in ('error','errorcode') for k in obj):
            raise ValueError
    if any(type(page[k]) is not int or page[k]!=len(rows) for k in ('RowCount','RecordCount')):
        raise ValueError
    result = []
    seen = set()
    for row in rows:
        v, label = row['Value'], row['Name']
        if type(v) is str and v.isascii() and v.isdecimal():
            v = int(v)
        if (type(v) is not int or not 0 <= v <= 2147483647 or v in seen or not security.text(label)
                or (expression=='MaintenanceLevel' and v not in (1,2,3))):
            raise ValueError
        seen.add(v)
        result.append(dict(Value=v, Name=label))
    return {expression:dict(SelectionValuesEx=result, RecordCount=len(rows), RowCount=len(rows))}


async def query(group, expression, fields, maintenance, concrete, offset):
    info = scope(group)
    if (expression not in info['allowed_expressions'] or concrete is not None or type(offset) is not int or offset
            or maintenance != info['selection_scope']['maintenance']):
        raise ValueError('仅允许契约列出的单字段候选与指定表单。')
    body = {} if fields is None else fields
    if not isinstance(body,dict) or set(body)!=set(info['selection_scope']['fields']):
        raise ValueError('请按 selection_scope.fields 提供明确上下文。')
    if group in ORDINARY and not security.text(body['name']):
        raise ValueError('请明确指定名称。')
    raw = ''
    try:
        if group == security.PERMISSIONS:
            ref = body['objectToChange']
            if not isinstance(ref,dict) or set(ref) != {'instanceId','name'} or not security.text(ref['name']):
                raise ValueError
            target, body = security.prepare(group,'perform_event',True,dict(event_name='Load',
                instance_id=ref['instanceId'], expected_name=ref['name'], context=dict(permission_type=body['permissionType'])))
            await security.verify(target, body)
        route = await contract(group, maintenance)
        raw = await native.request('POST', route['path'], params={'selectionValuesExpression':expression},
                                   body=body, response_formatter=raw_json)
        data = json.loads(raw, object_pairs_hook=unique)
        if expression in ('Factory','ObjectToChange'):
            result = choices.project(data,expression)
            if _has_next_link(data[expression]):
                result['complete'] = False
            return raw_json(result)
        return raw_json(enum(data,expression))
    except reads.ReadIssue as exc:
        return raw_json(exc.issue)
    except (KeyError, ValueError, TypeError, AttributeError, OSError):
        return raw_json(failure(group,raw if isinstance(raw,str) else ''))
