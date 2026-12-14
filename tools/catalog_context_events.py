"""Explicitly bound child loads, contextual drafts and calendar window loads."""
from datetime import datetime
import json
import re
import httpx

from config import CAMSTAR_QUERY_BASE_URL
from tools import catalog_maintenance_scope as scope, modeling_maintenance as native
from tools.modeling_details import _has_next_link, raw_json
from tools.process_context import ReadContext
from tools.production_reporting import identifier, query_rows, sql_number

ASSIGNED = 'AssignedMaintReqMaint'
RESOURCE = 'ResourceMaintReqMaint'
CLASS = 'MaintClassMaintReqMaint'
TRAINING = 'TrainingRecordMaint'
ROLE = 'EmployeeRoleMaint'
DELEGATION = 'DelegationTaskMaint'
PAGE = 'UIPersonalizationMaint'
CALENDAR = 'MfgCalendarUpdateCalShiftMaint'
MAINT = {ASSIGNED, RESOURCE, CLASS}
DRAFTS = MAINT | {TRAINING}
PARENTS = {
    ASSIGNED: ('Resources', 'MaintenanceClasses'), RESOURCE: ('Resources',), CLASS: ('MaintenanceClasses',),
    TRAINING: ('Employees',), ROLE: ('Employees',), DELEGATION: ('Employees',),
    PAGE: ('UIVirtualPages',), CALENDAR: ('MfgCalendars',),
}
RELATED = {
    **dict.fromkeys(MAINT, ('DateReqs', 'RecurringDateReqs', 'ThruputReqs')),
    TRAINING: ('TrainingRequirements',), ROLE: ('Roles',), DELEGATION: ('Employees',),
}
LINK = {**dict.fromkeys(MAINT, 'maintenanceReq'), TRAINING: 'trainingRequirement', ROLE: 'role'}
# Table, child identity, parent/assigned employee, related identity. No caller-defined SQL names.
TABLES = {
    **dict.fromkeys(MAINT, ('AssignedMaintReq', 'AssignedMaintReqId', 'ParentId', 'MaintenanceReqId')),
    TRAINING: ('TrainingRecord', 'TrainingRecordId', 'EmployeeId', 'TrainingRequirementId'),
    ROLE: ('EmployeeRole', 'EmployeeRoleId', 'EmployeeId', 'RoleId'),
    DELEGATION: ('DelegationTask', 'DelegationTaskId', 'AssignedEmployeeId', 'TargetEmployeeId'),
    PAGE: ('UIPersonalization', 'UIPersonalizationId', 'UIVirtualPageId', 'WorkspaceId'),
}


def supported(group, operation, keyed):
    return (group in scope.CONTEXT and operation in native.EVENT_OPERATIONS
            and (keyed or (operation == 'advanced_event' and group in DRAFTS)))


def shape(group):
    parent = 'assigned_employee' if group == DELEGATION else 'parent'
    refs = {parent: PARENTS[group]}
    if group in RELATED:
        refs['target_employee' if group == DELEGATION else 'related'] = RELATED[group]
    return refs


def describe(group, keyed):
    fields = {}
    for key, entities in shape(group).items():
        required = ['entity', 'instance_id', 'name']
        if key == 'related' and group in DRAFTS:
            required.append('revision')
        fields[key] = dict(entities=list(entities), required=required)
    if group == PAGE:
        fields['workspace_id'] = 'int32，限无 OwnerId 的页面工作区记录'
    if group == CALENDAR:
        fields.update(shift_start='含起点，带时区 ISO 8601', shift_end='不含终点，带时区 ISO 8601')
    return dict(context_fields=fields, allowed_events=['Load' if keyed else 'New'],
                preflight_fields=['event_name', 'context'] + (['instance_id'] if keyed else []),
                key_target=('calendar' if group == CALENDAR else 'child') if keyed else None,
                verified_tls_required=True, event_entity=group, write_enabled=True,
                support_note='仅初始化或加载维护上下文，可能产生审计。禁止修改、授权、保存及第二事件。')


def iid(value):
    if identifier(value) == '0'*16:
        raise ValueError
    return value


def timestamp(value):
    if not isinstance(value, str) or not re.fullmatch(
            r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)', value):
        raise ValueError
    return datetime.fromisoformat(value.replace('Z', '+00:00'))


