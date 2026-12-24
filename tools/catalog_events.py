"""Allowlisted native draft and load events. Never submit object changes or replay events."""
import json
import httpx
from pathlib import Path
from typing import Literal

from tools import modeling_maintenance as native, catalog_maintenance_scope as extra
from tools import catalog_base_maintenance as bases
from tools.modeling_details import _has_next_link, raw_json
from tools.process_context import ReadContext
from tools.production_reporting import identifier

ROUTES = json.loads((Path(__file__).resolve().parents[1]/'core/catalog_event_routes.json').read_text('utf8'))
BY_SERVICE = {name: entity for entity, (name, _) in ROUTES.items()}
Entity = Literal[tuple(ROUTES)]
if (extra.SUPPLEMENT_EVENTS.keys() & (ROUTES.keys() | extra.ROUTES.keys())
        or {v[0] for v in extra.SUPPLEMENT_EVENTS.values()} & (BY_SERVICE.keys() | extra.BY_SERVICE.keys())):
    raise ValueError('Duplicate maintenance event mapping')
ALL_ROUTES = {**ROUTES, **extra.ROUTES, **extra.SUPPLEMENT_EVENTS}
ALL_SERVICES = {**BY_SERVICE, **extra.BY_SERVICE}
ERRORS = (ValueError, KeyError, TypeError, AttributeError, OSError, IndexError)


def service(entity):
    name, kind = ALL_ROUTES[entity]
    if kind not in ('NamedObjectRef', 'RevisionedObjectRef'):
        raise ValueError
    return native.MaintenanceService(name, entity, 'item', kind == 'RevisionedObjectRef')


def check(service, operation, keyed, op, root, schemas):
    event = 'Load' if keyed else 'New'
    if event not in op.get('declared_context_events', ()) or '200' not in op.get('responses', {}):
        raise ValueError
    params = op.get('parameters', [])
    if any(p.get('required') and p.get('in') != 'path' for p in params):
        raise ValueError
    keys = [p for p in params if p.get('in') == 'path']
    if len(keys) != int(keyed) or (keys and (keys[0]['name']!='key' or keys[0]['schema']['type']!='string')):
        raise ValueError
    advanced = operation == 'advanced_event'
    slot = 'firstEvent' if advanced else 'event'
    ctx = 'beforeEventData' if advanced else 'data'
    props = root['properties']
    if set(root.get('required', [])) - ({slot, ctx} if keyed else {slot}):
        raise ValueError
    def ref(prop, target):
        if prop.get('$ref') != '#/components/schemas/' + target or prop.get('readOnly'):
            raise ValueError
    ref(props[slot], 'EventToPerform')
    event_schema = schemas['EventToPerform']
    if (event_schema['properties']['eventName'].get('type') != 'string'
            or event_schema['properties']['eventName'].get('readOnly')
            or set(event_schema.get('required', [])) - {'eventName'}):
        raise ValueError
    if keyed or advanced:
        ref(props[ctx], service.name)
    if service.entity in extra.SUPPLEMENT_EVENTS and service.name not in extra.BASES:
        from tools.catalog_reads import SUPPLEMENT_FORMS
        model = 'MfgLineEntity' if service.entity == 'MfgLines' else SUPPLEMENT_FORMS[service.entity][2]
        if schemas[service.name]['properties']['objectChanges'].get('$ref') != '#/components/schemas/'+model:
            raise ValueError
    typed = service.name in extra.BASES
    if typed:
        bases.validate(service, schemas)
    if service.name in extra.BLOCKED:
        if not keyed or service.name not in ('ResourceMaint','SPCControlMaint','CIOUserQueryMaint','ES_DictionaryMaintEx'):
            raise ValueError
        kind = 'NamedObjectRef'
    else:
        kind = bases.kind(service) if typed else ALL_ROUTES[service.entity][1]
    ref(schemas[service.name]['properties']['objectToChange'], kind)
    if keyed:
        if set(schemas[service.name].get('required', [])) - {'objectToChange'}:
            raise ValueError
        fields = {'name':'string', 'instanceId':'string'}
        if typed:
            fields.update(cdoTypeName='string')
        if kind == 'BaseObjectRef':
            fields.pop('name')
        elif service.revisioned:
            fields.update(revision='string', useROR='boolean')
        if set(schemas[kind].get('required', [])) - set(fields):
            raise ValueError
        for k, typ in fields.items():
            prop = schemas[kind]['properties'][k]
            if prop.get('type') != typ or prop.get('readOnly'):
                raise ValueError
    return event


