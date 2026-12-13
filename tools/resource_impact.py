"""Bounded, read-only evidence for get_resource_details(view='deletion_impact')."""
import asyncio
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone

from tools import resource_execution as plans, resource_operations as ops
from tools.modeling_details import _has_next_link
from tools.process_context import ReadContext
from tools.production_reporting import identifier, query_rows, sql_boolean, sql_number


GROUP_LIMIT = 50
SPEC_LIMIT = 50
READ_ERRORS = (ValueError, KeyError, TypeError, AttributeError, OSError, sqlite3.Error)


def pending_plans(rid, name):
    """Do not initialize or migrate the plan database during an inspection."""
    path = plans.PLAN_DB.resolve()
    if not path.exists():
        return []
    keys = {'resource:' + rid.casefold(), 'resource-name:' + name.casefold()}
    matches = []
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=2)) as db:
        for plan_id, state, payload in db.execute(
                "SELECT id,state,payload FROM plans WHERE state IN ('in_flight','unknown')"):
            snap = json.loads(payload)['snapshot']
            if snap['environments'] != plans.environments():
                continue
            if keys.intersection(k.casefold() for k in snap['resources']) or any(
                dep['entity'] == 'Resources' and identifier(dep['id']).casefold() == rid.casefold()
                for dep in snap.get('dependencies', [])
            ):
                matches.append({'plan_id': plan_id, 'state': state})
    return matches


def ref_ids(refs):
    if not isinstance(refs, list):
        raise ValueError('成员集合缺失')
    ids = [ops.ref_id(r).upper() for r in refs]
    if len(set(ids)) != len(ids):
        raise ValueError('重复引用')
    return set(ids)


def group_membership(records, rid):
    """Reject incomplete subgroups, then propagate matching membership to ancestors."""
    direct, resolved, children = set(), set(), {}
    for key, row in records.items():
        if rid.upper() in ref_ids(row['Entries']):
            direct.add(key)
        if rid.upper() in ref_ids(row['ResolvedEntries']):
            resolved.add(key)
        children[key] = ref_ids(row['Groups'])
    done = set()

    def visit(key, ancestors):
        if key in ancestors or key not in records:
            raise ValueError('资源组循环或引用未解析')
        if key not in done:
            for child in children[key]:
                visit(child, ancestors | {key})
            done.add(key)

    for key in children:
        visit(key, set())
    included = direct | resolved
    while new := {k for k, links in children.items() if links & included} - included:
        included.update(new)
    return [{'instance_id': k, 'name': records[k]['Name'], 'direct': k in direct,
             'resolved': k in resolved, 'via_subgroup': bool(children[k] & included)}
            for k in sorted(included)]


async def resource_groups(rid, expected_count):
    ctx = ReadContext(GROUP_LIMIT + 1)
    page = await ctx.get('ResourceGroups', params={
        '$select': 'InstanceID,Name', '$orderby': 'Name,InstanceID', '$top': GROUP_LIMIT + 1})
    rows = page['value']
    if (not isinstance(rows, list) or len(rows) > GROUP_LIMIT or len(rows) != expected_count
            or _has_next_link(page)):
        raise ValueError('资源组清单不完整')
    records = {}
    for entry in rows:
        key = identifier(entry['InstanceID'])
        row = await ctx.get('ResourceGroups', key, {'$select': 'InstanceID,Name,Entries,Groups,ResolvedEntries'})
        if (key.upper() in records or row['InstanceID'] != key or not entry['Name']
                or row['Name'] != entry['Name'] or _has_next_link(row)):
            raise ValueError('组身份不一致或明细未读完')
        records[key.upper()] = row
    return group_membership(records, rid)


async def referencing_specs(groups):
    if not groups:
        return []
    keys = {identifier(row['instance_id']) for row in groups}
    values = ','.join("'" + k + "'" for k in sorted(keys))
    rows = await query_rows(
        f'SELECT TOP {SPEC_LIMIT + 1} s.SpecId,b.SpecName,s.SpecRevision,s.ResourceGroupId '
        'FROM Spec s LEFT JOIN SpecBase b ON s.SpecBaseId=b.SpecBaseId '
        f'WHERE s.ResourceGroupId IN ({values}) ORDER BY s.SpecId')
    if len(rows) > SPEC_LIMIT or any(identifier(r['ResourceGroupId']).upper() not in keys
                                    or not r['SpecName'] or not r['SpecRevision'] for r in rows):
        raise ValueError('规范关联不完整')
    if len({identifier(r['SpecId']).upper() for r in rows}) != len(rows):
        raise ValueError('重复规范')
    return rows