def prepare(group, keyed, args):
    info = describe(group, keyed)
    if (not isinstance(args, dict) or set(args) != set(info['preflight_fields'])
            or args['event_name'] != info['allowed_events'][0]):
        raise ValueError
    ctx = args['context']
    if not isinstance(ctx, dict) or ctx.keys() != info['context_fields'].keys():
        raise ValueError
    refs = {}
    for key, entities in shape(group).items():
        obj = ctx[key]
        if (not isinstance(obj, dict) or set(obj) != set(info['context_fields'][key]['required'])
                or obj['entity'] not in entities or not all(isinstance(v, str) and v and v == v.strip()
                and v.isprintable() for v in obj.values())):
            raise ValueError
        ref = dict(instanceId=iid(obj['instance_id']), name=obj['name'])
        if 'revision' in obj:
            ref.update(revision=obj['revision'], useROR=False)
        refs[key] = ref
    key = iid(args['instance_id']) if keyed else None
    if group == DELEGATION:
        # AssignedEmployeeId and TargetEmployeeId are not proof of a parent relationship.
        if refs['assigned_employee']['instanceId'] == refs['target_employee']['instanceId']:
            raise ValueError
        return {'objectToChange': {'instanceId': key}}
    parent = refs['parent']
    if group == CALENDAR:
        if key != parent['instanceId'] or timestamp(ctx['shift_start']) >= timestamp(ctx['shift_end']):
            raise ValueError
        return dict(objectToChange=parent, shiftStart=ctx['shift_start'], shiftEnd=ctx['shift_end'])
    base = dict(instanceId=parent['instanceId'])
    data = dict(parentDataObject=base if group == ASSIGNED else parent)
    if keyed:
        data['objectToChange'] = dict(instanceId=key, parent=base)
    if group in LINK:
        data[LINK[group]] = refs['related']
    if group == PAGE:
        workspace = ctx['workspace_id']
        if type(workspace) is not int or not 0 <= workspace <= 2147483647:
            raise ValueError
        data.update(workspaceId=workspace)
    return data


def check_envelope(group, operation, keyed, op, root, schemas, event, *, with_data=True):
    keys = [p for p in op.get('parameters', []) if p.get('in') == 'path' or p.get('required')]
    if (operation not in native.EVENT_OPERATIONS or event not in op['declared_context_events']
            or '200' not in op['responses'] or len(keys) != int(keyed)
            or (keys and (keys[0]['in'] != 'path' or keys[0].get('required', True) is not True
                          or keys[0]['name'] != 'key' or keys[0]['schema']['type'] != 'string'))):
        raise ValueError
    advanced = operation == 'advanced_event'
    slot, ctx = ('firstEvent', 'beforeEventData') if advanced else ('event', 'data')
    validate = validate_fields
    validate(root, {slot:'EventToPerform', **({ctx:group} if with_data else {})})
    validate(schemas['EventToPerform'], {'eventName':'string'})
    return slot, ctx, validate


def validate_fields(schema, fields):
    if set(schema.get('required', [])) - set(fields):
        raise ValueError
    for name, kind in fields.items():
        prop = schema['properties'][name]
        if prop.get('readOnly'):
            raise ValueError
        if kind in ('string', 'integer', 'boolean'):
            if prop.get('type') != kind:
                raise ValueError
        elif prop.get('$ref') != '#/components/schemas/' + kind:
            raise ValueError


def check(group, operation, keyed, op, root, schemas, *, collection_load=False):
    if not supported(group, operation, keyed):
        raise ValueError
    event = 'Load' if keyed else 'New'
    slot, ctx, validate = check_envelope(group, operation, keyed and not collection_load, op, root, schemas, event)
    validate_model(group, keyed, schemas)
    return slot, ctx


def validate_model(group, keyed, schemas, extra_fields=None):
    validate = validate_fields
    fields = dict(extra_fields or {})
    if group == 'SubentityMaintenance':
        fields.update(parentDataObject='BaseObjectRef',objectToChange='SubentityRef')
    elif group == CALENDAR:
        fields.update(objectToChange='NamedObjectRef', shiftStart='string', shiftEnd='string')
        if any(schemas[group]['properties'][k]['format'] != 'date-time' for k in ('shiftStart','shiftEnd')):
            raise ValueError
    else:
        if group != DELEGATION:
            fields['parentDataObject'] = 'BaseObjectRef' if group == ASSIGNED else 'NamedObjectRef'
        if keyed:
            fields['objectToChange'] = 'SubentityRef'
        if group in LINK:
            fields[LINK[group]] = 'NamedObjectRef' if group == ROLE else 'RevisionedObjectRef'
        if group == PAGE:
            fields['workspaceId'] = 'integer'
    validate(schemas[group], fields)
    if 'NamedObjectRef' in fields.values():
        validate(schemas['NamedObjectRef'], dict(instanceId='string', name='string'))
    if group in DRAFTS:
        validate(schemas['RevisionedObjectRef'], dict(instanceId='string', name='string', revision='string', useROR='boolean'))
    if 'SubentityRef' in fields.values():
        child = dict(instanceId='string')
        if group != DELEGATION:
            child['parent'] = 'BaseObjectRef'
        if group == 'SubentityMaintenance':
            child['cdoTypeName'] = 'string'
        validate(schemas['SubentityRef'], child)
    if group == ASSIGNED or (keyed and group not in (CALENDAR, DELEGATION)):
        validate(schemas['BaseObjectRef'], dict(instanceId='string'))


