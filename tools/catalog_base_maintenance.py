"""Typed instance operations on reviewed Maintenance bases. No fallback or type probing."""
import json
from tools import catalog_maintenance_scope as scope, catalog_reads as reads, modeling_maintenance as native
from tools.modeling_details import raw_json, _has_next_link

BILLS = {'BOMs': 'BOMMaint', 'ResourceBOMs': 'ResourceBOMMaint', 'ERPBOMs': 'ERPBOMMaint'}
VERSIONED = {'BillMaint', 'DataCollectionDefMaint', 'MaintenanceReqMaint', 'ProcessListMaint',
             'ProductionProcessMaint', 'RevisionedObjectMaint', 'ES_RDOsMaint'}
ES_BASE_CHILDREN = {
    'ES_NDOsMaint': ('Computers', 'FeederSlots', 'Params', 'ProductConversionPlans', 'TDAReasons', 'TDAs'),
    'ES_RDOsMaint': ('FeederPlans',),
}
GENERIC = ('NamedDataObjectEntitySubEntities', 'RevisionedObjectEntitySubEntities')


def candidates(group, operation, *, package_only=False):
    from tools.catalog_events import ROUTES
    if group not in scope.BASES or operation not in (*native.EVENT_OPERATIONS, 'update'):
        return []
    if operation == 'update' and group not in scope.BASE_PUT and not (package_only and group=='DataTransportMaint'):
        return []
    if group in ES_BASE_CHILDREN:
        return list(ES_BASE_CHILDREN[group])
    if group == 'BillMaint':
        return sorted(BILLS)
    if group == 'DataTransportMaint':
        return sorted(set(reads.IDENTITY_TYPES['DataTransports']) & scope.NAMES.keys())
    if group == 'Maintenance':
        children = set().union(*(reads.SUBTYPES[k] for k in GENERIC))
    elif group == 'DataCollectionDefMaint':
        children = {'UserDataCollectionDefs', 'DataPointCollectionDefs'}
    else:
        base = scope.BASES[group]
        children = set(reads.IDENTITY_TYPES.get(base, reads.SUBTYPES.get(base, ())))
    # Restrict generic bases to definitions already reviewed for native instance operations.
    return sorted(e for e in children & ROUTES.keys()
                  if group == 'Maintenance' or (ROUTES[e][1] == 'RevisionedObjectRef') == (group in VERSIONED))


def resolve(group, operation, child, *, package_only=False):
    from tools.catalog_events import ALL_ROUTES
    if not isinstance(child, str) or child not in candidates(group, operation, package_only=package_only):
        raise ValueError('请使用服务契约 concrete_entities 中明确的子类。禁止自动改道。')
    revisioned = group in VERSIONED or (group == 'Maintenance' and ALL_ROUTES[child][1] == 'RevisionedObjectRef')
    return native.MaintenanceService(group, child, 'item', revisioned)


def cdo(child):
    from tools.catalog_events import ALL_ROUTES
    name = BILLS[child] if child in BILLS else ALL_ROUTES[child][0]
    if not name.endswith('Maint'):
        raise ValueError
    return name[:-5]


def kind(svc):
    if svc.name == 'Maintenance':
        return 'BaseObjectRef'
    return 'RevisionedObjectRef' if svc.revisioned else 'NamedObjectRef'


def validate(svc, schemas):
    props = schemas[svc.name]['properties']
    model = svc.name.removesuffix('Maint') + 'Entity'
    if (props['objectChanges']['$ref'] != '#/components/schemas/' + model or model not in schemas
            or props['objectToChange']['$ref'] != '#/components/schemas/' + kind(svc)):
        raise ValueError
    prop = schemas[kind(svc)]['properties']['cdoTypeName']
    if prop.get('type') != 'string' or prop.get('readOnly'):
        raise ValueError