def returned_fields(reply, svc, schemas):
    """Expose declared property names with values, never raw object or credential data."""
    try:
        envelope = json.loads(reply)
    except (ValueError, TypeError):
        return []
    changes = envelope.get('objectChanges', envelope.get('ObjectChanges')) if isinstance(envelope, dict) else None
    if not isinstance(changes, dict):
        return []
    definition = schemas[svc.name]['properties'].get('objectChanges', {})
    model = definition.get('$ref', '').rsplit('/', 1)[-1]
    present = {k.casefold() for k, v in changes.items() if v is not None}
    return sorted(k for k in schemas.get(model, {}).get('properties', {})
                  if k.casefold() in present and k.casefold() not in native.SECRET_FIELDS)


def payload(service, operation, target, schema, schemas):
    slot = 'event' if operation == 'perform_event' else 'firstEvent'
    body = {slot: {'eventName': 'Load' if target else 'New'}}
    if service.name in extra.BASES and target:
        ctx = 'data' if operation == 'perform_event' else 'beforeEventData'
        body[ctx] = {'objectToChange': bases.reference(service, target)}
        return native.normalize_modeling_payload(service.name, body, schema, schemas, strict=True, allow_object_to_change=True)
    if target:
        return native.bind_event_target(service, operation, body, target, schema, schemas)
    return native.normalize_modeling_payload(service.name, body, schema, schemas, strict=True)


def identity(service, keyed, args):
    required = {'event_name'}
    if keyed:
        required.update(('instance_id', 'expected_name'))
        if service.revisioned:
            required.add('expected_revision')
    if (not isinstance(args, dict) or set(args) != required
            or any(not isinstance(v, str) or not v.strip() or v != v.strip() or not v.isprintable()
                   for v in args.values()) or args['event_name'] != ('Load' if keyed else 'New')):
        raise ValueError
    if not keyed:
        return None
    return target_identity(service, args)


def target_identity(service, args):
    target = dict(InstanceID=identifier(args['instance_id']), Name=args['expected_name'])
    if target['InstanceID'] == '0'*16:
        raise ValueError
    if service.revisioned:
        target['Revision'] = args['expected_revision']
    return target


async def verify_target(service, target):
    row = await ReadContext(1).get(service.entity, target['InstanceID'], params={'$select': ','.join(target)})
    if service.name in extra.BASES:
        bases.check_type(row, service.entity)
    if _has_next_link(row) or any(row[k] != v for k,v in target.items()):
        raise ValueError


async def handle(entity, operation, keyed, key_format, *, args=None, preview=False, schema_name='', concrete_entity=None):
    if entity in extra.BASES:
        if keyed:
            svc = bases.resolve(entity, operation, concrete_entity)
        elif entity in extra.BASE_DRAFT and concrete_entity is None:
            if args is not None and args != {'event_name': 'New'}:
                raise ValueError('基类集合只允许无参数 New。')
            svc = native.MaintenanceService(entity, '', 'item', entity in bases.VERSIONED)
        else:
            raise ValueError('基类集合 New 不接受 concrete_entity。')
    else:
        svc = service(entity)
    try:
        async with extra.channel(entity, not preview or args is not None):
            return await _handle(entity, operation, keyed, key_format, args, preview, schema_name, svc)
    except extra.ChannelError:
        return raw_json(extra.channel_failure(preview=preview and args is not None))