def payload(group, args, slots, data, root, schemas):
    slot, ctx = slots
    body = {slot:{'eventName': args['event_name']}, ctx:data}
    wire = native.normalize_modeling_payload(group, body, root, schemas, strict=True, allow_object_to_change=True)
    if wire != body:
        raise ValueError
    return wire


def relation_sql(group, args):
    table, child, parent, related = TABLES[group]
    ctx = args['context']
    pid = iid(ctx['assigned_employee' if group == DELEGATION else 'parent']['instance_id'])
    where = f"{parent}='{pid}'"
    if 'instance_id' in args:
        where += f" AND {child}='{iid(args['instance_id'])}'"
    else:
        where += f" AND {related}='{iid(ctx['related']['instance_id'])}'"
    if group == PAGE:
        where += ' AND OwnerId IS NULL'
    if group == DELEGATION:
        where += ' AND ApplicationType=1'
    return (f"SELECT TOP 2 {child} AS ChildID,{parent} AS ParentID,{related} AS RelatedID,"
            f"ChangeCount AS RowVersionCount,IsFrozen FROM {table} WHERE {where}")


async def snapshot(group, args):
    ctx = args['context']
    for field in shape(group):
        obj = ctx[field]
        target = dict(InstanceID=obj['instance_id'], Name=obj['name'])
        if 'revision' in obj:
            target.update(Revision=obj['revision'])
        row = await ReadContext(1).get(obj['entity'], target['InstanceID'], params={'$select':','.join(target)})
        if _has_next_link(row) or any(row[k] != value for k, value in target.items()):
            raise ValueError
    if group == CALENDAR:
        return None
    if not CAMSTAR_QUERY_BASE_URL.lower().startswith('https://'):
        raise ValueError
    rows = await query_rows(relation_sql(group, args))
    if 'instance_id' not in args:
        if rows:
            raise ValueError
        return None
    row, = rows
    parent, *other = shape(group)
    if row['ChildID'] != args['instance_id'] or row['ParentID'] != ctx[parent]['instance_id']:
        raise ValueError
    if group == PAGE:
        if sql_number(row['RelatedID'], 'workspace', integer=True) != ctx['workspace_id']:
            raise ValueError
    elif row['RelatedID'] != ctx[other[0]]['instance_id']:
        raise ValueError
    sql_number(row['RowVersionCount'], 'version', integer=True)
    if row['IsFrozen'] is None:
        raise ValueError
    return row


def echo(reply, data):
    def unique(pairs):
        folded = {k.casefold():v for k,v in pairs}
        if len(folded) != len(pairs):
            raise ValueError
        return folded

    def matches(actual, expected):
        if isinstance(expected, dict):
            return isinstance(actual, dict) and all(matches(actual.get(k.casefold()), v) for k,v in expected.items())
        return type(actual) is type(expected) and actual == expected

    response = json.loads(reply, object_pairs_hook=unique)
    if not isinstance(response, dict) or _has_next_link(response):
        raise ValueError
    for k, value in data.items():
        actual = response.get(k.casefold())
        if k in ('shiftStart','shiftEnd'):
            if timestamp(actual) != timestamp(value):
                raise ValueError
        elif not matches(actual, value):
            raise ValueError
    if 'objectToChange' not in data and response.get('objecttochange') is not None:
        raise ValueError
    changes = response.get('objectchanges')
    if changes is not None:
        if not isinstance(changes, dict):
            raise ValueError
        target = data.get('objectToChange', {})
        if changes.get('instanceid') not in (None, '', target.get('instanceId')):
            raise ValueError
        for field in ('maintenanceReq', 'trainingRequirement', 'role', 'objectToChange'):
            nested = changes.get(field.casefold())
            if nested is not None and field in data and not matches(nested, data[field]):
                raise ValueError
        if changes.get('parent') is not None and 'parentDataObject' in data:
            if not matches(changes['parent'], {'instanceId': data['parentDataObject']['instanceId']}):
                raise ValueError
    return response


