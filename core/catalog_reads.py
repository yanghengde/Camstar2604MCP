"""Projected catalog reads. Write scopes are defined separately in tools.catalog_changes."""
from typing import Literal, get_args

VersionedRead = Literal['Bills', 'MaintenanceReqs', 'RevisionedObjectEntitySubEntities', 'isImages']
NamedRead = Literal[
    'AIServers', 'ActionsMenus', 'ActivityTmpltDisps', 'Applications', 'BonusReasonGroups', 'BonusReasons',
    'BuyReasonGroups', 'BuyReasons', 'CARSeverities', 'Computations', 'Dictionaries', 'ExternalPermissions',
    'FTPTransports', 'FilterTags', 'KPIMatrixs', 'KPITimeframes', 'KPITypes', 'LogEntryTypes', 'MSMQTransports',
    'MenuDefinitions', 'MessageCategoryLabels', 'ModelingESigReqs', 'NamedDataObjectEntitySubEntities',
    'NamedObjectGroups', 'ObjectGroups', 'Occupations', 'OperatorLogs', 'PortalMessageCategories', 'PortalTabs',
    'PriorityCodes', 'RevisionedObjectGroups', 'RollupReasonGroups', 'RollupReasons', 'SellReasonGroups',
    'SellReasons', 'SetSessionFilterTags', 'SignalRConfigurations', 'SummaryTableDefs', 'TextVariables',
    'UIProviderComponents', 'UserCodeGroups', 'UserCodeWithWMs', 'UserCodes', 'UserConstants', 'UserLabels',
    'V4_SystemSecurityGroups', 'WebParts',
]
# Keep the original P3-1 audit cohort stable for its acceptance scripts.
READ_ENTITIES = frozenset(get_args(VersionedRead)).union(get_args(NamedRead))
ReferenceRead = Literal[
    'CommentTypes', 'DataTransports', 'DocumentViewers', 'EMailDistributions', 'EMailMessages',
    'ESigCosignReasons', 'EmailGroups', 'LogEntryTypeGroups', 'PortalMenuDefinitions', 'ProcessLists',
    'SMTPTransports', 'SPCChartDefGroups', 'SPCViolations', 'TargetSystems', 'UIPageFlows', 'UIPreferences',
    'UIVirtualPages', 'WebServiceTransports',
]
ReasonMaintenance = Literal['ContainerDefectReasons', 'ReworkReasons']
QualitySelection = Literal['AQLLevels', 'InspectionLevels', 'SampleDataPoints', 'SampleTests', 'SamplingPlans']
ReadEntity = NamedRead | VersionedRead | ReferenceRead
VERSIONED = frozenset(get_args(VersionedRead)) | {'ProcessLists'}
REFERENCE_READS = frozenset(get_args(ReferenceRead))
REASON_MAINTENANCE = frozenset(get_args(ReasonMaintenance))
QUALITY_SELECTIONS = frozenset(get_args(QualitySelection))
PROJECTED = READ_ENTITIES | REFERENCE_READS | REASON_MAINTENANCE
FORM_PROJECTIONS = PROJECTED | QUALITY_SELECTIONS
