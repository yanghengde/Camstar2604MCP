"""Modeling catalogs for container policies and production reason definitions."""
from typing import Literal, get_args


Policies = Literal['ContainerGroups', 'DynamicNumberingRules', 'SmartScanRules']
ExistingPolicies = Literal['ContainerAutoHoldReqs', 'NumberingRules']
Reasons = Literal[
    'IssueConditions', 'IssueReasons', 'IssueDifferenceReasons', 'RemovalReasons', 'ReplaceReasons',
    'ScrapReasons', 'QtyAdjustReasons', 'PauseReasons', 'ReprintReasons', 'ShippingReasons',
]
ExistingQualityReasons = Literal['HoldReasons', 'LossReasons', 'LossReasonGroups']
ReasonGroups = Literal['QtyAdjustReasonGroups', 'PauseReasonGroups', 'ShippingReasonGroups']
DefectReasons = Literal['ComponentDefectReasons', 'LocalReworkReasons', 'RemoveDifferenceReasons']
DefectGroups = Literal['CompDefectReasonGroups', 'LocalReworkReasonGroups', 'ContDefectReasonGroups', 'ReworkReasonGroups']
DefectCatalog = DefectReasons | DefectGroups
EXTRA_GROUPS = {kind + 'ReasonGroups': kind + 'Reasons' for kind in ('Bonus', 'Buy', 'Rollup', 'Sell')}
EXTRA_GROUPS['LogEntryTypeGroups'] = 'LogEntryTypes'
PROJECTED_GROUPS = frozenset(EXTRA_GROUPS) | {'SPCChartDefGroups'}
DEFECT_GROUPS = frozenset(get_args(DefectGroups))
INCREMENTAL_GROUPS = DEFECT_GROUPS.union(EXTRA_GROUPS)
DEFECT_CATALOG = DEFECT_GROUPS.union(get_args(DefectReasons))

SERVICES = {
    'ContDefectReasonGroups': 'ContDefectReasonGroupMaint',
    'ReworkReasonGroups': 'ReworkReasonGroupMaint',
    'RemoveDifferenceReasons': 'RemoveDifferenceReasonMaint',
    'ComponentDefectReasons': 'ComponentDefectReasonMaint',
    'CompDefectReasonGroups': 'CompDefectReasonGroupMaint',
    'LocalReworkReasons': 'LocalReworkReasonMaint',
    'LocalReworkReasonGroups': 'LocalReworkReasonGroupMaint',
    'ContainerGroups': 'ContainerGroupMaint',
    'ContainerAutoHoldReqs': 'ContainerAutoHoldReqMaint',
    'NumberingRules': 'NumberingRuleMaint',
    'DynamicNumberingRules': 'DynamicNumberingRuleMaint',
    'SmartScanRules': 'SmartScanRuleMaint',
    'IssueConditions': 'IssueConditionMaint',
    'IssueReasons': 'IssueReasonMaint',
    'IssueDifferenceReasons': 'IssueDifferenceReasonMaint',
    'RemovalReasons': 'RemovalReasonMaint',
    'ReplaceReasons': 'ReplaceReasonMaint',
    'HoldReasons': 'HoldReasonMaint',
    'ScrapReasons': 'ScrapReasonMaint',
    'LossReasons': 'LossReasonMaint',
    'QtyAdjustReasons': 'QtyAdjustReasonMaint',
    'PauseReasons': 'PauseReasonMaint',
    'ReprintReasons': 'ReprintReasonMaint',
    'ShippingReasons': 'ShippingReasonMaint',
    'LossReasonGroups': 'LossReasonGroupMaint',
    'QtyAdjustReasonGroups': 'QtyAdjustReasonGroupMaint',
    'PauseReasonGroups': 'PauseReasonGroupMaint',
    'ShippingReasonGroups': 'ShippingReasonGroupMaint',
}

GROUP_MEMBERS = {
    **EXTRA_GROUPS,
    'ContDefectReasonGroups': 'ContainerDefectReasons',
    'ReworkReasonGroups': 'ReworkReasons',
    'CompDefectReasonGroups': 'ComponentDefectReasons',
    'LocalReworkReasonGroups': 'LocalReworkReasons',
    'ContainerGroups': 'Containers',
    'LossReasonGroups': 'LossReasons',
    'QtyAdjustReasonGroups': 'QtyAdjustReasons',
    'PauseReasonGroups': 'PauseReasons',
    'ShippingReasonGroups': 'ShippingReasons',
}


def defect_fields(entity, method):
    fields = {'name', 'description', 'notes'}
    if entity in INCREMENTAL_GROUPS:
        fields.update({'entries-Expanded', 'groups-Expanded'})
        if method == 'POST':
            fields.update({'entries', 'groups'})
    return fields


GROUP_COLLECTIONS = {'entries': 'Entries', 'groups': 'Groups', 'defaultForObjectTypes': 'DefaultForObjectTypes'}
GROUP_DETAILS = {**GROUP_COLLECTIONS, 'resolvedEntries': 'ResolvedEntries'}
NUMBERING = frozenset({'NumberingRules', 'DynamicNumberingRules'})
NUMBERING_COUNTERS = {'lastAssignedSequence', 'lastAssignedSequenceHex', 'lastAssignedSequenceAlphaNumeric'}
NUMBERING_RUNTIME = {'lastSequenceValue', 'newDynamicNumberingRule', 'resolvedNumberingRule'}
AUTO_HOLD_LISTS = {'containerList': 'ContainerList', 'lotList': 'LotList'}
COLLECTIONS = {
    **dict.fromkeys(GROUP_MEMBERS, GROUP_COLLECTIONS),
    **dict.fromkeys(NUMBERING, {'excludeLettersMap': 'ExcludeLettersMap'}),
    'SmartScanRules': {'smartScanPattern': 'SmartScanPattern'},
    'ContainerAutoHoldReqs': AUTO_HOLD_LISTS,
}
