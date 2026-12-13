"""Read-only reverse references for one verified data collection revision."""
import asyncio
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone

from config import CAMSTAR_BASE_URL, CAMSTAR_SHOPFLOOR_BASE_URL
from tools import collection_modeling, collection_submission, resource_execution
from tools.modeling_details import _has_next_link
from tools.process_context import ReadContext
from tools.production_reporting import identifier, query_rows, sql_boolean, sql_number

LIMIT = 50
ZERO = '0' * 16
READ_ERRORS = (ValueError, TypeError, KeyError, AttributeError, OSError, sqlite3.Error)


def key(value):
    if value in (None, '', ZERO):
        raise ValueError('缺少有效实例 ID。')
    return identifier(value)


async def locate(ref, kind):
    ctx = ReadContext(4)
    if 'InstanceID' in ref:
        key(ref['InstanceID'])
    obj = await ctx.resolve('DataCollectionDefs', ref)
    did = key(obj['InstanceID'])
    if _has_next_link(obj) or type(obj['IsRevOfRcd']) is not bool:
        raise ValueError('采集版本状态未核实。')
    matches = []
    for candidate, entity in collection_modeling.ENTITIES.items():
        page = await ctx.get(entity, params={'$filter': f"InstanceID eq '{did}'",
                             '$select': 'InstanceID,Name,Revision,IsRevOfRcd', '$top': 2})
        rows = page['value']
        if not isinstance(rows, list) or len(rows) > 1 or _has_next_link(page):
            raise ValueError('子类型查询不完整。')
        if rows:
            if any(rows[0][k] != obj[k] for k in ('InstanceID', 'Name', 'Revision', 'IsRevOfRcd')):
                raise ValueError('基类和子类身份不一致。')
            matches.append(candidate)
    if len(matches) != 1 or kind not in ('base', matches[0]):
        raise ValueError('采集定义类型不匹配。')
    return {'instance_id': did, 'base_id': key(obj['Base']['InstanceId']), 'kind': matches[0],
            'name': collection_modeling.name(obj['Name']), 'revision': collection_modeling.name(obj['Revision']),
            'is_ror': obj['IsRevOfRcd'], 'frozen': obj.get('IsFrozen'), 'locked': obj.get('InstanceLocked')}


async def version_token(target):
    did = key(target['instance_id'])
    rows = await query_rows(
        'SELECT d.DataCollectionDefId,d.DataCollectionDefBaseId,d.DataCollectionDefRevision,d.IsFrozen,'
        'd.ChangeCount,b.DataCollectionDefName,b.RevOfRcdId,b.ChangeCount AS BaseCount,'
        'currentRev.DataCollectionDefRevision AS CurrentRevision '
        'FROM DataCollectionDef d JOIN DataCollectionDefBase b ON b.DataCollectionDefBaseId=d.DataCollectionDefBaseId '
        'LEFT JOIN DataCollectionDef currentRev ON currentRev.DataCollectionDefId=b.RevOfRcdId '
        'AND currentRev.DataCollectionDefBaseId=b.DataCollectionDefBaseId '
        f"WHERE d.DataCollectionDefId='{did}'")
    if len(rows) != 1:
        raise ValueError('版本记录不唯一。')
    row = rows[0]
    if (row['DataCollectionDefId'] != did or row['DataCollectionDefBaseId'] != target['base_id']
            or row['DataCollectionDefName'] != target['name'] or row['DataCollectionDefRevision'] != target['revision']
            or (key(row['RevOfRcdId']) == did) != target['is_ror'] or not row['CurrentRevision']
            or (row['CurrentRevision'] == target['revision']) != target['is_ror']
            or sql_boolean(row['IsFrozen'], '冻结') != target['frozen']):
        raise ValueError('版本身份或 ROR 不一致。')
    for field in ('ChangeCount', 'BaseCount'):
        sql_number(row[field], field, integer=True)
    return row


# Only reviewed table/column literals are interpolated. Query parameters are validated IDs.
SOURCES = {
    'TxnMap': ('TxnMapId', 'DataCollectionDefinition', 'SpecId'),
    'MaintenanceReq': ('MaintenanceReqId', 'DataCollectionDef', 'MaintenanceReqId'),
    'A_MaintenanceReqChecklist': ('MaintenanceReqChecklistId', 'DataCollectionDef', 'MaintenanceReqId'),
    'A_JobModelDetail': ('JobModelDetailId', 'DataCollectionDef', 'JobModelId'),
    'A_JobModelDetailChecklist': ('JobModelDetailChecklistId', 'DataCollectionDef', 'JobModelDetailId'),
    'TaskItem': ('TaskItemId', 'DataCollectionDef', 'TaskListId'),
}


