"""Read-only evidence for catalog writes. No event execution or dynamic SQL identifiers."""
import hashlib
import json

from tools import catalog_reads
from tools.modeling_details import _has_next_link
from tools.process_context import ReadContext
from tools.production_reporting import query_rows, sql_number

# Scalar projections only. No hierarchy, versioning, account fields or collections.
COPYABLE = frozenset({
    'CommentTypes', 'Occupations', 'PriorityCodes', 'CARSeverities', 'KPITypes', 'KPITimeframes',
    'LogEntryTypes', 'BonusReasons', 'BuyReasons', 'RollupReasons', 'SellReasons',
})

PREFLIGHT = {
    'JobControls': ('create', 'update', 'delete'),
    'ProductionProcesses': ('create', 'update', 'delete', 'revise'),
    'RolePermissionses': ('create', 'update', 'delete'),
}

# Keep the write allowlist independent of additions to the read hierarchy.
WRITE_TYPES = {
    'JobControls': ('JobCauseCodes', 'JobModels', 'JobOrders', 'JobRepairCodes', 'JobStages', 'JobSymptomCodes'),
    'ProductionProcesses': ('ElectronicProcedures', 'MasterRecipes', 'MfgOrderProcedures'),
}
WRITE_BASE = {child: base for base, children in WRITE_TYPES.items() for child in children}
GUARDED = {**PREFLIGHT, **{child: PREFLIGHT[base] for child, base in WRITE_BASE.items()}}


class Blocked(ValueError):
    def __init__(self, code, message, issue=None):
        super().__init__(message)
        self.code = code
        self.evidence = {k: issue[k] for k in ('native_error_code', 'service_label') if issue and k in issue}


def read_failure(entity, error):
    if isinstance(error, Blocked):
        return error
    text = str(error)
    if entity in ('JobControls', 'ProductionProcesses') and ('2424886' in text or 'non-persistent field' in text.lower()):
        base = 'ProductionProcessBase' if entity == 'ProductionProcesses' else 'JobControl'
        return Blocked('2424886', f'{base} 非持久化字段无法核实目标或查重（2424886）。请按实际具体类型核对。')
    issue = catalog_reads.problem(entity, 'get', error)
    if issue:
        return Blocked(issue['error_code'], issue['error'], issue)
    return Blocked('unverified', f'{entity} 无法核实目标身份、权限或回读条件。')


async def sample_identity(entity):
    """Probe one visible identity only, never substitute it for a requested write target."""
    fields = ['InstanceID', 'Name']
    if 'revise' in GUARDED[entity]:
        fields.append('Revision')
    data = await ReadContext(1).get(entity, params={'$select': ','.join(fields), '$top': 1})
    rows = data.get('value')
    if rows == [] and not _has_next_link(data):
        raise Blocked('no_sample', '没有可用于核对详情读取能力的可见实例。')
    if not isinstance(rows, list) or len(rows) != 1:
        raise Blocked('unverified', '无法获取有效的身份样本。')
    return catalog_reads.project(rows[0], fields, {})


def check_state(entity, row):
    if (row.get('IsFrozen') is not False or row.get('InstanceLocked') is not False
            or _has_next_link(row)):
        raise Blocked('state_unverified', '对象冻结、锁定、状态未知或详情分页未完整读取。')
    if 'revise' in GUARDED[entity] and type(row.get('IsRevOfRcd')) is not bool:
        raise Blocked('state_unverified', '无法确认当前版本标记。')


async def package_counts(key):
    key = catalog_reads.instance(key)
    try:
        rows = await query_rows(
            f"SELECT (SELECT COUNT_BIG(*) FROM CPModelingInstance c WHERE c.ObjectInstanceId='{key}') AS PackageRows,"
            f"(SELECT COUNT_BIG(*) FROM ModelingInstanceLock l WHERE l.ParentId='{key}') AS LockRows")
        if len(rows) == 1:
            return {k: sql_number(rows[0][k], k, integer=True) for k in ('PackageRows', 'LockRows')}
    except (ValueError, KeyError, TypeError, OSError):
        pass
    raise ValueError('未能核实变更包及锁定记录。') from None


async def package_impact(entity, read_detail):
    result = {'entity': entity, 'view': 'change_package_impact', 'complete': False, 'status': 'unknown',
              'note': '按实例 ID 统计变更包明细行与锁记录。未核实包状态、审批、签名或写入权限。'}
    async def snapshot():
        detail = json.loads(await read_detail())
        row = detail['data']
        if not detail.get('complete') or _has_next_link(row) or not row.get('Name'):
            raise ValueError('目标不完整。')
        target = {k: row[k] for k in ('InstanceID', 'Name', 'Revision') if k in row}
        state = {k: row[k] for k in ('IsRevOfRcd', 'IsFrozen', 'InstanceLocked') if k in row}
        return target, state, await package_counts(target['InstanceID'])

    try:
        target, state, counts = await snapshot()
        if await snapshot() != (target, state, counts):
            raise ValueError('检查期间数据变化。')
        result.update(complete=True, target=target, counts=counts, lifecycle_state=state,
                      status='records_found' if any(counts.values()) else 'no_findings_in_scope')
    except (KeyError, TypeError, ValueError, AttributeError, OSError):
        result['error'] = '未能稳定核实对象身份、变更包明细或锁记录，不能推断无关联。'
    return result