def shifts(response, data):
    changes = response['objectchanges']
    rows = changes['mfgcalendarshifts']
    if (not isinstance(rows, list) or _has_next_link(changes) or changes.get('mfgcalendarshifts-expanded')
            or changes.get('instanceid') not in (None, data['objectToChange']['instanceId'])):
        raise ValueError
    start, end = timestamp(data['shiftStart']), timestamp(data['shiftEnd'])
    seen = set()
    for row in rows:
        key = iid(row['instanceid'])
        when = timestamp(row['shiftstart'])
        if (key in seen or not start <= when < end or timestamp(row['shiftend']) <= when
                or (row.get('parent') is not None and row['parent'].get('instanceid') != data['objectToChange']['instanceId'])):
            raise ValueError
        seen.add(key)
    return len(rows)


async def handle(group, operation, keyed, key_format, *, args=None, preview=False, schema_name=''):
    if not supported(group, operation, keyed):
        raise ValueError('该上下文不支持此维护事件路由。')
    try:
        async with scope.channel(group, not preview or args is not None):
            return await invoke(group, operation, keyed, key_format, args, preview, schema_name)
    except scope.ChannelError:
        return raw_json(scope.channel_failure(preview=preview))


async def invoke(group, operation, keyed, key_format, args, preview, schema_name, *, collection_load=False, generic_child=False):
    stage = 'contract'
    from tools import catalog_bound_load as bound
    restricted = group in bound.GROUPS
    result = dict(entity=group, submission_state='not_submitted', effect_verified=False)
    try:
        service = native.MaintenanceService('SubentityMaintenance' if generic_child else group, '', 'item')
        fmt = ('odata' if keyed else 'path') if key_format == 'auto' else key_format
        route_keyed = keyed and not collection_load
        method, template = native._route(service, operation, '1'*16 if route_keyed else None, fmt)
        op, root, schemas = await native._contract(service, method, template)
        if restricted:
            if not route_keyed or generic_child:
                raise ValueError
            slots = bound.check(group, operation, op, root, schemas)
        elif generic_child:
            slot, ctx, validate = check_envelope(service.name, operation, True, op, root, schemas, 'Load')
            validate_model(service.name, True, schemas)
            slots = slot, ctx
        else:
            slots = check(group, operation, keyed, op, root, schemas, collection_load=collection_load)
        if preview:
            result.update(bound.describe(group) if restricted else describe(group, keyed), method=method, path=template, parameters=op.get('parameters', []),
                          schema=schemas[schema_name] if schema_name else root, preflight_supported=not schema_name)
            if args is None:
                return raw_json(result)
        stage = 'context'
        data = bound.prepare(group,args) if restricted else prepare(group, keyed, args)
        if generic_child:
            child = data['objectToChange']
            child['cdoTypeName'] = TABLES[group][0]
            data = dict(parentDataObject=child['parent'], objectToChange=child)
        body = payload(service.name, args, slots, data, root, schemas)
        stage = 'relationship'
        capture = bound.snapshot if restricted else snapshot
        before = await capture(group, args)
        if preview:
            result['preflight'] = dict(status='checks_passed', submission_state='not_submitted',
                                       write_permission='unverified', event_name=args['event_name'])
            return raw_json(result)
        stage = 'recheck'
        if await capture(group, args) != before:
            raise ValueError
        key = args.get('instance_id')
        path = template.replace('{key}', f"'{key}'" if fmt == 'odata' else key) if route_keyed else template
        stage = 'submission'
        result.update(route=template if restricted else path, event_name=args['event_name'], submission_state='unknown', request_evidence={},
                      readback_required=True, note='可能产生维护审计记录，须按原请求号核实，禁止自动重发。')
        reply = await native.request(method, path, body=body, response_formatter=raw_json,
                                     request_evidence=result['request_evidence'])
        if (result['request_evidence'].get('http_status', None if restricted else 200) != 200
                or not native._acknowledged(reply, method, strict=True)):
            raise ValueError
        stage = 'echo'
        response = echo(reply, data)
        count = shifts(response, data) if group == CALENDAR else None
        if restricted:
            bound.verify(group,response,data)
        stage = 'readback'
        if await capture(group, args) != before:
            raise ValueError
        result.update(submission_state='acknowledged', context_echo_verified=True, identity_readback_verified=True)
        if count is not None:
            result['returned_shift_count'] = count
    except (ValueError, KeyError, TypeError, AttributeError, OSError, IndexError, OverflowError, httpx.HTTPError) as exc:
        if stage == 'contract' and isinstance(exc, native.CertificateRejected):
            return raw_json(scope.channel_failure(preview=preview, certificate=True))
        result['stage'] = stage
        if result['submission_state'] == 'unknown':
            result['warning'] = '回执、关联或窗口未核实，请只读核查原事务，不重发。'
        else:
            result.update(write_enabled=False, error='核对现场事件声明、上下文字段、实例身份及持久化关联。')
            if preview and args is not None:
                result['preflight'] = dict(status='blocked', stage=stage, submission_state='not_submitted')
    return raw_json(result)