async def reference_counts(rid):
    rid = identifier(rid)
    rows = await query_rows(
        'SELECT r.ResourceId,'
        '(SELECT COUNT(*) FROM Container c JOIN CurrentStatus s ON c.CurrentStatusId=s.CurrentStatusId '
        'WHERE s.ResourceId=r.ResourceId) AS CurrentContainers,'
        '(SELECT COUNT(*) FROM A_Job j WHERE j.ResourceId=r.ResourceId '
        'AND j.CompleteDate IS NULL AND j.CancelDate IS NULL) AS OpenRepairJobs,'
        '(SELECT COUNT(*) FROM A_JobOrderDetail d WHERE d.ResourceId=r.ResourceId) AS RepairOrderDetails,'
        '(SELECT COUNT(*) FROM HistoryMainline h WHERE h.ResourceId=r.ResourceId) AS HistoryRows,'
        '(SELECT COUNT(*) FROM MaintenanceStatus m WHERE m.ResourceId=r.ResourceId) AS MaintenanceStatuses,'
        '(SELECT COUNT(*) FROM ResourceGroupEntries e WHERE e.EntriesId=r.ResourceId) AS DirectGroups,'
        '(SELECT COUNT(*) FROM ResourceGroup) AS GroupTotal '
        f"FROM ResourceDef r WHERE r.ResourceId='{rid}'")
    if len(rows) != 1 or rows[0]['ResourceId'] != rid:
        raise ValueError('设备引用统计身份不符')
    return {k: sql_number(rows[0][k], k, integer=True) for k in
            ('CurrentContainers', 'OpenRepairJobs', 'RepairOrderDetails', 'HistoryRows',
             'MaintenanceStatuses', 'DirectGroups', 'GroupTotal')}