def reference(svc, target):
    ref = dict(instanceId=target['InstanceID'], cdoTypeName=cdo(svc.entity))
    if svc.name != 'Maintenance':
        ref['name'] = target['Name']
        if svc.revisioned:
            ref.update(revision=target['Revision'], useROR=False)
    return ref


def check_type(row, child):
    expected = cdo(child)
    for key, value in row.items():
        if key.casefold() == 'cdotypename' and value != expected:
            raise ValueError
        if key.casefold() == '@odata.type' and value != '#modeling.' + expected + 'Entity':
            raise ValueError


def unique(pairs):
    obj = {k.casefold(): v for k, v in pairs}
    if len(obj) != len(pairs):
        raise ValueError
    return obj


def draft_fields(reply, svc, schemas):
    response = json.loads(reply, object_pairs_hook=unique)
    changes = response.get('objectchanges')
    if not isinstance(changes, dict) or _has_next_link(response) or _has_next_link(changes):
        raise ValueError
    # The root InstanceID identifies the service context, not a persisted object.
    ref = response.get('objecttochange')
    for obj in ({} if ref is None else ref, changes):
        if not isinstance(obj, dict) or any(obj.get(k) for k in ('instanceid', 'name', 'revision')):
            raise ValueError
        if 'error' in obj or 'errorcode' in obj:
            raise ValueError
    model = svc.name.removesuffix('Maint') + 'Entity'
    return sorted(k for k in schemas[model]['properties']
                  if changes.get(k.casefold()) is not None and k.casefold() not in native.SECRET_FIELDS)


def echo(reply, svc, target):
    try:
        response = json.loads(reply, object_pairs_hook=unique)
        if not isinstance(response, dict) or _has_next_link(response):
            return 'conflict'
        ref = response.get('objecttochange')
        if ref is None:
            return 'missing'
        expected = reference(svc, target)
        if not isinstance(ref, dict) or ref.get('useror', False) is not False:
            return 'conflict'
        if any(ref.get(k.casefold()) != v for k, v in expected.items()):
            return 'conflict'
        changes = response.get('objectchanges')
        for obj in (ref, changes):
            if obj is None:
                continue
            if not isinstance(obj, dict):
                return 'conflict'
            check_type(obj, svc.entity)
            fields = target
            if any(obj.get(k.casefold()) not in (None, '', v) for k,v in fields.items()):
                return 'conflict'
            if obj.get('revision') and not svc.revisioned:
                return 'conflict'
        return 'matched'
    except (ValueError, TypeError, AttributeError):
        return 'conflict'


def describe(result, svc):
    result.update(concrete_entity=svc.entity, base_service=svc.name, concrete_entity_required=True,
                  cdo_type_name=cdo(svc.entity), verified_tls_required=True,
                  support_note='按具体集合复核 ID 和名称，版本对象须明确版本。仅调用所选基类，不自动切换服务。')
    if 'allowed_events' in result:
        binding = result['target_binding']
        binding['identity_fields'] = (['instanceId', 'cdoTypeName'] if svc.name == 'Maintenance'
                                      else binding['identity_fields'] + ['cdoTypeName'])
        result['response_scope'] = 'identity_only'
    else:
        result.update(maintenance_entity=svc.name)
        result['support_note'] += '必填 comments，仅支持单个变更包的关联或移除。'


async def discovery(group, operation, key_format, schema_name):
    service = native.MaintenanceService(group, '', 'item')
    result = json.loads(await native.get_contract(service, operation, True, key_format, schema_name))
    children = candidates(group, operation)
    result.update(concrete_entities=children, concrete_entity_required=bool(children),
                  write_enabled=False, preflight_supported=False, submission_state='not_submitted',
                  blocker='concrete_entity_required' if children else 'base_operation_restricted',
                  support_note=('请传 concrete_entity 查询该实例的维护契约。' if children else
                                '该基类未开放原生 PUT，请查询具体服务或专用工具。'))
    return raw_json(result)
