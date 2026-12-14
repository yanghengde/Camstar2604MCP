"""Bounded checks for deletion of a single, non-versioned catalog record."""
import json
from typing import Literal, get_args

from core.http_client import request
from tools import catalog_changes, catalog_reads, modeling_usage
from tools.modeling_details import _has_next_link, raw_json
from tools.process_context import ReadContext
from tools.production_reporting import query_rows, sql_boolean, sql_number
from tools.site_policy_catalog import EXTRA_GROUPS, DEFECT_GROUPS, GROUP_MEMBERS
from tools import catalog_delete_dependencies as dependencies, catalog_guarded_delete as guarded

RelatedCatalog = Literal['DocumentViewers', 'PortalMenuDefinitions', 'EMailMessages', 'EMailDistributions', 'EmailGroups']
RELATED = frozenset(get_args(RelatedCatalog))
AdditionalCatalog = Literal['ReworkReasons', 'ContainerDefectReasons', 'KPIMatrixs']
Deletable = Literal[
    AdditionalCatalog, dependencies.Additional,
    RelatedCatalog,
    'CommentTypes', 'LogEntryTypeGroups',
    'Occupations', 'PriorityCodes', 'CARSeverities', 'KPITypes', 'KPITimeframes', 'LogEntryTypes',
    'BonusReasons', 'BuyReasons', 'RollupReasons', 'SellReasons',
    'BonusReasonGroups', 'BuyReasonGroups', 'RollupReasonGroups', 'SellReasonGroups',
]
ENABLED = frozenset(get_args(Deletable))
REVISION_LIMITS = {
    'ProcessLists': '通用任务清单无法核实源 ROR 与任务继承，请核对实际 TaskLists 或 MfgOrderTaskLists 子类。',
    'Bills': 'BillBase 名称查询失败，无法核实源 ROR、目标版本和物料行继承。标准 BOM 使用 prepare_bom_change。',
    'MaintenanceReqs': '基类详情拒绝授权，须先核实具体 DateReqs、RecurringDateReqs 或 ThruputReqs 子类。',
    'RevisionedObjectEntitySubEntities': '通用版本基类无法核实具体类型、源 ROR 及子表继承。',
}
LIMITS = {
    **catalog_changes.BLOCKED,
    **dict.fromkeys(('SMTPTransports', 'TargetSystems', 'WebServiceTransports'),
                    '传输和目标系统配置需要独立的凭据与连接验证。'),
    **dict.fromkeys(('AIServers', 'FTPTransports', 'MSMQTransports', 'SignalRConfigurations'),
                    '连接配置需要专用地址、凭据及脱敏回读校验。'),
    'ModelingESigReqs': '电子签名要求涉及继承及审批控制，未核实专用维护语义。',
    'ExternalPermissions': '外部授权配置缺少权限变更及回读验证。',
    'V4_SystemSecurityGroups': '安全组涉及域身份和权限映射，未核实变更效果。',
    'OperatorLogs': '操作日志关联业务实例，未核实审计记录维护语义。',
    'isImages': '涉及文件与版本关联，未核实文件持久化及回读。',
    **dict.fromkeys(('MessageCategoryLabels', 'UserLabels'),
                    '未核实语言、标签编号及界面引用。'),
    **dict.fromkeys(('Computations', 'TextVariables', 'UserConstants', 'SummaryTableDefs'),
                    '表达式、调度和 SQL 依赖不能由对象 ID 完整定位。'),
    'RevisionedObjectGroups': '通用分组的成员类型、继承和反向引用尚未核实。',
    'ActivityTmpltDisps': '未核实活动模板及执行历史引用。',
    'FilterTags': '标签可能按文本保存在多个实体中，未核实全部关联。',
}

# Static SQL identifiers only. Bind the subqueries to the row selected by verified ID.
COMMON = ('CPModelingInstance.ObjectInstanceId', 'ModelingInstanceLock.ParentId',
          'RolePermission.ObjectInstanceId', 'OperatorLog.ObjectInstanceId',
          'AttachDocumentHistory.ObjectInstanceId', 'NamedObjectGroupEntries.EntriesId',
          'UserCodeGroupEntries.EntriesId')
