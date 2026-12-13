"""Explicit service names for read-only maintenance discovery. Never a write registry."""
from typing import Literal, get_args

NamedSelection = Literal[
    'AIServerMaint', 'AQLLevelMaint', 'ActionsMenuMaint', 'ActivityTmpltDispMaint', 'BonusReasonGroupMaint',
    'BonusReasonMaint', 'BuyReasonGroupMaint', 'BuyReasonMaint', 'CARSeverityMaint', 'CommentTypeMaint',
    'ComputationMaint', 'ContainerDefectReasonMaint', 'ContainerLevelMaint', 'DataTransportMaint',
    'DictionaryMaint', 'DocumentViewerMaint', 'EMailDistributionMaint', 'EMailMessageMaint',
    'ESigCosignReasonMaint', 'EmailGroupMaint', 'EnterpriseMaint', 'ExternalPermissionMaint',
    'FTPTransportMaint', 'FactoryMaint', 'FilterTagMaint', 'InspectionLevelMaint', 'KPIMatrixMaint',
    'KPITimeframeMaint', 'KPITypeMaint', 'LogEntryTypeGroupMaint', 'LogEntryTypeMaint', 'MSMQTransportMaint',
    'MenuDefinitionMaint', 'MessageCategoryLabelMaint', 'MfgCalendarMaint', 'MfgOrderMaint',
    'ModelingESigReqMaint', 'NamedObjectGroupMaint', 'OccupationMaint', 'OperatorLogMaint',
    'OrganizationMaint', 'PhysicalLocationMaint', 'PortalMenuDefinitionMaint', 'PortalMessageCategoryMaint',
    'PortalTabMaint', 'PriorityCodeMaint', 'ResourceFamilyMaint', 'ResourceGroupMaint', 'ResourceLayoutMaint',
    'ResourceMaint', 'ResourceStatusCodeMaint', 'ResourceStatusModelMaint', 'ResourceStatusReasonMaint',
    'ResourceTypeMaint', 'RevisionedObjectGroupMaint', 'ReworkReasonMaint', 'RollupReasonGroupMaint',
    'RollupReasonMaint', 'SMTPTransportMaint', 'SPCChartDefGroupMaint', 'SPCViolationMaint',
    'SellReasonGroupMaint', 'SellReasonMaint', 'SetSessionFilterTagMaint', 'ShiftMaint',
    'SignalRConfigurationMaint', 'SummaryTableDefMaint', 'TargetSystemMaint', 'TextVariableMaint',
    'UIPageFlowMaint', 'UIPreferenceMaint', 'UIVirtualPageMaint', 'UOMMaint', 'UserCodeGroupMaint',
    'UserConstantMaint', 'UserLabelMaint', 'V4_SystemSecurityGroupMaint', 'WebPartMaint',
    'WebServiceTransportMaint', 'WorkCenterMaint',
]
RevisionSelection = Literal[
    'DataCollectionDefMaint', 'DataPointCollectionDefMaint', 'MaintenanceReqMaint', 'SampleDataPointMaint',
    'SampleTestMaint', 'SamplingPlanMaint', 'UserDataCollectionDefMaint', 'isImageMaint',
]
NonPersistent = Literal[
    'ApplicationMaint', 'BillMaint', 'NamedDataObjectMaint', 'ObjectGroupMaint', 'ProcessListMaint',
    'RevisionedObjectMaint', 'UIProviderComponentMaint', 'UserCodeMaint', 'UserCodeWithWMMaint',
]
ContextRequired = Literal[
    'EmployeeRoleMaint', 'Maintenance', 'MfgCalendarUpdateCalShiftMaint', 'SubentityMaintenance',
    'UIPersonalizationMaint', 'V4_InstanceSecurity', 'V4_ObjectTypeSecurity', 'V4_Security',
    'V4_ServiceSecurity', 'WIPMsgMaint',
]

SelectionService = NamedSelection | RevisionSelection
ReviewService = SelectionService | NonPersistent | ContextRequired
SELECTION_TYPES = {
    **dict.fromkeys(get_args(NamedSelection), 'NamedObjectRef'),
    **dict.fromkeys(get_args(RevisionSelection), 'RevisionedObjectRef'),
}
CONTRACT_ONLY = {
    **dict.fromkeys(get_args(NonPersistent), '现场 ObjectToChange 查询报非持久化字段错误 2424886。'),
    **dict.fromkeys(get_args(ContextRequired), '缺少独立对象引用或需要父对象、业务上下文。'),
}
REVIEW_SERVICES = frozenset(SELECTION_TYPES) | CONTRACT_ONLY.keys()
