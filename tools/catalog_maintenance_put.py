"""Reviewed Maintenance PUT routes. One target, one action and no write retries."""
import httpx
from config import CAMSTAR_QUERY_BASE_URL
from core.http_client import get_client
from tools import catalog_events as events, catalog_reads, modeling_maintenance as native
from tools import catalog_base_maintenance as bases
from tools import catalog_maintenance_scope as extra, catalog_special as special
from tools.modeling_details import _has_next_link, raw_json
from tools.process_context import ReadContext
from tools.production_reporting import identifier, query_rows, sql_number

ASSIGN = 'changePackageToAssign'
REMOVE = 'changePackagesToRemove'
EDIT = 'objectChanges'
TEXT = ('description', 'notes')


def check(svc, op, root, schemas):
    keys = [p for p in op.get('parameters', []) if p.get('in') == 'path' or p.get('required')]
    if ('200' not in op['responses'] or len(keys) != 1 or keys[0]['in'] != 'path'
            or keys[0]['name'] != 'key' or keys[0]['schema']['type'] != 'string'
            or not keys[0].get('required') or root != schemas[svc.name]
            or set(root.get('required', ())) - {'comments', 'objectToChange'}):
        raise ValueError
    props = root['properties']
    if svc.name in extra.BASES:
        bases.resolve(svc.name, 'update', svc.entity, package_only=True)
        bases.validate(svc, schemas)
        kind = bases.kind(svc)
    elif svc.name in extra.PACKAGE_TARGETS:
        if extra.PACKAGE_TARGETS[svc.name] != svc.entity:
            raise ValueError
        kind = 'RevisionedObjectRef' if svc.revisioned else 'NamedObjectRef'
    elif svc.entity in extra.SUPPLEMENT_EVENTS or svc.entity in events.ROUTES or svc.entity in extra.PUT:
        kind = events.ALL_ROUTES[svc.entity][1]
    else:
        raise ValueError
    if (any(props[k].get('readOnly') for k in (ASSIGN, REMOVE, 'comments', 'objectToChange', 'dataVersion'))
            or props['comments']['type'] != 'string' or props['dataVersion']['type'] != 'integer'
            or props['dataVersion']['format'] != 'int32' or props[REMOVE]['type'] != 'array'):
        raise ValueError
    for prop, model in [(props[ASSIGN], 'NamedObjectRef'), (props[REMOVE]['items'], 'NamedObjectRef'),
                        (props['objectToChange'], kind)]:
        if prop['$ref'] != '#/components/schemas/' + model:
            raise ValueError
        fields = dict(name='string', instanceId='string')
        if model == 'BaseObjectRef':
            fields = dict(instanceId='string', cdoTypeName='string')
        elif model == 'RevisionedObjectRef':
            fields.update(revision='string', useROR='boolean')
        ref = schemas[model]
        if set(ref.get('required', ())) - fields.keys() or any(
                ref['properties'][k].get('readOnly') or ref['properties'][k]['type'] != typ
                for k, typ in fields.items()):
            raise ValueError
    if svc.entity in extra.SUPPLEMENT_EVENTS or svc.name in extra.BASES or svc.name in extra.PACKAGE_TARGETS:
        return []
    changes = props[EDIT]
    model = schemas[changes['$ref'].rsplit('/', 1)[-1]]
    if svc.entity in extra.PROFILE:
        if not special.scope(svc.entity, 'PUT', model)['write_enabled']:
            raise ValueError
    elif svc.entity in extra.ROUTES and svc.entity not in extra.TEXT:
        return []
    identity = {'name', 'revision'} if svc.revisioned else {'name'}
    if changes.get('readOnly') or set(model.get('required', ())) - identity:
        return []
    def writable(k):
        field = model['properties'].get(k, {})
        return field.get('type') == 'string' and not field.get('readOnly')
    return [k for k in TEXT if writable(k)] if all(map(writable, identity)) else []


def text(value):
    return isinstance(value, str) and bool(value.strip()) and value == value.strip() and value.isprintable()


def payload(svc, args, allowed, root, schemas):
    identity = {'instance_id', 'expected_name'}
    if svc.revisioned:
        identity.add('expected_revision')
    required = identity | {'fields'}
    if svc.entity in extra.PROFILE:
        required.add('special_profile')
    if (not isinstance(args, dict) or set(args) != required
            or not all(text(args[k]) for k in identity)):
        raise ValueError
    target = events.target_identity(svc, args)
    ref = dict(name=target['Name'], instanceId=target['InstanceID'])
    changes = dict(name=target['Name'])
    if svc.revisioned:
        ref.update(revision=target['Revision'], useROR=False)
        changes.update(revision=target['Revision'])
    fields = args['fields']
    if not isinstance(fields, dict) or not text(fields.get('comments')):
        raise ValueError
    version = fields.get('dataVersion', 0)
    if type(version) is not int or not 0 <= version <= 2147483647:
        raise ValueError
    action, = fields.keys() - {'comments', 'dataVersion'}
    value = fields[action]
    if svc.name in extra.BASES:
        if action not in (ASSIGN, REMOVE):
            raise ValueError
        ref = bases.reference(svc, target)
    body = dict(fields, objectToChange=ref)
    package = None
    if action == EDIT:
        if (not isinstance(value, dict) or not value or value.keys() - set(allowed)
                or not all(map(text, value.values()))):
            raise ValueError
        if svc.entity in extra.PROFILE:
            special.profile(svc.entity, 'PUT', dict(args, fields=value))
        body[action] = {**changes, **value}
    elif action in (ASSIGN, REMOVE) and svc.entity not in extra.PROFILE:
        package = package_ref(action, value)
    else:
        raise ValueError
    wire = native.normalize_modeling_payload(svc.name, body, root, schemas, strict=True, allow_object_to_change=True)
    if wire != body:
        raise ValueError
    return target, action, package, wire