LINKS = {
    **dependencies.LINKS,
    'KPIMatrixs': ('KPIEntry.KPIMatrixId',),
    'ReworkReasons': ('ES_Settings.ES_DefaultReworkReasonId', 'TxnDetails.ReworkReasonId'),
    'ContainerDefectReasons': ('ComponentDefectHistoryDetail.ReasonCodeId', 'isDefectHistoryDetail.ReasonCodeId',
                               'QtyHistoryDetails.ReasonCodeId'),
    'DocumentViewers': modeling_usage.CATALOG['DocumentViewers'][2] + (
        'isImage.ViewerId', 'CIOWorkflow.ViewerId', 'ES_CADInstructions.ViewerId',
        'ES_CADLayers.ViewerId', 'ES_CADPrimary.ViewerId'),
    'PortalMenuDefinitions': modeling_usage.CATALOG['PortalMenuDefinitions'][2] + (
        'PortalMenuItem.MenuDefinitionId', 'PortalMenuItem.ParentId'),
    'EMailMessages': modeling_usage.CATALOG['EMailMessages'][2] + (
        'ContentCollaborationReminder.EMailMessageId', 'PackageApprovalReminder.EMailMessageId',
        'CollaboratorData.EMailMessageToCollaboratorId', 'CollaboratorData.EMailMessageToOwnerId',
        'isDefectReason.isEMailMessageId'),
    'EMailDistributions': modeling_usage.CATALOG['EMailDistributions'][2] + (
        'isDefectReason.isEMailDistributionId', 'EMailDistributionEmployee.EMailDistributionId',
        'EMailDistributionRoleRecipient.EMailDistributionId', 'EMailDistExternalRecipents.EMailDistributionId'),
    'EmailGroups': ('A_EmailGroupEntries.EmailGroupId', 'A_EmailGroupGroups.EmailGroupId',
                    'A_EmailGroupGroups.GroupsId', 'A_EmailGroupDefaultForObjectTy.EmailGroupId',
                    'NamedObjectGroupGroups.GroupsId', 'ResourceFamily.JobNotificationEmailGroupId',
                    'A_YieldLimits.FailureEmailGroupId', 'A_YieldLimitsTxn.FailureEmailGroupId',
                    'Factory.PartRequestEmailGroupId', 'Product.LimitsEmailGroupId',
                    'Product.MinQtyReorderEmailGroupId', 'TrainingRequirement.WarningEmailGroupId'),
    'CommentTypes': ('EventLog.CommentTypeId', 'EventLogHistoryDetail.CommentTypeId'),
    'Occupations': ('EventCheckBoxFieldData.OccupationId', 'EventCheckBoxFieldHistDetail.OccupationId',
                    'EventData.OccupationId', 'EventDataHistoryDetail.OccupationId'),
    'PriorityCodes': ('Container.PriorityCodeId', 'StartHistoryDetail.PriorityCodeId',
                      'Product.StdStartPriorityCodeId', 'ProductFamily.StdStartPriorityCodeId',
                      'MfgOrder.PriorityId', 'ContainerMaintHistDetail.PriorityId'),
    'CARSeverities': ('CAPA.CARSeverityId', 'CAPAHistoryDetail.CARSeverityId'),
    'KPITypes': ('KPIEntry.KPITypeId',),
    'KPITimeframes': ('KPIEntry.KPITimeframeId',),
    'LogEntryTypes': ('RecordLogEntryHistory.LogEntryTypeId', 'LogEntryTypeGroupEntries.EntriesId'),
}
GROUP_LINKS = ('NamedObjectGroupGroups.GroupsId', 'UserCodeGroupGroups.GroupsId',
               'NamedObjectGroupGroups.NamedObjectGroupId', 'UserCodeGroupGroups.InstanceId',
               'NamedObjectGroupEntries.NamedObjectGroupId', 'UserCodeGroupEntries.InstanceId',
               'NamedObjGrpDftForObjTypes.NamedObjectGroupId', 'DataPoint.ObjectGroupId')
CHECK_GROUPS = EXTRA_GROUPS.keys() | dependencies.GROUPS
for group in dependencies.GROUPS:
    LINKS[group] = GROUP_LINKS + ('Operation.AutoAdjustReasonId', 'ContainerGroupGroups.GroupsId',
                                  'RevisionedObjectGroupGroups.GroupsId')
for group in DEFECT_GROUPS:
    LINKS[group] += ('Operation.' + GROUP_MEMBERS[group] + 'Id',)
LINKS['SPCChartDefGroups'] += ('DataCollectionDef.SPCChartDefGroupId',)