async def copy_preview(entity, name, instance_id):
    if entity not in COPYABLE:
        raise ValueError('该实体不支持基础字段复制。')
    result = await catalog_reads.detail(entity, name, None, instance_id)
    row = result['data']
    if not result['complete'] or row.get('IsFrozen') is not False or row.get('InstanceLocked') is not False:
        raise ValueError('源对象状态不完整、已冻结或锁定。')
    counts = await package_counts(row['InstanceID'])
    if any(counts.values()):
        raise ValueError('源对象存在变更包或锁定记录，请先复核。')
    values = {}
    for field in ('Description', 'Notes'):
        text = row[field]
        if text is not None and not isinstance(text, str):
            raise ValueError('源对象基础字段类型异常。')
        if text:
            values[field.lower()] = text
    if entity == 'PriorityCodes':
        if type(row['RelativePriority']) is not int:
            raise ValueError('优先级未核实。')
        values['relativePriority'] = row['RelativePriority']
    source = {'instance_id': row['InstanceID'], 'name': row['Name']}
    canonical = json.dumps([entity, source, values], sort_keys=True, ensure_ascii=False, separators=(',', ':'))
    source['sha256'] = hashlib.sha256(canonical.encode('utf-8')).hexdigest()
    return {'entity': entity, 'view': 'copy_preview', 'complete': True, 'copy_from': source,
            'copy_fields': values, 'has_values': bool(values),
            'note': '仅复制所列非空基础字段。新名称通过 fields.name 指定，不复制成员、版本、权限、历史或变更包。'}


async def copy_payload(entity, fields, source):
    if (not isinstance(source, dict) or set(source) != {'instance_id', 'name', 'sha256'}
            or not all(isinstance(v, str) and v.strip() for v in source.values())
            or not isinstance(fields, dict) or set(fields) != {'name'}
            or not isinstance(fields['name'], str) or not fields['name'].strip()
            or fields['name'].strip().casefold() == source['name'].strip().casefold()):
        raise ValueError('须原样提供预览的 copy_from，fields 仅接受不同的新名称 name。')
    catalog_reads.instance(source['instance_id'])
    preview = await copy_preview(entity, source['name'], source['instance_id'])
    if preview['copy_from'] != source or not preview['has_values']:
        raise ValueError('源对象与预览不一致或无可复制字段，请重新核实。')
    return {**fields, **preview['copy_fields']}


def copy_result(raw, source, body):
    result = json.loads(raw)
    after = result.get('readback') or {}
    verified = (result.get('submission_state') == 'acknowledged' and not result.get('readback_required')
                and after.get('Name') == body['name'] and bool(after.get('InstanceID'))
                and after['InstanceID'].casefold() != source['instance_id'].casefold()
                and all(result.get('field_checks', {}).get(k[0].upper() + k[1:]) is True for k in body))
    result.update(copy_verified=verified, copy_from=source)
    if not verified:
        result.update(submission_state='unknown', readback_required=True)
    return result


async def revision_result(raw, entity, action, source, name, revision):
    result = json.loads(raw)
    switching = action == 'set_current'
    result['revision_verified'] = False
    try:
        after = result['readback']
        key = catalog_reads.instance(after['InstanceID'])
        same_instance = key.casefold() == source['InstanceID'].casefold()
        if (result.get('submission_state') != 'acknowledged' or result.get('readback_required')
                or after.get('Name') != name or after.get('Revision') != revision
                or after.get('IsRevOfRcd') is not switching or same_instance != switching):
            raise ValueError('目标回读不符。')
        current = await ReadContext(2).resolve(entity, {'Name': name, 'UseROR': True}, revisioned=True)
        if (current['InstanceID'] != source['InstanceID'] or current['Revision'] != source['Revision']
                or current.get('IsRevOfRcd') is not True or _has_next_link(current)):
            raise ValueError('当前版本未核实。')
        result.update(revision_verified=True, current_revision=current['Revision'])
    except (KeyError, ValueError, TypeError, AttributeError, OSError):
        result.update(submission_state='unknown', readback_required=True,
                      readback_error='未完整核实版本身份与 ROR，请核对原提交，不要自动重发。')
    return result
