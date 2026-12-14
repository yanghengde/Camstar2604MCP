"""Reviewed non-versioned DELETE targets and their physical reference columns."""
from typing import Literal, get_args

from tools.site_policy_catalog import DefectReasons, DefectGroups, DEFECT_GROUPS

SamplingLevel = Literal['AQLLevels', 'InspectionLevels']
Additional = Literal[
    DefectReasons, DefectGroups, SamplingLevel, 'NamedObjectGroups', 'UserCodeGroups', 'ESigCosignReasons', 'SPCChartDefGroups', 'SPCViolations',
    'ActionsMenus', 'Dictionaries', 'MenuDefinitions', 'PortalTabs', 'PortalMessageCategories',
    'UIPageFlows', 'UIPreferences', 'UIVirtualPages', 'WebParts',
]
ENTITIES = frozenset(get_args(Additional))
LEVELS = frozenset(get_args(SamplingLevel))
GENERIC_GROUPS = frozenset({'NamedObjectGroups', 'UserCodeGroups'})
GROUPS = DEFECT_GROUPS | GENERIC_GROUPS | {'SPCChartDefGroups'}
# CDO, physical table, identity column prefix. Some tables store multiple CDO types.
OVERRIDES = {
    'Dictionaries': ('Dictionary', 'Dictionary', 'Dictionary'),
    'PortalMessageCategories': ('PortalMessageCategory', 'PortalMessageCategory', 'PortalMessageCategory'),
    'PortalTabs': ('PortalTab', 'PortalTab', 'MenuTab'),
    'CompDefectReasonGroups': ('ComponentDefectReasonGroup', 'CompDefectReasonGroup', 'CompDefectReasonGroup'),
    'ContDefectReasonGroups': ('ContainerDefectReasonGroup', 'ContDefectReasonGroup', 'DefectReasonGroup'),
    'SPCChartDefGroups': ('SPCChartDefGroup', 'NamedObjectGroup', 'NamedObjectGroup'),
    'SPCViolations': ('SPCViolation', 'SPCViolation', 'SPCRuleViolation'),
}
STORAGE = {g: OVERRIDES.get(g, (g[:-1],)*3) for g in ENTITIES}
SAMPLING = ('CollectSamplingDataHistory', 'ContainerSampleData', 'LotSampleData', 'SamplingPlan', 'SamplingPlanDetails')
LINKS = {
    'ComponentDefectReasons': ('ComponentDefectHistoryDetail.ReasonCodeId',),
    'LocalReworkReasons': ('MoveHistory.ReworkReasonId', 'ReworkStatus.ReworkReasonId', 'TxnDetails.ReworkReasonId'),
    'RemoveDifferenceReasons': ('HVRemoveHistoryDetail.RemoveDifferenceReasonId', 'RemoveHistoryDetail.RemoveDifferenceReasonId'),
    'ESigCosignReasons': ('ESigHistoryDetail.CosignReasonId', 'ModelingESigHistoryDetail.CosignReasonId'),
    'SPCViolations': ('SPCRuleViolations.SPCViolationId', 'SPCViolationParams.ParentId',
                      'SPCViolationHistoryDetail.ViolationName'),
    'AQLLevels': tuple(t+'.AQLLevelId' for t in SAMPLING) + (
        'SampleSizeDetails.AQLLevelId', 'SamplingCurrentStatus.AQLLevelId'),
    'InspectionLevels': tuple(t+'.InspectionLevelId' for t in SAMPLING) + (
        'LotSizeDetails.InspectionLevelId', 'SamplingCurrentStatus.CurrentInspectionLevelId',
        'SamplingCurrentStatus.SamplePlanInspectionLevelId', 'SwitchingRuleDetails.FromInspectionLevelId',
        'SwitchingRuleDetails.ToInspectionLevelId'),
    'ActionsMenus': ('Operation.ActionsMenuId', 'ActionsMenuItem.ParentId'),
    'Dictionaries': ('DictionaryLabel.DictionaryId', 'Employee.LanguageDictionaryId', 'Employee.TerminologyDictionaryId'),
    'MenuDefinitions': ('Employee.MenuDefinitionId', 'Employee.WebDrillDownMenuDefinitionId', 'Employee.WebMenuDefinitionId',
                        'MenuItem.MenuDefinitionId', 'MenuItem.ParentId', 'PortalMenuItem.MenuDefinitionId'),
    'PortalTabs': ('MenuDefinition.PortalTabId', 'MenuItem.PortalTabId', 'PortalMenuDefinition.PortalTabId',
                   'PortalMenuItem.PortalTabId', 'UIAction.PortalTabId'),
    'PortalMessageCategories': ('CategoryNotificationMap.ParentId',),
    'UIPageFlows': ('PortalMenuItem.PageFlowId', 'RecordDecisionTreeHistory.DecisionTreeId',
                    'RegulatoryAgency.DecisionTreePageFlowId', 'UIAction.UIPageFlowId', 'UIPageFlowState.UIPageFlowId'),
    'UIPreferences': ('ContainerLevel.UIPreferenceId', 'ResourceFamily.UIPreferenceId', 'ResourceType.UIPreferenceId',
                      'UIPreferenceMap.UIPreferenceId', 'UIPrefFieldDef.UIPreferenceId'),
    'UIVirtualPages': ('A_Computer.DefaultPageId', 'ActionsMenuItem.UIVirtualPageId', 'Organization.PortalHomePageId',
                       'Organization.PortalMobileHomePageId', 'Organization.PortalV8HomePageId', 'PortalMenuItem.VirtualPageId',
                       'QualityReportConfig.ReportPageId', 'TaskItem.TransactionPageId', 'UIAction.UIVirtualPageId',
                       'UIPageFlow.StartPageId', 'UIPersonalization.UIVirtualPageId', 'UIPortalProfile.PortalHomePageId',
                       'UIPortalProfile.PortalMobileHomePageId', 'UIPortalProfile.PortalV8HomePageId',
                       'UISourcePage.UIVirtualPageId', 'UIVirPageUserPersonalizations.UIVirtualPageId'),
    'WebParts': ('DataCollectionDef.WebPartId', 'WebPartWorkspacePersonalizatio.WebPartId'),
}


def guard(entity, links):
    # Compare metadata against fixed identifiers. Never execute names returned by MES.
    cdo, table, stem = STORAGE[entity]
    reviewed = (*links, f'{table}.{stem}Id')
    known = ','.join(f"'{name}'" for name in reviewed)
    predicate = (f" AND EXISTS (SELECT 1 FROM CDODefinition c WHERE c.CDODefID=d.CDOTypeId"
                 f" AND c.CDOName='{cdo}' AND c.IsAbstract=0)")
    predicate += (
        " AND NOT EXISTS (SELECT 1 FROM FieldDefinitions f"
        " JOIN CDOFields x ON x.FieldDefID=f.FieldDefID"
        " JOIN DBColumns b ON b.DBColumnID=x.DBColumnID"
        " JOIN DBTableDefinition t ON t.DBTableID=b.DBTableID"
        " WHERE f.CDODefID=d.CDOTypeId"
        f" AND CONCAT(t.DBTableName,'.',b.ColumnName) NOT IN ({known}))")
    if entity in ('WebParts', 'UIVirtualPages'):
        predicate += ' AND d.DeveloperPersonalizationId IS NULL'
    return predicate