for reason, (_, _, references) in modeling_usage.REASONS.items():
    if reason in LINKS:
        LINKS[reason] += tuple(ref for ref in references if ref not in COMMON)

for group, member in EXTRA_GROUPS.items():
    if group == 'LogEntryTypeGroups':
        LINKS[group] = GROUP_LINKS + ('ShopFloorSettings.DefaultLogEntryTypeGroupId', 'OperatorLog.LogEntryTypeGroupId',
                                      'LogEntryTypeGroupEntries.LogEntryTypeGroupId', 'LogEntryTypeGroupGroups.GroupsId',
                                      'LogEntryTypeGroupGroups.LogEntryTypeGroupId',
                                      'LogEntryTypeGroupDefaultForObj.LogEntryTypeGroupId')
        continue
    links = ('Operation.' + member + 'Id',) if member != 'RollupReasons' else ()
    LINKS[group] = GROUP_LINKS + links
    LINKS[member] = ('QtyHistoryDetails.ReasonCodeId',) + links + (
        ('Operation.DefaultRollupReasonId', 'QtyHistory.RollupReasonId') if member == 'RollupReasons' else ())


OTHER_LIMITS = {
    'Resources': '设备关联在制品、状态及保养记录，尚未核实可退役条件。',
    'SPCControls': '实体未核实持久化实例，禁止按名称推断键。',
    'ProcessObjectTemplates': '模板基类缺少具体类型及派生任务依赖核实。',
    'DataCollectionDefs': '须按具体采集定义核对版本、数据点与采集历史。',
    **dict.fromkeys(('SamplingPlans', 'SampleDataPoints', 'SampleTests'),
                    '抽检版本对象需核实当前版、执行历史、关联计划与检验批。'),
}


def contract(entity, op):
    params = op.get('parameters', [])
    if ('requestBody' in op or '200' not in op.get('responses', {}) or len(params) != 1
            or params[0].get('name') != 'key' or params[0].get('in') != 'path'
            or params[0].get('required') is not True or params[0].get('schema', {}).get('type') != 'string'):
        raise ValueError('现场删除契约与单实例路径键不一致。')
    if entity in guarded.typed.DIRECT:
        return dict(guarded.contract(entity),writable_fields=[],empty_group_required=False,
                    support_note=guarded.typed.NOTES[entity])
    if entity in guarded.ENTITIES:
        return dict(writable_fields=[], empty_group_required=False, **guarded.contract(entity))
    note = LIMITS.get(entity) or OTHER_LIMITS.get(entity)
    if entity == 'RevisionedObjectGroups':
        note = '模型声明为抽象分组，不能将派生实例作为基类删除。'
    return {'write_enabled': entity in ENABLED, 'writable_fields': [],
            'empty_group_required': entity in CHECK_GROUPS,
            'support_note': note or '单实例删除。先检查引用、冻结、锁定及并发变化，提交后核实原 ID 与名称。',
            'checked_references': list(COMMON + LINKS[entity]) if entity in ENABLED else []}


def sql(entity, instance_id=None):
    if entity not in ENABLED:
        raise ValueError('该目录未开放删除。')
    table = 'CARSeverity' if entity == 'CARSeverities' else entity[:-1]
    physical = 'A_EmailGroup' if entity == 'EmailGroups' else table
    if entity in modeling_usage.REASONS:
        physical, table, _ = modeling_usage.REASONS[entity]
    if entity in dependencies.ENTITIES:
        _, physical, table = dependencies.STORAGE[entity]
    key = f'd.[{table}Id]'
    parts = []
    for i, column in enumerate(COMMON + LINKS[entity]):
        source, field = column.split('.')
        match = f'd.[{table}Name]' if column == 'SPCViolationHistoryDetail.ViolationName' else key
        parts.append(f'(SELECT COUNT_BIG(*) FROM [{source}] r WHERE r.[{field}]={match}) AS N{i}')
    condition = '1=0' if instance_id is None else f"{key}='{catalog_reads.instance(instance_id)}'"
    if entity in dependencies.ENTITIES:
        condition += dependencies.guard(entity, COMMON + LINKS[entity])
    return (f'SELECT {key} AS TargetId,d.[{table}Name] AS TargetName,d.ChangeCount,d.IsFrozen,'
            + ','.join(parts) + f' FROM [{physical}] d WHERE {condition}')