def package_ref(action, value):
    if action == REMOVE:
        if not isinstance(value, list) or len(value) != 1:
            raise ValueError
        value = value[0]
    if (action not in (ASSIGN, REMOVE) or not isinstance(value, dict) or set(value) != {'name', 'instanceId'}
            or not text(value['name']) or identifier(value['instanceId']) == '0'*16):
        raise ValueError
    return value


def package_sql(key, pid):
    key, pid = identifier(key), identifier(pid)
    return f"""SELECT p.Name AS PackageName,p.ChangeCount AS PackageVersion,p.Status AS PackageStatus,
    p.CurrentStatusId AS StatusID,
    (SELECT COUNT_BIG(*) FROM CPModelingInstance c WHERE c.ObjectInstanceId='{key}') AS TotalRows,
    (SELECT COUNT_BIG(*) FROM CPModelingInstance c WHERE c.ObjectInstanceId='{key}'
        AND c.ParentId=p.ChangePackageId) AS MemberRows,
    (SELECT COUNT_BIG(*) FROM CPModelingInstance c WHERE c.ObjectInstanceId='{key}'
        AND c.ParentId=p.ChangePackageId AND c.IsReference=0) AS DirectRows,
    (SELECT COUNT_BIG(*) FROM ModelingInstanceLock l WHERE l.ParentId='{key}') AS LockRows
    FROM ChangePackage p WHERE p.ChangePackageId='{pid}'"""


async def membership(key, package, expected):
    row, = await query_rows(package_sql(key, package['instanceId']))
    def number(k):
        return sql_number(row[k], k, integer=True)
    if (row['PackageName'] != package['name'] or number('LockRows')
            or number('MemberRows') != expected or number('DirectRows') != expected
            or number('TotalRows') < expected):
        raise ValueError
    return (row['PackageStatus'], row['StatusID'], number('TotalRows') - expected, number('PackageVersion'))


async def snapshot(svc, target, changes, package, member, *, after=False):
    columns = list(target) + ['IsFrozen', 'InstanceLocked']
    if svc.revisioned:
        columns.append('IsRevOfRcd')
    columns.extend(k.title() for k in changes)
    key = target['InstanceID']
    if svc.entity in extra.PROFILE:
        if await special.net.locate(get_client(), '/api/' + svc.entity, target['Name']) != key:
            raise ValueError
        protected = {special.column(k) for k in special.OUTPUT[svc.entity]} | special.SNAPSHOT.get(svc.entity, set())
        columns.extend(sorted((protected | {'Description', 'Notes'}) - set(columns)))
    try:
        row = await ReadContext(1).get(svc.entity, key, params={'$select': ','.join(columns)})
    except ValueError as exc:
        issue = catalog_reads.problem(svc.entity, 'get', exc)
        if issue:
            raise catalog_reads.ReadIssue(issue) from None
        raise
    if svc.name in extra.BASES:
        bases.check_type(row, svc.entity)
    if svc.entity in extra.SUPPLEMENT_EVENTS or svc.name in extra.BASES or svc.name in extra.PACKAGE_TARGETS or svc.entity == 'ShopFloorSettingses':
        if not CAMSTAR_QUERY_BASE_URL.lower().startswith('https://'):
            raise ValueError
    if (_has_next_link(row) or any(row[k] != v for k, v in target.items())
            or row['IsFrozen'] is not False or row['InstanceLocked'] is not False
            or (svc.revisioned and type(row['IsRevOfRcd']) is not bool)):
        raise ValueError
    values = {k: row[k.title()] for k in changes}
    if changes and (values == changes) != after:
        raise ValueError
    state = await membership(key, package, member) if package else ()
    changed = {x.title() for x in changes}
    unchanged = {k: row[k] for k in columns if k not in changed}
    return unchanged, values, state


async def handle(entity, key_format, *, args=None, preview=False, schema_name='', concrete_entity=None):
    if entity in extra.PACKAGE_TARGETS:
        svc = native.MaintenanceService(entity, extra.PACKAGE_TARGETS[entity], 'item')
    elif entity in extra.BASES:
        svc = bases.resolve(entity, 'update', concrete_entity, package_only=True)
    else:
        svc = events.service(entity)
    try:
        async with extra.channel(entity, not preview or args is not None):
            return await _handle(entity, key_format, args, preview, schema_name, svc)
    except extra.ChannelError:
        return raw_json(extra.channel_failure(preview=preview and args is not None))


