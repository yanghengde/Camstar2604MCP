"""Bound security context events. No role/permission changes, privileged fields or raw replies."""
import json
import re

import httpx

from core.http_client import get_client
from tools import catalog_maintenance_scope as scope, catalog_context_events as ctx
from tools import catalog_reads, modeling_maintenance as native
from tools.modeling_details import raw_json, _has_next_link
from tools.process_context import ReadContext

PERMISSIONS = 'RolePermissionsMaint'
SERVICE = 'V4_ServiceSecurity'
NAMED = {'EmployeeMaint':'Employees', 'RoleMaint':'Roles', PERMISSIONS:'RolePermissionses'}
SUBJECTS = {'Employees':(1,'userName','LoadPermissionsUser'),
            'V4_SystemSecurityGroups':(2,'groupName','LoadPermissionsGroup')}
V4 = scope.SECURITY - NAMED.keys()


def allowed(group, operation, keyed):
    if operation not in native.EVENT_OPERATIONS:
        return []
    if group in NAMED:
        return ['Load'] if keyed else ([] if group == PERMISSIONS else ['New'])
    if group in V4 and not keyed and operation == 'advanced_event':
        return [v[2] for v in SUBJECTS.values()] if group == SERVICE else ['Load']
    return []


def describe(group, operation, keyed):
    fields = ['event_name']
    context = {}
    if keyed:
        fields.extend(['instance_id','expected_name'])
    if group == PERMISSIONS:
        context['permission_type'] = '现场核实的 RBAC Permission Type，非负 int32，不推断分类'
    if group in V4:
        context.update(subject_entity=list(SUBJECTS), subject_id='16 位实例 ID', subject_name='精确名称')
        if group == SERVICE:
            context['service_name'] = '精确 Modeling 服务名，必须有对应维护 Swagger'
    if context:
        fields.append('context')
    return dict(event_entity=group, allowed_events=allowed(group,operation,keyed),
                preflight_fields=fields, context_fields=context, verified_tls_required=True,
                subject_events={k:v[2] for k,v in SUBJECTS.items()} if group == SERVICE else {},
                write_enabled=True, permission_changes_enabled=False, response_scope='summary_only',
                support_note='只初始化草稿或加载上下文，可能产生审计。不保存，不授予、撤销或复制权限。返回数量不代表有效权限。')


def check(group, operation, keyed, op, root, schemas, *, collection_load=False):
    choices = allowed(group, operation, keyed)
    if not choices:
        raise ValueError
    draft = group in NAMED and not keyed
    for event in choices:
        slot, key, validate = ctx.check_envelope(group, operation, keyed and not collection_load, op, root, schemas, event,
                                                with_data=not draft)
    model = schemas[group]
    props = model['properties']
    if group in NAMED:
        if props['objectToChange'].get('$ref') != '#/components/schemas/NamedObjectRef':
            raise ValueError
        if not draft:
            fields = dict(objectToChange='NamedObjectRef')
            if group == PERMISSIONS:
                fields['permissionType'] = 'integer'
                if (set(model.get('required',())) != set(fields)
                        or props['permissionType'].get('format') != 'int32'):
                    raise ValueError
            validate(model, fields)
            validate(schemas['NamedObjectRef'], dict(instanceId='string', name='string'))
    else:
        fields = dict(maintenanceLevel='integer', userName='string', groupName='string')
        if group == SERVICE:
            fields.update(serviceName='string')
        validate(model, fields)
        if (set(model.get('required',())) & {'userName','groupName'}
                or props['maintenanceLevel'].get('format') != 'int32'
                or props['permissions']['type'] != 'array'
                or props['permissions']['items']['$ref'] != '#/components/schemas/V4_PermissionEntry'):
            raise ValueError
    return slot, key


def text(value):
    return isinstance(value,str) and bool(value) and value.strip()==value and value.isprintable()


def service_names():
    from tools.catalog_events import ALL_SERVICES
    from tools.catalog_modeling import EntityService
    return (set(ALL_SERVICES) | set(EntityService.values()) | scope.BASES.keys() | scope.CONTEXT
            | NAMED.keys() | {'OperationMaint','SpecMaint'})


def prepare(group, operation, keyed, args):
    info = describe(group, operation, keyed)
    if (not isinstance(args,dict) or set(args) != set(info['preflight_fields'])
            or args['event_name'] not in info['allowed_events']):
        raise ValueError
    context = args.get('context', {})
    if not isinstance(context,dict):
        raise ValueError
    if group in NAMED:
        if not keyed:
            return None, {}
        entity, key, name = NAMED[group], ctx.iid(args['instance_id']), args['expected_name']
        data = dict(objectToChange=dict(instanceId=key, name=name))
        if group == PERMISSIONS:
            value = context['permission_type']
            if set(context) != {'permission_type'} or type(value) is not int or not 0 <= value <= 2147483647:
                raise ValueError
            data.update(permissionType=value)
    else:
        required = {'subject_entity','subject_id','subject_name'}
        if group == SERVICE:
            required.add('service_name')
        if set(context) != required:
            raise ValueError
        entity, key, name = context['subject_entity'], ctx.iid(context['subject_id']), context['subject_name']
        level, field, event = SUBJECTS[entity]
        data = {'maintenanceLevel':level, field:name}
        if group == SERVICE:
            svc = context['service_name']
            if args['event_name'] != event or not text(svc) or svc not in service_names():
                raise ValueError
            data.update(serviceName=svc)
    if not text(name):
        raise ValueError
    return (entity,key,name), data