async def inspect_resource(name, instance_id):
    report = {
        'view': 'deletion_impact', 'checked_at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
        'complete': False, 'deletion_supported': False, 'decision': 'unknown',
        'checks': {}, 'blockers': [], 'unknown': [],
        'limits': ['只核对当前连接可见的数据，跨服务读取不是事务快照。',
                   '未穷尽自定义字段、外部系统、工装及历史归档。未查到引用也不能据此删除设备。'],
    }
    checks = report['checks']

    def record(key, source, found, evidence):
        status = 'unknown' if found is None else 'found' if found else 'not_found'
        checks[key] = {'source': source, 'status': status, 'evidence': evidence}
        if found is None:
            report['unknown'].append(key)
        elif found:
            report['blockers'].append(key)

    try:
        target = await ops.read_resource(name, instance_id)
        rid = identifier(target['InstanceID'])
        actual = ops.name(target['Name'])
        if _has_next_link(target) or (instance_id and instance_id != rid) or (name and name.strip() != actual):
            raise ValueError('目标未核实')
    except READ_ERRORS:
        record('identity', 'Modeling/Resources', None, '设备未唯一匹配或读取失败，请用 list_resources 核对名称和实例 ID。')
        return report
    report['target'] = {'name': actual, 'instance_id': rid}
    state = None
    try:
        state = await ops.operational(target)
        if state['ResourceId'] != rid or state['ResourceName'] != actual:
            state = None
            raise ValueError('持久身份不匹配')
        frozen, locked = target['IsFrozen'], target['InstanceLocked']
        if type(frozen) is not bool or type(locked) is not bool or frozen != sql_boolean(state['IsFrozen'], '冻结'):
            raise ValueError('状态不一致')
        record('protection', 'Resources / ResourceDef', frozen or locked, {'frozen': frozen, 'locked': locked})
    except READ_ERRORS:
        record('protection', 'Resources / ResourceDef', None, '持久身份、锁定或冻结状态未核实。')
    try:
        if state is None:
            raise ValueError('设备状态未知')
        parent = ops.ref_id(target['ParentResource']) if target['ParentResource'] is not None else None
        children = ref_ids(target['ChildResources'])
        if (parent != (state['ParentResourceId'] or None)
                or len(children) != sql_number(state['ChildCount'], '子设备', integer=True)):
            raise ValueError('层级不一致')
        record('hierarchy', 'Resources / ResourceDef', bool(parent or children),
               {'parent_id': parent, 'child_ids': sorted(children)})
    except READ_ERRORS:
        record('hierarchy', 'Resources / ResourceDef', None, '父子设备关联缺失或不一致。')
    try:
        if state is None or not state['ProductionStatusId']:
            raise ValueError('未找到运行状态')
        identifier(state['ProductionStatusId'])
        sql_number(state['StatusChangeCount'], '运行状态变更计数', integer=True)
        refs = {k: state[k] for k in ('ActiveMfgOrderId', 'MfgOrderId', 'SetupId', 'ProductId', 'Run',
                                       'MaintenanceClassId') if state[k]}
        record('runtime', 'ResourceDef / ProductionStatus', bool(refs), refs)
    except READ_ERRORS:
        record('runtime', 'ResourceDef / ProductionStatus', None, '未能确认运行配置和工单。')
    try:
        pending = await asyncio.to_thread(pending_plans, rid, actual)
        record('pending', 'resource_plans.sqlite3', bool(pending), pending)
    except READ_ERRORS:
        record('pending', 'resource_plans.sqlite3', None, '当前环境的未决设备计划未核实。')
    try:
        assignments = await ops.maintenance_rows(rid)
        if any(r['ParentId'] != rid for r in assignments):
            raise ValueError('维护分配身份不一致')
        record('maintenance', 'AssignedMaintReq', bool(assignments),
               sorted({identifier(r['MaintenanceReqId']) for r in assignments}))
    except READ_ERRORS:
        record('maintenance', 'AssignedMaintReq', None, '维护要求未完整读取。')
    counts = None
    try:
        counts = await reference_counts(rid)
        for key, source in [('CurrentContainers', 'Container / CurrentStatus'), ('OpenRepairJobs', 'A_Job'),
                            ('RepairOrderDetails', 'A_JobOrderDetail'), ('HistoryRows', 'HistoryMainline'),
                            ('MaintenanceStatuses', 'MaintenanceStatus'), ('DirectGroups', 'ResourceGroupEntries')]:
            record(key, source, counts[key] > 0, counts[key])
    except READ_ERRORS:
        record('reference_counts', 'Query/AdHoc', None, '容器、维修、历史、保养状态及组引用计数未核实。')
    try:
        if counts is None:
            raise ValueError('组总数未知')
        groups = await resource_groups(rid, counts['GroupTotal'])
        if counts['DirectGroups'] != sum(g['direct'] for g in groups):
            raise ValueError('组成员不一致')
        record('groups', 'Modeling/ResourceGroups', bool(groups), groups)
    except READ_ERRORS:
        groups = None
        record('groups', 'Modeling/ResourceGroups', None, '资源组或子组未完整核对，检查权限、分页、循环和数量上限。')
    try:
        if groups is None:
            raise ValueError('组范围未知')
        specs = await referencing_specs(groups)
        record('specs', 'Spec / SpecBase', bool(specs), specs)
    except READ_ERRORS:
        record('specs', 'Spec / SpecBase', None, '工序规范关联未核实。')
    try:
        after = await ops.read_resource(actual, rid)
        if state is None or _has_next_link(after) or any(after[k] != target[k] for k in
                ('Name', 'InstanceID', 'IsFrozen', 'InstanceLocked', 'ParentResource', 'ChildResources')):
            raise ValueError('设备身份或配置变化')
        latest = await ops.operational(after)
        sql_number(state['ResourceChangeCount'], '资源变更计数', integer=True)
        if state != latest:
            raise ValueError('持久状态变化')
        record('changed', 'Resources / ProductionStatus', False, '首尾设备身份和运行状态一致。')
    except READ_ERRORS:
        record('changed', 'Resources / ProductionStatus', None, '设备或运行状态发生变化，或无法复核，请重新检查。')
    report['complete'] = not report['unknown']
    report['decision'] = 'blocked' if report['blockers'] else 'unknown' if report['unknown'] else 'no_findings_in_scope'
    return report
