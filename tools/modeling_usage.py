"""Read-only direct reference counts. No dynamic schema or service event execution."""
from tools import catalog_reads
from tools.modeling_details import _has_next_link
from tools.process_context import ReadContext
from tools.production_reporting import query_rows, sql_number

# Map Modeling sets to physical table, identity column prefix and checked links.
FACTORY = {
    'Enterprises': ('Enterprise', 'Enterprise', ('Factory.EnterpriseId',)),
    'Factories': ('Factory', 'Factory', ('ResourceDef.FactoryId', 'MfgOrder.ReportingFactoryId',
                                         'ShipmentDestination.FactoryId', 'Location.FactoryId')),
    'Organizations': ('Organization', 'Organization', ('Employee.PrimaryOrganizationId', 'Factory.OrganizationId',
                                                        'Organization.ParentOrganizationId')),
    'WorkCenters': ('WorkCenter', 'WorkCenter', ('Operation.WorkCenterId', 'Terminal.WorkCenterId')),
    'PhysicalLocations': ('A_PhysicalLocation', 'PhysicalLocation', ('ProductionStatus.PhysicalLocationId',
                         'A_PhysicalLocationPosition.PhysicalLocationId', 'ResourceStatusHistory.PhysicalLocationId')),
    'MfgCalendars': ('MfgCalendar', 'MfgCalendar', ('WorkCenter.MfgCalendarId', 'Factory.MfgCalendarId')),
    'Shifts': ('Shift', 'Shift', ('CalendarShift.ShiftId',)),
    'ResourceTypes': ('ResourceType', 'ResourceType', ('ResourceDef.ResourceTypeId', 'KPIEntry.ResourceTypeId')),
    'ResourceFamilies': ('ResourceFamily', 'ResourceFamily', ('ResourceDef.ResourceFamilyId',)),
    'ResourceLayouts': ('ResourceLayout', 'ResourceLayout', ('ResourceLayoutDetails.LinkedLayoutId',)),
    'ResourceStatusModels': ('ResourceStatusModel', 'ResourceStatusModel', ('ResourceDef.ResourceStatusModelId',
                             'Factory.ResourceStatusModelId', 'ResourceFamily.ResourceStatusModelId',
                             'ResourceType.ResourceStatusModelId', 'A_StatusModelDetail.ResourceStatusModelId')),
    'ResourceStatusCodes': ('ResourceStatusCode', 'ResourceStatusCode', ('HistoryMainline.ResourceStatusCodeId',
                            'SPCChartDef.SetResourceStatusId', 'A_StatusModelDetail.StatusId',
                            'A_StatusModelDetail.ToStatusId', 'ResStatusCodeGroupEntries.EntriesId')),
    'ResourceStatusReasons': ('ResourceStatusReason', 'ResourceStatusReason', ('HistoryMainline.ResourceStatusReasonId',
                              'A_StatusModelDetail.AutoSetReasonId', 'ResStatusReasonGroupEntries.EntriesId')),
    'ResStatusCodeGroups': ('ResourceStatusCodeGroup', 'ResourceStatusCodeGroup',
                            ('ResStatusCodeGroupEntries.ResourceStatusCodeGroupId', 'ResStatusCodeGroupGroups.GroupsId',
                             'ResourceStatusModel.InitStatusCodesId')),
    'ResStatusReasonGroups': ('ResStatusReasonGroup', 'ResStatusReasonGroup',
                              ('ResourceStatusCode.ResourceStatusReasonsId', 'ResStatusReasonGroupGroups.GroupsId',
                               'ResStatusReasonGroupEntries.ResStatusReasonGroupId')),
}
RESOURCE_GROUP = {
    'ResourceGroups': ('ResourceGroup', 'ResourceGroup', ('ResourceGroupEntries.ResourceGroupId',
                       'Setup.ResourceGroupId', 'WorkCenter.ResourceGroupId', 'Spec.ResourceGroupId',
                       'ProcessTimerDtl.ResourceGroupId', 'BillOfProcessOverride.ResourceGroupId')),
}
PERSONNEL_AND_TRIAGE = {
    'Employees': ('Employee', 'Employee', ('EmployeeRole.EmployeeId', 'TriageSpecDetail.OwnerId', 'Event.OwnerId')),
    'Roles': ('RoleDef', 'Role', ('EmployeeRole.RoleId', 'TriageSpecDetail.RoleId', 'Event.RoleId')),
    'TriageSpecs': ('TriageSpec', 'TriageSpec', ('CategoryMap.TriageSpecId', 'TriageSpecDetail.TriageSpecId')),
}
CATALOG = {
    **PERSONNEL_AND_TRIAGE,
    'DocumentViewers': ('DocumentViewer', 'DocumentViewer', ('Document.ViewerId',)),
    'PortalMenuDefinitions': ('PortalMenuDefinition', 'PortalMenuDefinition', (
        'Employee.PortalMenuDefinitionId', 'Employee.PortalMobileMenuDefinitionId', 'Employee.PortalV8MenuDefinitionId',
        'Terminal.PortalMenuDefinitionId', 'Terminal.PortalMobileMenuDefinitionId', 'Terminal.PortalV8MenuDefinitionId')),
    'EMailMessages': ('EMailMessage', 'EMailMessage', ('SwitchingRule.EMailMessageId', 'SPCChartDef.EMailMessageId',
                                                       'NotificationEvent.EMailMessageId')),
    'EMailDistributions': ('EMailDistribution', 'EMailDistribution', ('SwitchingRule.EMailDistributionId',
                           'NotificationEvent.EMailDistributionId', 'SwitchingRuleDetails.EMailDistributionId')),
    'ContDefectReasonGroups': ('ContDefectReasonGroup', 'DefectReasonGroup', ('Operation.ContainerDefectReasonsId',)),
    'ReworkReasonGroups': ('ReworkReasonGroup', 'ReworkReasonGroup', ('Operation.ReworkReasonsId',)),
}
QUALITY = {'defect_reason': 'ContainerDefectReasons', 'rework_reason': 'ReworkReasons'}
REASONS = {
    'ContainerDefectReasons': ('ContainerDefectReason', 'DefectReason', ('ContainerDefectHistoryDetail.ReasonCodeId',
                               'NamedObjectGroupEntries.EntriesId', 'UserCodeGroupEntries.EntriesId')),
    'ReworkReasons': ('ReworkReason', 'ReworkReason', ('ProcessTimerDtl.ReworkReasonId', 'MoveHistory.ReworkReasonId',
                      'ExecuteSamplingLotHistory.ReworkReasonId', 'ReworkStatus.ReworkReasonId',
                      'NamedObjectGroupEntries.EntriesId', 'UserCodeGroupEntries.EntriesId')),
}
SCOPE = {**FACTORY, **RESOURCE_GROUP, **CATALOG, **REASONS}