def payload(group, slots, event, data, root, schemas):
    slot, key = slots
    body = {slot:{'eventName':event}}
    if data:
        body[key] = data
    wire = native.normalize_modeling_payload(group, body, root, schemas, strict=True, allow_object_to_change=True)
    if wire != body:
        raise ValueError
    return wire


async def verify(target, data):
    if not target:
        return
    entity, key, name = target
    try:
        row = await ReadContext(1).get(entity,key,params={'$select':'InstanceID,Name'})
        if _has_next_link(row) or row['InstanceID'] != key or row['Name'] != name:
            raise ValueError
        if 'maintenanceLevel' in data:
            # The V4 wire uses only a name. Reject duplicate or ambiguous matches.
            if await scope.connections.locate(get_client(), '/api/'+entity, name) != key:
                raise ValueError
    except ValueError as exc:
        issue = catalog_reads.problem(entity,'get',exc)
        if issue:
            raise catalog_reads.ReadIssue(issue) from None
        raise


def summary(group, reply, data):
    res = ctx.echo(reply, data)
    changes = res.get('objectchanges') or {}
    if group in NAMED:
        expected = data.get('objectToChange', {})
        if group == PERMISSIONS and changes.get('permissiontype') not in (None, data['permissionType']):
            raise ValueError
        if changes.get('name') not in (None, '', expected.get('name')):
            raise ValueError
        if not data and (changes.get('instanceid') or (not isinstance(res.get('objectchanges'),dict)
                         and res.get('success') is not True and res.get('ok') is not True)):
            raise ValueError
    else:
        opposite = 'groupname' if 'userName' in data else 'username'
        if (res.get(opposite) not in (None,'') or res.get('copyfromservicename') not in (None,'')
                or (group != SERVICE and res.get('servicename') not in (None,''))):
            raise ValueError
    fields = res if group in V4 else changes
    rows = fields.get('permissions')
    if rows is None:
        return {}
    if not isinstance(rows,list) or not all(isinstance(r,dict) for r in rows):
        raise ValueError
    return dict(returned_permission_count=len(rows))


async def handle(group, operation, keyed, key_format, *, args=None, preview=False, schema_name='', collection_load=False):
    if not allowed(group,operation,keyed):
        raise ValueError('该安全服务不支持此事件路径。请查询对应契约。')
    stage = 'context'
    result = dict(entity=group, submission_state='not_submitted', effect_verified=False,
                  permission_changes_enabled=False)
    try:
        if args is not None:
            target, data = prepare(group,operation,keyed,args)
        elif not preview:
            raise ValueError
        fmt = ('odata' if keyed else 'path') if key_format=='auto' else key_format
        svc = native.MaintenanceService(group,'','item')
        method, template = native._route(svc,operation,'1'*16 if keyed and not collection_load else None,fmt)
        async with scope.channel(group, args is not None):
            stage = 'contract'
            op, root, schemas = await native._contract(svc,method,template)
            if preview:
                result.update(method=method,path=template,parameters=op.get('parameters',[]),
                              schema=schemas[schema_name] if schema_name else root, selection_enabled=False)
            slots = check(group,operation,keyed,op,root,schemas,collection_load=collection_load)
            if preview:
                result.update(describe(group,operation,keyed), preflight_supported=not schema_name)
                if args is None:
                    return raw_json(result)
            event = args['event_name']
            body = payload(group,slots,event,data,root,schemas)
            if group == SERVICE:
                name = data['serviceName']
                _, fields = await native.read_operation_contract(name,'POST',f'/api/{name}/PerformEvent')
                if name not in fields:
                    raise ValueError
            stage = 'identity'
            await verify(target,data)
            if preview:
                result['preflight'] = dict(status='checks_passed', submission_state='not_submitted',
                                           write_permission='unverified', event_name=event)
                return raw_json(result)
            path = template
            if keyed:
                key = target[1]
                path = template.replace('{key}', f"'{key}'" if fmt=='odata' else key)
            stage = 'submission'
            result.update(event_name=event, submission_state='unknown', request_evidence={}, readback_required=True,
                          note='可能产生维护审计记录，请按请求号核实，不自动重发。')
            reply = await native.request(method,path,body=body,response_formatter=raw_json,
                                         request_evidence=result['request_evidence'])
            if (result['request_evidence'].get('http_status',200) != 200
                    or not native._acknowledged(reply,method,strict=True)):
                if isinstance(reply,str) and re.search(r'"ErrorCode"\s*:\s*"?13369354\b',reply,re.I):
                    result.update(error_code='permission_denied', native_error_code='13369354')
                raise ValueError
            stage = 'echo'
            counts = summary(group,reply,data)
            stage = 'readback'
            await verify(target,data)
            result.update(submission_state='acknowledged', identity_readback_verified=bool(target), **counts)
    except (ValueError, TypeError, AttributeError, OSError, KeyError, IndexError, httpx.HTTPError) as exc:
        result['stage'] = stage
        if result['submission_state'] == 'unknown':
            result['warning'] = '回执、上下文或身份回读未核实，禁止自动重发。'
        elif isinstance(exc,(scope.ChannelError,native.CertificateRejected)):
            return raw_json(scope.channel_failure(preview=preview,certificate=isinstance(exc,native.CertificateRejected)))
        else:
            result.update(write_enabled=False,error='请核对事件、服务契约和目标身份。拒绝保存、授权、复制和第二事件。')
            if preview and args is not None:
                result['preflight'] = dict(status='blocked',stage=stage,submission_state='not_submitted')
        if isinstance(exc,catalog_reads.ReadIssue):
            result.update(exc.issue)
    return raw_json(result)