async def evidence(entity, target):
    rows = await query_rows(sql(entity, target['InstanceID']))
    if len(rows) != 1:
        raise ValueError('身份不唯一。')
    row = rows[0]
    if (row['TargetId'].casefold() != target['InstanceID'].casefold() or row['TargetName'] != target['Name']
            or sql_boolean(row['IsFrozen'], '冻结') != target['IsFrozen']):
        raise ValueError('读取源身份不一致。')
    token = sql_number(row['ChangeCount'], '变更次数', integer=True)
    counts = {key: sql_number(row[f'N{i}'], key, integer=True)
              for i, key in enumerate(COMMON + LINKS[entity])}
    return token, counts


async def inspect(entity, name, instance_id):
    if entity not in ENABLED:
        raise ValueError(LIMITS.get(entity, '该目录未提供删除影响检查。'))
    out = {'entity': entity, 'view': 'deletion_impact', 'complete': False, 'decision': 'unknown',
           'blockers': [], 'note': '仅核实所列引用及当前可见记录。未覆盖外部、自定义或文本引用，不提供删除授权。'}
    stage = 'identity'
    try:
        result = await catalog_reads.detail(entity, name, None, instance_id)
        target = result['data']
        if (not result['complete'] or (instance_id is not None and instance_id != target['InstanceID'])
                or (name and name.strip() != target['Name'])):
            raise ValueError('详情不完整。')
        key = target['InstanceID']
        out['target'] = {k: target[k] for k in ('InstanceID', 'Name', 'InstanceLocked', 'IsFrozen')}
        for flag in ('InstanceLocked', 'IsFrozen'):
            if type(target[flag]) is not bool:
                raise ValueError('保护状态不明。')
            if target[flag]:
                out['blockers'].append(flag)
        stage = 'type_and_references' if entity in dependencies.ENTITIES else 'references'
        token, counts = await evidence(entity, target)
        out['references'] = counts
        out['blockers'].extend(k for k, n in counts.items() if n)
        if entity in CHECK_GROUPS:
            stage = 'members'
            fields = ('Entries', 'Groups', 'ResolvedEntries', 'DefaultForObjectTypes')
            group = await catalog_reads.read(ReadContext(1), entity,
                {'$select': ','.join(('InstanceID', 'Name', *fields))}, key)
            if (group['InstanceID'] != key or group['Name'] != target['Name'] or _has_next_link(group)
                    or not all(isinstance(group[k], list) for k in fields)):
                raise ValueError('成员未核实。')
            out['members'] = {k: len(group[k]) for k in fields}
            out['blockers'].extend(k for k in fields if group[k])
        stage = 'stability'
        again = await catalog_reads.detail(entity, target['Name'], None, key)
        if again != result or await evidence(entity, target) != (token, counts):
            raise ValueError('检查期间数据变化。')
        out.update(complete=True, decision='blocked' if out['blockers'] else 'no_findings_in_scope')
    except (ValueError, TypeError, AttributeError, KeyError, OSError, OverflowError):
        out.update(unknown=stage, warning='身份、引用或稳定性未核实，停止删除。')
    return out


async def delete(entity, key, name, path):
    catalog_reads.instance(key)
    check = await inspect(entity, name, key)
    if check['decision'] != 'no_findings_in_scope' or not check['complete']:
        return {**check, 'submission_state': 'not_submitted', 'error': '删除影响检查未通过。'}
    out = {'entity': entity, 'instance_id': key, 'submission_state': 'unknown', 'readback_required': True}
    try:
        reply = await request('DELETE', path, response_formatter=raw_json)
        if not reply.startswith('✅ DELETE succeeded (HTTP 200,'):
            data = json.loads(reply)
            if not isinstance(data, dict) or not data or any(k.casefold() in ('error', 'errorcode') or
                                               (k.casefold() in ('ok', 'success') and v is not True)
                                               for k, v in data.items()):
                raise ValueError('未核实回执。')
        raw = await request('GET', path, params={'$select': 'InstanceID,Name'}, response_formatter=raw_json)
        if not raw.startswith('❌ HTTP 404 Error\n'):
            raise ValueError('未核实原实例消失。')
        page = await catalog_reads.page(ReadContext(1), entity, {'Name': name}, 0, 1)
        if page['complete'] and not page['rows']:
            out.update(submission_state='acknowledged', readback_required=False, original_instance_missing=True)
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        pass
    if out['readback_required']:
        out['warning'] = '删除回执或回读不明确，请复核原 ID 与名称，不要自动重发。'
    return out
