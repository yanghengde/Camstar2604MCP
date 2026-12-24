"""Shared native Modeling maintenance routes with live contract validation."""
from dataclasses import dataclass
import json
import re
from typing import Literal

from core.http_client import request
from core.modeling_payload import normalize_modeling_payload
from tools.modeling_details import raw_json
from tools import electronics_catalog as es
from tools.process_context import ReadContext


@dataclass(frozen=True)
class MaintenanceService:
    name: str
    entity: str
    result_prefix: str
    revisioned: bool = False


KeyFormat = Literal['path', 'odata']
EventKeyFormat = Literal['auto', 'path', 'odata']
EVENT_OPERATIONS = ('perform_event', 'advanced_event')
MaintenanceOperation = Literal['perform_event', 'advanced_event', 'selection_values', 'update']
ROUTES = {
    'perform_event': ('POST', '/PerformEvent'),
    'advanced_event': ('POST', '/AdvancedPerformEvent'),
    'selection_values': ('POST', '/RequestSelectionValues'),
    'update': ('PUT', ''),
}
SECRET_FIELDS = {'password', 'passwd', 'passphrase', 'esignaturepassword', 'token', 'authorization', 'credential'}


def _route(service, operation, instance_id, key_format):
    if key_format not in ('path', 'odata'):
        raise ValueError('不支持的维护服务键格式。')
    method, suffix = ROUTES[operation]
    key = ''
    if instance_id is not None:
        if not re.fullmatch(r'[0-9a-fA-F]{16}', instance_id):
            raise ValueError('请使用实际的 16 位 InstanceID。')
        key = '({key})' if key_format == 'odata' else '/{key}'
    elif operation == 'update' or key_format == 'odata':
        raise ValueError('该路由须提供 InstanceID。')
    return method, f'/api/{service.name}' + key + suffix


def context_events(doc, *, security=False):
    description = doc.get('info', {}).get('description', '')
    if not isinstance(description, str):
        return []
    text = re.sub(r'<[^>]*>', '', description)
    _, marker, events = text.partition('List of events:')
    allowed = {'Load', 'New'}
    if security:
        allowed.update(('LoadPermissionsGroup', 'LoadPermissionsUser'))
    return sorted(allowed & {v.strip() for v in events.split(';')}) if marker else []


class CertificateRejected(ValueError):
    pass


async def read_operation_contract(group, method, path):
    raw = await request('GET', f'/swagger/{group}/swagger.json', response_formatter=raw_json)
    if isinstance(raw, str) and raw.startswith('❌ Request failed:') and 'CERTIFICATE_VERIFY_FAILED' in raw:
        raise CertificateRejected('维护服务 HTTPS 证书验证失败。')
    try:
        doc = json.loads(raw)
        op = doc['paths'][path][method.lower()]
        if not isinstance(op, dict):
            raise TypeError
        if path.endswith(('/PerformEvent', '/AdvancedPerformEvent')):
            op = {**op, 'declared_context_events': context_events(doc, security=group == 'V4_ServiceSecurity')}
        if group == 'ProcessTimerMaint' and path.endswith('/PerformEvent'):
            names = re.findall(r'\b(?:Freeze|UnFreeze|AssignChangePackage|RemoveChangePackages)\b',
                               doc.get('info', {}).get('description', ''))
            op = {**op, 'declared_lifecycle_events': sorted(set(names))}
        return op, doc.get('components', {}).get('schemas', {})
    except (ValueError, KeyError, TypeError, AttributeError):
        raise ValueError(f'现场 Swagger 无法确认 {method} {path}。') from None


def request_body_schema(op, schemas, method, path):
    try:
        schema = op['requestBody']['content']['application/json']['schema']
        if '$ref' in schema:
            ref = schema['$ref']
            if not ref.startswith('#/components/schemas/'):
                raise KeyError(ref)
            schema = schemas[ref.rsplit('/', 1)[1]]
        if schema.get('type') != 'object':
            raise TypeError
    except (ValueError, KeyError, TypeError, AttributeError):
        raise ValueError(f'现场 Swagger 无法确认 {method} {path} 的 JSON 契约。') from None
    return schema


async def _contract(service, method, path):
    op, schemas = await read_operation_contract(service.name, method, path)
    return op, request_body_schema(op, schemas, method, path), schemas


def _check_credentials(value):
    if isinstance(value, dict):
        for key, child in value.items():
            if key.casefold() in SECRET_FIELDS:
                raise ValueError('维护服务使用当前连接的 MES 身份，工具参数须省略口令和令牌。')
            _check_credentials(child)
    elif isinstance(value, list):
        for child in value:
            _check_credentials(child)