async def _handle(entity, key_format, args, preview, schema_name, svc):
    stage = 'contract'
    result = dict(entity=entity, submission_state='not_submitted', effect_verified=False, comments_verified=False)
    try:
        typed = entity in extra.BASES
        if typed:
            result.update(concrete_entity=svc.entity)
        method, template = native._route(svc, 'update', '0'*16, key_format)
        op, root, schemas = await native._contract(svc, method, template)
        allowed = check(svc, op, root, schemas)
        if preview:
            actions = ([] if entity in extra.PROFILE else [ASSIGN, REMOVE]) + ([EDIT] if allowed else [])
            if not actions:
                raise ValueError
            result.update(method=method, path=template, schema=schemas[schema_name] if schema_name else root,
                          parameters=op['parameters'], write_enabled=True, allowed_actions=actions,
                          writable_fields=['comments', 'dataVersion', *actions], metadata_fields=allowed,
                          preflight_supported=not schema_name, target_binding='objectToChange',
                          preflight_fields=['instance_id', 'expected_name', 'fields'] +
                                           (['expected_revision'] if svc.revisioned else []),
                          support_note='必填 comments，可选原始 dataVersion。一次仅一项操作，变更包必须指定 name 和 instanceId，移除传单元素数组。预查不证明写权限。')
            if entity in extra.PACKAGE_SERVICES:
                result.update(verified_tls_required=True, maintenance_entity=entity, identity_entity=svc.entity,
                              native_scope='package', object_changes_enabled=False)
            if entity in extra.SUPPLEMENT_EVENTS:
                result.update(verified_tls_required=True, maintenance_entity=svc.name, object_changes_enabled=False)
            if entity in extra.ROUTES:
                result.update(verified_tls_required=True, maintenance_entity=entity)
            if entity in extra.PROFILE:
                result['preflight_fields'].append('special_profile')
                result.update(special_profile_required=True, support_note='必填 comments 和绑定目标的 special_profile。仅修改 objectChanges 内的描述或备注，不修改权限、签名或关联。')
            if typed:
                bases.describe(result, svc)
            if args is None:
                return raw_json(result)
        stage = 'payload'
        target, action, package, body = payload(svc, args, allowed, root, schemas)
        changes = args['fields'].get(EDIT, {})
        result.update(action=action)
        stage = 'before'
        before = await snapshot(svc, target, changes, package, int(action == REMOVE))
        if preview:
            result['preflight'] = dict(status='checks_passed', submission_state='not_submitted',
                                       write_permission='unverified', action=action)
            return raw_json(result)
        stage = 'recheck'
        if before != await snapshot(svc, target, changes, package, int(action == REMOVE)):
            raise ValueError
        key = target['InstanceID']
        path = template.replace('{key}', f"'{key}'" if key_format == 'odata' else key)
        stage = 'submission'
        result.update(route=path, submission_state='unknown', request_evidence={}, readback_required=True)
        reply = await native.request(method, path, body=body, response_formatter=raw_json,
                                     request_evidence=result['request_evidence'])
        result['target_echo'] = (bases.echo(reply, svc, target) if typed else
                                 native.event_target_echo(reply, target, svc.revisioned))
        if (result['request_evidence'].get('http_status', 200) != 200
                or not native._acknowledged(reply, method, strict=True) or result['target_echo'] == 'conflict'
                or ((typed or entity in extra.SUPPLEMENT_EVENTS or entity in extra.PACKAGE_SERVICES or entity == 'ShopFloorSettingses') and result['target_echo'] != 'matched')):
            raise ValueError
        if entity in extra.PACKAGE_TARGETS:
            native.verify_named_echo(reply, target)
        stage = 'readback'
        after = await snapshot(svc, target, changes, package, int(action == ASSIGN), after=True)
        if before[0] != after[0] or before[2][:-1] != after[2][:-1]:
            raise ValueError
        result.update(submission_state='acknowledged', effect_verified=True, readback_required=False)
    except native.CertificateRejected:
        if result['submission_state'] == 'unknown':
            result['warning'] = '提交后无法核实，请按原请求号核对，不要重发。'
            return raw_json(result)
        return raw_json(extra.channel_failure(preview=preview and args is not None, certificate=True))
    except (*events.ERRORS, httpx.HTTPError, httpx.InvalidURL) as exc:
        result['stage'] = stage
        if result['submission_state'] == 'unknown':
            result['warning'] = '回执或业务效果未核实，请按请求号核对，禁止自动重发。'
        else:
            result.update(write_enabled=False, error='请检查维护契约、明确身份、操作字段、锁定状态和变更包成员关系。')
            if preview and args is not None:
                result['preflight'] = dict(status='blocked', submission_state='not_submitted', stage=stage)
        if isinstance(exc, catalog_reads.ReadIssue):
            result.update(exc.issue)
    return raw_json(result)