def sql(entity, key=None):
    table, prefix, links = SCOPE[entity]
    target = f't.[{prefix}Id]'
    counts = []
    for index, link in enumerate(links):
        source, column = link.split('.')
        counts.append(f'(SELECT COUNT_BIG(*) FROM [{source}] r WHERE r.[{column}]={target}) AS N{index}')
    condition = '1=0' if key is None else f"{target}='{catalog_reads.instance(key)}'"
    return (f'SELECT {target} AS TargetId,t.[{prefix}Name] AS TargetName,t.ChangeCount,'
            + ','.join(counts) + f' FROM [{table}] t WHERE {condition}')


async def identity(entity, name, key):
    ctx = ReadContext(2)
    expected = {'Name': name} if name else {}
    params = {'$select': 'InstanceID,Name'}
    if key is None:
        page = await catalog_reads.read(ctx, entity, {**params, '$top': 2,
                                        '$filter': "Name eq '" + name.replace("'", "''") + "'"})
        rows = page.get('value')
        if not isinstance(rows, list) or len(rows) != 1 or _has_next_link(page):
            raise ValueError('名称未唯一定位。')
        key = catalog_reads.project(rows[0], ('InstanceID', 'Name'), expected)['InstanceID']
    expected['InstanceID'] = catalog_reads.instance(key)
    row = await catalog_reads.read(ctx, entity, params, key)
    if _has_next_link(row):
        raise ValueError('目标未读完整。')
    return catalog_reads.project(row, ('InstanceID', 'Name'), expected)


async def evidence(entity, target):
    rows = await query_rows(sql(entity, target['InstanceID']))
    if len(rows) != 1 or rows[0]['TargetId'].lower() != target['InstanceID'].lower() or rows[0]['TargetName'] != target['Name']:
        raise ValueError('身份不一致。')
    row = rows[0]
    counts = {k: sql_number(row[f'N{i}'], k, integer=True) for i, k in enumerate(SCOPE[entity][2])}
    return sql_number(row['ChangeCount'], '变更次数', integer=True), counts


async def inspect(entity, name, instance_id):
    if entity not in SCOPE or not (name.strip() or instance_id):
        raise ValueError('反查需要支持的对象和明确的名称或实例 ID。')
    if instance_id is not None:
        catalog_reads.instance(instance_id)
    result = {'view': 'where_used', 'entity': entity, 'complete': False, 'status': 'unknown',
              'checked_links': list(SCOPE[entity][2]), 'source': ['Modeling', 'Query/AdHoc'],
              'note': '仅统计所列字段的直接引用行，含关联明细。不同字段可能重复计数。未覆盖继承、间接、文本及外部引用，不提供删除授权。'}
    stage = 'identity'
    try:
        target = await identity(entity, name.strip(), instance_id)
        stage = 'references'
        token, counts = await evidence(entity, target)
        stage = 'stability'
        if (await identity(entity, target['Name'], target['InstanceID']) != target
                or await evidence(entity, target) != (token, counts)):
            raise ValueError('数据发生变化。')
        result.update(target=target, complete=True, references=counts,
                      status='references_found' if any(counts.values()) else 'no_findings_in_scope')
    except (ValueError, TypeError, KeyError, AttributeError, OSError):
        result.update(failed_stage=stage, error='目标身份、引用计数或两次读取的一致性未核实，不能判断是否存在引用。')
    return result