def _event(name, parameters):
    if not name or name != name.strip() or not name.strip():
        raise ValueError('请提供明确的、已知的原生事件名。')
    result = {'eventName': name}
    if parameters is not None:
        for parameter in parameters:
            if not isinstance(parameter, dict):
                raise ValueError('事件参数须为 name/value 对象。')
            for key, value in parameter.items():
                if key.casefold() == 'name' and isinstance(value, str) and value.strip().casefold() in SECRET_FIELDS:
                    raise ValueError('事件参数须省略口令和令牌。')
        result['parameters'] = parameters
    return result


def _check_target(body, target):
    for context in (body, body.get('data'), body.get('beforeEventData'), body.get('afterEventData')):
        if context is None:
            continue
        if any(key in context for key in ('user', 'employee', 'serverName', 'isRemoteService', 'liveRelayInfo')):
            raise ValueError('维护服务身份和连接由当前会话确定。')
        ref = context.get('objectToChange')
        if target is None or ref is None:
            continue
        if not isinstance(ref, dict) or ref.get('useROR') is True or any(
            ref.get(key) is not None and ref[key] != target.get(field)
            for key, field in (('name', 'Name'), ('revision', 'Revision'), ('instanceId', 'InstanceID'))
        ):
            raise ValueError('请求体 ObjectToChange 与路径指定的目标不一致。')


def bind_event_target(service, operation, body, target, schema, schemas):
    """Bind only keyed events, after resolving the exact entity and canonicalizing caller fields."""
    _check_target(body, target)
    ref = {'instanceId': target['InstanceID'], 'name': target['Name']}
    if service.revisioned:
        ref.update(revision=target['Revision'], useROR=False)
    if any(not isinstance(v, str) or not v.strip() for k, v in ref.items() if k != 'useROR'):
        raise ValueError('原生事件的目标身份不完整。')
    bound = dict(body)
    contexts = ('data',) if operation == 'perform_event' else ('beforeEventData', 'afterEventData')
    for key in contexts:
        context = body.get(key, {})
        if not isinstance(context, dict):
            raise ValueError('事件上下文须为对象。')
        if key == 'afterEventData' and 'objectToChange' not in context:
            continue
        supplied = context.get('objectToChange', {})
        if not isinstance(supplied, dict) or any(k in supplied and supplied[k] != v for k, v in ref.items()):
            raise ValueError('事件目标不能使用空引用或冲突的身份字段。')
        bound[key] = {**context, 'objectToChange': {**supplied, **ref}}
    return normalize_modeling_payload(service.name, bound, schema, schemas, strict=True, allow_object_to_change=True)


def verify_named_echo(response, target):
    # Additional strict check for service-name routes. Reject contradictory change data.
    from tools.catalog_base_maintenance import unique
    data = json.loads(response, object_pairs_hook=unique)
    if event_target_echo(response, target, False) != 'matched':
        raise ValueError
    changes = data.get('objectchanges')
    if changes is not None and (not isinstance(changes, dict)
            or changes.get('name') not in (None, '', target['Name'])
            or changes.get('instanceid') not in (None, '', target['InstanceID'])
            or 'error' in changes or 'errorcode' in changes):
        raise ValueError


def event_target_echo(response, target, revisioned):
    """The root InstanceID belongs to the maintenance service, not the edited entity."""
    try:
        data = json.loads(response)
    except (ValueError, TypeError):
        return 'missing'
    if not isinstance(data, dict):
        return 'missing'
    refs = [v for k, v in data.items() if k.casefold() == 'objecttochange']
    if not refs or refs == [None]:
        return 'missing'
    if len(refs) != 1 or not isinstance(refs[0], dict):
        return 'conflict'
    ref = {k.casefold(): v for k, v in refs[0].items()}
    fields = ('InstanceID', 'Name', 'Revision') if revisioned else ('InstanceID', 'Name')
    if len(ref) != len(refs[0]) or ('useror' in ref and ref['useror'] is not False) or any(
        ref.get(k.casefold()) not in (None, '', target[k]) for k in fields
    ):
        return 'conflict'
    return 'matched' if all(ref.get(k.casefold()) == target[k] for k in fields) else 'missing'


def _error(error):
    return raw_json({'submission_state': 'not_submitted', 'error': str(error)})


def _package_action(body):
    if not body:
        return False
    for key in ('event', 'firstEvent', 'secondEvent'):
        event = body.get(key) or {}
        if str(event.get('eventName', '')).casefold() in ('assignchangepackage', 'removechangepackages'):
            return True
    return any(isinstance(ctx, dict) and any(k in ctx for k in (
        'changePackageToAssign', 'changePackagesToRemove', 'changePackagesToRemove-Expanded'))
        for ctx in (body, body.get('data'), body.get('beforeEventData'), body.get('afterEventData')))