def reference_mode(row, target):
    fixed, base = row['FixedId'], row['BaseId']
    if fixed == target['instance_id'] and base in (None, '', ZERO):
        return 'fixed'
    if base == target['base_id'] and fixed in (None, '', ZERO):
        return 'ror'
    raise ValueError('引用的版本 ID 与基类 ID 无法唯一解释。')


async def references(source, target):
    row_id, column, owner = SOURCES[source]
    did, bid = key(target['instance_id']), key(target['base_id'])
    extra = joins = ''
    if source == 'TxnMap':
        extra = (',b.SpecName,s.SpecRevision,t.TxnToUse,t.Required,t.Sequence,'
                 '(SELECT COUNT(*) FROM Container c JOIN CurrentStatus cs ON c.CurrentStatusId=cs.CurrentStatusId '
                 'WHERE cs.SpecId=t.SpecId) AS CurrentContainers')
        joins = ' LEFT JOIN Spec s ON s.SpecId=t.SpecId LEFT JOIN SpecBase b ON b.SpecBaseId=s.SpecBaseId'
    rows = await query_rows(
        f'SELECT TOP {LIMIT + 1} t.{row_id} AS RowId,t.{owner} AS OwnerId,'
        f't.{column}Id AS FixedId,t.{column}BaseId AS BaseId{extra} FROM {source} t{joins} '
        f"WHERE t.{column}Id='{did}' OR t.{column}BaseId='{bid}' ORDER BY t.{row_id}")
    if len(rows) > LIMIT or len({key(r['RowId']).upper() for r in rows}) != len(rows):
        raise ValueError('引用过多或重复。')
    results = []
    for row in rows:
        mode = reference_mode(row, target)
        item = {'mode': mode, 'uses_target_now': mode == 'fixed' or target['is_ror'],
                'owner_id': key(row['OwnerId']), 'row_id': row['RowId']}
        if source == 'TxnMap':
            item.update(spec=collection_modeling.name(row['SpecName']),
                        revision=collection_modeling.name(row['SpecRevision']),
                        transaction=row['TxnToUse'], sequence=row['Sequence'],
                        current_containers=sql_number(row['CurrentContainers'], '当前容器数', integer=True),
                        required=sql_boolean(row['Required'], '采集要求'))
        results.append(item)
    return results


async def historical_usage(did):
    did = key(did)
    rows = await query_rows(
        'SELECT d.DataCollectionDefId,d.SPCChartDefGroupId,'
        '(SELECT COUNT(*) FROM DataPointHistory h WHERE h.DataCollectionDefId=d.DataCollectionDefId) AS PointHistory,'
        '(SELECT COUNT(*) FROM DataPointHistoryDetail h WHERE h.DataCollectionDefId=d.DataCollectionDefId) AS PointDetails,'
        '(SELECT COUNT(*) FROM CollectDataHistory h WHERE h.DataCollectionDefId=d.DataCollectionDefId) AS CollectionHistory,'
        '(SELECT COUNT(*) FROM CollectDataPointsHistory h WHERE h.DataPointCollectionId=d.DataCollectionDefId) AS GroupHistory,'
        '(SELECT COUNT(*) FROM DataPointHistory h JOIN HistoryMainline m ON m.HistoryMainlineId=h.HistoryMainlineId '
        "WHERE h.DataCollectionDefId=d.DataCollectionDefId AND m.TxnTypeName='CollectResourceData') AS ResourceHistory,"
        '(SELECT COUNT(*) FROM AddSPCAnnotationHistory h WHERE h.DataCollectionDefId=d.DataCollectionDefId) AS SPCAnnotations,'
        '(SELECT COUNT(*) FROM CompleteMaintHistoryDetails h WHERE h.DataCollectionDefId=d.DataCollectionDefId) AS CompletedMaintenance,'
        '(SELECT COUNT(*) FROM ActivityTemplate a WHERE a.DataCollectionDefId=d.DataCollectionDefId) AS ActivityTemplates '
        f"FROM DataCollectionDef d WHERE d.DataCollectionDefId='{did}'")
    if len(rows) != 1 or rows[0]['DataCollectionDefId'] != did:
        raise ValueError('历史汇总身份不符。')
    row = rows[0]
    counts = {k: sql_number(row[k], k, integer=True) for k in (
        'PointHistory', 'PointDetails', 'CollectionHistory', 'GroupHistory', 'ResourceHistory',
        'SPCAnnotations', 'CompletedMaintenance', 'ActivityTemplates')}
    group = row['SPCChartDefGroupId']
    counts['spc_group_id'] = None if group in (None, '', ZERO) else key(group)
    return counts