async def _handle(entity, operation, keyed, key_format, args, preview, schema_name, svc):
    stage = 'contract'
    result = dict(entity=entity, submission_state='not_submitted', effect_verified=False)
    try:
        typed = keyed and entity in extra.BASES
        draft = not keyed and entity in extra.BASE_DRAFT
        if draft:
            result.update(base_service=entity, response_scope='draft_only', verified_tls_required=True)
        if typed:
            result.update(concrete_entity=svc.entity, response_scope='identity_only')
        if operation not in native.EVENT_OPERATIONS:
            raise ValueError
        fmt = ('odata' if keyed else 'path') if key_format == 'auto' else key_format
        method, template = native._route(svc, operation, '0'*16 if keyed else None, fmt)
        op, root, schemas = await native._contract(svc, method, template)
        if preview and draft:
            result.update(method=method, path=template, selection_enabled=False)
        if preview and (entity in extra.ROUTES or entity in extra.SUPPLEMENT_EVENTS):
            result.update(method=method, path=template, parameters=op.get('parameters', []),
                          schema=schemas[schema_name] if schema_name else root, verified_tls_required=True,
                          response_scope='identity_only')
        empty_form = not keyed and entity in (extra.BLOCKED.keys() | extra.CONTEXT | {'RolePermissionsMaint'})
        if empty_form:
            from tools.catalog_context_events import check_envelope
            check_envelope(entity, operation, False, op, root, schemas, 'New', with_data=False)
            event = 'New'
        else:
            event = check(svc, operation, keyed, op, root, schemas)
        if preview:
            result.update(method=method, path=template, schema=schemas[schema_name] if schema_name else root,
                          parameters=op.get('parameters', []), write_enabled=True, event_entity=entity,
                          allowed_events=[event], preflight_supported=not schema_name,
                          preflight_fields=['event_name'] + (['instance_id', 'expected_name'] if keyed else [])
                          + (['expected_revision'] if keyed and svc.revisioned else []),
                          support_note='只提交一个事件，不传参数或变更。New 不提交保存，Load 需精确身份。均可能产生审计记录。')
            if keyed:
                result['target_binding'] = dict(context='data' if operation=='perform_event' else 'beforeEventData',
                    reference='objectToChange', default_event_key_format='odata',
                    identity_fields=['name','instanceId'] + (['revision','useROR'] if svc.revisioned else []))
            if draft:
                result.update(concrete_entity_required=False,
                              support_note='只初始化基类空表单，不选择子类、不保存。可能产生维护审计记录。')
            if typed:
                bases.describe(result, svc)
            if args is None:
                return raw_json(result)
        stage = 'identity'
        target = identity(svc, keyed, args)
        if target:
            await verify_target(svc, target)
        stage = 'payload'
        body = payload(svc, operation, target, root, schemas)
        if preview:
            result['preflight'] = dict(status='checks_passed', submission_state='not_submitted',
                                       write_permission='unverified', event_name=event)
            return raw_json(result)
        path = template
        if target:
            key = target['InstanceID']
            path = template.replace('{key}', f"'{key}'" if fmt=='odata' else key)
        stage = 'submission'
        result.update(route=path, event_name=event, submission_state='unknown', request_evidence={},
                      readback_required=True, note='可能产生维护审计记录。请按请求号核实，不要自动重发。')
        reply = await native.request(method, path, body=body, response_formatter=raw_json,
                                     request_evidence=result['request_evidence'])
        if (result['request_evidence'].get('http_status', 200) != 200
                or not native._acknowledged(reply, method, strict=True)):
            raise ValueError
        if target:
            stage = 'readback'
            result['target_echo'] = (bases.echo(reply, svc, target) if typed else
                                     native.event_target_echo(reply, target, svc.revisioned))
            await verify_target(svc, target)
            result['identity_readback_verified'] = True
            if entity in extra.BLOCKED:
                native.verify_named_echo(reply, target)
            if result['target_echo'] != 'matched':
                raise ValueError
        if entity in extra.SUPPLEMENT_EVENTS:
            stage = 'event_response'
            response = json.loads(reply, object_pairs_hook=bases.unique)
            changes = response.get('objectchanges')
            if not isinstance(changes, dict) or _has_next_link(response) or _has_next_link(changes):
                raise ValueError
            if 'error' in changes or 'errorcode' in changes:
                raise ValueError
            if target:
                if any(changes.get(k.lower()) not in (None, '', v) for k,v in target.items()):
                    raise ValueError
            elif response.get('objecttochange') or changes.get('instanceid'):
                raise ValueError
            result['response_scope'] = 'identity_only'
        elif draft:
            stage = 'draft_response'
            result['populated_change_fields'] = bases.draft_fields(reply, svc, schemas)
        elif empty_form:
            response = json.loads(reply, object_pairs_hook=bases.unique)
            changes = response.get('objectchanges')
            if (not isinstance(changes, dict) or _has_next_link(response) or _has_next_link(changes)
                    or response.get('objecttochange') or any(changes.get(k) for k in ('name','instanceid','revision'))
                    or 'error' in changes or 'errorcode' in changes):
                raise ValueError
            result['response_scope'] = 'draft_only'
        elif entity in extra.BLOCKED:
            result['response_scope'] = 'identity_only'
        elif typed or entity in extra.ROUTES:
            result['response_scope'] = 'identity_only'
        else:
            result['populated_change_fields'] = returned_fields(reply, svc, schemas)
        result['submission_state'] = 'acknowledged'
    except native.CertificateRejected:
        if result['submission_state'] == 'unknown':
            result['warning'] = '提交后无法核实，请按原请求号核对，不要重发。'
            return raw_json(result)
        return raw_json(extra.channel_failure(preview=preview and args is not None, certificate=True))
    except (*ERRORS, httpx.HTTPError):
        result['stage'] = stage
        if result['submission_state'] == 'unknown':
            result['warning'] = '回执、目标回显或回读未核实，禁止重发。'
        else:
            result.update(write_enabled=False, error='请核对事件声明、契约和目标身份。集合仅 New，实例仅 Load。')
            if preview and args is not None:
                result['preflight'] = dict(status='blocked', submission_state='not_submitted', stage=stage)
    return raw_json(result)