def _acknowledged(response, method, *, strict=False):
    if not isinstance(response, str):
        return False
    if response.startswith(f'✅ {method} succeeded (HTTP '):
        return True
    try:
        data = json.loads(response)
    except ValueError:
        return False
    return (isinstance(data, dict) and bool(data)
            and not any(k.casefold() in ('error', 'errorcode') or
                        (k.casefold() in ('ok', 'success') and (v is not True if strict else v is False))
                        for k, v in data.items()))


async def invoke(service, operation, payload, instance_id=None, expected_name=None, expected_revision=None,
                 key_format='path', selection_values_expression=None):
    if service.name == 'ProcessTimerMaint' and operation != 'selection_values':
        return _error('ProcessTimerMaint 原生写入仅供核对契约，事件目标绑定尚未验证。')
    try:
        if key_format == 'auto' and operation in EVENT_OPERATIONS:
            key_format = 'odata' if instance_id is not None else 'path'
        method, template = _route(service, operation, instance_id, key_format)
        op, schema, schemas = await _contract(service, method, template)
        if service.entity in es.SERVICES:
            if operation in EVENT_OPERATIONS:
                event = (payload.get('event') or payload.get('firstEvent') or {}).get('eventName')
                if event not in op.get('declared_context_events', []):
                    raise ValueError('现场维护契约未声明该事件。')
            if not service.revisioned and expected_revision is not None:
                raise ValueError('该实体无版本参数。')
        body = None
        if payload is not None:
            _check_credentials(payload)
            body = normalize_modeling_payload(
                service.name, payload, schema, schemas, strict=True, allow_object_to_change=True,
            )
        target = None
        if instance_id is not None:
            if not (expected_name and expected_name.strip()) or (
                service.revisioned and not (expected_revision and expected_revision.strip())
            ):
                required = '当前名称和明确版本' if service.revisioned else '当前名称'
                raise ValueError(f'按 ID 执行时须提供目标的{required}。')
            ref = {'InstanceID': instance_id, 'Name': expected_name}
            if service.revisioned:
                ref['Revision'] = expected_revision
            target = await ReadContext(1).resolve(service.entity, ref, revisioned=service.revisioned)
        keyed_event = operation in EVENT_OPERATIONS and target is not None
        if keyed_event:
            body = bind_event_target(service, operation, body, target, schema, schemas)
        elif body is not None:
            _check_target(body, target)
            if target is None and any(str((body.get(k) or {}).get('eventName', '')).casefold()
                                      in ('freeze', 'unfreeze') for k in ('event', 'firstEvent', 'secondEvent')):
                raise ValueError('冻结或解冻事件须指定明确的实例。')
        params = None
        if selection_values_expression is not None:
            if not any(p.get('name') == 'selectionValuesExpression' and p.get('in') == 'query'
                       for p in op.get('parameters', [])):
                raise ValueError('现场契约未声明选择值表达式参数。')
            params = {'selectionValuesExpression': selection_values_expression}
        package = operation != 'selection_values' and _package_action(body)
        if package:
            from tools.catalog_write_checks import package_counts
            if target is None:
                raise ValueError('变更包操作需要明确目标实例。')
            before = await package_counts(instance_id)
        path = template
        if instance_id is not None:
            key = f"'{instance_id}'" if key_format == 'odata' else instance_id
            path = template.replace('{key}', key)
    except (ValueError, KeyError, TypeError) as exc:
        return _error(exc)

    if operation == 'selection_values':
        return await request(method, path, body={} if body is None else body, params=params, response_formatter=raw_json)
    result = {'route': path, f'{service.result_prefix}_instance_id': instance_id,
              'submission_state': 'unknown', 'effect_verified': False, 'readback_required': True,
              'note': '回执和对象回读不证明事件效果，须核对原事务与审计记录，不能自动重发。'}
    if package:
        result['package_before'] = before
    if keyed_event:
        result['target_echo'] = 'missing'
    options = {}
    if operation in EVENT_OPERATIONS:
        options['request_evidence'] = result['request_evidence'] = {}
        if any(str((body.get(k) or {}).get('eventName', '')).casefold() == 'load'
               for k in ('event', 'firstEvent', 'secondEvent')):
            result['note'] = 'Load 可能伴随维护审计记录。按请求标识核对服务日志和事务，不能据回执判定只读或自动重发。'
    try:
        response = await request(method, path, body=body, params=params, response_formatter=raw_json, **options)
        if service.entity not in es.CONNECTORS:
            result['mes_response'] = response
        if _acknowledged(response, method):
            result['submission_state'] = 'acknowledged'
            if keyed_event:
                result['target_echo'] = event_target_echo(response, target, service.revisioned)
                if result['target_echo'] == 'conflict':
                    result.update(submission_state='unknown', readback_error='事件回执目标冲突，请核对原事务，不要重发。')
            if target is not None:
                result[f'{service.result_prefix}_after'] = await ReadContext(1).resolve(
                    service.entity, ref, revisioned=service.revisioned)
                if package:
                    result['package_after'] = await package_counts(instance_id)
    except (OSError, ValueError, KeyError, TypeError):
        result.update(submission_state='unknown', readback_error='未能确认提交回执或原目标回读。')
    return raw_json(es.public(result) if service.entity in es.CONNECTORS else result)