def pending_plans(source, target):
    path = {'modeling': collection_modeling.PLAN_DB, 'container': collection_submission.PLAN_DB,
            'resource': resource_execution.PLAN_DB}[source].resolve()
    if not path.exists():
        return []
    did = target['instance_id'].casefold()
    result = []
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=2)) as db:
        for plan_id, state, payload in db.execute(
                "SELECT id,state,payload FROM plans WHERE state IN ('in_flight','unknown')"):
            snap = json.loads(payload)['snapshot']
            scope = 'revision'
            if source == 'resource':
                if snap['environments'] != resource_execution.environments():
                    continue
                matches = 'definition:' + did in {k.casefold() for k in snap['resources']}
            elif source == 'container':
                if snap['environment'] != CAMSTAR_SHOPFLOOR_BASE_URL.rstrip('/'):
                    continue
                matches = key(snap['body']['dataCollectionDef']['instanceId']).casefold() == did
            else:
                if snap['environment'] != CAMSTAR_BASE_URL.rstrip('/'):
                    continue
                if snap['kind'] == 'binding':
                    matches = key(snap['definition']['InstanceID']).casefold() == did
                else:
                    matches = (snap.get('target_id') or '').casefold() == did
                    if not matches and snap['name'].casefold() == target['name'].casefold():
                        scope, matches = 'same_name', True
            if matches:
                result.append({'plan_id': plan_id, 'state': state, 'scope': scope})
    return result


async def inspect_definition(ref, kind):
    out = {'view': 'change_impact', 'checked_at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
           'complete': False, 'decision': 'unknown', 'checks': {}, 'unknown': [], 'blockers': [],
           'note': '只读检查当前环境可见范围；固定引用不随 ROR 切换。历史行可能重叠。未涵盖自定义引用、外部系统或其他主机计划。结果不授权写入。'}

    def record(source, evidence, found, blocking=False):
        status = 'unknown' if found is None else 'found' if found else 'not_found'
        out['checks'][source] = {'status': status, 'evidence': evidence}
        if found is None:
            out['unknown'].append(source)
        elif found and blocking:
            out['blockers'].append(source)

    try:
        target = await locate(ref, kind)
        token = await version_token(target)
        out['target'] = {**target, 'current_revision': token['CurrentRevision']}
    except READ_ERRORS:
        record('identity', '未唯一核实名称、版本、子类型或 ROR，请核对实例 ID 与权限，类型不明时用 kind=base。', None)
        return out
    if type(target['locked']) is not bool or type(target['frozen']) is not bool:
        record('protection', '锁定或冻结状态未知。', None)
    else:
        record('protection', {'locked': target['locked'], 'frozen': target['frozen']},
               target['locked'] or target['frozen'], True)
    fixed = floating = 0
    for source in SOURCES:
        try:
            rows = await references(source, target)
            fixed += sum(r['mode'] == 'fixed' for r in rows)
            floating += sum(r['mode'] == 'ror' for r in rows)
            record(source, rows, bool(rows))
        except READ_ERRORS:
            record(source, '查询失败、身份冲突或超过 50 条，引用未核实。', None)
    try:
        counts = await historical_usage(target['instance_id'])
        record('history_and_spc', counts, any(counts.values()))
    except READ_ERRORS:
        record('history_and_spc', '历史、活动模板或 SPC 关联未完整核实。', None)
    for source in ('modeling', 'container', 'resource'):
        try:
            plans = await asyncio.to_thread(pending_plans, source, target)
            record(source + '_plans', plans, bool(plans), True)
        except READ_ERRORS:
            record(source + '_plans', '本地未决计划无法核实。', None)
    try:
        if await version_token(target) != token or await locate(ref, kind) != target:
            raise ValueError('版本已变化')
    except READ_ERRORS:
        record('stability', '检查期间版本、锁定状态或 ROR 变化，或无法复核。请重新查询。', None)
    out['reference_rows'] = {'fixed': fixed, 'follow_ror': floating,
                             'using_this_revision': fixed + (floating if target['is_ror'] else 0),
                             'complete': not set(out['unknown']).intersection((*SOURCES, 'stability'))}
    out['complete'] = not out['unknown']
    out['impact'] = {
        'update': '核对使用本版本的引用及既有采集点约束。若已有历史，需验证旧数据的解释和追溯。',
        'revise': ('现有升版入口要求源版本为 ROR。创建新版本后需另行核实 ROR 指向。'
                   if target['is_ror'] else '当前目标不是 ROR，不能直接作为现有升版入口的源版本。'),
        'switch_ror': '固定版本引用保留原目标，按基类引用的记录随 ROR 切换。',
        'delete': '先核实版本引用、历史保留、当前版本去向及未决计划。不得将本次检查当作删除许可。',
    }
    if out['blockers']:
        out['decision'] = 'blocked'
    elif out['complete']:
        out['decision'] = ('review_required' if target['is_ror'] or any(
            r['status'] == 'found' for r in out['checks'].values()) else 'no_findings_in_scope')
    return out
