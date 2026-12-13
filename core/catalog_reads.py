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
ReadEntity = NamedRead | VersionedRead
VERSIONED = frozenset(get_args(VersionedRead))
READ_ENTITIES = VERSIONED.union(get_args(NamedRead))