async def get_contract(service, operation, keyed, key_format, schema_name):
    try:
        use_key = operation == 'update' or (keyed and operation != 'selection_values')
        method, path = _route(service, operation, '0' * 16 if use_key else None, key_format)
        op, schema, schemas = await _contract(service, method, path)
        result = {'method': method, 'path': path, 'parameters': op.get('parameters', []),
                  'schema': schemas[schema_name] if schema_name else schema}
        fields = schemas.get(service.name, {}).get('properties', {})
        ref_type = fields.get('objectToChange', {}).get('$ref', '').rsplit('/', 1)[-1]
        if use_key and operation in EVENT_OPERATIONS and ref_type in ('NamedObjectRef', 'RevisionedObjectRef'):
            result['target_binding'] = {'context': 'data' if operation == 'perform_event' else 'beforeEventData',
                                        'reference': 'objectToChange', 'default_event_key_format': 'odata',
                                        'identity_fields': ['name', 'instanceId'] + (
                                            ['revision', 'useROR'] if ref_type == 'RevisionedObjectRef' else [])}
        from tools.catalog_maintenance_scope import BLOCKED, CONTEXT, BASES, SECURITY
        if service.name in SECURITY and operation != 'selection_values':
            result.update(write_enabled=False, blocker='security_context', preflight_supported=False)
        if service.name in BASES and operation != 'selection_values':
            result.update(write_enabled=False, blocker='base_or_abstract', preflight_supported=False)
        if service.name in CONTEXT and operation != 'selection_values':
            result.update(write_enabled=False, blocker='requires_context_event', preflight_supported=False)
        if service.name in BLOCKED and operation != 'selection_values':
            result.update(write_enabled=False, blocker=BLOCKED[service.name], preflight_supported=False)
        if service.name == 'ProcessTimerMaint' and operation != 'selection_values':
            result.update(write_enabled=False, support_note='路径键 Load 定位错误，OData 键 Load 未回显目标。切换 ROR 使用 revise_catalog_item。')
            if operation == 'perform_event':
                result['declared_lifecycle_events'] = op.get('declared_lifecycle_events', [])
        return raw_json(result)
    except (TypeError, KeyError, ValueError) as exc:
        return _error(exc)


async def update(service, instance_id, expected_name, fields, key_format, expected_revision=None):
    if not fields:
        return _error(f'请提供明确的 {service.name} 维护字段。')
    return await invoke(service, 'update', fields, instance_id, expected_name, expected_revision, key_format)


async def perform_event(service, event_name, parameters, fields, instance_id, expected_name, key_format,
                        expected_revision=None):
    try:
        body = {'event': _event(event_name, parameters)}
        if fields is not None:
            if instance_id is None:
                raise ValueError(f'{service.name} 集合 PerformEvent 契约仅接收 event。')
            body['data'] = fields
    except (ValueError, TypeError) as exc:
        return _error(exc)
    return await invoke(service, 'perform_event', body, instance_id, expected_name, expected_revision, key_format)


async def advanced_event(service, first_event_name, first_parameters, second_event_name, second_parameters,
                         before_event_data, after_event_data, instance_id, expected_name, key_format,
                         expected_revision=None):
    try:
        if first_event_name is None and second_event_name is None:
            raise ValueError('至少提供一个明确的原生事件名。')
        body = {}
        if first_event_name is not None:
            body['firstEvent'] = _event(first_event_name, first_parameters)
        elif first_parameters is not None:
            raise ValueError('提供第一事件参数时须同时提供第一事件名称。')
        if second_event_name is not None:
            body['secondEvent'] = _event(second_event_name, second_parameters)
        elif second_parameters is not None:
            raise ValueError('提供第二事件参数时须同时提供第二事件名称。')
        if before_event_data is not None:
            body['beforeEventData'] = before_event_data
        if after_event_data is not None:
            body['afterEventData'] = after_event_data
    except (ValueError, TypeError) as exc:
        return _error(exc)
    return await invoke(service, 'advanced_event', body, instance_id, expected_name, expected_revision, key_format)
