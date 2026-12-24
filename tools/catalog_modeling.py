"""Shared interfaces for catalog Modeling entities with verified contracts."""
import json
from datetime import datetime
from typing import Literal, get_args

from core.catalog_reads import (ReadEntity, PROJECTED, ReasonMaintenance, REASON_MAINTENANCE,
                                QualitySelection, QUALITY_SELECTIONS, FORM_PROJECTIONS)
from core.http_client import request
from core.modeling_requirements import supplied, write_requirements
from core import maintenance_catalog as review
from core.modeling_payload import normalize_modeling_payload
from tools import catalog_connections as connections, catalog_special as special, catalog_events as events
from tools import catalog_maintenance_put as maintenance_put, catalog_maintenance_scope as extra
from tools import catalog_approved as approved, catalog_supplement_writes as basic
from tools import catalog_changes, catalog_deletion, catalog_reads, catalog_write_checks as write_checks, mcp, modeling_maintenance as native
from tools import business_modeling as business, catalog_dispatch as dispatch
from tools import catalog_restricted_reads as restricted_reads, catalog_service_routes as service_routes
from tools import catalog_base_definition as base_definition, catalog_typed_base as typed, catalog_typed_delete as typed_delete
from tools import catalog_maintenance_choices as maintenance_choices
from tools import catalog_context_choices as context_choices, catalog_definitions as definitions
from tools import catalog_context_events as context_events, catalog_base_maintenance as base_maint
from tools import catalog_security_events as security_events
from tools import catalog_members as members
from tools import catalog_image_revision as image_revision
from tools import change_management as change
from tools import equipment_status_catalog as equipment_status
from tools import electronics_catalog as es
from tools import facility_catalog as facility
from tools import quality_catalog as quality_modeling
from tools import query_report_catalog as query_report
from tools import site_policy_catalog as site_policy
from tools import spc_modeling as spc
from tools import training_status_catalog as training_status
from tools.modeling_details import _has_next_link, raw_json
from tools.process_context import ReadContext
from tools.production_reporting import container_state, identifier
from tools.resources import _list_configuration, reference


MaterialEntity = Literal[
    'ProductFamilies', 'Parts', 'PartFamilies', 'ResourceMaterialParts', 'ERPBOMs', 'ResourceBOMs',
    'BillTypes', 'SubstitutionReasons',
]
ProductionDefinition = Literal['ProcessTimers', 'MasterRecipes', 'Recipes', 'RecipeLists', 'TrainingRequirements']
ProductionReference = Literal['ProcessTimerTypes', 'DispatchRules', 'JobRepairCodes', 'TrainingPlans']
RepairCatalog = Literal['JobOrders', 'JobStages', 'JobControls', 'JobCauseCodes', 'JobSymptomCodes', 'JobModels']
WorkInstructionEntity = Literal['ElectronicProcedures', 'TaskLists', 'MfgOrderProcedures', 'MfgOrderTaskLists']
MaintenanceConfiguration = Literal['Setups', 'MaintenanceClasses', 'MaintenanceReasons', 'DateReqs', 'RecurringDateReqs', 'ThruputReqs']
EquipmentCatalog = Literal['Carriers', 'CarrierFamilies', 'CarrierGroups', 'CarrierStatusCodes', 'CarrierStatusReasons',
                           'Tools', 'ToolPlans', 'ToolGroups', 'ToolFamilies', 'Scales', 'ScaleGroups', 'ScaleFamilies']
ShippingCatalog = Literal['ShipmentDestinations', 'ShipmentDestinationGrps', 'PrinterLabelDefinitions', 'PrintQueues']
RoutingCatalog = Literal['SchedulingRoutes', 'ERPRoutes', 'BillOfProcesses', 'ProductionProcesses']
QualityConfiguration = Literal['ChecklistTemplates', 'ResponseSets', 'ProcessModelTemplates', 'ActivityTemplates',
                               'TriageSpecs', 'TrainingReqGroups', 'StartReasons']
ApprovalCatalog = Literal['ApprovalSheetTemplates', 'ApprovalDecisionLists']
OrderCatalog = Literal['SalesOrders', 'Customers', 'Vendors', 'OrderTypes', 'Owners']
IdentityCatalog = Literal['SetupAccesses', 'Employees', 'EmployeeGroups', 'Roles', 'RolePermissionses',
                          'ESigRequirements', 'ESigRoleGroups', 'ESigMeanings', 'ShopFloorSettingses']
ListedCatalogEntity = (es.Entity | MaterialEntity | ProductionDefinition | ProductionReference | WorkInstructionEntity
                  | MaintenanceConfiguration | EquipmentCatalog | ShippingCatalog | RoutingCatalog
                  | QualityConfiguration | OrderCatalog | RepairCatalog | business.BusinessCatalog | ApprovalCatalog
                  | quality_modeling.CodeGroup | quality_modeling.ProcessTemplate | change.Configuration
                  | spc.Configuration | site_policy.Policies | site_policy.ReasonGroups | equipment_status.Configuration
                  | training_status.Configuration | query_report.Configuration | facility.Configuration
                  | Literal['Documents', 'DocumentSets'])
ExtendedEntity = ListedCatalogEntity | Literal['ReleaseReasons']
DelegationReasonEntity = Literal['DelegationReasonCodes']
DeletableCatalogEntity = (
    ExtendedEntity | IdentityCatalog | DelegationReasonEntity | quality_modeling.Dictionary | spc.Chart
    | site_policy.ExistingPolicies | site_policy.Reasons | site_policy.ExistingQualityReasons
)
WritableCatalogEntity = DeletableCatalogEntity | site_policy.DefectCatalog
MaintenanceEntity = es.Entity | MaterialEntity | Literal['Products', 'ProductTypes', 'BOMs', 'Workflows']
CatalogEntity = (MaintenanceEntity | WritableCatalogEntity | quality_modeling.BaseTemplate | spc.Control
                 | equipment_status.AssignmentService | training_status.RecordService)
DetailEntity = ExtendedEntity | IdentityCatalog | quality_modeling.BaseTemplate | site_policy.Reasons | site_policy.DefectCatalog
BrowsableEntity = ListedCatalogEntity | IdentityCatalog | Literal['BOMs'] | quality_modeling.BaseTemplate | site_policy.DefectGroups
# Dedicated business tools own maintenance. DataCollectionDefs also dispatches to plan preparation.
FormQueryEntity = Literal['UOMs', 'Resources', 'DataCollectionDefs', 'UserDataCollectionDefs', 'DataPointCollectionDefs']
FORM_QUERY_ENTITIES = frozenset(get_args(FormQueryEntity))
CountableEntity = (
    BrowsableEntity | Literal['ReleaseReasons', 'ContainerAutoHoldReqs'] | quality_modeling.Dictionary | spc.Chart
    | site_policy.Reasons | site_policy.ExistingQualityReasons | FormQueryEntity | site_policy.DefectReasons
)
RevisionEntity = Literal['ES_Documents', 'ES_Images', 'ES_Schematics', 'ES_CADDocuments',
                         'ES_CADPrimaries', 'ES_CADLayerses', 'ES_CADInstructionses',
                         'ES_BOMs', 'ES_ProductionBOMs', 'ES_NPIJobs', 'Products', 'ResourceMaterialParts', 'ERPBOMs', 'ResourceBOMs', 'Workflows', 'Documents',
                         'ProcessTimers', 'MasterRecipes', 'Recipes', 'RecipeLists', 'TrainingRequirements',
                         'ElectronicProcedures', 'TaskLists', 'MfgOrderProcedures', 'MfgOrderTaskLists',
                         'Setups', 'DateReqs', 'RecurringDateReqs', 'ThruputReqs', 'PrinterLabelDefinitions',
                         'SchedulingRoutes', 'ERPRoutes', 'BillOfProcesses', 'ProductionProcesses',
                         'ChecklistTemplates', 'ProcessModelTemplates', 'ReportTemplates',
                         business.BusinessRevision, change.Revisioned]
CatalogOperation = Literal['list', 'get', 'count', 'selection_values', 'create', 'update', 'delete', 'revise']
EntityService = {
    **es.SERVICES,
    **business.SERVICES,
    **change.SERVICES,
    **spc.SERVICES, 'SPCControls': 'SPCControlMaint',
    **quality_modeling.SERVICES,
    **site_policy.SERVICES,
    **equipment_status.SERVICES,
    **training_status.SERVICES,
    **query_report.SERVICES,
    **facility.SERVICES,
    'ApprovalSheetTemplates': 'ApprovalSheetTemplateMaint', 'ApprovalDecisionLists': 'ApprovalDecisionListMaint',
    'Products': 'ProductMaint', 'ProductTypes': 'ProductTypeMaint', 'ProductFamilies': 'ProductFamilyMaint',
    'Parts': 'PartMaint', 'PartFamilies': 'PartFamilyMaint', 'ResourceMaterialParts': 'ResourceMaterialPartMaint',
    'BOMs': 'BOMMaint', 'ERPBOMs': 'ERPBOMMaint', 'ResourceBOMs': 'ResourceBOMMaint',
    'BillTypes': 'BillTypeMaint', 'SubstitutionReasons': 'SubstitutionReasonMaint',
    'Workflows': 'WorkflowMaint',
    'Documents': 'DocumentMaint', 'DocumentSets': 'DocumentSetMaint',
    'ProcessTimers': 'ProcessTimerMaint', 'ProcessTimerTypes': 'ProcessTimerTypeMaint',
    'MasterRecipes': 'MasterRecipeMaint', 'Recipes': 'RecipeMaint', 'RecipeLists': 'RecipeListMaint',
    'TrainingRequirements': 'TrainingRequirementMaint', 'TrainingPlans': 'TrainingPlanMaint',
    'DispatchRules': 'DispatchRuleMaint', 'JobRepairCodes': 'JobRepairCodeMaint',
    'JobOrders': 'JobOrderMaint', 'JobStages': 'JobStageMaint', 'JobControls': 'JobControlMaint',
    'JobCauseCodes': 'JobCauseCodeMaint', 'JobSymptomCodes': 'JobSymptomCodeMaint', 'JobModels': 'JobModelMaint',
    'ElectronicProcedures': 'ElectronicProcedureMaint', 'TaskLists': 'TaskListMaint',
    'MfgOrderProcedures': 'MfgOrderProcedureMaint', 'MfgOrderTaskLists': 'MfgOrderTaskListMaint',
    'Setups': 'SetupMaint', 'SetupAccesses': 'SetupAccessMaint', 'MaintenanceClasses': 'MaintenanceClassMaint',
    'MaintenanceReasons': 'MaintenanceReasonMaint', 'DateReqs': 'DateReqMaint',
    'RecurringDateReqs': 'RecurringDateReqMaint', 'ThruputReqs': 'ThruputReqMaint',
    'Carriers': 'CarrierMaint', 'CarrierFamilies': 'CarrierFamilyMaint', 'CarrierGroups': 'CarrierGroupMaint',
    'CarrierStatusCodes': 'CarrierStatusCodeMaint', 'CarrierStatusReasons': 'CarrierStatusReasonMaint',
    'Tools': 'ToolMaint', 'ToolPlans': 'ToolPlanMaint', 'ToolGroups': 'ToolGroupMaint', 'ToolFamilies': 'ToolFamilyMaint',
    'Scales': 'ScaleMaint', 'ScaleGroups': 'ScaleGroupMaint', 'ScaleFamilies': 'ScaleFamilyMaint',
    'ShipmentDestinations': 'ShipmentDestinationMaint', 'ShipmentDestinationGrps': 'ShipmentDestinationGrpMaint',
    'PrinterLabelDefinitions': 'PrinterLabelDefinitionMaint', 'PrintQueues': 'PrintQueueMaint',
    'SchedulingRoutes': 'SchedulingRouteMaint', 'ERPRoutes': 'ERPRouteMaint',
    'BillOfProcesses': 'BillOfProcessMaint', 'ProductionProcesses': 'ProductionProcessMaint',
    'ChecklistTemplates': 'ChecklistTemplateMaint', 'ResponseSets': 'ResponseSetMaint',
    'ProcessModelTemplates': 'ProcessModelTemplateMaint', 'ActivityTemplates': 'ActivityTemplateMaint',
    'TriageSpecs': 'TriageSpecMaint', 'TrainingReqGroups': 'TrainingReqGroupMaint',
    'ShopFloorSettingses': 'ShopFloorSettingsMaint', 'StartReasons': 'StartReasonMaint', 'ReleaseReasons': 'ReleaseReasonMaint',
    'SalesOrders': 'SalesOrderMaint', 'Customers': 'CustomerMaint', 'Vendors': 'VendorMaint',
    'OrderTypes': 'OrderTypeMaint', 'Owners': 'OwnerMaint',
    'Employees': 'EmployeeMaint', 'EmployeeGroups': 'EmployeeGroupMaint', 'Roles': 'RoleMaint',
    'DelegationReasonCodes': 'DelegationReasonCodeMaint',
    'RolePermissionses': 'RolePermissionsMaint', 'ESigRequirements': 'ESigRequirementMaint',
    'ESigRoleGroups': 'ESigRoleGroupMaint', 'ESigMeanings': 'ESigMeaningMaint',
}
REVISIONED = {*get_args(RevisionEntity), 'BOMs'}
APPROVAL_COLLECTIONS = {
    'ApprovalSheetTemplates': {'approvalEntries': 'ApprovalEntries'},
    'ApprovalDecisionLists': {'approvalDecisions': 'ApprovalDecisions'},
}
APPROVAL_TEMPLATE_FIELDS = {'approvalDecisionList', 'approvalRequired', 'fromStage', 'toStage', 'generalInstructions'}
APPROVAL_DETAIL_FIELDS = {
    'ApprovalSheetTemplates': {
        'approver', 'approverRole', 'sheetLevel', 'substituteOption', 'editOption', 'entryRequired',
        'completeWithinQty', 'completeWithinUOM', 'specialInstructions', 'plmApprovalCode', 'plmApprovalURL',
    },
    'ApprovalDecisionLists': {'name', 'decisionType', 'includeComments'},
}
PROCESS_CONFIGURATION = business.SERVICES.keys() | change.SERVICES.keys()
PROCESS_COLLECTIONS = business.COLLECTIONS | change.COLLECTIONS
CHECKED_DEFINITIONS = (es.SERVICES.keys() | catalog_changes.UPDATABLE | PROCESS_CONFIGURATION | APPROVAL_COLLECTIONS.keys() | quality_modeling.SERVICES.keys()
                       | spc.SERVICES.keys() | site_policy.SERVICES.keys() | equipment_status.SERVICES.keys()
                       | training_status.SERVICES.keys() | query_report.SERVICES.keys() | facility.SERVICES.keys())
SCOPED_COLLECTION_READS = business.PROCESS_COLLECTION_READS | {'ReportTemplates'}
TYPED_CATALOG_ROWS = {
    **dict.fromkeys(query_report.QUERY_ENTITIES, query_report.query_rows),
    **dict.fromkeys(facility.NOTIFICATION_TYPES, facility.notification_rows),
}
READ_ONLY_NATIVE_CONTRACTS = {
    **{name: (scope, equipment_status.ASSIGNMENT_NOTE) for name, scope in equipment_status.ASSIGNMENT_SCOPES.items()},
    **{name: (scope, training_status.RECORD_ENVELOPES_NOTE + note)
       for name, (scope, note) in training_status.RECORD_CONTRACTS.items()},
}
IDENTITY_ENTITIES = frozenset(get_args(IdentityCatalog))
IDENTITY_SELECTIONS = frozenset({
    'Employees', 'EmployeeGroups', 'Roles', 'ESigMeanings', 'ESigRequirements',
    'ESigRoleGroups', 'SetupAccesses', 'ShopFloorSettingses', 'SPCConnections',
})
NATIVE_IDENTITY_SELECTIONS = IDENTITY_SELECTIONS | {'Sites'}
SELECTION_BASES = {
    'ApplicationMaint': 'Applications', 'BillMaint': 'Bills',
    'NamedDataObjectMaint': 'NamedDataObjectEntitySubEntities', 'ObjectGroupMaint': 'ObjectGroups',
    'ProcessListMaint': 'ProcessLists', 'RevisionedObjectMaint': 'RevisionedObjectEntitySubEntities',
    'UIProviderComponentMaint': 'UIProviderComponents', 'UserCodeMaint': 'UserCodes',
    'UserCodeWithWMMaint': 'UserCodeWithWMs',
}


def identity_selection(entity, maintenance):
    return entity in (NATIVE_IDENTITY_SELECTIONS if maintenance else IDENTITY_SELECTIONS)


def _selection_scope(entity, maintenance, operation):
    if operation != 'selection_values':
        return {}
    if entity in es.SERVICES and maintenance:
        return {'selection_enabled': True, 'selection_scope': {
            'selection_values_expression': 'ObjectToChange', 'fields': {}}}
    if entity in context_choices.FIELDS:
        return context_choices.scope(entity)
    if identity_selection(entity, maintenance):
        return {'selection_enabled': True, 'selection_scope': {
            'selection_values_expression': 'ObjectToChange', 'fields': {}, 'columns': ['Name', 'InstanceId']}}
    if maintenance and entity in maintenance_choices.FIELDS:
        result = maintenance_choices.scope(entity)
        if entity not in SELECTION_BASES:
            return result
        base = SELECTION_BASES[entity]
        return {**result, 'alternative': {
            'tool': 'request_catalog_selection_values', 'entity': base, 'maintenance': False,
            'selection_values_expression': 'ObjectToChange', 'concrete_entities': catalog_reads.SUBTYPES[base]}}
    if entity in ('SPCControls', 'RolePermissionses') or entity in READ_ONLY_NATIVE_CONTRACTS:
        return {'selection_enabled': False, 'selection_reason': {
            'RolePermissionses': '详情 Load 授权拒绝 13369354，权限类型与服务授权映射待核实。',
            'SPCControls': spc.CONTROL_NOTE,
        }.get(entity, '需核实父对象和记录上下文。')}
    return {}
PERSONNEL_ENTITIES = frozenset({'Employees', 'EmployeeGroups', 'Roles', 'RolePermissionses', 'ESigRequirements',
                                'ESigRoleGroups', 'ESigMeanings'})
IDENTITY_FIELDS = ('InstanceID', 'Name')
IDENTITY_METADATA = {'description': 'Description', 'notes': 'Notes'}
IDENTITY_CONFIGURATION = {
    'Employees': ('FullName', 'EmailAddress', 'CanLogin', 'ModelerAccess', 'PrimaryOrganization',
                  'TrainingPlan', 'ESigRoleGroup'),
    'Roles': ('PermissionType', 'RoleType'),
    'ShopFloorSettingses': ('DefaultLogEntryTypeGroup', 'DefaultLogNameExpression', 'IssueDifferenceReason',
                            'Level', 'Owner', 'ProductType', 'StartReason', 'Workflow'),
}
IDENTITY_COLLECTIONS = {
    'Employees': {'roles': 'Roles'},
    'EmployeeGroups': {'entries': 'Entries', 'groups': 'Groups', 'defaultForObjectTypes': 'DefaultForObjectTypes'},
    'Roles': {'members': 'Members', 'permissions': 'Permissions'},
    'RolePermissionses': {'permissions': 'Permissions'},
    'ESigRequirements': {'eSigReqDetails': 'ESigReqDetails'},
    'ESigRoleGroups': {'entries': 'Entries', 'groups': 'Groups', 'defaultForObjectTypes': 'DefaultForObjectTypes'},
}
IDENTITY_STRUCTURAL_COLLECTIONS = frozenset({'Entries', 'Groups', 'DefaultForObjectTypes'})
PERSONNEL_COLLECTION_SCHEMAS = {
    'roles': 'EmployeeRoleEntity', 'members': 'EmployeeRoleEntity', 'permissions': 'RolePermissionChanges',
    'eSigReqDetails': 'ESigReqDetailChanges', 'entries': 'NamedObjectRef', 'groups': 'NamedObjectRef',
    'defaultForObjectTypes': '',
}
PERSONNEL_GROUP_MEMBERS = {'EmployeeGroups': 'Employees', 'ESigRoleGroups': 'Roles'}
WRITABLE_CATALOG_ENTITIES = catalog_changes.UPDATABLE | frozenset(
    value for group in get_args(
        ExtendedEntity | DelegationReasonEntity | quality_modeling.Dictionary | spc.Chart | site_policy.DefectCatalog
        | site_policy.ExistingPolicies | site_policy.Reasons | site_policy.ExistingQualityReasons
    )
    for value in get_args(group)
)
INSTRUCTION_DETAILS = {'ElectronicProcedures': 'EProcedureDetails', 'MfgOrderProcedures': 'EProcedureDetails',
                       'TaskLists': 'Tasks', 'MfgOrderTaskLists': 'Tasks'}
PROCEDURE_TASK_LIST = {'ElectronicProcedures': 'TaskLists', 'MfgOrderProcedures': 'MfgOrderTaskLists'}
WORK_INSTRUCTION_ENTITIES = frozenset(get_args(WorkInstructionEntity))
ROUTING_ENTITIES = frozenset(get_args(RoutingCatalog))
REPAIR_ENTITIES = frozenset(get_args(RepairCatalog))
FOUNDATION_ENTITIES = frozenset({'TrainingReqGroups', 'ShopFloorSettingses', 'StartReasons', 'ReleaseReasons'})
SHOP_FLOOR_REFERENCES = {
    'defaultLogEntryTypeGroup': 'LogEntryTypeGroups', 'issueDifferenceReason': 'IssueDifferenceReasons',
    'level': 'ContainerLevels', 'owner': 'Owners', 'productType': 'ProductTypes', 'startReason': 'StartReasons',
    'workflow': 'Workflows',
}
TRAINING_GROUP_DETAILS = ('Entries', 'Groups', 'DefaultForObjectTypes', 'ResolvedEntries')
ORDER_SHIPPING_ENTITIES = frozenset((*get_args(OrderCatalog), *get_args(ShippingCatalog)))
ORDER_SHIPPING_STRUCTURAL_DETAILS = {
    'SalesOrders': ('Containers',), 'OrderTypes': ('IssueConditions',),
    'ShipmentDestinationGrps': ('Entries', 'Groups', 'DefaultForObjectTypes'),
}
ORDER_SHIPPING_READBACK_FIELDS = {
    'description': 'Description', 'notes': 'Notes', 'product': 'Product', 'qty': 'Qty', 'qty2': 'Qty2',
    'uom': 'UOM', 'uoM2': 'UOM2', 'requireIssueCondition': 'RequireIssueCondition',
    'company': 'Company', 'country': 'Country', 'city': 'City', 'state': 'State', 'zipCode': 'ZipCode',
    'addressLine1': 'AddressLine1', 'addressLine2': 'AddressLine2', 'phoneNumber': 'PhoneNumber',
    'faxNumber': 'FaxNumber', 'webSite': 'WebSite', 'customer': 'Customer', 'factory': 'Factory',
    'location': 'Location', 'remoteSite': 'RemoteSite', 'localContainerStatus': 'LocalContainerStatus',
    'remoteContainerStatus': 'RemoteContainerStatus', 'labelTemplate': 'LabelTemplate',
    'beginDelimiter': 'BeginDelimiter', 'endDelimiter': 'EndDelimiter', 'printQueue': 'PrintQueue',
    'outputToFile': 'OutputToFile', 'printFile': 'PrintFile', 'encodingType': 'EncodingType',
}
QUALITY_TEMPLATES = frozenset({'ChecklistTemplates', 'ResponseSets', 'ProcessModelTemplates', 'ActivityTemplates',
                               'TriageSpecs', *quality_modeling.TEMPLATE_DETAILS})
QUALITY_RULE_FIELDS = ('onStartRules', 'onCompleteRules', 'onExecuteRules')
QUALITY_COLLECTION_SCHEMAS = {
    'checklistEntries': 'ChecklistEntryChanges', 'responses': 'ResponseItemChanges',
    'details': 'ProcessObjectChanges', 'organizations': 'NamedObjectRef',
    'triageSpecDetails': 'TriageSpecDetailChanges', 'businessRules': 'NamedObjectRef',
    'handlers': 'NamedObjectRef', 'parameters': 'BizRuleParameterChanges',
    'prerequisites': 'NamedSubentityRef',
    'approvalSheets': 'ApprovalSheetChanges', 'approvalEntries': 'ApprovalSheetEntryChanges',
    'failures': 'FailureDataChanges',
    **{field: 'BusinessRuleDataChanges' for field in QUALITY_RULE_FIELDS},
}
QUALITY_STRUCTURAL_DETAILS = {
    'ProcessModelTemplates': ('Organizations',), 'ActivityTemplates': ('Organizations',),
    'TriageSpecs': ('BusinessRules',),
    **dict.fromkeys(quality_modeling.TEMPLATE_DETAILS, ('Organizations',)),
    **dict.fromkeys(quality_modeling.GROUP_MEMBERS, quality_modeling.GROUP_DETAILS),
}
QUALITY_OBJECT_REFERENCES = {
    'assignee': 'Employees', 'assigneeRole': 'Roles', 'documentSet': 'DocumentSets',
    'dataCollectionDef': 'DataCollectionDefs', **quality_modeling.TEMPLATE_REFERENCES,
}
QUALITY_READBACK_FIELDS = {
    'description': 'Description', 'notes': 'Notes', 'checklistInstructions': 'ChecklistInstructions',
    'assignee': 'Assignee', 'assigneeRole': 'AssigneeRole', 'documentSet': 'DocumentSet',
    'dataCollectionDef': 'DataCollectionDef', 'status': 'Status', 'ruleList': 'RuleList',
    'allowReassignment': 'AllowReassignment', 'assigneeOption': 'AssigneeOption',
    'executionContextType': 'ExecutionContextType', 'approvalRequired': 'ApprovalRequired',
    'autoStart': 'AutoStart', 'autoComplete': 'AutoComplete', 'autoExecute': 'AutoExecute',
    'isRequired': 'IsRequired', 'defaultAssigneeInfo': 'DefaultAssigneeInfo',
    'completeWithinQty': 'CompleteWithinQty', 'completeWithinUOM': 'CompleteWithinUOM',
}
MAINTENANCE_REQUIREMENTS = frozenset({'DateReqs', 'RecurringDateReqs', 'ThruputReqs'})
MAINTENANCE_ENTITIES = frozenset(get_args(MaintenanceConfiguration))
EQUIPMENT_ENTITIES = frozenset(get_args(EquipmentCatalog))
EQUIPMENT_FAMILIES = {'Carriers': 'CarrierFamilies', 'Tools': 'ToolFamilies', 'Scales': 'ScaleFamilies'}
EQUIPMENT_GROUPS = {'CarrierGroups': 'Carriers', 'ToolGroups': 'Tools', 'ScaleGroups': 'Scales'}
EQUIPMENT_BASE_REFERENCES = {
    'bom': 'ResourceBOMs', 'factory': 'Factories', 'maintenanceClass': 'MaintenanceClasses',
    'printQueue': 'PrintQueues', 'resourceStatusModel': 'ResourceStatusModels', 'resourceType': 'ResourceTypes',
    'smartScanRule': 'SmartScanRules', 'toolPlan': 'ToolPlans', 'trainingReqGroup': 'TrainingReqGroups',
    'vendor': 'Vendors', 'webServiceTransport': 'WebServiceTransports',
}
EQUIPMENT_FAMILY_REFERENCES = {'jobNotificationEmailGroup': 'EmailGroups', 'resourceStatusModel': 'ResourceStatusModels',
                               'uiPreference': 'UIPreferences'}
TOOL_PLAN_REFERENCES = {'tool': 'Tools', 'toolFamily': 'ToolFamilies', 'toolGroup': 'ToolGroups'}
EQUIPMENT_STRUCTURAL_DETAILS = {
    **{entity: ('ChildResources',) for entity in EQUIPMENT_FAMILIES},
    **{entity: ('Entries', 'Groups', 'DefaultForObjectTypes') for entity in EQUIPMENT_GROUPS},
    'CarrierStatusCodes': ('StatusReasons',),
}
EQUIPMENT_READBACK_FIELDS = {
    'description': 'Description', 'notes': 'Notes', 'resourceFamily': 'ResourceFamily',
    'parentResource': 'ParentResource', 'uom': 'UOM', 'workingRangeMin': 'WorkingRangeMin',
    'workingRangeMax': 'WorkingRangeMax', 'decimalPrecision': 'DecimalPrecision', 'decimalScale': 'DecimalScale',
    'availability': 'Availability', 'resourceState': 'ResourceState', 'resourceStatusReasons': 'ResourceStatusReasons',
    'statusId': 'StatusId', 'statusCodeBehavior': 'StatusCodeBehavior', 'nextTxnType': 'NextTxnType',
    'omlStatus': 'OMLStatus', 'documentSet': 'DocumentSet', 'jobNotificationEmailGroup': 'JobNotificationEmailGroup',
    'uiPreference': 'UIPreference', 'bom': 'BOM', 'factory': 'Factory', 'maintenanceClass': 'MaintenanceClass',
    'printQueue': 'PrintQueue', 'resourceStatusModel': 'ResourceStatusModel', 'resourceType': 'ResourceType',
    'smartScanRule': 'SmartScanRule', 'toolPlan': 'ToolPlan', 'trainingReqGroup': 'TrainingReqGroup',
    'vendor': 'Vendor', 'webServiceTransport': 'WebServiceTransport',
}
MAINTENANCE_NOTIFICATION_FIELDS = ('dueEmailTarget', 'pendingEmailTarget', 'pastDueEmailTarget')
MAINTENANCE_REFERENCES = {
    'maintenanceReason': 'MaintenanceReasons', 'bom': 'ResourceBOMs', 'dataCollectionDef': 'DataCollectionDefs',
    'documentSet': 'DocumentSets', 'eSigRequirement': 'ESigRequirements', 'jobModel': 'JobModels',
    'uom': 'UOMs', 'uoM2': 'UOMs',
}
MAINTENANCE_READBACK_FIELDS = {
    'description': 'Description', 'notes': 'Notes',
    'stdSetupTime': 'StdSetupTime', 'stdSetupLaborTime': 'StdSetupLaborTime', 'resourceGroup': 'ResourceGroup',
    'scheduleDate': 'ScheduleDate', 'seedDate': 'SeedDate', 'endDate': 'EndDate', 'frequency': 'Frequency',
    'recurringDatePattern': 'RecurringDatePattern', 'recurringDateType': 'RecurringDateType', 'timeZone': 'TimeZone',
    'dayOfMonth': 'DayOfMonth', 'dayOfWeek': 'DayOfWeek', 'monthOfYear': 'MonthOfYear', 'occurrences': 'Occurrences',
    'qty': 'Qty', 'qty2': 'Qty2', 'warningQty': 'WarningQty', 'warningQty2': 'WarningQty2',
    'toleranceQty': 'ToleranceQty', 'toleranceQty2': 'ToleranceQty2',
    'warningPeriod': 'WarningPeriod', 'tolerancePeriod': 'TolerancePeriod',
    'uom': 'UOM', 'uoM2': 'UOM2', 'bom': 'BOM', 'dataCollectionDef': 'DataCollectionDef',
    'documentSet': 'DocumentSet', 'eSigRequirement': 'ESigRequirement', 'jobModel': 'JobModel',
    'maintenanceReason': 'MaintenanceReason', 'enforceChecklistSequence': 'EnforceChecklistSequence',
    'dueEmailText': 'DueEmailText', 'pendingEmailText': 'PendingEmailText', 'pastDueEmailText': 'PastDueEmailText',
}
ROUTING_DETAILS = {
    'SchedulingRoutes': 'routeSteps', 'ERPRoutes': 'routeSteps',
    'BillOfProcesses': 'billOfProcessOverrides', 'ProductionProcesses': 'eProcedureDetails',
}
PROCESS_OVERRIDE_REFERENCES = {
    'spec': 'Specs', 'electronicProcedure': 'ElectronicProcedures', 'recipeFile': 'Documents',
    'setup': 'Setups', 'documentSet': 'DocumentSets', 'resourceGroup': 'ResourceGroups',
    'trainingReqGroup': 'TrainingReqGroups',
}
DELTA_COLLECTIONS = {
    **es.COLLECTIONS,
    **{entity: tuple(fields) for entity, fields in
       (PROCESS_COLLECTIONS | APPROVAL_COLLECTIONS | quality_modeling.COLLECTIONS | spc.COLLECTIONS
        | site_policy.COLLECTIONS).items()},
    **dict.fromkeys(equipment_status.GROUP_MEMBERS, tuple(site_policy.GROUP_COLLECTIONS)),
    'ScaleStatusCodes': ('statusReasons',),
    **{entity: tuple(fields) for entity, fields in IDENTITY_COLLECTIONS.items()},
    'DocumentSets': ('documentEntries',), 'MasterRecipes': ('eProcedureDetails',),
    'RecipeLists': ('tasks',), 'TrainingRequirements': ('trainers',),
    'ElectronicProcedures': ('eProcedureDetails', 'eProcedureVariantDetails'),
    'MfgOrderProcedures': ('eProcedureDetails', 'eProcedureVariantDetails'),
    'TaskLists': ('tasks', 'variantTasks'), 'MfgOrderTaskLists': ('tasks', 'variantTasks'),
    **{entity: ('checklist', *MAINTENANCE_NOTIFICATION_FIELDS) for entity in MAINTENANCE_REQUIREMENTS},
    'ProductionProcesses': ('eProcedureDetails', 'eProcedureVariantDetails'), 'BillOfProcesses': ('billOfProcessOverrides',),
    'ChecklistTemplates': ('checklistEntries',),
    **{entity: ('childResources',) for entity in EQUIPMENT_FAMILIES},
    **{entity: ('entries', 'groups', 'defaultForObjectTypes') for entity in EQUIPMENT_GROUPS},
    'ToolPlans': ('details',), 'CarrierStatusCodes': ('statusReasons',),
    'ShipmentDestinationGrps': ('entries', 'groups', 'defaultForObjectTypes'),
    'PrinterLabelDefinitions': ('labelTags',), 'SalesOrders': ('containers',),
    'SchedulingRoutes': ('routeSteps',), 'ERPRoutes': ('routeSteps',),
    'ProcessModelTemplates': ('details', 'organizations', 'onCompleteRules', 'onStartRules'),
    'ActivityTemplates': ('details', 'organizations', 'onExecuteRules'),
    'TriageSpecs': ('triageSpecDetails', 'businessRules'),
    'TrainingReqGroups': ('entries', 'groups', 'defaultForObjectTypes'),
    'ResponseSets': ('responses',), 'Customers': ('customerContacts',),
    'JobModels': ('details',), 'JobOrders': ('details', 'technicians'),
    'Vendors': ('vendorItems',), 'OrderTypes': ('issueConditions',),
    **{entity: tuple(fields) for entity, fields in query_report.COLLECTIONS.items()},
    **{entity: tuple(fields) for entity, fields in facility.COLLECTIONS.items()},
    'UserQueryGroups': tuple(site_policy.GROUP_COLLECTIONS),
}
DETAIL_COLLECTIONS = {
    entity: {field: field[0].upper() + field[1:] for field in fields if field not in MAINTENANCE_NOTIFICATION_FIELDS}
    for entity, fields in DELTA_COLLECTIONS.items() if entity not in IDENTITY_ENTITIES
}
DETAIL_COLLECTIONS['ProductionProcesses'].pop('eProcedureVariantDetails')
DETAIL_COLLECTIONS['TrainingReqGroups']['resolvedEntries'] = 'ResolvedEntries'
for entity in ('ProcessModelTemplates', 'ActivityTemplates'):
    for rule in QUALITY_RULE_FIELDS:
        if rule in DETAIL_COLLECTIONS[entity]:
            DETAIL_COLLECTIONS[entity][rule] = rule
DETAIL_COLLECTIONS['ActivityTemplates']['checklist'] = 'Checklist'
DETAIL_COLLECTIONS.update({
    entity: {**PROCESS_COLLECTIONS.get(entity, {}), **business.SINGLETONS.get(entity, {})}
    for entity in PROCESS_COLLECTIONS.keys() | business.SINGLETONS.keys()
})
DETAIL_COLLECTIONS.update(APPROVAL_COLLECTIONS)
DETAIL_COLLECTIONS.update(spc.COLLECTIONS)
DETAIL_COLLECTIONS.update(site_policy.COLLECTIONS)
DETAIL_COLLECTIONS.update(dict.fromkeys(site_policy.GROUP_MEMBERS, site_policy.GROUP_DETAILS))
DETAIL_COLLECTIONS.update(dict.fromkeys(equipment_status.GROUP_MEMBERS, site_policy.GROUP_DETAILS))
DETAIL_COLLECTIONS.update(quality_modeling.TEMPLATE_DETAILS)
DETAIL_COLLECTIONS['UserQueryGroups'] = site_policy.GROUP_DETAILS
DETAIL_COLLECTIONS['HistoryViews'].update((query_report.MAINLINE_FIELD,))
DETAIL_COLLECTIONS['Terminals'] = {'uiPortalProfile': facility.TERMINAL_PROFILE}
DETAIL_COLLECTIONS.update({
    entity: {**quality_modeling.GROUP_COLLECTIONS, 'resolvedEntries': 'ResolvedEntries'}
    for entity in quality_modeling.GROUP_MEMBERS
})
ROUTES = {
    'list': ('GET', ''), 'get': ('GET', '/{key}'), 'count': ('GET', '/$count'),
    'selection_values': ('POST', '/RequestSelectionValues'), 'create': ('POST', ''),
    'update': ('PUT', '/{key}'), 'delete': ('DELETE', '/{key}'), 'revise': ('PATCH', ''),
}


def _native_service(entity):
    if entity not in EntityService:
        for known_entity, svc_name in EntityService.items():
            if svc_name == entity:
                raise ValueError(f'请使用实体名 entity="{known_entity}" 并传 maintenance=true 查询 {entity} 的原生维护契约。')
        raise ValueError(f'未知原生维护实体：{entity}。')
    return native.MaintenanceService(EntityService[entity], entity, 'item', revisioned=entity in REVISIONED)


def _error(exc):
    if isinstance(exc, write_checks.Blocked):
        return raw_json({'submission_state': 'not_submitted', 'error_code': exc.code, 'error': str(exc), **exc.evidence})
    return raw_json({'submission_state': 'not_submitted', 'error': str(exc)})


def _write_entities(operation):
    # Special-profile actions are direct only. Preserve the reviewed subtype matrix.
    blocked = special.CREATE if operation == 'create' else special.UPDATE
    return WRITABLE_CATALOG_ENTITIES - blocked


def _require_writable_catalog(entity):
    if entity not in WRITABLE_CATALOG_ENTITIES:
        raise ValueError('该实体未开放目录写入。')


async def _identity_record(entity, ref, fields, collections=()):
    ctx = ReadContext(1)
    params = {'$select': ','.join(fields)}
    if collections:
        params['$select'] += ',' + ','.join(collections)
        navigations = [field for field in collections if field not in IDENTITY_STRUCTURAL_COLLECTIONS]
        if navigations:
            params['$expand'] = ','.join(navigations)
    instance_id = ref.get('InstanceID')
    if instance_id is None:
        params.update({'$top': 2, '$filter': "Name eq '" + ref['Name'].replace("'", "''") + "'"})
        found = await ctx.get(entity, params=params)
        rows = found.get('value')
        if _has_next_link(found) or not isinstance(rows, list) or len(rows) != 1:
            raise ValueError('名称查询未唯一匹配。')
        data = rows[0]
    else:
        data = await ctx.get(entity, instance_id, params)
    if not isinstance(data, dict):
        raise ValueError('目录项响应须为对象。')
    if entity == 'RolePermissionses' and _has_next_link(data):
        raise write_checks.Blocked('incomplete', '角色权限明细分页不完整。')
    actual_id = identifier(data.get('InstanceID'))
    if (not data.get('Name') or ref.get('Name', data['Name']) != data['Name']
            or instance_id is not None and actual_id != instance_id or not set(fields) <= data.keys()):
        raise ValueError('目录返回身份或指定字段不完整。')
    if any(not isinstance(data.get(key), list) for key in collections):
        raise ValueError('管理目录未返回所请求的集合。')
    result = {key: _project_managed_values(data[key]) for key in (*fields, *collections)}
    for key in collections:
        if _has_next_link(data.get(key)) or data.get(f'{key}@odata.nextLink'):
            result[f'{key}@odata.nextLink'] = True
    return result


def _project_managed_values(value):
    if isinstance(value, list):
        return [_project_managed_values(item) for item in value]
    if isinstance(value, dict):
        return {key: _project_managed_values(item) for key, item in value.items()
                if not any(term in key.casefold() for term in ('password', 'passwd', 'credential', 'token', 'secret',
                                                               'connection', 'authorization', 'passphrase'))}
    return value


def _managed_field_names(entity, *, creating=False):
    configured = (*IDENTITY_CONFIGURATION.get(entity, ()), *IDENTITY_COLLECTIONS.get(entity, {}))
    allowed = {*IDENTITY_METADATA, *(key.casefold() for key in configured),
               *(key.casefold() + '-expanded' for key in IDENTITY_COLLECTIONS.get(entity, {}))}
    if creating:
        allowed.add('name')
    return allowed


def _identity_fields(entity, fields, *, creating=False):
    allowed = _managed_field_names(entity, creating=creating)
    if not fields or any(not isinstance(key, str) or key.casefold() not in allowed for key in fields):
        raise ValueError('该管理目录可写字段为 ' + ', '.join(sorted(allowed)))
    if any(not isinstance(value, str) for key, value in fields.items() if key.casefold() in IDENTITY_METADATA):
        raise ValueError('管理目录描述和备注须使用明确文本，清空请使用空字符串。')
    for value in fields.values():
        if isinstance(value, dict):
            reference_fields = {key.casefold(): field for key, field in value.items()}
            instance_id = reference_fields.get('instanceid')
            if instance_id is not None:
                identifier(instance_id)
            else:
                _nonempty(reference_fields.get('name'), '引用名称')


async def _managed_target(entity, instance_id, expected_name, expected_revision, fields=(), collections=()):
    if expected_revision is not None:
        raise ValueError('该管理资料按名称管理。')
    target = {'InstanceID': identifier(instance_id), 'Name': _nonempty(expected_name, 'expected_name')}
    if entity == 'RolePermissionses':
        catalog_reads.instance(instance_id)
    try:
        before = await _identity_record(entity, target, (*IDENTITY_FIELDS, 'IsFrozen', 'InstanceLocked', *fields), collections)
    except (ValueError, KeyError, TypeError, OSError) as exc:
        if entity == 'RolePermissionses':
            raise write_checks.read_failure(entity, exc) from None
        raise
    if entity == 'RolePermissionses':
        write_checks.check_state(entity, before)
    if before['IsFrozen'] is not False or before['InstanceLocked'] is not False:
        raise ValueError('该对象已冻结、锁定或状态未知。')
    return before


def _managed_write_fields(entity, body):
    scalar_names = {**IDENTITY_METADATA, **{k.casefold(): k for k in IDENTITY_CONFIGURATION.get(entity, ())}}
    changes = {scalar_names[k.casefold()]: v for k, v in body.items() if k.casefold() in scalar_names}
    collections = tuple(field for key, field in IDENTITY_COLLECTIONS.get(entity, {}).items()
                        if key in body or key + '-Expanded' in body)
    return changes, collections


async def _update_identity_item(entity, instance_id, expected_name, fields, expected_revision):
    _identity_fields(entity, fields)
    contract = await _contract(entity, 'update')
    body = _body(entity, {'name': _nonempty(expected_name, 'expected_name'), **fields}, contract, require_fields=True)
    changes, collections = _managed_write_fields(entity, body)
    edited = tuple(field for key, field in IDENTITY_COLLECTIONS.get(entity, {}).items()
                   if any((item.get('listItemAction') or 'change') != 'add'
                          for item in body.get(key + '-Expanded') or ()))
    if entity == 'RolePermissionses':
        edited = collections
    before = await _managed_target(entity, instance_id, expected_name, expected_revision, changes, edited)
    if entity == 'ShopFloorSettingses':
        await _check_foundation_references(entity, body)
        changes, _ = _managed_write_fields(entity, body)
    if not collections and all(_catalog_detail_matches(before[key], value) for key, value in changes.items()):
        return raw_json({'entity': entity, 'instance_id': instance_id, 'submission_state': 'not_needed', 'readback': before})
    method, template, _, _ = contract
    path = template.format(key=instance_id)
    await _check_personnel_references(entity, body, before)
    targets = _managed_delta_targets(entity, body, before)
    return await _submit_managed(entity, method, path, body, {'InstanceID': instance_id, 'Name': expected_name},
                                 targets=targets)


async def _submit_managed(entity, method, path, body, target, *, targets=None):
    changes, collections = _managed_write_fields(entity, body)
    outcome = {'entity': entity, 'instance_id': target.get('InstanceID'), 'route': path,
               'submission_state': 'unknown', 'verified': False}
    try:
        response = await request(method, path, body=body, response_formatter=raw_json)
    except (OSError, ValueError, TypeError):
        response = None
    if not isinstance(response, str) or response.startswith(('❌', 'Error')):
        return raw_json({**outcome, 'readback_required': True})
    try:
        after = await _identity_record(entity, target, (*IDENTITY_FIELDS, *changes), collections)
        if entity == 'RolePermissionses' and 'InstanceID' not in target:
            # A collection match alone does not establish that the keyed detail is readable.
            after = await _identity_record(entity, {**target, 'InstanceID': catalog_reads.instance(after['InstanceID'])},
                                           (*IDENTITY_FIELDS, *changes), collections)
        checks = {key: _catalog_value_matches(after[key], value) for key, value in changes.items()}
        ack = response.startswith(f'✅ {method} succeeded (HTTP ')
        if entity == 'RolePermissionses':
            ack = native._acknowledged(response, method)
        elif not ack:
            envelope = json.loads(response)
            ack = isinstance(envelope, dict) and not (envelope.get('error') or envelope.get('ErrorCode'))
        outcome.update(instance_id=after['InstanceID'], readback=after, field_checks=checks,
                       submission_state='acknowledged' if ack else 'unknown',
                       verified=ack and not collections and all(checks.values()))
        if collections:
            complete = not _has_next_link(after)
            verified_collections = _managed_collection_checks(entity, body, after, targets) if complete else {}
            outcome.update(readback_details_complete=complete, collection_checks=verified_collections,
                           verified=ack and complete and all(checks.values())
                           and all(verified_collections.get(field) is True for field in collections))
        if not outcome['verified']:
            outcome['readback_required'] = True
    except (ValueError, KeyError, TypeError, AttributeError, OSError):
        outcome['readback_required'] = True
    if entity == 'RolePermissionses' and not outcome['verified']:
        outcome.update(submission_state='unknown', readback_required=True)
    return raw_json(outcome)


def _catalog_value_matches(actual, requested):
    if isinstance(requested, dict):
        if not isinstance(actual, dict):
            return False
        fields = {key.casefold(): value for key, value in actual.items()}
        return all(key.casefold() in fields and fields[key.casefold()] == value
                   for key, value in requested.items() if key != 'cdoTypeName')
    return actual == requested


def _catalog_detail_matches(actual, requested):
    if isinstance(requested, dict):
        if not isinstance(actual, dict):
            return False
        fields = {key.casefold(): value for key, value in actual.items()}
        return all(key.casefold() in fields and (
            fields[key.casefold()] == value if key.casefold() == 'uifields'
            else _catalog_detail_matches(fields[key.casefold()], value)
        ) for key, value in requested.items() if key != 'cdoTypeName')
    if isinstance(requested, list):
        if not isinstance(actual, list) or len(actual) != len(requested):
            return False
        remaining = list(actual)
        for expected in requested:
            matches = [index for index, item in enumerate(remaining) if _catalog_detail_matches(item, expected)]
            if not matches:
                return False
            remaining.pop(matches[0])
        return True
    if type(actual) is bool or type(requested) is bool:
        return actual is requested
    return actual == requested


def _managed_delta_targets(entity, body, before):
    targets = {}
    for key, field in IDENTITY_COLLECTIONS.get(entity, {}).items():
        deltas = body.get(key + '-Expanded') or ()
        selected = _catalog_delta_indexes(field, deltas, before)
        if selected:
            targets[field] = {position: before[field][index] for position, index in selected.items()}
    return targets


def _catalog_delta_indexes(field, deltas, before):
    original = before.get(field)
    selected = {}
    removed = []
    indexed_insert = False
    for position, delta in enumerate(deltas):
        action = delta.get('listItemAction') or 'change'
        if action == 'add':
            indexed_insert = indexed_insert or delta.get('index') is not None
            continue
        if not isinstance(original, list) or _has_next_link(before):
            raise ValueError(f'{field} 的原始集合未完整读取。')
        selector = delta.get('key')
        index = delta.get('index')
        if selector:
            if not (selector.get('name') or selector.get('instanceId')):
                raise ValueError(f'{field} 的行键须提供名称或实例 ID。')
            matches = [i for i, row in enumerate(original) if _catalog_value_matches(row, selector)]
            if len(matches) != 1 or index is not None and index != matches[0]:
                raise ValueError(f'{field} 的行键或索引未匹配到同一条原始记录。')
            index = matches[0]
        if type(index) is not int or not 0 <= index < len(original) or index in selected.values():
            raise ValueError(f'{field} 的变更索引无效或指向重复记录。')
        if delta.get('index') is not None and (indexed_insert or any(old < index for old in removed)):
            raise ValueError(f'{field} 的索引会随前序增删变化，请使用行键或按降序删除。')
        selected[position] = index
        if action == 'delete':
            removed.append(index)
    return selected


def _managed_collection_checks(entity, body, after, targets):
    checks = {}
    for key, field in IDENTITY_COLLECTIONS.get(entity, {}).items():
        if key in body:
            checks[field] = isinstance(body[key], list) and _catalog_detail_matches(after[field], body[key])
        elif key + '-Expanded' in body:
            deltas = body[key + '-Expanded']
            if not isinstance(deltas, list):
                checks[field] = False
                continue
            checks[field] = all(
                _managed_delta_verified(after[field], delta, (targets or {}).get(field, {}).get(position))
                for position, delta in enumerate(deltas)
            )
    return checks


def _managed_delta_verified(rows, delta, original):
    action = delta.get('listItemAction') or 'change'
    if action == 'add':
        return sum(_catalog_detail_matches(row, delta.get('value')) for row in rows) == 1
    if original is None:
        return False
    if action == 'change' and isinstance(original, (str, int, float)):
        expected = delta.get('value')
        return (sum(_catalog_detail_matches(row, expected) for row in rows) == 1
                and (original == expected or original not in rows))
    identity = original
    if isinstance(original, dict):
        instance_id = _value(original, 'instanceId')
        name = _value(original, 'name')
        if instance_id:
            identity = {'instanceId': instance_id}
        elif name:
            identity = {'name': name}
        elif delta.get('key'):
            identity = delta['key']
        else:
            return False
    matches = [row for row in rows if _catalog_detail_matches(row, identity)]
    if action == 'delete':
        return not matches
    return len(matches) == 1 and _catalog_detail_matches(matches[0], delta.get('value'))


def _route(entity, operation):
    if entity in catalog_reads.SUPPLEMENT_FORMS:
        if entity in basic.ENTITIES and operation in ('create','update'):
            method, suffix = ROUTES[operation]
            return method, f'/api/{entity}{suffix}'
        if entity not in catalog_reads.SUPPLEMENT or operation not in ('list', 'get', 'count'):
            raise ValueError('扩展目录只支持身份查询和计数。')
        method, suffix = ROUTES[operation]
        return method, f'/api/{entity}{suffix}'
    if operation == 'delete':
        if entity in catalog_deletion.OTHER_LIMITS:
            raise ValueError(catalog_deletion.OTHER_LIMITS[entity])
        if entity in catalog_deletion.ENABLED:
            return 'DELETE', f'/api/{entity}/{{key}}'
    if entity in QUALITY_SELECTIONS:
        if operation not in ('count', 'selection_values'):
            raise ValueError('质量定义使用专用维护工具。')
        method, suffix = ROUTES[operation]
        return method, f'/api/{entity}{suffix}'
    if entity in PROJECTED:
        if entity in REASON_MAINTENANCE and operation in ('list', 'get'):
            raise ValueError('原因列表和详情使用已有生产及质量查询入口。')
        if operation in ('create', 'update'):
            if reason := catalog_changes.reason(entity, ROUTES[operation][0]):
                raise ValueError(reason)
        elif operation == 'delete':
            raise ValueError(catalog_deletion.LIMITS[entity])
        elif operation == 'revise' and entity == image_revision.ENTITY:
            return 'PATCH', image_revision.PATH
        elif operation not in ('list', 'get', 'count', 'selection_values'):
            raise ValueError('此目录不支持删除、升版或原生事件。')
        method, suffix = ROUTES[operation]
        return method, f'/api/{entity}{suffix}'
    if entity in site_policy.DEFECT_CATALOG and operation == 'revise':
        raise ValueError('该原因或原因组未开放升版。')
    if entity in FORM_QUERY_ENTITIES:
        if operation not in ('count', 'selection_values'):
            raise ValueError('此实体仅开放目录计数和普通表单选择值查询。')
    elif entity not in EntityService:
        raise ValueError('实体不在此目录工具范围。')
    method, suffix = ROUTES[operation]
    return method, f'/api/{entity}{suffix}'


async def _contract(entity, operation, key_format='path'):
    method, path = _route(entity, operation)
    if key_format == 'odata' and path.endswith('/{key}'):
        path = path.removesuffix('/{key}') + '({key})'
    op, schemas = await native.read_operation_contract(entity, method, path)
    return method, path, op, schemas


def _process_write_schemas(entity, schemas):
    steps = change.STEP_REFERENCES if entity == 'ChangeMgtWorkflows' else None
    return business.write_schemas(schemas, entity, step_references=steps)


def _body(entity, fields, contract, *, require_fields=False, password_secret=None):
    method, path, op, schemas = contract
    if password_secret is not None:
        if entity not in ('SPCConnections', 'Sites'):
            raise ValueError('password_secret 适用于 SPC 连接和站点。')
        spc.check_secret_alias(password_secret, '站点' if entity == 'Sites' else 'SPC 连接')
    if require_fields and not fields and password_secret is None:
        raise ValueError('请提供明确的实体字段。')
    native._check_credentials(fields)
    if entity in es.SERVICES:
        es.public(fields, reject=True)
    if (entity == 'Documents' or entity in es.FILES) and any(key.casefold() == 'uploadfile' for key in fields):
        raise ValueError('文件上传需要已核实的部署文件服务。此入口维护文档记录。')
    schema = native.request_body_schema(op, schemas, method, path)
    if entity in QUALITY_TEMPLATES:
        schemas = _quality_schema(schemas)
    if entity in PROCESS_CONFIGURATION:
        schemas = _process_write_schemas(entity, schemas)
    collections = members.FIELDS.get(entity, DELTA_COLLECTIONS.get(entity, ()))
    allowed_deltas = {collection + '-Expanded' for collection in collections}
    payload = normalize_modeling_payload(entity, fields, schema, schemas, strict=True,
                                         odata_deltas=bool(collections) or entity in PROCESS_CONFIGURATION)
    if entity in PROJECTED and require_fields:
        catalog_changes.validate(entity, method, payload, schema, schemas)
        if entity in site_policy.EXTRA_GROUPS:
            _validate_site_policy(entity, payload, method, schema, schemas)
    if (entity == 'TrainingRecordStatuses' and 'permission' in payload
            and payload['permission'] not in training_status.TRAINING_PERMISSION.values()):
        raise ValueError('培训状态权限使用 Allow=1、Disallow=2 或 AllowWithESig=3。')
    if entity == 'DelegationReasonCodes' and set(payload) - {'name', 'description', 'notes'}:
        raise ValueError('委托原因仅维护名称、描述和备注。')
    for key in payload:
        if key.endswith('-Expanded') and key not in allowed_deltas:
            raise ValueError('该集合未开放增量维护。')
    for collection in collections:
        if collection in payload and collection + '-Expanded' in payload:
            raise ValueError(f'{collection} 请明确使用一种表示方式。')
    if entity in WORK_INSTRUCTION_ENTITIES and not path.endswith('/RequestSelectionValues'):
        _validate_execution_mode(payload)
        collection = 'eProcedureDetails' if entity in PROCEDURE_TASK_LIST else 'tasks'
        _validate_catalog_detail_rows(collection, payload, method, schema, schemas, max_rows=100)
    elif entity in ('MasterRecipes', 'RecipeLists', 'TrainingRequirements') and not path.endswith('/RequestSelectionValues'):
        if entity != 'TrainingRequirements':
            _validate_execution_mode(payload)
        for collection in collections:
            _validate_catalog_detail_rows(collection, payload, method, schema, schemas, max_rows=100)
    elif entity in ROUTING_ENTITIES and not path.endswith('/RequestSelectionValues'):
        if entity == 'ProductionProcesses':
            _validate_execution_mode(payload)
        _validate_catalog_detail_rows(ROUTING_DETAILS[entity], payload, method, schema, schemas)
    elif entity in MAINTENANCE_ENTITIES and not path.endswith('/RequestSelectionValues'):
        _validate_maintenance_fields(entity, payload)
        if entity in MAINTENANCE_REQUIREMENTS:
            for collection in DELTA_COLLECTIONS[entity]:
                _validate_catalog_detail_rows(collection, payload, method, schema, schemas)
    elif (entity in EQUIPMENT_ENTITIES or entity in equipment_status.SERVICES) and not path.endswith('/RequestSelectionValues'):
        for collection in DELTA_COLLECTIONS.get(entity, ()):
            _validate_catalog_detail_rows(collection, payload, method, schema, schemas)
        _validate_equipment_fields(entity, payload)
    elif entity in QUALITY_TEMPLATES and not path.endswith('/RequestSelectionValues'):
        _validate_quality_definition(payload, method, schemas)
    elif entity in quality_modeling.GROUP_MEMBERS and not path.endswith('/RequestSelectionValues'):
        for field in quality_modeling.GROUP_COLLECTIONS:
            _validate_catalog_detail_rows(field, payload, method, schema, schemas)
    elif entity in site_policy.SERVICES and not path.endswith('/RequestSelectionValues'):
        _validate_site_policy(entity, payload, method, schema, schemas)
    elif entity in PERSONNEL_ENTITIES and not path.endswith('/RequestSelectionValues'):
        _validate_personnel_definition(entity, payload, method, schemas)
    elif entity in ORDER_SHIPPING_ENTITIES and not path.endswith('/RequestSelectionValues'):
        for collection in DELTA_COLLECTIONS.get(entity, ()):
            _validate_catalog_detail_rows(collection, payload, method, schema, schemas)
        _validate_order_shipping_fields(entity, payload)
    elif entity in REPAIR_ENTITIES and not path.endswith('/RequestSelectionValues'):
        _validate_repair_fields(entity, payload, method, schema, schemas)
    elif (entity in PROCESS_CONFIGURATION or entity in spc.SERVICES) and not path.endswith('/RequestSelectionValues'):
        _validate_process_definition(entity, payload, method, schema, schemas)
    elif entity in APPROVAL_COLLECTIONS and not path.endswith('/RequestSelectionValues'):
        _validate_approval_definition(entity, payload, method, schema, schemas)
    elif entity == 'TrainingReqGroups' and not path.endswith('/RequestSelectionValues'):
        for collection in DELTA_COLLECTIONS[entity]:
            _validate_catalog_detail_rows(collection, payload, method, schema, schemas)
    elif entity in query_report.SERVICES and not path.endswith('/RequestSelectionValues'):
        _validate_query_report_definition(entity, payload, method, schema, schemas)
    elif entity in facility.SERVICES and not path.endswith('/RequestSelectionValues'):
        _validate_facility_definition(entity, payload, method, schema, schemas)
    if entity in es.SERVICES and not path.endswith('/RequestSelectionValues'):
        for collection in collections:
            _validate_catalog_detail_rows(collection, payload, method, schema, schemas)
    if require_fields and method in ('POST', 'PATCH'):
        present = supplied(payload)
        if entity == definitions.PORTAL and definitions.MAP in present:
            present.add(definitions.MAP + '-Expanded')
        if password_secret is not None:
            present.add('password')
        elif entity == 'SPCConnections' and 'password' in schema.get('required', ()):
            raise ValueError('新建 SPC 连接须指定 password_secret。')
        elif entity == 'Sites' and 'password' in schema.get('required', ()):
            raise ValueError('新建站点须指定 password_secret。')
        for collection in collections:
            alternate = collection + '-Expanded'
            if present & {collection, alternate}:
                # Swagger lists both wire forms as required for the same collection.
                present.update((collection, alternate))
        if missing := set(schema.get('required', ())) - present:
            raise ValueError('缺少必填字段 ' + ', '.join(sorted(missing)))
    return payload


def _value(fields, key):
    return next((value for name, value in fields.items() if name.casefold() == key.casefold()), None)


def _nonempty(value, field):
    if not isinstance(value, str) or not value.strip() or value != value.strip() or '\x00' in value:
        raise ValueError(f'{field} 须为无首尾空白的非空字符串。')
    return value


def _validate_execution_mode(payload):
    if 'executionMode' in payload and payload['executionMode'] not in (1, 2):
        raise ValueError('executionMode 须为 1（顺序执行）或 2（非顺序执行）。')


def _maintenance_datetime(value, field):
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.utcoffset() is not None:
            return parsed
    except (TypeError, ValueError):
        pass
    raise ValueError(f'{field} 须使用含时区的 ISO 8601 日期时间。')


def _validate_maintenance_fields(entity, payload):
    for field in ('scheduleDate', 'seedDate', 'endDate'):
        if payload.get(field) is not None:
            _maintenance_datetime(payload[field], field)
    if entity == 'RecurringDateReqs' and payload.get('frequency') is not None and payload['frequency'] <= 0:
        raise ValueError('周期保养频率 frequency 须大于零。')
    for field in ('stdSetupTime', 'stdSetupLaborTime', 'warningPeriod', 'tolerancePeriod', 'occurrences',
                  'qty', 'qty2', 'warningQty', 'warningQty2', 'toleranceQty', 'toleranceQty2'):
        if payload.get(field) is not None and payload[field] < 0:
            raise ValueError(f'{field} 须为非负数。')


def _validate_order_shipping_fields(entity, payload):
    if entity == 'SalesOrders':
        for field in ('qty', 'qty2'):
            if payload.get(field) is not None and payload[field] < 0:
                raise ValueError(f'{field} 须为非负数。')
    elif entity == 'Customers':
        if sum(row.get('primaryContact') is True for row in _catalog_detail_values(payload, 'customerContacts')) > 1:
            raise ValueError('同一客户只能指定一个主要联系人。')
    elif entity == 'Vendors':
        rows = _catalog_detail_values(payload, 'vendorItems')
        if payload.get('vendorItemItem') is not None:
            rows.append(payload['vendorItemItem'])
        for row in rows:
            for field in ('leadTime', 'minOrderQty', 'minOrderQty2'):
                if row.get(field) is not None and row[field] < 0:
                    raise ValueError(f'{field} 须为非负数。')
    elif entity == 'ShipmentDestinations':
        for field in ('localContainerStatus', 'remoteContainerStatus'):
            if payload.get(field) is not None and payload[field] not in range(5):
                raise ValueError(f'{field} 须为现场定义的容器状态 0..4。')
    elif entity == 'PrinterLabelDefinitions':
        if 'labelTemplate' in payload:
            _nonempty(payload['labelTemplate'], '标签模板路径')
        for row in _catalog_detail_values(payload, 'labelTags'):
            if 'expression' in row:
                expression = row['expression']
                if not isinstance(expression, str) or not expression.strip():
                    raise ValueError('标签字段 expression 须为非空文本。')
    elif entity == 'PrintQueues':
        if 'printQueue' in payload:
            _nonempty(payload['printQueue'], '打印队列地址')
        if payload.get('encodingType') is not None and payload['encodingType'] not in (1, 2, 3, 4):
            raise ValueError('encodingType 须为 1（UTF-16 LE）、2（UTF-16 BE）、3（UTF-8）或 4（ASCII）。')


def _validate_repair_fields(entity, payload, method, schema, schemas):
    for collection in DELTA_COLLECTIONS.get(entity, ()):
        _validate_catalog_detail_rows(collection, payload, method, schema, schemas)
    if entity == 'JobModels':
        detail_schema = schemas.get('JobModelDetailChanges', {})
        for row in _catalog_detail_values(payload, 'details'):
            for field in ('checklist', 'toStages'):
                if field in row and field + '-Expanded' in row:
                    raise ValueError(f'{field} 请明确使用一种表示方式。')
                if row.get(field + 'String') is not None:
                    raise ValueError(f'维修模型请使用结构化的 {field} 明细。')
                _validate_catalog_detail_rows(field, row, method, detail_schema, schemas)
    elif entity == 'JobOrders':
        for row in _catalog_detail_values(payload, 'technicians'):
            if {'acknowledgeCount', 'clockOnCount', 'technicianStatus'} & row.keys():
                raise ValueError('技术员确认、计时和现场状态字段由 JobTxn 事务维护。')


def _validate_equipment_fields(entity, payload):
    if payload.get('availability') is not None and payload['availability'] not in (1, 2):
        raise ValueError('availability 须为 1（可用）或 2（不可用）。')
    if entity in ('CarrierStatusCodes', 'ScaleStatusCodes') and payload.get('resourceState') is not None and payload['resourceState'] not in range(1, 7):
        raise ValueError('状态码的 resourceState 须为 1..6。')
    if entity == 'Scales' and any(payload.get(key) is not None and payload[key] < 0
                                  for key in ('decimalPrecision', 'decimalScale')):
        raise ValueError('称重设备的小数精度与小数位数须为非负整数。')
    if entity == 'ToolPlans':
        for row in _catalog_detail_values(payload, 'details'):
            minimum, maximum = row.get('minRequired'), row.get('maxRequired')
            if any(value is not None and value < 0 for value in (minimum, maximum)):
                raise ValueError('工装计划需求数量须为非负整数。')
            if minimum is not None and maximum is not None and minimum > maximum:
                raise ValueError('工装计划最少需求不能大于最多需求。')


def _catalog_detail_values(payload, field):
    return [*(payload.get(field) or ()), *(delta['value'] for delta in payload.get(field + '-Expanded') or ()
                                           if isinstance(delta, dict) and delta.get('value') is not None)]


def _validate_site_policy(entity, payload, method, schema, schemas):
    if entity in site_policy.DEFECT_CATALOG or entity in site_policy.EXTRA_GROUPS:
        if payload.keys() - site_policy.defect_fields(entity, method):
            raise ValueError('原因及组可维护名称、描述、备注。组成员修改须使用 entries-Expanded 或 groups-Expanded。')
        for key in ('entries', 'groups'):
            if key in payload and not isinstance(payload[key], list):
                raise ValueError(f'{key} 须为引用数组。')
            if key + '-Expanded' in payload and not payload[key + '-Expanded']:
                raise ValueError(f'{key}-Expanded 须提供非空成员增量。')
            for row in payload.get(key + '-Expanded', []):
                if not isinstance(row, dict) or row.get('listItemAction') not in ('add', 'delete'):
                    raise ValueError('原因组成员仅支持 add 或按行键 delete。')
                ref_key = 'key' if row['listItemAction'] == 'delete' else 'value'
                if set(row) != {'listItemAction', ref_key} or not isinstance(row[ref_key], dict):
                    raise ValueError('移除成员须使用 key，新增成员仅提供 value。')
            refs = _catalog_detail_values(payload, key)
            refs.extend(row['key'] for row in payload.get(key + '-Expanded', []) if 'key' in row)
            for ref in refs:
                if not isinstance(ref, dict) or not ref or ref.keys() - {'name', 'instanceId'}:
                    raise ValueError('请仅使用名称或实例 ID 引用组成员。')
                if 'name' in ref:
                    _nonempty(ref['name'], '成员名称')
                if 'instanceId' in ref:
                    identifier(ref['instanceId'])
    if entity in site_policy.NUMBERING:
        runtime = set(site_policy.NUMBERING_RUNTIME)
        if method == 'PUT':
            runtime.update(site_policy.NUMBERING_COUNTERS)
        if invalid := payload.keys() & runtime:
            raise ValueError('编号规则配置不接受运行计数或分配结果字段 ' + ', '.join(sorted(invalid)) + '。')
        if 'sequenceLength' in payload and payload['sequenceLength'] < 1:
            raise ValueError('编号流水长度须为正整数。')
        if 'numberingRuleType' in payload and payload['numberingRuleType'] not in (0, 1):
            raise ValueError('编号规则类型使用 0（允许跳号）或 1（不允许跳号）。')
    for field in site_policy.COLLECTIONS.get(entity, {}):
        deltas = field + '-Expanded'
        if deltas in payload and not isinstance(payload[deltas], list):
            raise ValueError(f'{deltas} 须为数组。')
        _validate_catalog_detail_rows(field, payload, method, schema, schemas)


def _approval_write_fields(entity, method):
    collection = next(iter(APPROVAL_COLLECTIONS[entity]))
    allowed = {'name', 'description', 'notes', collection + '-Expanded'}
    if entity == 'ApprovalSheetTemplates':
        allowed.update(APPROVAL_TEMPLATE_FIELDS)
    if method == 'POST':
        allowed.add(collection)
    return allowed


def _validate_approval_definition(entity, payload, method, schema, schemas):
    collection = next(iter(APPROVAL_COLLECTIONS[entity]))
    if method == 'PUT' and collection in payload:
        raise ValueError(f'修改已有明细请使用 {collection}-Expanded 单独定位增删改项。')
    if invalid := payload.keys() - _approval_write_fields(entity, method):
        raise ValueError('审批配置不接受字段 ' + ', '.join(sorted(invalid)) + '。')
    if 'approvalDecisionList' in payload and payload['approvalDecisionList'] is None:
        raise ValueError('审批模板需关联决策清单。')
    for key in (collection, collection + '-Expanded'):
        if key in payload and not isinstance(payload[key], list):
            raise ValueError(f'{key} 须为数组。')
    _validate_catalog_detail_rows(collection, payload, method, schema, schemas)
    for row in _catalog_detail_values(payload, collection):
        if invalid := row.keys() - APPROVAL_DETAIL_FIELDS[entity]:
            raise ValueError('审批定义明细不接受字段 ' + ', '.join(sorted(invalid)) + '。')
        if collection == 'approvalDecisions':
            if 'name' in row:
                _nonempty(row['name'], '决策项名称')
        else:
            if 'sheetLevel' in row and row['sheetLevel'] < 1:
                raise ValueError('审批层级须为正整数，同层条目可以并行。')
            qty, uom = row.get('completeWithinQty'), row.get('completeWithinUOM')
            if (qty is not None and qty < 0) or (uom is not None and uom not in (0, 1, 24, 168)):
                raise ValueError('期限数量须为非负数，期限单位为 0（未设）、1（小时）、24（天）或 168（周）。')
            if qty and 'completeWithinUOM' in row and not uom:
                raise ValueError('设置期限数量时须使用有效期限单位。')


async def _check_approval_references(entity, payload):
    if entity == 'ApprovalSheetTemplates':
        ctx = ReadContext()
        if 'approvalDecisionList' in payload:
            payload['approvalDecisionList'] = await _resolve_catalog_reference(
                ctx, 'ApprovalDecisionLists', payload['approvalDecisionList'])
        for row in _catalog_detail_values(payload, 'approvalEntries'):
            for field, recipient in (('approver', 'Employees'), ('approverRole', 'Roles')):
                if row.get(field) is not None:
                    row[field] = await _resolve_catalog_reference(ctx, recipient, row[field])


def _validate_process_definition(entity, payload, method, schema, schemas):
    operations = (*PROCESS_COLLECTIONS.get(entity, spc.COLLECTIONS.get(entity, ())),
                  *business.NESTED_COLLECTIONS, 'violationParams')
    pending = [(payload, schema, method in ('POST', 'PATCH'))]
    while pending:
        data, definition, creating = pending.pop()
        if creating and data is not payload:
            missing = set(definition.get('required', ())) - {key for key, value in data.items() if value is not None}
            if missing:
                raise ValueError('业务明细缺少必填字段 ' + ', '.join(sorted(missing)))
        for key in operations:
            if key not in data and key + '-Expanded' not in data:
                continue
            if key in data and key + '-Expanded' in data:
                raise ValueError(f'{key} 请明确使用一种表示方式。')
            if key + '-Expanded' in data and not isinstance(data[key + '-Expanded'], list):
                raise ValueError(f'{key}-Expanded 须为数组。')
            _validate_catalog_detail_rows(key, data, 'POST' if creating else method, definition, schemas)
        for key, value in data.items():
            field = definition.get('properties', {}).get(key, {})
            if isinstance(value, dict) and '$ref' in field:
                pending.append((value, schemas[field['$ref'].rsplit('/', 1)[-1]], creating))
            elif isinstance(value, list) and '$ref' in field.get('items', {}):
                child = schemas[field['items']['$ref'].rsplit('/', 1)[-1]]
                pending.extend((row, child, creating or row.get('listItemAction') == 'add')
                               for row in value if isinstance(row, dict))
        if entity == 'BusinessRules' and 'scope' in data and data['scope'] not in (0, 1):
            raise ValueError('规则 scope 须为 0（全局）或 1（局部）。')
    if entity == 'CollaboratorTemplates':
        for row in _catalog_detail_values(payload, 'collaboratorEntries'):
            if row.get('status') not in (None, 0, 1):
                raise ValueError('协作者模板条目只接受初始或待处理状态。')
            if 'sheetLevel' in row and row['sheetLevel'] < 1:
                raise ValueError('协作者层级须为正整数。')
            if row.get('duration') is not None and row['duration'] < 0:
                raise ValueError('协作期限须为非负数。')
            if row.get('durationUOM') not in (None, 0, 1, 24, 168):
                raise ValueError('协作期限单位使用小时 1、天 24 或周 168。')
    if entity == 'PackageCreationTemplates' and payload.get('packageType1') is not None:
        identifier(payload['packageType1'].get('instanceId'))
    if entity == 'SPCQueries' and 'queryText' in payload and not payload['queryText'].strip():
        raise ValueError('SPC 查询定义须填写 queryText。')
    if entity == 'SPCRules':
        added = [*(payload.get('violations') or ()), *(row['value'] for row in payload.get('violations-Expanded') or ()
                                                     if row.get('listItemAction') == 'add')]
        if any(not row.get('spcViolation') for row in added):
            raise ValueError('新规则成员须指定 SPC 违例定义。')
    if entity == 'SPCConnections':
        for field in ('dsn', 'username'):
            if field in payload:
                _nonempty(payload[field], field)


async def _check_process_references(entity, payload, target):
    ctx = ReadContext()
    pending = [payload]
    if entity in change.SERVICES:
        object_refs = change.OBJECT_REFERENCES.get(entity, {})
        collections = change.COLLECTION_REFERENCES
        step_types = change.STEP_REFERENCES if entity == 'ChangeMgtWorkflows' else {}
    elif entity in spc.SERVICES:
        object_refs = spc.REFERENCES.get(entity, {})
        collections = {}
        step_types = {}
    else:
        object_refs = business.OBJECT_REFERENCES
        collections = business.COLLECTION_REFERENCES
        step_types = business.STEP_REFERENCES
    while pending:
        obj = pending.pop()
        refs = object_refs
        if step := step_types.get(obj.get('@odata.type')):
            refs = {**refs, step[0]: step[1]}
        for key, catalog in refs.items():
            if obj.get(key) is not None:
                obj[key] = await _resolve_catalog_reference(ctx, catalog, obj[key])
                if entity in spc.SERVICES and (catalog in spc.SERVICES or catalog == 'SPCViolations'):
                    spc.require_formal_target(catalog, obj[key].get('name'), obj[key].get('instanceId'))
        if entity == 'ChangeMgtWorkflows' and (child := obj.get('subWorkflow')) and target:
            if child.get('instanceId') == target['InstanceID'] or (
                child.get('useROR') is True and child.get('name') == target['Name']
            ):
                raise ValueError('变更管理工作流不能直接引用自身。')
        for key, catalog in collections.items():
            for ref in _catalog_detail_values(obj, key):
                ref.update(await _resolve_catalog_reference(ctx, catalog, ref))
        for key, value in obj.items():
            if key in refs or key.removesuffix('-Expanded') in collections:
                continue
            if isinstance(value, dict):
                pending.append(value)
            elif isinstance(value, list):
                pending.extend(row for row in value if isinstance(row, dict))
    if entity == 'ScheduledBusinessRules' and {'startDate', 'endDate'} & payload.keys():
        dates = {
            key: _maintenance_datetime(value, key)
            for key in ('startDate', 'endDate')
            if (value := payload.get(key, _value(target or {}, key))) is not None
        }
        if len(dates) == 2 and dates['endDate'] < dates['startDate']:
            raise ValueError('计划规则的结束日期不能早于开始日期。')


def _quality_schema(schemas):
    if 'ProcessObjectChanges' not in schemas or 'BusinessRuleDataChanges' not in schemas:
        return schemas
    rule_fields = {
        field: {'type': 'array', 'items': {'$ref': '#/components/schemas/BusinessRuleDataChanges'}}
        for field in QUALITY_RULE_FIELDS
    }
    if 'BusinessRuleDataChangesExpandedListItem' in schemas:
        rule_fields.update({
            field + '-Expanded': {'type': 'array',
                                  'items': {'$ref': '#/components/schemas/BusinessRuleDataChangesExpandedListItem'}}
            for field in QUALITY_RULE_FIELDS
        })
    phase_rules = {key: value for key, value in rule_fields.items() if not key.startswith('onExecuteRules')}
    activity_rules = {key: value for key, value in rule_fields.items() if key.startswith('onExecuteRules')}
    def nested(field, element):
        if element not in schemas:
            return {}
        return {
            field + suffix: {'type': 'array', 'items': {'$ref': f'#/components/schemas/{ref}'}}
            for suffix, ref in (('', element), ('-Expanded', element + 'ExpandedListItem')) if ref in schemas
        }

    activity = {'autoExecute': {'type': 'boolean', 'nullable': True}, **activity_rules}
    phase = {**phase_rules, **nested('approvalSheets', 'ApprovalSheetChanges')}
    return {**schemas, 'ProcessObjectChanges': {
        **schemas['ProcessObjectChanges'], 'x-odata-types': {
            '#modeling.ActivityChanges': activity,
            '#modeling.ActivityInvestigationChanges': {**activity, **nested('failures', 'FailureDataChanges')},
            '#modeling.ActivityDispositionChanges': {
                **activity, 'disposition': {'$ref': '#/components/schemas/NamedObjectRef'},
                'displayConformingQuantity': {'type': 'boolean', 'nullable': True},
                'reconcileQuantity': {'type': 'boolean', 'nullable': True},
            },
            '#modeling.ProcessModelChanges': phase_rules,
            **{f'#modeling.{name}': phase for name in (
                'PhaseChanges', 'PlanChanges', 'PhaseDispositionChanges', 'PlanDispositionChanges',
            )},
        },
    }}


def _validate_quality_definition(payload, method, schemas):
    pending = [payload]
    while pending:
        obj = pending.pop()
        for field, element in QUALITY_COLLECTION_SCHEMAS.items():
            if field not in obj and field + '-Expanded' not in obj:
                continue
            if field in obj and field + '-Expanded' in obj:
                raise ValueError(f'{field} 请明确使用一种表示方式。')
            schema = {'properties': {field: {'items': {'$ref': f'#/components/schemas/{element}'}}}}
            _validate_catalog_detail_rows(field, obj, method, schema, schemas)
        if obj.get('checklist') is not None:
            pending.append(obj['checklist'])
        pending.extend(_catalog_detail_values(obj, 'details'))
        for sheet in _catalog_detail_values(obj, 'approvalSheets'):
            if {'lastApprovalCycle', 'lastApprovalCycleGMT', 'comments'} & sheet.keys():
                raise ValueError('模板审批表仅维护审批定义。')
            pending.append(sheet)
        for entry in _catalog_detail_values(obj, 'approvalEntries'):
            if entry.keys() - APPROVAL_DETAIL_FIELDS['ApprovalSheetTemplates']:
                raise ValueError('模板审批条目仅维护审批人、角色、层级、期限及其他定义字段。')
        for field in QUALITY_RULE_FIELDS:
            for rule in _catalog_detail_values(obj, field):
                if rule.get('scope') is not None and rule['scope'] not in (0, 1):
                    raise ValueError('规则 scope 须为 0（全局）或 1（局部）。')
                pending.append(rule)
        categories = set()
        for detail in _catalog_detail_values(obj, 'triageSpecDetails'):
            category = detail.get('toCategory')
            if category is not None:
                if category < 1 or category in categories:
                    raise ValueError('分流目标类别须为正整数，同一提交中的类别不能重复。')
                categories.add(category)
        for entry in _catalog_detail_values(obj, 'checklistEntries'):
            if entry.get('checklistText') is not None:
                _nonempty(entry['checklistText'], '检查表条目文字')


def _validate_personnel_definition(entity, payload, method, schemas):
    for field in IDENTITY_COLLECTIONS.get(entity, {}):
        element = PERSONNEL_COLLECTION_SCHEMAS[field]
        schema = {'properties': {field: {'items': {'$ref': f'#/components/schemas/{element}'}}}}
        _validate_catalog_detail_rows(field, payload, method, schema, schemas)
    membership = {'Employees': ('roles', 'role'), 'Roles': ('members', 'employee')}.get(entity)
    if membership:
        field, participant = membership
        additions = [*(payload.get(field) or ()), *(delta['value'] for delta in payload.get(field + '-Expanded') or ()
                                                      if delta.get('listItemAction') == 'add')]
        if any(not row.get(participant) for row in additions):
            raise ValueError(f'新建 {field} 关系须指定 {participant}。')
    for row in _catalog_detail_values(payload, 'eSigReqDetails'):
        if row.get('signatureCount') is not None and row['signatureCount'] <= 0:
            raise ValueError('签名要求的 signatureCount 须大于零。')
    for row in _catalog_detail_values(payload, 'permissions'):
        if 'modes' in row and 'modes-Expanded' in row:
            raise ValueError('modes 和 modes-Expanded 请选择一种。')
        _validate_catalog_detail_rows('modes', row, method, {}, schemas)
        object_ref = row.get('objectInstanceId')
        object_id = (object_ref or {}).get('instanceId')
        id_string = row.get('objectInstanceIdString')
        if object_id is not None:
            identifier(object_id)
        if id_string:
            identifier(id_string)
        if object_id and id_string and object_id.casefold() != id_string.casefold():
            raise ValueError('权限对象的实例 ID 与 objectInstanceIdString 不一致。')


def _validate_query_report_definition(entity, payload, method, schema, schemas):
    for field in DELTA_COLLECTIONS.get(entity, ()):
        _validate_catalog_detail_rows(field, payload, method, schema, schemas)
    if entity in query_report.QUERY_TYPES and 'queryText' in payload:
        from tools.queries import _validate_read_only_query
        if error := _validate_read_only_query(payload['queryText']):
            raise ValueError(error.removeprefix('❌ '))
    if entity == 'UserQueryGroups' and 'entryType' in payload:
        raise ValueError('查询组成员类型在各成员引用的 cdoTypeName 中设置。')
    if entity == 'ReportTemplates' and payload.get('uploadFile'):
        raise ValueError('此入口维护报表文档元数据。文件上传需要已核实的部署文件服务。')
    if entity == 'ReportMappingConfigs':
        for field in ('reportMappingConfigFile', 'reportTemplate'):
            if field in payload:
                _nonempty(payload[field], field)
    if entity == 'WhereUsedConfigs':
        for row in _catalog_detail_values(payload, 'whereUsedConfigDetails'):
            for field in ('dbTableName', 'objectColumn', 'objectBaseColumn'):
                if row.get(field) is not None and not query_report.QUALIFIED_IDENTIFIER.fullmatch(row[field]):
                    raise ValueError(f'{field} 须为数据库标识符。')
    if entity == 'HistoryViews':
        if {'historyObjects', 'lookupObject'} & payload.keys():
            raise ValueError('historyObjects 和 lookupObject 用于历史对象选择。')
        mainline, _ = query_report.MAINLINE_FIELD
        if mainline in payload:
            _validate_history_view_detail(payload[mainline], adding=method == 'POST')
        for row in payload.get('histViewDtls') or ():
            _validate_history_view_detail(row, adding=True)
        for delta in payload.get('histViewDtls-Expanded') or ():
            if (action := delta.get('listItemAction') or 'change') != 'delete':
                _validate_history_view_detail(delta.get('value'), adding=action == 'add')


def _validate_facility_definition(entity, payload, method, schema, schemas):
    for field in facility.COLLECTIONS.get(entity, ()):
        _validate_catalog_detail_rows(field, payload, method, schema, schemas)
    if entity == 'Sites' and 'url' in payload and not facility.valid_site_url(payload['url']):
        raise ValueError('url 须为无嵌入式凭据、查询参数或片段的 HTTP(S) 地址。')
    if entity == 'Terminals' and 'ipAddress' in payload:
        facility.validate_terminal_address(payload['ipAddress'])
    if entity == 'EMailNotifications':
        for field in ('recipient', 'sender', 'eMailProfile'):
            value = payload.get(field)
            if isinstance(value, str) and ('\r' in value or '\n' in value):
                raise ValueError(f'{field} 须为单行配置值。')
        if 'recipient' in payload:
            _nonempty(payload['recipient'], 'recipient')
    if entity == 'RegulatoryAgencies':
        for row in _catalog_detail_values(payload, 'regulatoryReportMap'):
            if 'submissionPeriod' in row and (row['submissionPeriod'] is None or row['submissionPeriod'] < 0):
                raise ValueError('submissionPeriod 须为非负的天数。')


def _validate_history_view_detail(row, *, adding):
    if not isinstance(row, dict) or not row:
        raise ValueError('历史视图明细须填写配置字段。')
    if 'uiFields-Expanded' in row:
        raise ValueError('历史视图内的显示字段请按顺序提供完整 uiFields 数组。')
    if adding and not {'name', 'uiFields'} <= row.keys():
        raise ValueError('新增历史视图明细须填写 name 和 uiFields。')
    if 'name' in row:
        _nonempty(row['name'], '明细名称')
    if 'uiFields' in row:
        if not isinstance(row['uiFields'], list):
            raise ValueError('uiFields 须为字符串数组。')
        for field in row['uiFields']:
            _nonempty(field, '显示字段')


def _validate_catalog_detail_rows(collection, payload, method, schema, schemas, *, max_rows=None):
    item_ref = schema.get('properties', {}).get(collection, {}).get('items', {}).get('$ref', '')
    required = set(schemas.get(item_ref.rsplit('/', 1)[-1], {}).get('required', ()))
    if collection == 'histViewDtls':
        required.discard('uiFields-Expanded')
    rows = payload.get(collection) or []
    deltas = payload.get(collection + '-Expanded') or []
    if max_rows is not None and len(rows) + len(deltas) > max_rows:
        raise ValueError(f'{collection} 每次最多维护 {max_rows} 条明细。')
    additions = list(rows)
    for delta in deltas:
        if not isinstance(delta, dict):
            raise ValueError(f'{collection} 增量须为对象。')
        action = delta.get('listItemAction') or 'change'
        if action not in ('add', 'change', 'delete') or method in ('POST', 'PATCH') and action != 'add':
            raise ValueError(f'{collection} 增量动作须为 add、change 或 delete。创建新版本时仅可 add。')
        if action == 'add':
            additions.append(delta.get('value'))
        elif not delta.get('key') and (type(delta.get('index')) is not int or delta['index'] < 0):
            raise ValueError(f'{collection} 的 change 和 delete 须提供行键或非负索引。')
        elif action == 'change' and (delta.get('value') is None or delta['value'] == {}):
            raise ValueError(f'{collection} 的 change 须提供变更字段。')
        elif action == 'delete' and delta.get('value') is not None:
            raise ValueError(f'{collection} 的 delete 只接受行定位信息。')
        if collection in site_policy.AUTO_HOLD_LISTS and action != 'add':
            if 'key' in delta or type(delta.get('index')) is not int or delta['index'] < 0:
                raise ValueError(f'{collection} 的字符串条目须按非负索引定位。')
            if action == 'change':
                _nonempty(delta.get('value'), collection)
    if collection == 'checklist' and any(
        {'employee', 'txnDate', 'comments'} & row.keys()
        for row in [*additions, *(delta.get('value') for delta in deltas)]
        if isinstance(row, dict)
    ):
        raise ValueError('检查表员工、事务日期及完工备注由 CompleteMaintenance 事务记录。')
    row_names = set()
    for row in additions:
        if collection in site_policy.AUTO_HOLD_LISTS:
            _nonempty(row, collection)
            continue
        if collection in ('defaultForObjectTypes', 'modes') and type(row) is int:
            continue
        if not isinstance(row, dict) or not row:
            raise ValueError(f'{collection} 新增行须填写业务字段。')
        missing = required - supplied(row)
        if missing:
            raise ValueError(f'{collection} 新增行缺少 ' + ', '.join(sorted(missing)))
        identity_field = {'checklist': 'checklistId', 'details': 'itemName'}.get(collection, 'name')
        if identity_field in required:
            name = _nonempty(row[identity_field], '明细标识').casefold()
            if identity_field != 'itemName':
                if name in row_names:
                    raise ValueError(f'{collection} 同一次提交中新增的明细名称不能重复。')
                row_names.add(name)
        if collection == 'checklist' and 'instruction' in required:
            _nonempty(row['instruction'], '检查表说明')


async def _check_procedure_task_lists(entity, payload, target=None):
    task_entity = PROCEDURE_TASK_LIST.get(entity)
    if not task_entity:
        if entity in WORK_INSTRUCTION_ENTITIES and payload.get('prerequisiteTaskList') is not None:
            prerequisite = await resolve_fixed_procedure_reference(ReadContext(2), entity, payload['prerequisiteTaskList'])
            name = payload.get('name') or (target or {}).get('Name')
            revision = payload.get('revision') or (target or {}).get('Revision')
            if ((target and target['InstanceID'] == prerequisite['instanceId'])
                    or (name, revision) == (prerequisite['name'], prerequisite['revision'])):
                raise ValueError('任务清单不能将自身设为前置清单。')
            payload['prerequisiteTaskList'] = prerequisite
        return
    links = list(payload.get('eProcedureDetails') or ())
    links.extend(item.get('value') for item in payload.get('eProcedureDetails-Expanded') or () if item.get('value'))
    if len(links) > 100:
        raise ValueError('一次最多核对100条作业指导明细。')
    ctx = ReadContext(200)
    for link in links:
        if 'taskList' in link:
            link['taskList'] = await resolve_fixed_procedure_reference(ctx, task_entity, link['taskList'])


async def resolve_fixed_procedure_reference(ctx, entity, ref):
    if (not isinstance(ref, dict) or ref.get('useROR') not in (None, False)
            or not ref.get('revision') or not (ref.get('name') or ref.get('instanceId'))):
        raise ValueError('作业指导或任务清单须明确指定固定版本。')
    _nonempty(ref['revision'], 'revision')
    if ref.get('name') is not None:
        _nonempty(ref['name'], 'name')
    row = await ctx.resolve(entity, reference(ref.get('name', ''),
        identifier(ref['instanceId']) if ref.get('instanceId') is not None else None, ref['revision']))
    if row.get('IsFrozen') is True:
        raise ValueError('引用的作业指导或任务清单已冻结。')
    return {**ref, 'name': row['Name'], 'revision': row['Revision'],
            'instanceId': identifier(row['InstanceID']), 'useROR': False}


async def bind_modeling_procedures(payload, entity, references):
    ctx = ReadContext(4)
    for field, ref in references.items():
        if ref is None:
            continue
        if field in payload:
            raise ValueError(f'{field} 请只传入一次。')
        if not isinstance(ref, dict) or ref.keys() - {'name', 'revision', 'instanceId'}:
            raise ValueError(f'{field} 只接受 name、revision 和 instanceId。')
        _nonempty(ref.get('revision'), 'revision')
        if 'name' in ref:
            _nonempty(ref['name'], 'name')
        payload[field] = await resolve_fixed_procedure_reference(ctx, entity, ref)


async def _check_catalog_references(entity, payload, target=None):
    if entity == 'Parts' and payload.get('product') is not None:
        payload['product'] = await _resolve_catalog_reference(ReadContext(), 'Products', payload['product'])
    if entity == 'TrainingRequirements':
        trainers = _catalog_detail_values(payload, 'trainers')
        ctx = ReadContext(2 * len(trainers))
        for trainer in trainers:
            trainer.update(await _resolve_catalog_reference(ctx, 'Employees', trainer))
        return
    if entity in facility.REFERENCES:
        ctx = ReadContext()
        for field, catalog in facility.REFERENCES[entity].items():
            if payload.get(field) is not None:
                payload[field] = await _resolve_catalog_reference(ctx, catalog, payload[field])
        if entity == 'RegulatoryAgencies':
            for row in _catalog_detail_values(payload, 'regulatoryReportMap'):
                for field, catalog in facility.REGULATORY_MAP_REFERENCES.items():
                    if row.get(field) is not None:
                        row[field] = await _resolve_catalog_reference(ctx, catalog, row[field])
        return
    if entity in APPROVAL_COLLECTIONS:
        await _check_approval_references(entity, payload)
        return
    if entity in PROCESS_CONFIGURATION or entity in spc.SERVICES:
        await _check_process_references(entity, payload, target)
        return
    if entity in REPAIR_ENTITIES:
        await _check_repair_references(entity, payload)
        return
    if entity in FOUNDATION_ENTITIES:
        await _check_foundation_references(entity, payload, target)
        return
    if entity in ORDER_SHIPPING_ENTITIES:
        await _check_order_shipping_references(entity, payload, target)
        return
    if entity in QUALITY_TEMPLATES:
        await _check_quality_references(payload)
        return
    if entity in quality_modeling.GROUP_MEMBERS or entity in quality_modeling.DICTIONARY_REFERENCES:
        await _check_quality_dictionary_references(entity, payload, target)
        return
    if entity in site_policy.GROUP_MEMBERS:
        await _check_group_references(ReadContext(), entity, site_policy.GROUP_MEMBERS[entity], payload, target)
        if entity in site_policy.INCREMENTAL_GROUPS and not target:
            for key in ('entries', 'groups'):
                _check_reason_additions(payload, key, [])
        return
    if entity in equipment_status.GROUP_MEMBERS:
        await _check_group_references(ReadContext(), entity, equipment_status.GROUP_MEMBERS[entity], payload, target)
        return
    if entity == 'UserQueryGroups':
        await _check_group_references(ReadContext(), entity, 'UserQueries', payload, target)
        return
    if entity == 'ReportTemplates':
        if payload.get('viewer') is not None:
            payload['viewer'] = await _resolve_catalog_reference(ReadContext(2), 'DocumentViewers', payload['viewer'])
        return
    if entity == 'ContainerAutoHoldReqs' and payload.get('mfgOrder') is not None:
        payload['mfgOrder'] = await _resolve_catalog_reference(ReadContext(2), 'MfgOrders', payload['mfgOrder'])
        return
    if entity in EQUIPMENT_ENTITIES or entity == 'ScaleStatusCodes':
        await _check_equipment_references(entity, payload, target)
        return
    if entity in MAINTENANCE_ENTITIES:
        await _check_maintenance_references(entity, payload, target)
        return
    if entity != 'MasterRecipes' and entity not in ROUTING_ENTITIES:
        await _check_procedure_task_lists(entity, payload, target)
        return
    collection = 'eProcedureDetails' if entity == 'MasterRecipes' else ROUTING_DETAILS[entity]
    rows = list(payload.get(collection) or ())
    rows.extend(delta['value'] for delta in payload.get(collection + '-Expanded') or () if delta.get('value'))
    if entity in ('SchedulingRoutes', 'ERPRoutes'):
        references = [(payload, 'product', 'Products')]
    elif entity == 'BillOfProcesses':
        references = [(row, field, catalog) for row in rows for field, catalog in PROCESS_OVERRIDE_REFERENCES.items()]
    else:
        process_lists = {'TaskList': 'TaskLists', 'MfgOrderTaskList': 'MfgOrderTaskLists', 'RecipeList': 'RecipeLists'}
        references = [
            (row, 'taskList', process_lists.get(row['taskList'].get('cdoTypeName'), 'ProcessLists'))
            for row in rows if isinstance(row.get('taskList'), dict)
        ]
        if entity == 'MasterRecipes':
            references.extend((row, 'spec', 'Specs') for row in rows)
    supplied = [(row, field, catalog) for row, field, catalog in references if row.get(field) is not None]
    ctx = ReadContext(2 * len(supplied))
    for row, field, catalog in supplied:
        row[field] = await _resolve_catalog_reference(ctx, catalog, row[field])


async def _check_repair_references(entity, payload):
    supplied = []
    if entity == 'JobModels':
        if payload.get('documentSet') is not None:
            supplied.append((payload, 'documentSet', 'DocumentSets'))
        for detail in _catalog_detail_values(payload, 'details'):
            for field, catalog in (('stage', 'JobStages'), ('documentSet', 'DocumentSets'),
                                   ('dataCollectionDef', 'DataCollectionDefs')):
                if detail.get(field) is not None:
                    supplied.append((detail, field, catalog))
            for item in _catalog_detail_values(detail, 'checklist'):
                for field, catalog in (('documentSet', 'DocumentSets'), ('dataCollectionDef', 'DataCollectionDefs')):
                    if item.get(field) is not None:
                        supplied.append((item, field, catalog))
            supplied.extend((step, 'toStage', 'JobStages') for step in _catalog_detail_values(detail, 'toStages')
                            if step.get('toStage') is not None)
    elif entity == 'JobOrders':
        if payload.get('jobModel') is not None:
            supplied.append((payload, 'jobModel', 'JobModels'))
        for collection, field, catalog in (('details', 'resource', 'Resources'), ('technicians', 'technician', 'Employees')):
            supplied.extend((row, field, catalog) for row in _catalog_detail_values(payload, collection)
                            if row.get(field) is not None)
    ctx = ReadContext(2 * len(supplied))
    for row, field, catalog in supplied:
        row[field] = await _resolve_catalog_reference(ctx, catalog, row[field])


async def _check_foundation_references(entity, payload, target=None):
    if entity == 'ShopFloorSettingses':
        supplied = [(field, catalog) for field, catalog in SHOP_FLOOR_REFERENCES.items()
                    if payload.get(field) is not None]
        ctx = ReadContext(2 * len(supplied))
        for field, catalog in supplied:
            payload[field] = await _resolve_catalog_reference(ctx, catalog, payload[field])
    elif entity == 'TrainingReqGroups':
        requirements = _catalog_detail_values(payload, 'entries')
        subgroups = _catalog_detail_values(payload, 'groups')
        if payload.get('newEntry') is not None:
            requirements.append(payload['newEntry'])
        if payload.get('newGroup') is not None:
            subgroups.append(payload['newGroup'])
        ctx = ReadContext(2 * (len(requirements) + len(subgroups)) + (160 if subgroups else 0))
        if subgroups:
            before = target or {}
            await _check_catalog_hierarchy(ctx, entity, 'Groups', subgroups, payload.get('name') or before.get('Name'),
                                           before.get('InstanceID'))
        for ref in subgroups:
            ref.update(await _resolve_catalog_reference(ctx, entity, ref))
        for ref in requirements:
            ref.update(await _resolve_catalog_reference(ctx, 'TrainingRequirements', ref))


async def _check_order_shipping_references(entity, payload, target):
    before = target or {}
    fields = {}
    member_references = []
    groups = []
    if entity == 'SalesOrders':
        fields = {'product': 'Products', 'uom': 'UOMs', 'uoM2': 'UOMs'}
    elif entity == 'OrderTypes':
        member_references.extend((ref, 'IssueConditions') for ref in _catalog_detail_values(payload, 'issueConditions'))
    elif entity == 'ShipmentDestinations':
        fields = {'customer': 'Customers', 'factory': 'Factories', 'remoteSite': 'Sites'}
    elif entity == 'ShipmentDestinationGrps':
        fields = {'newEntry': 'ShipmentDestinations', 'newGroup': entity}
        groups = _catalog_detail_values(payload, 'groups')
        member_references.extend((ref, entity) for ref in groups)
        member_references.extend((ref, 'ShipmentDestinations') for ref in _catalog_detail_values(payload, 'entries'))
        if payload.get('newGroup'):
            groups.append(payload['newGroup'])
    elif entity == 'PrintQueues' and {'outputToFile', 'printFile'} & payload.keys():
        if payload.get('outputToFile', before.get('OutputToFile')) is True:
            _nonempty(payload.get('printFile', before.get('PrintFile')), '文件输出路径')

    supplied = [(field, catalog) for field, catalog in fields.items() if payload.get(field) is not None]
    containers = _catalog_detail_values(payload, 'containers') if entity == 'SalesOrders' else []
    ctx = ReadContext(2 * (len(supplied) + len(member_references)) + 2 * len(containers) + 3
                      + (160 if groups else 0))
    if groups:
        await _check_catalog_hierarchy(ctx, entity, 'Groups', groups, payload.get('name') or before.get('Name'),
                                       before.get('InstanceID'))
    for field, catalog in supplied:
        payload[field] = await _resolve_catalog_reference(ctx, catalog, payload[field])
    for ref, catalog in member_references:
        ref.update(await _resolve_catalog_reference(ctx, catalog, ref))
    seen = set()
    for container in containers:
        await _resolve_container_reference(ctx, container)
        if container['instanceId'] in seen:
            raise ValueError('同一销售订单提交中的容器不能重复。')
        seen.add(container['instanceId'])
    if entity == 'ShipmentDestinations' and {'factory', 'location'} & payload.keys():
        location = payload.get('location', before.get('Location'))
        if location is not None:
            verified = await _resolve_shipment_location(ctx, location, payload.get('factory', before.get('Factory')))
            if 'location' in payload:
                payload['location'] = verified
    if entity == 'Customers' and target:
        await _check_customer_primary_contact(ctx, target, payload.get('customerContacts-Expanded') or ())


async def _check_customer_primary_contact(ctx, target, deltas):
    if not any((delta.get('value') or {}).get('primaryContact') is True for delta in deltas):
        return
    original = await _expand_catalog_details(ctx, 'Customers', target, ('CustomerContacts',))
    if _has_next_link(original):
        raise ValueError('客户联系人原始集合未完整读取。')
    indexes = _catalog_delta_indexes('CustomerContacts', deltas, original)
    primary = {i for i, row in enumerate(original['CustomerContacts']) if row.get('PrimaryContact') is True}
    added = 0
    for position, delta in enumerate(deltas):
        action = delta.get('listItemAction') or 'change'
        primary_contact = (delta.get('value') or {}).get('primaryContact')
        if action == 'add':
            added += primary_contact is True
        elif action == 'delete' or primary_contact is False:
            primary.discard(indexes[position])
        elif primary_contact is True:
            primary.add(indexes[position])
    if len(primary) + added > 1:
        raise ValueError('客户已有主要联系人，请在同一次变更中取消原主要联系人。')


async def _resolve_container_reference(ctx, ref):
    name, instance_id = ref.get('name'), ref.get('instanceId')
    if instance_id is not None:
        identifier(instance_id)
    if not name and instance_id:
        from tools.container_lifecycle import persistent_state
        name = (await persistent_state(instance_id)).get('ContainerName')
    state, actual_id = await container_state(_nonempty(name, '容器名称'), instance_id)
    if ref.get('level') is not None:
        level = await _resolve_catalog_reference(ctx, 'ContainerLevels', ref['level'])
        if not _catalog_value_matches(state.get('ContainerLevel'), level):
            raise ValueError('容器引用的层级与容器当前层级不一致。')
        ref['level'] = level
    ref.update(name=name, instanceId=actual_id)


async def _resolve_shipment_location(ctx, location, factory):
    parent = _value(location, 'parent') or {}
    factory_ref = factory or parent
    name, instance_id = _value(factory_ref, 'name'), _value(factory_ref, 'instanceId')
    if not (name or instance_id):
        raise ValueError('发运位置须指定所属工厂。')
    found = await ctx.resolve('Factories', reference(name or '', identifier(instance_id) if instance_id else None),
                              revisioned=False)
    if found.get('IsFrozen') is True:
        raise ValueError('发运位置的所属工厂已冻结。')
    parent_identity = {field: value for field in ('name', 'instanceId') if (value := _value(parent, field)) is not None}
    if parent and (not parent_identity or not _catalog_value_matches(found, parent_identity)):
        raise ValueError('发运位置的父工厂与发运目的地工厂不一致。')
    locations = await _expand_catalog_details(ctx, 'Factories', found, ('Locations',))
    if _has_next_link(locations):
        raise ValueError('工厂位置清单未完整读取。')
    loc_name, loc_id = _value(location, 'name'), _value(location, 'instanceId')
    if not (loc_name or loc_id):
        raise ValueError('发运位置须明确提供名称或实例 ID。')
    matches = [row for row in locations['Locations']
               if isinstance(row, dict) and (not loc_name or row.get('Name') == loc_name)
               and (not loc_id or identifier(loc_id) == row.get('InstanceID'))]
    if len(matches) != 1 or matches[0].get('IsFrozen') is True:
        raise ValueError('发运位置未在指定工厂内唯一匹配，或位置已冻结。')
    result = {'name': _nonempty(matches[0].get('Name'), '发运位置名称'),
              'instanceId': identifier(matches[0].get('InstanceID')),
              'parent': {'instanceId': identifier(found['InstanceID'])}}
    if cdo_type := _value(location, 'cdoTypeName'):
        result['cdoTypeName'] = cdo_type
    return result


async def _check_personnel_references(entity, payload, target=None):
    if entity not in PERSONNEL_ENTITIES:
        return
    references = []
    members = []
    groups = []
    if entity == 'Employees':
        for field, catalog in (('primaryOrganization', 'Organizations'), ('trainingPlan', 'TrainingPlans'),
                               ('eSigRoleGroup', 'ESigRoleGroups')):
            if payload.get(field) is not None:
                references.append((payload, field, catalog))
    if entity in ('Employees', 'Roles'):
        field, parent, member, catalog = (
            ('roles', 'employee', 'role', 'Roles') if entity == 'Employees'
            else ('members', 'role', 'employee', 'Employees')
        )
        for row in _catalog_detail_values(payload, field):
            parent_ref = row.get(parent)
            if parent_ref is not None:
                _check_personnel_parent(parent_ref, payload['name'], (target or {}).get('InstanceID'))
            for key, group in ((member, catalog), ('organization', 'Organizations')):
                if row.get(key) is not None:
                    references.append((row, key, group))
    elif entity in PERSONNEL_GROUP_MEMBERS:
        members.extend((ref, PERSONNEL_GROUP_MEMBERS[entity]) for ref in _catalog_detail_values(payload, 'entries'))
        groups = _catalog_detail_values(payload, 'groups')
        members.extend((ref, entity) for ref in groups)
    elif entity == 'ESigRequirements':
        for row in _catalog_detail_values(payload, 'eSigReqDetails'):
            for field, catalog in (('meaning', 'ESigMeanings'), ('role', 'Roles'), ('cosignerRole', 'Roles')):
                if row.get(field) is not None:
                    references.append((row, field, catalog))
    ctx = ReadContext(2 * (len(references) + len(members)) + (160 if groups else 0))
    if groups:
        await _check_catalog_hierarchy(ctx, entity, 'Groups', groups, payload['name'], (target or {}).get('InstanceID'))
    for row, field, catalog in references:
        row[field] = await _resolve_catalog_reference(ctx, catalog, row[field])
    for ref, catalog in members:
        ref.update(await _resolve_catalog_reference(ctx, catalog, ref))


def _check_personnel_parent(ref, expected_name, expected_id):
    name, instance_id = ref.get('name'), ref.get('instanceId')
    if (not (name or instance_id) or name is not None and name != expected_name
            or instance_id is not None and identifier(instance_id).casefold() != (expected_id or '').casefold()):
        raise ValueError('角色成员关系引用的父对象与当前维护的员工或角色不一致。')


async def _check_quality_references(payload):
    pending = [payload]
    references = []
    members = []
    while pending:
        obj = pending.pop()
        references.extend((obj, field, catalog) for field, catalog in QUALITY_OBJECT_REFERENCES.items()
                          if obj.get(field) is not None)
        if obj.get('businessRuleToLoad') is not None:
            references.append((obj, 'businessRuleToLoad', 'BusinessRules'))
        for field, catalog in (('organizations', 'Organizations'), ('businessRules', 'BusinessRules'),
                               ('handlers', 'BusinessRuleHandlers')):
            members.extend((ref, catalog) for ref in _catalog_detail_values(obj, field))
        for row in _catalog_detail_values(obj, 'checklistEntries'):
            if row.get('responseSet') is not None:
                references.append((row, 'responseSet', 'ResponseSets'))
        for row in _catalog_detail_values(obj, 'triageSpecDetails'):
            for field, catalog in (('owner', 'Employees'), ('role', 'Roles'), ('checklistTemplate', 'ChecklistTemplates')):
                if row.get(field) is not None:
                    references.append((row, field, catalog))
        pending.extend(_catalog_detail_values(obj, 'details'))
        for field in ('approvalSheets', 'approvalEntries', 'failures'):
            pending.extend(_catalog_detail_values(obj, field))
        if obj.get('checklist') is not None:
            pending.append(obj['checklist'])
        for field in QUALITY_RULE_FIELDS:
            pending.extend(_catalog_detail_values(obj, field))
    ctx = ReadContext(2 * (len(references) + len(members)))
    for row, field, catalog in references:
        row[field] = await _resolve_catalog_reference(ctx, catalog, row[field])
    for ref, catalog in members:
        ref.update(await _resolve_catalog_reference(ctx, catalog, ref))


async def _check_quality_dictionary_references(entity, payload, target):
    ctx = ReadContext()
    if entity in quality_modeling.GROUP_MEMBERS:
        await _check_group_references(ctx, entity, quality_modeling.GROUP_MEMBERS[entity], payload, target)
        return
    for field, catalog in quality_modeling.DICTIONARY_REFERENCES.get(entity, {}).items():
        if payload.get(field) is not None:
            payload[field] = await _resolve_catalog_reference(ctx, catalog, payload[field])


async def _check_group_references(ctx, entity, member, payload, target):
    entries = _catalog_detail_values(payload, 'entries')
    groups = _catalog_detail_values(payload, 'groups')
    if payload.get('newEntry') is not None:
        entries.append(payload['newEntry'])
    if payload.get('newGroup') is not None:
        groups.append(payload['newGroup'])
    if groups:
        await _check_catalog_hierarchy(ctx, entity, 'Groups', groups,
                                       payload.get('name') or (target or {}).get('Name'),
                                       (target or {}).get('InstanceID'))
        for ref in groups:
            ref.update(await _resolve_catalog_reference(ctx, entity, ref))
    for ref in entries:
        if member == 'Containers':
            await _resolve_container_reference(ctx, ref)
            continue
        catalog = member
        if entity in equipment_status.GROUP_MEMBERS:
            catalog = equipment_status.status_catalog(member, ref)
        elif entity == 'UserQueryGroups':
            catalog = query_report.query_group_member(ref)
        checked = await _resolve_catalog_reference(ctx, catalog, ref)
        if entity == 'UserQueryGroups' and catalog == 'SPCQueries':
            spc.require_formal_target(catalog, checked['name'], checked['instanceId'])
        ref.update(checked)


def _check_reason_additions(payload, key, existing):
    """Compare resolved IDs and names, including references supplied in different forms."""
    ids, names = set(), set()
    for ref in [*existing, *_catalog_detail_values(payload, key)]:
        if not isinstance(ref, dict):
            raise ValueError('原因组成员引用无效。')
        instance_id, name = _value(ref, 'instanceId'), _value(ref, 'name')
        if not instance_id and not name:
            raise ValueError('无法核实已有成员的身份。')
        if instance_id:
            value = identifier(instance_id).casefold()
            if value in ids:
                raise ValueError(f'{key} 成员重复。')
            ids.add(value)
        if name:
            value = _nonempty(name, '成员名称').casefold()
            if value in names:
                raise ValueError(f'{key} 成员重复。')
            names.add(value)


async def _check_equipment_references(entity, payload, target):
    root = {}
    rows = []
    member_references = []
    hierarchy_fields = {}
    if entity in EQUIPMENT_FAMILIES:
        hierarchy_catalog = 'Resources' if entity == 'Tools' else entity
        root = {**EQUIPMENT_BASE_REFERENCES, 'resourceFamily': EQUIPMENT_FAMILIES[entity],
                'parentResource': hierarchy_catalog}
        if entity == 'Scales':
            root['uom'] = 'UOMs'
            if {'workingRangeMin', 'workingRangeMax'} & payload.keys():
                minimum = payload.get('workingRangeMin', (target or {}).get('WorkingRangeMin'))
                maximum = payload.get('workingRangeMax', (target or {}).get('WorkingRangeMax'))
                if minimum is not None and maximum is not None and minimum > maximum:
                    raise ValueError('称重设备工作范围的下限不能大于上限。')
        children = _catalog_detail_values(payload, 'childResources')
        member_references.extend((ref, hierarchy_catalog) for ref in children)
        if payload.get('parentResource'):
            hierarchy_fields['ParentResource'] = (hierarchy_catalog, [payload['parentResource']])
        if children:
            hierarchy_fields['ChildResources'] = (hierarchy_catalog, children)
    elif entity in EQUIPMENT_FAMILIES.values():
        root = EQUIPMENT_FAMILY_REFERENCES
    elif entity in EQUIPMENT_GROUPS:
        root = {'newEntry': EQUIPMENT_GROUPS[entity], 'newGroup': entity}
        entries = _catalog_detail_values(payload, 'entries')
        groups = _catalog_detail_values(payload, 'groups')
        member_references.extend((ref, EQUIPMENT_GROUPS[entity]) for ref in entries)
        member_references.extend((ref, entity) for ref in groups)
        if payload.get('newGroup'):
            groups.append(payload['newGroup'])
        if groups:
            hierarchy_fields['Groups'] = (entity, groups)
    elif entity == 'ToolPlans':
        root = {'documentSet': 'DocumentSets'}
        rows = [(row, field, catalog) for row in _catalog_detail_values(payload, 'details')
                for field, catalog in TOOL_PLAN_REFERENCES.items() if row.get(field) is not None]
    elif entity in ('CarrierStatusCodes', 'ScaleStatusCodes'):
        root = {'resourceStatusReasons': 'ResStatusReasonGroups'}
        for ref in _catalog_detail_values(payload, 'statusReasons'):
            if entity == 'ScaleStatusCodes':
                catalog = equipment_status.status_catalog('ResourceStatusReasons', ref)
            else:
                catalog = 'CarrierStatusReasons' if ref.get('cdoTypeName') == 'CarrierStatusReason' else 'ResourceStatusReasons'
            member_references.append((ref, catalog))

    supplied = rows + [(payload, field, catalog) for field, catalog in root.items() if payload.get(field) is not None]
    ctx = ReadContext(2 * (len(supplied) + len(member_references)) + (160 if hierarchy_fields else 0))
    target_name = payload.get('name') or (target or {}).get('Name')
    for field, (catalog, refs) in hierarchy_fields.items():
        await _check_catalog_hierarchy(ctx, catalog, field, refs, target_name,
                                         (target or {}).get('InstanceID'))
    for row, field, catalog in supplied:
        row[field] = await _resolve_catalog_reference(ctx, catalog, row[field])
    for ref, catalog in member_references:
        ref.update(await _resolve_catalog_reference(ctx, catalog, ref))


async def _check_catalog_hierarchy(ctx, entity, field, refs, target_name, target_id):
    pending = list(refs)
    seen = set()
    while pending:
        ref = pending.pop()
        if not isinstance(ref, dict):
            raise ValueError('层级引用须为对象。')
        name, instance_id = _value(ref, 'name'), _value(ref, 'instanceId')
        if ((target_name and isinstance(name, str) and name.casefold() == target_name.casefold())
                or (target_id and isinstance(instance_id, str) and instance_id.casefold() == target_id.casefold())):
            raise ValueError(f'{field} 不能引用自身或形成循环层级。')
        key = (name, instance_id)
        if key in seen:
            continue
        seen.add(key)
        item = await ctx.resolve(entity, reference(name or '', identifier(instance_id) if instance_id else None),
                                 revisioned=False)
        actual_id = identifier(item['InstanceID'])
        if target_id and actual_id.casefold() == target_id.casefold():
            raise ValueError(f'{field} 不能形成循环层级。')
        if field not in item or _has_next_link(item):
            raise ValueError(f'{field} 层级数据不完整。')
        children = item[field]
        if field == 'ParentResource':
            if children is not None:
                pending.append(children)
        elif isinstance(children, list):
            pending.extend(children)
        else:
            raise ValueError(f'{field} 层级集合无效。')


async def _check_maintenance_references(entity, payload, target):
    if entity == 'RecurringDateReqs' and {'seedDate', 'endDate'} & payload.keys():
        seed = payload.get('seedDate', (target or {}).get('SeedDate'))
        end = payload.get('endDate', (target or {}).get('EndDate'))
        if seed and end and _maintenance_datetime(end, 'endDate') < _maintenance_datetime(seed, 'seedDate'):
            raise ValueError('周期保养结束日期不能早于起始日期。')
    if entity == 'Setups':
        root_fields = {'resourceGroup': 'ResourceGroups', 'documentSet': 'DocumentSets'}
    elif entity in MAINTENANCE_REQUIREMENTS:
        root_fields = MAINTENANCE_REFERENCES
    else:
        return
    supplied = [(payload, field, catalog) for field, catalog in root_fields.items() if payload.get(field) is not None]
    checklist = list(payload.get('checklist') or ())
    checklist += [delta['value'] for delta in payload.get('checklist-Expanded') or () if delta.get('value')]
    for row in checklist:
        for field, catalog in (('dataCollectionDef', 'DataCollectionDefs'), ('employeeGroup', 'EmployeeGroups')):
            if row.get(field) is not None:
                supplied.append((row, field, catalog))
    recipients = [
        ref for field in MAINTENANCE_NOTIFICATION_FIELDS
        for ref in (payload.get(field) or ())
    ]
    recipients.extend(
        delta['value'] for field in MAINTENANCE_NOTIFICATION_FIELDS
        for delta in (payload.get(field + '-Expanded') or ()) if delta.get('value')
    )
    ctx = ReadContext(2 * (len(supplied) + len(recipients)))
    for row, field, catalog in supplied:
        row[field] = await _resolve_catalog_reference(ctx, catalog, row[field])
    for ref in recipients:
        ref.update(await _resolve_catalog_reference(ctx, 'EMailNotifications', ref))


async def _resolve_catalog_reference(ctx, entity, ref):
    name, revision, instance_id = ref.get('name'), ref.get('revision'), ref.get('instanceId')
    use_ror = ref.get('useROR') is True
    if name is not None:
        _nonempty(name, '引用名称')
    if instance_id is not None:
        identifier(instance_id)
    revisioned = entity in REVISIONED or entity in ('Specs', 'ProcessLists', 'DataCollectionDefs')
    if use_ror:
        if not revisioned or not name or instance_id is not None or revision is not None:
            raise ValueError(f'{entity} 的当前版本引用须使用 name 和 useROR=true。')
        current_ref = {'Name': name, 'UseROR': True}
        current = (await _read_process_catalog(ctx, entity, current_ref)
                   if entity in SCOPED_COLLECTION_READS else await ctx.resolve(entity, current_ref))
        if current.get('IsFrozen') is True:
            raise ValueError(f'{entity} 引用的当前版本已冻结。')
        return ref
    if revision is not None:
        _nonempty(revision, '引用版本')
    if not instance_id and (not name or revisioned and not revision):
        raise ValueError(f'{entity} 引用须提供实际 ID 或明确的名称与版本。')
    target = reference(name or '', instance_id, revision)
    if entity in IDENTITY_ENTITIES:
        item = await _identity_record(entity, target, (*IDENTITY_FIELDS, 'IsFrozen'))
    elif entity in ('DataTransports', 'SMTPTransports'):
        try:
            item = await _identity_record(entity, target, (*IDENTITY_FIELDS, 'IsFrozen'))
        except (ValueError, TypeError, KeyError):
            raise ValueError(f'未能核实 {entity} 的引用身份。') from None
    elif entity == 'Sites':
        item = await _read_site(target)
    elif entity == 'SPCConnections':
        item = await _read_spc_connection(target)
    elif entity in SCOPED_COLLECTION_READS:
        item = await _read_process_catalog(ctx, entity, target)
    elif entity in TYPED_CATALOG_ROWS:
        if revision is not None:
            raise ValueError(f'{entity} 引用按名称管理。')
        item = await _read_typed_catalog_record(ctx, entity, target)
    else:
        item = await ctx.resolve(entity, target, revisioned=revisioned)
    if item.get('IsFrozen') is True:
        raise ValueError(f'{entity} 引用的对象已冻结。')
    verified = {**ref, 'name': item['Name'], 'instanceId': identifier(item['InstanceID'])}
    if revisioned:
        verified.update(revision=_nonempty(item.get('Revision'), '引用版本'), useROR=False)
    return verified


async def _find(entity, name, revision=None):
    if entity in PROJECTED:
        page = await catalog_reads.page(ReadContext(1), entity, {'Name': name}, 0, 1)
        return page['rows']
    if entity in query_report.QUERY_TYPES or entity in facility.NOTIFICATION_TYPES:
        return await TYPED_CATALOG_ROWS[entity](entity, {'Name': name})
    filters = ["Name eq '" + name.replace("'", "''") + "'"]
    if revision is not None:
        filters.append("Revision eq '" + revision.replace("'", "''") + "'")
    params = {'$top': 2, '$filter': ' and '.join(filters)}
    if entity in IDENTITY_ENTITIES or entity in es.CONNECTORS or entity in ('SPCConnections', 'Sites') or entity in write_checks.WRITE_BASE:
        params['$select'] = ','.join(IDENTITY_FIELDS)
        if revision is not None:
            params['$select'] += ',Revision'
    try:
        result = await ReadContext(1).get(entity, params=params)
    except (ValueError, OSError, TypeError, KeyError) as exc:
        if entity in write_checks.GUARDED:
            raise write_checks.read_failure(entity, exc) from None
        if entity in es.CONNECTORS or entity in ('SPCConnections', 'Sites'):
            raise ValueError(f'未能核实 {entity} 目录中的同名对象。') from None
        raise
    rows = result.get('value')
    if not isinstance(rows, list) or any(
        not isinstance(row, dict) or str(row.get('Name', '')).casefold() != name.casefold()
        or (revision is not None and str(row.get('Revision', '')).casefold() != revision.casefold()) for row in rows
    ):
        raise ValueError('同名检查的返回结果无法核实。')
    if not rows and _has_next_link(result):
        raise ValueError('同名检查出现空分页，无法核实名称是否可用。')
    return rows


async def _read_spc_connection(ref):
    try:
        return await _identity_record('SPCConnections', ref, (*spc.CONNECTION_PUBLIC_FIELDS, *spc.CONNECTION_SETTING_FIELDS))
    except (ValueError, TypeError, KeyError):
        raise ValueError('未能核实 SPC 连接的身份或配置。') from None


async def _read_site(ref):
    try:
        item = await _identity_record('Sites', ref, facility.SITE_FIELDS)
    except (ValueError, TypeError, KeyError):
        raise ValueError('未能核实站点身份或公开配置。') from None
    if item.get('URL') is not None and not facility.valid_site_url(item['URL']):
        item.pop('URL')
    return item


async def _read_typed_catalog_record(ctx, entity, ref):
    rows = await TYPED_CATALOG_ROWS[entity](entity, ref)
    scope = '查询类型' if entity in query_report.QUERY_ENTITIES else '通知类型'
    if len(rows) != 1:
        raise ValueError(f'{entity} 未唯一匹配指定{scope}和身份。')
    identity = {field: rows[0][field] for field in ('InstanceID', 'Name')}
    if any(identity[field] != value for field, value in ref.items() if field in identity):
        raise ValueError(f'{entity} 持久化定义的身份与请求不一致。')
    data = await ctx.get(entity, identity['InstanceID'])
    if any(data.get(field) != value for field, value in identity.items()):
        raise ValueError(f'{entity} 返回的身份与持久化定义不一致。')
    return data


async def _read_update_record(ctx, entity, ref):
    if entity in basic.ENTITIES:
        return await basic.record(ctx, entity, ref)
    if entity in PROJECTED:
        result = await catalog_reads.detail(entity, ref['Name'], None, ref.get('InstanceID'))
        if not result['complete']:
            raise ValueError('目录详情不完整。')
        return result['data']
    if entity in es.CONNECTORS:
        try:
            return es.public(await ctx.resolve(entity, ref, revisioned=False))
        except ValueError:
            raise ValueError('无法核实连接器身份。') from None
    if entity == 'Sites':
        return await _read_site(ref)
    if entity in TYPED_CATALOG_ROWS:
        return await _read_typed_catalog_record(ctx, entity, ref)
    if entity == 'ReportTemplates':
        return await _read_process_catalog(ctx, entity, ref)
    return await ctx.resolve(entity, ref, revisioned=entity in REVISIONED)


async def _target(entity, instance_id, name, revision):
    ref = {'InstanceID': identifier(instance_id), 'Name': _nonempty(name, 'expected_name')}
    if entity in write_checks.GUARDED:
        catalog_reads.instance(instance_id)
    if entity in REVISIONED:
        ref['Revision'] = _nonempty(revision, 'expected_revision')
    elif (entity in CHECKED_DEFINITIONS or entity in write_checks.GUARDED) and revision is not None:
        raise ValueError('该实体按名称管理，无版本参数。')
    try:
        row = (await _read_spc_connection(ref) if entity == 'SPCConnections'
               else await _read_update_record(ReadContext(1), entity, ref))
    except (ValueError, OSError, TypeError, KeyError) as exc:
        if entity in write_checks.GUARDED:
            raise write_checks.read_failure(entity, exc) from None
        raise
    if entity in write_checks.GUARDED:
        write_checks.check_state(entity, row)
    if entity in PROJECTED and (row.get('IsFrozen') is not False or row.get('InstanceLocked') is not False):
        raise ValueError('对象已冻结、锁定或状态无法确认。')
    if entity in spc.SERVICES or entity in catalog_changes.SPC:
        spc.require_formal_target(entity, row['Name'], row['InstanceID'])
    if row.get('IsFrozen') is True or row.get('InstanceLocked') is True:
        raise ValueError('该对象已冻结或锁定。')
    return row


async def _read_process_catalog(ctx, entity, ref, params=None):
    if not ref.get('InstanceID') and not (ref.get('Name') and (ref.get('Revision') or ref.get('UseROR') is True)):
        raise ValueError(f'{entity} 须提供实例 ID 或名称及明确版本。')
    identity = {key: ref[key] for key in ('InstanceID', 'Name', 'Revision') if key in ref}
    filters = [key + " eq '" + value.replace("'", "''") + "'" for key, value in identity.items()]
    if ref.get('UseROR') is True:
        identity['IsRevOfRcd'] = True
        filters.append('IsRevOfRcd eq true')
    result = await ctx.get(entity, params={**(params or {}), '$filter': ' and '.join(filters), '$top': 2})
    rows = result.get('value')
    envelope = {key: value for key, value in result.items() if key != 'value'}
    if not isinstance(rows, list) or len(rows) != 1 or _has_next_link(envelope):
        raise ValueError(f'{entity} 未唯一匹配指定身份。')
    row = rows[0]
    if not isinstance(row, dict) or not row.get('InstanceID') or any(row.get(key) != value for key, value in identity.items()):
        raise ValueError(f'{entity} 返回的身份与查询条件不一致。')
    return row


async def _expand_catalog_details(ctx, entity, base, fields, *, collection_read=False):
    identity_fields = ('InstanceID', 'Name', 'Revision') if entity in REVISIONED else ('InstanceID', 'Name')
    structural = {*EQUIPMENT_STRUCTURAL_DETAILS.get(entity, ()), *QUALITY_STRUCTURAL_DETAILS.get(entity, ()),
                  *ORDER_SHIPPING_STRUCTURAL_DETAILS.get(entity, ())}
    if entity == 'TrainingRequirements':
        structural.add('Trainers')
    if entity == 'TrainingReqGroups':
        structural.update(TRAINING_GROUP_DETAILS)
    if entity in site_policy.GROUP_MEMBERS or entity in ('UserQueryGroups', 'SPCChartDefGroups'):
        structural.update(site_policy.GROUP_DETAILS.values())
    if entity in equipment_status.GROUP_MEMBERS:
        structural.update(site_policy.GROUP_DETAILS.values())
    if entity == 'ScaleStatusCodes':
        structural.add('StatusReasons')
    if entity == 'ContainerAutoHoldReqs':
        structural.update(site_policy.AUTO_HOLD_LISTS.values())
    structural.update(business.STRUCTURAL.get(entity, ()))
    structural.update(change.STRUCTURAL.get(entity, ()))
    singleton = set(business.SINGLETONS.get(entity, {}).values())
    if entity == 'HistoryViews':
        singleton.add(query_report.MAINLINE_FIELD[1])
    if entity == 'Terminals':
        structural.add(facility.TERMINAL_PROFILE)
        singleton.add(facility.TERMINAL_PROFILE)
    if entity == 'ActivityTemplates':
        singleton.add('Checklist')
    if entity in quality_modeling.TEMPLATE_DETAILS:
        singleton.add('Checklist')
    params = {}
    children = business.EXPAND_CHILDREN if entity in PROCESS_CONFIGURATION else {}
    if 'Checklist' in singleton:
        children = {'Checklist': 'ChecklistEntries'}
    if entity in quality_modeling.TEMPLATE_DETAILS:
        children['ApprovalSheets'] = 'ApprovalEntries'
    if entity == 'SPCRules':
        children = {'Violations': 'ViolationParams'}
    if entity == 'JobModels':
        children['Details'] = 'Checklist,ToStages'
    nested = [f'{field}($expand={children[field]})' if field in children else field
              for field in fields if field not in structural]
    if nested:
        params['$expand'] = ','.join(nested)
    if structural.intersection(fields):
        params['$select'] = ','.join((*identity_fields, *fields))
    key = identifier(base['InstanceID'])
    if entity in site_policy.PROJECTED_GROUPS:
        data = await catalog_reads.read(ctx, entity, params, key)
        if _has_next_link(data):
            raise ValueError('组成员未完整读取。')
        data = {k: data[k] for k in (*identity_fields, *fields) if k in data}
    elif collection_read:
        data = await _read_process_catalog(ctx, entity, {'InstanceID': key}, params)
    else:
        data = await ctx.get(entity, key, params)
    if (any(data.get(key) != base.get(key) for key in identity_fields)
            or any(not isinstance(data.get(field), list) for field in fields if field not in singleton)
            or any(field not in data or data[field] is not None and (
                not isinstance(data[field], dict) or field == 'Checklist'
                and not isinstance(data[field].get('ChecklistEntries'), list))
                   for field in singleton.intersection(fields))):
        raise ValueError('明细展开未核实实体身份或缺少集合。')
    if entity == 'JobModels' and 'Details' in fields and any(
        not isinstance(row, dict) or any(child not in row or row[child] is not None and not isinstance(row[child], list)
                                        for child in ('Checklist', 'ToStages')) for row in data['Details']
    ):
        raise ValueError('维修阶段的检查表或转换明细未完整返回。')
    return {**base, **data} if '$select' in params else data


def _definition_readback_checks(entity, body, after, originals):
    details = DETAIL_COLLECTIONS.get(entity, {})
    actual_keys = {key.casefold(): key for key in after}
    checks = {}
    for key, value in body.items():
        if key.endswith('-Expanded'):
            field = details[key.removesuffix('-Expanded')]
            rows = after.get(field)
            checks[field] = isinstance(rows, list) and not _has_next_link(after) and all(
                _managed_delta_verified(rows, delta, originals.get(field, {}).get(position))
                for position, delta in enumerate(value)
            )
        else:
            field = details.get(key, key)
            actual_field = actual_keys.get(field.casefold(), field)
            checks[actual_field] = actual_field in after and (
                _readback_matches(key, after[actual_field], value) if key in ('startDate', 'endDate')
                else _catalog_detail_matches(after[actual_field], value)
            )
    return checks


async def _submit(entity, method, path, body, *, instance_id=None, name=None, revision=None, originals=None,
                  password_secret=None, expected_members=None):
    if entity == 'Sites' and password_secret is not None:
        response = await spc.submit_with_password(method, path, body, password_secret, label='站点',
                                                  password_prefix=facility.SITE_PASSWORD_PREFIX,
                                                  ca_variable=facility.SITE_CA_VARIABLE)
    elif password_secret is not None:
        response = await spc.submit_with_password(method, path, body, password_secret)
    else:
        try:
            response = await request(method, path, body=body, response_formatter=raw_json)
        except (OSError, ValueError, TypeError):
            response = '❌'
        if not isinstance(response, str):
            response = '❌'
    result = {'entity': entity, 'instance_id': instance_id, 'route': path, 'mes_response': response}
    if (entity in es.SERVICES or entity in IDENTITY_ENTITIES or entity in ('SPCConnections', 'Sites')
            or entity in PROJECTED or entity in basic.ENTITIES or entity in write_checks.GUARDED):
        result.pop('mes_response')
    if password_secret is not None:
        result['credential_readback_verified'] = False
    if response.startswith(('❌', 'Error')):
        result.update(submission_state='unknown', readback_required=True)
        return raw_json(result)
    try:
        data = json.loads(response)
    except ValueError:
        data = None
    acknowledged = response.startswith(f'✅ {method} succeeded (HTTP ') or (
        isinstance(data, dict) and not (data.get('error') or data.get('ErrorCode'))
    )
    if isinstance(data, dict) and any(
            (k.casefold() in ('error', 'errorcode') and (entity in PROJECTED or v))
            or (k.casefold() in ('ok', 'success') and v is False) for k, v in data.items()):
        acknowledged = False
    if entity in catalog_changes.SPC or entity in basic.ENTITIES:
        acknowledged = native._acknowledged(response, method, strict=True)
    if entity in write_checks.GUARDED and method == 'DELETE':
        acknowledged = native._acknowledged(response, method)
    result['submission_state'] = 'acknowledged' if acknowledged else 'unknown'
    if not acknowledged:
        result['readback_required'] = True
    try:
        if method == 'DELETE':
            if entity in ('SPCConnections', 'Sites', 'RolePermissionses'):
                readback = await request('GET', path, params={'$select': 'InstanceID,Name'}, response_formatter=raw_json)
            else:
                readback = await request('GET', path, response_formatter=raw_json)
            result['original_instance_missing'] = readback.startswith('❌ HTTP 404 Error\n')
            if not result['original_instance_missing']:
                result['readback_required'] = True
        else:
            ref = {'InstanceID': instance_id} if instance_id else {'Name': name}
            if instance_id and name is not None and (entity in basic.ENTITIES or entity in CHECKED_DEFINITIONS or entity in write_checks.WRITE_BASE):
                ref['Name'] = name
            if revision is not None:
                ref['Revision'] = revision
            details = [
                field for key, field in DETAIL_COLLECTIONS.get(entity, {}).items()
                if key in body or key + '-Expanded' in body
            ]
            ctx = ReadContext(3)
            if entity == 'SPCConnections':
                connection = await _read_spc_connection(ref)
                result['readback'] = spc.public_connection(connection)
            elif entity in definitions.ENTITIES and method == 'POST':
                result['readback'], definition = await definitions.readback(entity, body, name)
            elif entity == 'EMailMessages' and body.keys() & catalog_changes.MAIL_FIELDS.keys():
                mail_fields = [v for k, v in catalog_changes.MAIL_FIELDS.items() if k in body]
                mail = await catalog_reads.detail(entity, name, None, instance_id, mail_check=mail_fields)
                if not mail['complete']:
                    raise ValueError('邮件模板回读不完整。')
                result['readback'] = {k: v for k, v in mail['data'].items() if k not in mail_fields}
            else:
                result['readback'] = await _read_update_record(ctx, entity, ref)
            if details:
                result['readback'] = await _expand_catalog_details(ctx, entity, result['readback'], details)
                result['readback_details_complete'] = not _has_next_link(result['readback'])
            result['instance_id'] = result['readback']['InstanceID']
            fields = {'name': 'Name', 'revision': 'Revision', 'executionMode': 'ExecutionMode',
                      'isRevOfRcd': 'IsRevOfRcd', 'prerequisiteTaskList': 'PrerequisiteTaskList',
                      'product': 'Product', 'description': 'Description', 'notes': 'Notes'}
            if entity == 'Parts':
                fields['partQty'] = 'PartQty'
            if entity == 'ProcessTimers':
                fields.update(timerType='TimerType', minTime='MinTime', maxTime='MaxTime',
                              minWarningTime='MinWarningTime', maxWarningTime='MaxWarningTime')
            if entity in MAINTENANCE_ENTITIES:
                fields.update(MAINTENANCE_READBACK_FIELDS)
            if entity in EQUIPMENT_ENTITIES:
                fields.update(EQUIPMENT_READBACK_FIELDS)
            if entity in QUALITY_TEMPLATES:
                fields.update(QUALITY_READBACK_FIELDS)
            if entity in ORDER_SHIPPING_ENTITIES:
                fields.update(ORDER_SHIPPING_READBACK_FIELDS)
            if entity in REPAIR_ENTITIES:
                fields.update(jobModel='JobModel',
                              jobType='JobType', isSimpleMode='IsSimpleMode', documentSet='DocumentSet')
            checks = {field: field in result['readback'] and _readback_matches(key, result['readback'][field], body[key])
                      for key, field in fields.items() if key in body}
            if entity in CHECKED_DEFINITIONS:
                actual = connection if entity == 'SPCConnections' else result['readback']
                if entity == 'EMailMessages' and body.keys() & catalog_changes.MAIL_FIELDS.keys():
                    actual = mail['data']
                if entity in definitions.ENTITIES and method == 'POST':
                    actual = definition
                scalars = body
                if expected_members is not None:
                    scalars = {k: v for k, v in body.items()
                               if members.title(k.removesuffix('-Expanded')) not in expected_members}
                checks = _definition_readback_checks(entity, scalars, actual, originals or {})
                if expected_members is not None:
                    after = await members.snapshot(ctx, entity, actual, expected_members)
                    for col, expected in expected_members.items():
                        checks[col] = _catalog_detail_matches(after[col], expected)
                if not result.get('readback_details_complete', True):
                    result['readback_required'] = True
            elif details and method in ('POST', 'PATCH'):
                collections = DETAIL_COLLECTIONS[entity]
                submitted = {k: v for k, v in body.items() if k.removesuffix('-Expanded') in collections}
                checks.update(_definition_readback_checks(entity, submitted, result['readback'], {}))
                if not result['readback_details_complete']:
                    result['readback_required'] = True
            if entity in basic.ENTITIES:
                result['readback'] = {k:result['readback'][k] for k in ('Name','InstanceID')}
            if checks:
                result['field_checks'] = checks
                if not all(checks.values()):
                    result['readback_required'] = True
            if entity in MAINTENANCE_REQUIREMENTS:
                collections = [field[0].upper() + field[1:] for field in MAINTENANCE_NOTIFICATION_FIELDS
                               if field in body or field + '-Expanded' in body]
                if collections:
                    result['notification_readback_complete'] = all(
                        isinstance(result['readback'].get(field), list)
                        and not result['readback'].get(f'{field}@odata.nextLink')
                        and not _has_next_link(result['readback'][field]) for field in collections
                    )
                    if not result['notification_readback_complete']:
                        result['readback_required'] = True
    except (ValueError, KeyError, TypeError, OSError, AttributeError) as exc:
        result['readback_error'] = str(exc)
        result['readback_required'] = True
    if (entity in es.SERVICES or entity in PROJECTED or entity in basic.ENTITIES or entity in write_checks.GUARDED) and result.get('readback_required'):
        result['submission_state'] = 'unknown'
        result['readback_error'] = '未完整核实写入结果，请按目标身份复核，不要自动重发。'
    return raw_json(es.public(result) if entity in es.CONNECTORS else result)


def _readback_matches(key, actual, requested):
    if key in ('timerType', 'minTime', 'maxTime', 'minWarningTime', 'maxWarningTime'):
        return _catalog_detail_matches(actual, requested)
    if key in ('scheduleDate', 'seedDate', 'endDate') and actual is not None and requested is not None:
        try:
            return _maintenance_datetime(actual, key) == _maintenance_datetime(requested, key)
        except ValueError:
            return False
    if key == 'location':
        return _catalog_detail_matches(actual, requested)
    return _catalog_value_matches(actual, requested)


@mcp.tool
async def list_catalog_items(
    entity: catalog_reads.SupplementEntity | catalog_reads.ESReadBase | BrowsableEntity | ReadEntity, name: str = '', revision: str | None = None, offset: int = 0, limit: int = 20,
    concrete_entity: str | None = None,
) -> str:
    """可从契约 concrete_entities 选择 concrete_entity，仅查该具体类型。分页查询 Modeling 目录。CIO、Feeder 等扩展目录仅返回名称、实例 ID 和适用版本。基础目录如 Occupations、PriorityCodes 返回身份字段，版本对象通常附版本和 ROR。MaintenanceReqs、DataTransports 指定子类后仅返回身份字段。人员、权限、签名、现场设置、容器缺陷原因组和返工原因组仅返回名称和实例ID。已支持成员展开的组用 get_catalog_item(include_details=true)。"""
    try:
        if entity in catalog_reads.ES_READ_BASES and concrete_entity is None:
            return raw_json(dict(complete=False, error_code='2424886',
                                 error=f'{entity} 非持久化字段不可查询（2424886）。请指定 concrete_entity，结果仅限所选类型。',
                                 concrete_entities=list(catalog_reads.ES_READ_BASES[entity])))
        identity_only = (entity in catalog_reads.SUPPLEMENT or
                         (entity in catalog_reads.IDENTITY_TYPES or entity in catalog_reads.ES_READ_BASES) and concrete_entity is not None)
        entity = catalog_reads.read_entity(entity, concrete_entity, 'list')
        _route(entity, 'list')
        if identity_only or entity in PROJECTED:
            return raw_json(await catalog_reads.page(ReadContext(1), entity,
                                                     catalog_reads.filters(entity, name, revision), offset, limit,
                                                     identity_only=identity_only))
        if revision is not None and entity not in REVISIONED:
            raise ValueError('该实体按名称管理，无版本筛选。')
        # Collection GET can return empty member arrays even for non-empty groups.
        if entity in IDENTITY_ENTITIES or entity in ('ContDefectReasonGroups', 'ReworkReasonGroups'):
            return await _list_configuration(entity, 'rows', name, offset, limit, select=IDENTITY_FIELDS)
        if entity in es.CONNECTORS or entity in ('SPCConnections', 'Sites'):
            page = await _list_configuration(entity, 'rows', name, offset, limit, select=IDENTITY_FIELDS)
            result = json.loads(page)
            if result.get('warnings') and 'rows' not in result:
                result['warnings'] = [f'未能读取 {entity} 目录。']
            if entity in es.CONNECTORS:
                result['rows'] = [{k: row[k] for k in IDENTITY_FIELDS if k in row} for row in result.get('rows', [])]
            return raw_json(result)
        if entity in query_report.QUERY_TYPES or entity in facility.NOTIFICATION_TYPES:
            if type(offset) is not int or type(limit) is not int or not 1 <= limit <= 100 or offset < 0:
                raise ValueError('limit 应为 1..100，offset >= 0。')
            filters = {'Name': name.strip()} if name.strip() else {}
            rows = await TYPED_CATALOG_ROWS[entity](entity, filters, offset, limit + 1)
            more = len(rows) > limit
            return raw_json({'source': f'Modeling/{entity}', 'rows': rows[:limit], 'offset': offset,
                             'limit': limit, 'has_more': more, 'next_offset': offset + limit if more else None,
                             'complete': not more and offset == 0, 'warnings': []})
        raw = await _list_configuration(entity, 'rows', name, offset, limit, revision=revision)
        if entity in catalog_reads.SUBTYPES:
            issue = catalog_reads.problem(entity, 'list', json.loads(raw).get('warnings', []))
            if issue:
                return raw_json(issue)
        return raw
    except (ValueError, TypeError) as exc:
        issue = catalog_reads.problem(entity, 'list', exc)
        return raw_json(issue) if issue else _error(exc)


@mcp.tool
async def get_catalog_item(
    entity: catalog_reads.SupplementEntity | catalog_reads.ESReadBase | Literal["Workflows"] | DetailEntity | ReadEntity | ReasonMaintenance | catalog_deletion.dependencies.SamplingLevel | catalog_deletion.guarded.Entity | typed_delete.Entity, name: str = '', revision: str | None = None, instance_id: str | None = None,
    include_details: bool = False, detail_fields: list[str] | None = None,
    view: Literal['details', 'deletion_impact', 'where_used', 'copy_preview', 'change_package_impact', 'full', 'related', 'deep'] = 'details',
    concrete_entity: str | None = None,
) -> str:
    """details 和受限基类 deletion_impact 可用 concrete_entity 指定具体类型。MaintenanceReqs、DataTransports 指定子类后仅返回身份字段。读取目录实体详情。CIO、Feeder 等扩展目录仅返回身份字段。组及邮件分发用 include_details=true 展开直接成员或收件人，外部地址仅返回索引。copy_preview 预览可复制的基础字段，change_package_impact 统计变更包明细与锁记录。版本化实体须明确名称及版本，或使用真实 InstanceID。where_used 反查员工、角色、分流规范、文档查看器、门户菜单、邮件消息与分发、容器缺陷及返工原因组的直接引用。容器缺陷原因、返工原因、AQLLevels 和 InspectionLevels 仅支持 deletion_impact。deletion_impact 只读检查目录引用。受限目标传名称和 ID，版本对象另传 revision，不执行删除。"""
    if entity in catalog_reads.ES_READ_BASES:
        if view != 'details':
            return raw_json({'error': 'ES 基类目录仅开放具体子类身份查询，不支持扩展视图。'})
        if concrete_entity is None:
            return raw_json(dict(complete=False, error_code='2424886',
                                 error=f'{entity} 非持久化字段不可查询（2424886）。请指定 concrete_entity，结果仅限所选类型。',
                                 concrete_entities=list(catalog_reads.ES_READ_BASES[entity])))
    if entity in catalog_reads.SUPPLEMENT and (view != "details" or concrete_entity is not None):
        return raw_json({"error": "扩展目录仅开放身份字段，不支持扩展视图或子类分派。"})
    if entity == "Workflows":
        if (view != "details" or not name or not revision or include_details
                or detail_fields is not None or concrete_entity):
            return raw_json({"error":"Workflow identity requires exact name and revision only."})
        rows = await _find(entity, name, revision)
        if (len(rows) != 1 or rows[0].get("Name") != name or rows[0].get("Revision") != revision
                or not rows[0].get("InstanceID") or (instance_id and rows[0]["InstanceID"] != instance_id)):
            return raw_json({"error":"Missing or ambiguous Workflow identity."})
        return raw_json({"entity":entity, "scope":"identity_only",
                         "data":{k:rows[0].get(k) for k in ("Name","Revision","InstanceID","IsRevOfRcd","IsFrozen")}})
    if view in ("full", "related", "deep"):
        from tools.detail_views import read_view
        return await read_view(get_catalog_item, locals())
    try:
        if entity in typed_delete.BASES and view=='deletion_impact':
            typed_delete.validate(entity,concrete_entity)
            if include_details or detail_fields is not None:
                raise ValueError('仅接受精确删除目标。')
            return raw_json(await catalog_deletion.guarded.handle(concrete_entity,instance_id,name,revision,base=entity))
        if entity in catalog_deletion.guarded.ENTITIES | typed_delete.DIRECT and view=='deletion_impact':
            if concrete_entity is not None or include_details or detail_fields is not None:
                raise ValueError('仅接受精确删除目标。')
            return raw_json(await catalog_deletion.guarded.handle(entity,instance_id,name,revision))
        if concrete_entity is not None and view != 'details':
            raise ValueError('concrete_entity 仅用于 details 详情查询。')
        identity_only = (entity in catalog_reads.SUPPLEMENT or
                         (entity in catalog_reads.IDENTITY_TYPES or entity in catalog_reads.ES_READ_BASES) and concrete_entity is not None)
        entity = catalog_reads.read_entity(entity, concrete_entity, 'get')
        if view == 'deletion_impact':
            if revision is not None or include_details or detail_fields is not None:
                raise ValueError('删除检查只接受非版本对象名称或实例 ID。')
            return raw_json(await catalog_deletion.inspect(entity, name, instance_id))
        _route(entity, 'get')
        if identity_only:
            if include_details or detail_fields is not None:
                raise ValueError('此具体类型查询仅返回身份字段，不支持展开或自选字段。')
            return raw_json(await catalog_reads.detail(entity, name, revision, instance_id, identity_only=True))
        if view in ('copy_preview', 'change_package_impact'):
            if include_details or detail_fields is not None:
                raise ValueError('预查不能同时展开明细。')
            if view == 'copy_preview':
                if revision is not None:
                    raise ValueError('基础字段复制不接受版本。')
                return raw_json(await write_checks.copy_preview(entity, name, instance_id))
            return raw_json(await write_checks.package_impact(
                entity, lambda: get_catalog_item(entity, name, revision, instance_id)))
        if view == 'where_used':
            from tools import modeling_usage
            if entity not in modeling_usage.CATALOG:
                raise ValueError('此目录未接入 where_used，已开放删除影响检查的对象请用 deletion_impact。')
            if revision is not None or include_details or detail_fields is not None:
                raise ValueError('直接引用反查仅接受名称或实例 ID。')
            return raw_json(await modeling_usage.inspect(entity, name, instance_id))
        if view != 'details':
            raise ValueError('不支持的目录视图。')
        if entity in PROJECTED:
            if entity in members.FIELDS and (include_details or detail_fields is not None):
                result = await catalog_reads.detail(entity, name, revision, instance_id)
                if not result['complete']:
                    raise ValueError('基础记录未完整读取。')
                result['data'] = await members.details(entity, result['data'], detail_fields)
                result['projection'] = '直接与解析成员分列，外部收件人仅返回索引。'
                return raw_json(result)
            if entity in site_policy.PROJECTED_GROUPS and (include_details or detail_fields is not None):
                supported = tuple(site_policy.GROUP_DETAILS.values())
                requested = supported if detail_fields is None else tuple(dict.fromkeys(detail_fields))
                if not requested or not set(requested) <= set(supported):
                    raise ValueError('可展开明细为 ' + ', '.join(supported))
                result = await catalog_reads.detail(entity, name, revision, instance_id)
                result['data'] = await _expand_catalog_details(ReadContext(1), entity, result['data'], requested)
                result['projection'] = '基础资料与指定成员字段，直接成员和解析成员分别列出。'
                return raw_json(result)
            if include_details or detail_fields is not None:
                raise ValueError('此目录仅提供基础详情，不支持展开或自选字段。')
            return raw_json(await catalog_reads.detail(entity, name, revision, instance_id))
        if entity == 'ProcessObjectTemplates' and instance_id is None:
            raise ValueError(quality_modeling.BASE_READ_ERROR)
        if entity in CHECKED_DEFINITIONS and entity not in REVISIONED and revision is not None:
            raise ValueError('该实体按名称管理，无版本参数。')
        ref = reference(name, identifier(instance_id) if instance_id is not None else None, revision)
        ctx = ReadContext(3 if include_details or detail_fields is not None else 2)
        if entity == 'Sites':
            if detail_fields is not None and not set(detail_fields) <= set(facility.SITE_FIELDS):
                raise ValueError('站点详情仅提供身份和公开配置。')
            return raw_json({'entity': entity, 'data': await _read_site(ref), 'complete': True})
        if entity == 'SPCConnections':
            if detail_fields is not None and not set(detail_fields) <= set(spc.CONNECTION_PUBLIC_FIELDS):
                raise ValueError('SPC 连接详情仅提供身份、描述、状态和连接字段配置标志。')
            data = await _read_spc_connection(ref)
            return raw_json({'entity': entity, 'data': spc.public_connection(data), 'complete': True})
        if entity in IDENTITY_ENTITIES:
            if revision is not None:
                raise ValueError('该管理资料按名称管理。')
            supported = (*IDENTITY_METADATA.values(), *IDENTITY_CONFIGURATION.get(entity, ()))
            collections = tuple(IDENTITY_COLLECTIONS.get(entity, {}).values())
            if detail_fields is not None:
                requested = tuple(dict.fromkeys(detail_fields))
            elif include_details:
                requested = supported if entity == 'ShopFloorSettingses' else tuple(IDENTITY_METADATA.values())
            else:
                requested = ()
            if not set(requested) <= {*supported, *collections}:
                raise ValueError('可读取管理字段为 ' + ', '.join((*supported, *collections)))
            data = await _identity_record(entity, ref, (*IDENTITY_FIELDS, *(f for f in requested if f in supported)),
                                          tuple(f for f in requested if f in collections))
            return raw_json({'entity': entity, 'data': data, 'complete': not _has_next_link(data)})
        fields = ()
        if detail_fields is not None or (include_details and
                                          (entity not in PROCESS_CONFIGURATION or entity in DETAIL_COLLECTIONS)):
            supported = tuple(DETAIL_COLLECTIONS.get(entity, {}).values())
            if not supported:
                raise ValueError('该实体当前未提供明细展开。')
            field = INSTRUCTION_DETAILS.get(entity)
            canonical = {key.casefold(): key for key in supported}
            fields = (tuple(dict.fromkeys(canonical.get(key.casefold(), key) for key in detail_fields))
                      if detail_fields is not None else ((field,) if field else supported))
            if not fields or len(fields) > len(supported) or not set(fields) <= set(supported):
                raise ValueError('可展开明细为 ' + ', '.join(supported))
        collection_read = entity in SCOPED_COLLECTION_READS
        data = (await _read_process_catalog(ctx, entity, ref) if collection_read
                else await _read_update_record(ctx, entity, ref))
        if fields:
            data = await _expand_catalog_details(ctx, entity, data, fields, collection_read=collection_read)
            if entity in es.CONNECTORS:
                data = es.public(data)
        return raw_json({'entity': entity, 'data': data, 'complete': not _has_next_link(data)})
    except (ValueError, TypeError) as exc:
        issue = catalog_reads.problem(entity, 'get', exc)
        return raw_json(issue) if issue else _error(exc)


async def _check_role_readback(body):
    changes, collections = _managed_write_fields('RolePermissionses', body)
    try:
        sample = await write_checks.sample_identity('RolePermissionses')
        detail = await _identity_record('RolePermissionses', sample, (*IDENTITY_FIELDS, *changes), collections)
        if _has_next_link(detail):
            raise write_checks.Blocked('incomplete', '角色权限明细分页不完整。')
    except write_checks.Blocked:
        raise
    except (ValueError, KeyError, TypeError, OSError) as exc:
        raise write_checks.read_failure('RolePermissionses', exc) from None


async def _write_preflight(entity, operation, options):
    """Probe identity and visibility. Never return sampled names, IDs or permissions."""
    report = {'submission_state': 'not_submitted', 'write_permission': 'unverified',
              'status': 'blocked', 'scope': 'target'}
    permitted = {'name'} if operation == 'create' else {'name', 'instance_id'}
    if entity in REVISIONED:
        permitted.add('revision')
        if operation == 'revise':
            permitted.add('new_revision')
    try:
        sample_only = operation != 'create' and options == {}
        if not sample_only and (not isinstance(options, dict) or options.keys() != permitted
                                or any(not isinstance(v, str) or not v.strip() for v in options.values())):
            raise write_checks.Blocked('invalid_input', '预查须完整提供 ' + ', '.join(sorted(permitted)))
        if operation == 'create':
            name = _nonempty(options.get('name'), 'name')
            if entity in REVISIONED:
                _nonempty(options.get('revision'), 'revision')
            if await _find(entity, name):
                raise write_checks.Blocked('duplicate', '目标名称已存在。')
            report['duplicate_check'] = 'clear'
            if entity == 'RolePermissionses':
                await _check_role_readback({})
                report['detail_probe'] = 'sample_only'
        else:
            if sample_only:
                report['scope'] = 'sample'
                sample = await write_checks.sample_identity(entity)
                name, key, revision = sample['Name'], sample['InstanceID'], sample.get('Revision')
            else:
                name = _nonempty(options.get('name'), 'name')
                try:
                    key = catalog_reads.instance(options['instance_id'])
                except ValueError:
                    raise write_checks.Blocked('invalid_input', '预查实例 ID 无效。') from None
                revision = options.get('revision')
            read = _managed_target if entity == 'RolePermissionses' else _target
            target = await read(entity, key, name, revision)
            if operation == 'revise' and options:
                new = _nonempty(options.get('new_revision'), 'new_revision')
                if not target['IsRevOfRcd'] or revision.casefold() == new.casefold():
                    raise write_checks.Blocked('invalid_source', '升版须指定当前 ROR 源和不同的新版本。')
                if await _find(entity, name, new):
                    raise write_checks.Blocked('duplicate', '目标版本已存在。')
                report['duplicate_check'] = 'clear'
        report['status'] = 'sample_readable' if report['scope'] == 'sample' else 'checks_passed'
    except write_checks.Blocked as exc:
        report.update(error_code=exc.code, error=str(exc), **exc.evidence)
    except (ValueError, TypeError, KeyError, OSError) as exc:
        failure = write_checks.read_failure(entity, exc)
        report.update(error_code=failure.code, error=str(failure), **failure.evidence)
    return report


@mcp.tool
async def get_catalog_contract(
    entity: extra.SupplementEvent | catalog_reads.SupplementForm | es.Restricted | approved.Create | approved.Update | approved.Delete | approved.Service | CatalogEntity | ReadEntity | ReasonMaintenance | catalog_deletion.dependencies.SamplingLevel | Literal['Resources'] | review.ReviewService | dispatch.Base | events.Entity | extra.EventEntity | extra.Service, operation: CatalogOperation | native.MaintenanceOperation,
    maintenance: bool = False, keyed: bool = True, key_format: native.KeyFormat = 'path',
    schema_name: str = '', preflight: dict | None = None, concrete_entity: str | None = None,
    direct_definition: bool = False, native_scope: service_routes.Scope | None = None, typed_base: bool = False,
    approved_request: str | None = None,
) -> str:
    """受限原路径须先用 get_catalog_contract 的 approved_request=describe 查契约，再传部署端一次性审批摘要。typed_base=true 查看基类原路径限制，删除时须选择 concrete_entity，选择 concrete_entity 后可预查允许的修改或升版。按服务名查询受限原生路径传 maintenance=true 和 native_scope，draft 为空表单 New，identity 为实例 Load，collection_load 为集合高级 Load，package 为单包 PUT，review 仅查未开放路径的限制。独立 DataCollectionDefs 新增、修改、升版传 direct_definition=true，不传子类。基类升版可传 concrete_entity。读取现场 Swagger。维护事件传 maintenance=true，基类集合 New 不传子类，实例操作先查 concrete_entities，再传 concrete_entity。集合 keyed=false，实例 keyed=true。查看 allowed_events 和 preflight_fields，预查不提交事件。V4 安全服务用 advanced_event、keyed=false，按 context_fields 指定主体。父子记录和班次维护使用服务名查询，按 context_fields 提供 context。创建或修改基类时先查询 concrete_entities，再传 concrete_entity 取得实际子类契约。plan_entities 只生成计划。特殊定义预查传 special_profile、fields，连接配置预查传 connection_profile、fields，修改另传 instance_id、expected_name。MaintenanceReqs、DataTransports 普通查询列出可选 concrete_entities。JobControls、ProductionProcesses 写入请从 concrete_entities 选具体类型作为 entity 重新查询和提交。契约标记 preflight_input=fields 时，preflight 可传完整创建字段进行只读校验和查重。组、邮件分发、邮件模板和 SPC 基础定义更新预查传 instance_id、expected_name、fields，isImages 另传 expected_revision。JobControls、ProductionProcesses 及其写入子类和 RolePermissionses 使用身份预查。创建传 name，已有目标传 instance_id 和 name，版本对象加 revision，升版加 new_revision。非创建时 {} 仅检查样本。预查不证明写权限。maintenance=true 查原生服务契约，集合事件用 keyed=false。"""
    try:
        if entity in extra.SUPPLEMENT_EVENTS and maintenance and operation == 'update':
            if (not keyed or any(v is not None for v in (concrete_entity, native_scope, approved_request))
                    or typed_base or direct_definition or schema_name):
                raise ValueError('单实例维护仅允许指定一个变更包。')
            return await maintenance_put.handle(entity, key_format, args=preflight, preview=True)
        if (entity in approved.EXTRA_DELETE or entity in approved.ES_BASE_WRITE) and approved_request is not None:
            if (operation not in ('create', 'update', 'delete', 'revise') or maintenance or typed_base
                    or direct_definition or schema_name or key_format != 'path'
                    or any(v is not None for v in (preflight, concrete_entity, native_scope))):
                raise ValueError('扩展审批仅接受实体原路径。')
            return await approved.handle(entity, operation, operation in ('update', 'delete'), approved_request)
        if entity in extra.SUPPLEMENT_EVENTS and maintenance and operation in native.EVENT_OPERATIONS:
            if (any(v is not None for v in (concrete_entity, native_scope, approved_request))
                    or typed_base or direct_definition or schema_name):
                raise ValueError('扩展维护事件仅允许单个 New 或 Load。')
            return await events.handle(entity, operation, keyed, key_format, args=preflight, preview=True)
        if entity in catalog_reads.SUPPLEMENT_FORMS and not (entity in extra.BLOCKED and native_scope is not None):
            if (any(x is not None for x in (preflight, concrete_entity, native_scope, approved_request))
                    or typed_base or direct_definition or schema_name or key_format != 'path'
                    or maintenance != entity.endswith('Maint')):
                raise ValueError('扩展目录仅支持标准路径。维护服务按服务名传 maintenance=true。')
            if operation == 'selection_values':
                return raw_json(await _maintenance_choices(entity, identity=True, maintenance=maintenance,
                                                           describe=True))
            if entity in extra.BLOCKED and maintenance and operation in (*native.EVENT_OPERATIONS, 'update'):
                recommended = service_routes.mode(entity, operation, keyed)
                scopes = sorted({
                    m for op, ky in (
                        ('perform_event', False), ('perform_event', True),
                        ('advanced_event', False), ('update', True),
                    ) if (m := service_routes.mode(entity, op, ky))
                })
                return raw_json(dict(
                    entity=entity, operation=operation, maintenance=True, keyed=keyed,
                    write_enabled=False, submission_state='not_submitted',
                    native_scope_required=True, recommended_native_scope=recommended,
                    supported_native_scopes=scopes,
                    support_note=(f'{entity} 为受限原生维护服务，查询契约须显式传入 native_scope'
                                  + (f'="{recommended}"' if recommended else '')
                                  + f'（可用范围：{", ".join(scopes)}；draft 仅空表单 New，identity 仅实例 Load，package 仅单包 PUT）。'),
                ))
            if (not maintenance and operation in ('create', 'update', 'delete', 'revise')
                    and (entity, operation, operation in ('update', 'delete')) in approved.EXTRA_ROUTES):
                method, path = approved.EXTRA_ROUTES[entity, operation, operation in ('update', 'delete')]
                ops = sorted(a for g, a, _ in approved.EXTRA_ROUTES if g == entity)
                return raw_json(dict(
                    entity=entity, operation=operation, method=method, path=path,
                    write_enabled=False, submission_state='not_submitted',
                    approval_required=True, approved_request_hint='describe',
                    tool=approved.TOOLS[operation], supported_approved_operations=ops,
                    support_note=(f'{entity} 的 {operation}（{method} {path}）属于受限部署审批路径，'
                                  f'请调用 get_catalog_contract(entity="{entity}", operation="{operation}", approved_request="describe") 获取审批契约与要求'
                                  f'（本实体已开放的审批操作：{", ".join(ops)}；升版 PATCH 使用 operation="revise" 与 revise_catalog_item）。'),
                ))
            contract = await _contract(entity, operation)
            method, path = contract[:2]
            if operation in ('create','update'):
                basic.checked_schema(entity, contract)
                return raw_json(dict(entity=entity, method=method, path=path, write_enabled=True,
                                     confirmation_required=True, submitted=False,
                                     allowed_fields=(['name'] if operation=='create' else []) + sorted(basic.TEXT),
                                     required=['name'] if operation=='create' else ['instance_id','expected_name']))
            return raw_json(dict(entity=entity, method=method, path=path, write_enabled=False,
                                 columns=[] if operation == 'count' else catalog_reads.identity_fields(entity)))
        if entity in es.RESTRICTED and not (entity == 'ES_DictionaryMaintEx' and native_scope is not None):
            if any(v is not None for v in (approved_request, preflight, concrete_entity, native_scope)) or typed_base or direct_definition:
                raise ValueError('仅支持契约查询，不支持写入预查或子类分派。')
            group = es.RESTRICTED[entity]
            if maintenance:
                service = native.MaintenanceService(group, entity, 'item', revisioned=entity == 'ES_RDOses')
                info = json.loads(await native.get_contract(service, operation, keyed, key_format, schema_name))
            else:
                if entity == group:
                    raise ValueError('字典扩展须传 maintenance=true。')
                method, suffix = ROUTES[operation]
                path = '/api/' + entity + suffix
                if key_format == 'odata':
                    path = path.replace('/{key}', '({key})')
                op, schemas = await native.read_operation_contract(entity, method, path)
                info = dict(method=method, path=path, parameters=op.get('parameters', []))
                if 'requestBody' in op:
                    info['schema'] = schemas[schema_name] if schema_name else native.request_body_schema(op, schemas, method, path)
            info.update(write_enabled=False, selection_enabled=operation == 'selection_values',
                        support_note='字典目标未核实。' if entity == group else '现场 2424886，基类 Name 不持久化。')
            if entity == 'ES_DictionaryMaintEx' and maintenance:
                recommended = service_routes.mode(entity, operation, keyed)
                info.update(native_scope_required=True, recommended_native_scope=recommended,
                            supported_native_scopes=['draft', 'identity', 'package'])
            if entity in approved.ES_BASE_WRITE and not maintenance and operation in ('create', 'update', 'delete', 'revise'):
                ops = sorted(a for g, a, _ in approved.EXTRA_ROUTES if g == entity)
                if operation in ops:
                    info.update(approval_required=True, approved_request_hint='describe',
                                tool=approved.TOOLS[operation], supported_approved_operations=ops)
            return raw_json(info)
        if approved_request is not None:
            if preflight is not None or typed_base or concrete_entity is not None or direct_definition or native_scope is not None or schema_name or key_format!='path':
                raise ValueError('审批请求不能混用普通写入参数。')
            selected={'update':'native_update','perform_event':'event','advanced_event':'advanced'}.get(operation) if maintenance else operation
            if not maintenance and selected not in ('create','update','delete'):
                raise ValueError('未支持该审批操作。')
            return await approved.handle(entity,selected,keyed if selected!='create' else False,approved_request)
        if typed_base:
            if maintenance or direct_definition or native_scope is not None or schema_name or key_format!='path':
                raise ValueError('基类直连仅使用普通根契约。')
            if operation=='delete':
                if entity not in typed_delete.BASES or not keyed or preflight is not None:
                    raise ValueError('仅限允许的基类实例删除契约。影响检查使用 deletion_impact。')
                path='/api/'+entity+'/{key}'
                op,_=await native.read_operation_contract(entity,'DELETE',path)
                info=catalog_deletion.contract(entity,op)
                if concrete_entity is not None:
                    typed_delete.validate(entity,concrete_entity)
                    info.update(catalog_deletion.guarded.contract(concrete_entity),
                                empty_group_required=concrete_entity=='BonusReasonGroups')
                info.update(method='DELETE',path=path,parameters=op['parameters'],typed_base=True,
                            concrete_entity=concrete_entity,concrete_entities=list(typed_delete.BASES[entity]),
                            concrete_entity_required=True,support_note=typed_delete.NOTES[entity],
                            deletion_profile_required=True,submission_state='not_submitted')
                return raw_json(info)
            return await typed.handle(entity,operation,concrete_entity,preflight,preview=True)
        if entity in ('NCRFailureCodes','NCRCauseCodes','NCRFailureTypes','NCRResolutionCodes') and operation=='create' and native_scope is not None:
            raise ValueError('NCR 字典请用 get_catalog_contract(entity="'+entity+'", operation="create", keyed=false)，省略 native_scope 和 maintenance，再用 create_catalog_item。')
        if native_scope is not None:
            if not maintenance or direct_definition:
                raise ValueError('native_scope 只用于原生维护契约。')
            return await service_routes.route(entity, operation, keyed, key_format, native_scope, preflight,
                                              preview=True, child=concrete_entity, schema_name=schema_name)
        if direct_definition:
            if (entity != base_definition.ENTITY or operation not in base_definition.METHODS or maintenance
                    or schema_name or key_format != 'path' or concrete_entity is not None):
                raise ValueError('独立采集定义仅使用普通写入根契约。')
            return await base_definition.handle(operation, preflight, preview=True)
        if operation == 'revise' and entity in dispatch.REVISION_BASES:
            if maintenance or key_format != 'path' or preflight is not None:
                raise ValueError('升版分派请使用普通 PATCH 契约，不接受预查。')
            info = dispatch.revision_summary(entity, REVISIONED)
            if concrete_entity is not None:
                if concrete_entity not in info['concrete_entities']:
                    raise ValueError('请明确指定允许升版的具体实体。')
                if concrete_entity in dispatch.PLANS:
                    if schema_name:
                        raise ValueError('计划入口请使用 changes_schema。')
                    return raw_json(dispatch.plan_contract(entity, concrete_entity, operation))
                result = json.loads(await get_catalog_contract(concrete_entity, operation, schema_name=schema_name))
                return raw_json({**result, 'base_entity': entity, 'concrete_entity': concrete_entity})
            if entity == base_definition.ENTITY:
                return raw_json({**info, 'direct_definition_available': True})
        if operation == 'delete' and (entity in catalog_deletion.OTHER_LIMITS or entity in catalog_deletion.LIMITS
                                      or entity in catalog_deletion.ENABLED):
            if maintenance or not keyed or schema_name or concrete_entity is not None or preflight is not None:
                raise ValueError('删除契约仅支持普通实例路径，影响检查请用 deletion_impact。')
            if key_format not in ('path', 'odata'):
                raise ValueError('无效的路径键格式。')
            path = '/api/' + entity + ('({key})' if key_format == 'odata' else '/{key}')
            op, _ = await native.read_operation_contract(entity, 'DELETE', path)
            return raw_json({'method': 'DELETE', 'path': path, 'parameters': op.get('parameters', []),
                             **catalog_deletion.contract(entity, op)})
        if entity in catalog_deletion.dependencies.LEVELS or entity == 'Resources':
            raise ValueError('该实体在此仅支持删除契约。')
        if operation == 'selection_values' and entity in restricted_reads.GROUPS:
            if preflight is not None or concrete_entity is not None:
                raise ValueError('受限候选不接受预查或子类。')
            return raw_json(await restricted_reads.contract(entity, maintenance, schema_name))
        if entity in maintenance_choices.FIELDS and operation == 'selection_values':
            if not maintenance or concrete_entity is not None or preflight is not None:
                raise ValueError('按服务名读取候选契约仅支持 maintenance=true，不接受子类或预查。')
            contract = await maintenance_choices.contract(entity, schema_name)
            return raw_json({**contract, **_selection_scope(entity, True, operation)})
        if entity in extra.SECURITY and entity not in review.REVIEW_SERVICES and not maintenance:
            raise ValueError('按安全维护服务名查询请传 maintenance=true。')
        if maintenance and entity in extra.SECURITY and operation in (*native.EVENT_OPERATIONS, 'update'):
            if concrete_entity is not None or (schema_name and preflight is not None):
                raise ValueError('安全维护预查仅支持服务根契约。')
            if security_events.allowed(entity, operation, keyed):
                return await security_events.handle(entity, operation, keyed, key_format,
                                                    args=preflight, preview=True, schema_name=schema_name)
            if preflight is not None:
                raise ValueError('此安全服务路径仅提供契约，不能预查或提交。')
            svc = native.MaintenanceService(entity, '', 'item')
            info = json.loads(await native.get_contract(svc, operation, keyed, key_format, schema_name))
            return raw_json({**info, 'write_enabled': False, 'selection_enabled': False,
                             'permission_changes_enabled': False, 'blocker': 'security_context',
                             'support_note': ('V4 服务只允许 advanced_event、keyed=false 的明确主体加载。'
                                              if entity in security_events.V4 else '不开放此路径的安全变更。')})
        if maintenance and entity in extra.BASES and operation in (*native.EVENT_OPERATIONS, 'update'):
            if schema_name and preflight is not None:
                raise ValueError('预查只接受根契约。')
            if not keyed:
                if operation == 'update':
                    raise ValueError('基类 PUT 须使用实例路径。')
                return await events.handle(entity, operation, False, key_format, args=preflight,
                                           preview=True, schema_name=schema_name, concrete_entity=concrete_entity)
            elif concrete_entity is None:
                if preflight is not None:
                    raise ValueError('请在预查外层指定 concrete_entity。')
                return await base_maint.discovery(entity, operation, key_format, schema_name)
            elif operation == 'update':
                return await maintenance_put.handle(entity, key_format, args=preflight, preview=True,
                                                    schema_name=schema_name, concrete_entity=concrete_entity)
            else:
                return await events.handle(entity, operation, True, key_format, args=preflight,
                                           preview=True, schema_name=schema_name, concrete_entity=concrete_entity)
        if maintenance and context_events.supported(entity, operation, keyed):
            if concrete_entity is not None or (schema_name and preflight is not None):
                raise ValueError('上下文事件不接受具体类型覆盖，预查请使用根契约。')
            return await context_events.handle(entity, operation, keyed, key_format, args=preflight,
                                               preview=True, schema_name=schema_name)
        event_entity = events.ALL_SERVICES.get(entity, entity)
        if (maintenance and entity in extra.BASES and operation not in (*native.EVENT_OPERATIONS, 'update')
                and concrete_entity is None and preflight is None):
            children = base_maint.candidates(entity, 'perform_event')
            hint = f'可选 concrete_entities：{", ".join(children)}。' if children else ''
            raise ValueError(f'{entity} 为维护基类，仅支持原生契约操作 perform_event / advanced_event / update（查询子类清单请传 maintenance=true, keyed=true）。{hint}')
        if (maintenance and (entity in extra.BLOCKED or entity in extra.BASES) and entity not in review.REVIEW_SERVICES
                and entity not in READ_ONLY_NATIVE_CONTRACTS):
            if operation not in (*native.EVENT_OPERATIONS, 'update') or concrete_entity is not None or preflight is not None:
                raise ValueError('该服务名仅用于查询原生 PUT 或事件契约。')
            return await native.get_contract(native.MaintenanceService(entity, '', 'item'),
                                             operation, keyed, key_format, schema_name)
        if maintenance and operation == 'update' and event_entity in extra.ROUTES and event_entity not in extra.PUT:
            if not keyed or preflight is not None or concrete_entity is not None:
                raise ValueError('该服务仅支持 New 和 Load，不支持原生 PUT 预查或提交。')
            contract = await native.get_contract(events.service(event_entity), operation, True, key_format, schema_name)
            return raw_json({**json.loads(contract), 'write_enabled': False, 'blocker': 'event_only',
                             'support_note': '仅支持维护上下文事件。连接、成员和签名配置须走原有专用流程。'})
        if maintenance and operation == 'update' and (event_entity in events.ROUTES or event_entity in extra.PUT):
            if not keyed or concrete_entity is not None or (schema_name and preflight is not None):
                raise ValueError('维护 PUT 必须指定实际实体和实例路由，预查须使用根契约。')
            return await maintenance_put.handle(event_entity, key_format, args=preflight,
                                                preview=True, schema_name=schema_name)
        if maintenance and operation in native.EVENT_OPERATIONS and event_entity in events.ALL_ROUTES:
            if concrete_entity is not None or (schema_name and preflight is not None):
                raise ValueError('维护事件仅支持实际类型，预查须使用根契约。')
            info = await events.handle(event_entity, operation, keyed, key_format,
                                       args=preflight, preview=True, schema_name=schema_name)
            if entity in extra.BY_SERVICE:
                return raw_json({**json.loads(info), 'selection_enabled': entity in review.SELECTION_TYPES})
            return info
        base_write = entity in dispatch.BASES and operation in ('create', 'update') and not maintenance
        if concrete_entity is not None:
            if not base_write or key_format != 'path':
                raise ValueError('写入分派仅支持基类普通路径的创建与修改。')
            child = dispatch.resolve(entity, concrete_entity, operation, _write_entities(operation))
            if child in dispatch.PLANS:
                if preflight is not None or schema_name:
                    raise ValueError('专用计划请按 changes_schema 准备，不支持普通预查。')
                return raw_json(dispatch.plan_contract(entity, child, operation))
            raw = await get_catalog_contract(child, operation, schema_name=schema_name, preflight=preflight)
            return raw_json({**json.loads(raw), 'base_entity': entity, 'concrete_entity': child})
        if base_write and entity == 'DataCollectionDefs':
            if preflight is not None or schema_name:
                raise ValueError('采集定义请先指定具体类型。')
            return raw_json({**dispatch.summary(entity, operation, _write_entities(operation)),
                             'direct_definition_available': True})
        connection_write = entity in connections.ENTITIES and operation in ('create', 'update')
        special_write = operation in ('create', 'update') and special.handles(entity, ROUTES[operation][0])
        basic_create = entity in catalog_changes.PREFLIGHT_CREATE and operation == 'create'
        image_update = entity == image_revision.ENTITY and operation == 'update'
        field_update = operation == 'update' and (
            entity in members.FIELDS or entity == 'EMailMessages' or entity in catalog_changes.SPC or image_update)
        image_patch = entity == image_revision.ENTITY and operation == 'revise'
        supported = (connection_write or special_write or basic_create or field_update or image_patch
                     or operation in write_checks.GUARDED.get(entity, ())) and not maintenance and not schema_name
        if preflight is not None and (not supported or key_format != 'path'):
            raise ValueError('该预查仅支持指定目录的普通写入根契约和实际写入路径。')
        choices = catalog_reads.children(entity, operation, maintenance)
        if entity in PROJECTED and not choices:
            if maintenance or operation not in ('create', 'update', 'delete', 'revise'):
                raise ValueError('此目录仅支持普通 REST 写入契约查询。')
            if operation == 'revise' and not image_patch and entity not in catalog_deletion.REVISION_LIMITS:
                raise ValueError('该实体没有版本化 PATCH 契约。')
            method, suffix = ROUTES[operation]
            path = '/api/' + entity + (suffix.replace('/{key}', '({key})') if key_format == 'odata' else suffix)
            op, schemas = await native.read_operation_contract(entity, method, path)
            schema = native.request_body_schema(op, schemas, method, path)
            if image_patch:
                out = {'method': method, 'path': path, 'parameters': op.get('parameters', []),
                       'schema': schemas[schema_name] if schema_name else schema, **image_revision.contract(op, schema)}
                if preflight is not None:
                    out['preflight'] = await image_revision.preflight(preflight)
                return raw_json(out)
            if operation == 'revise':
                return raw_json({'method': method, 'path': path, 'parameters': op.get('parameters', []),
                                 'schema': schemas[schema_name] if schema_name else schema,
                                 **dispatch.revision_summary(entity, REVISIONED),
                                 'support_note': catalog_deletion.REVISION_LIMITS[entity]})
            out = {'method': method, 'path': path, 'parameters': op.get('parameters', []),
                   'schema': schemas[schema_name] if schema_name else schema,
                   'copy_preview_supported': operation == 'create' and entity in write_checks.COPYABLE,
                   **catalog_changes.scope(entity, method, schema, schemas)}
            if base_write:
                out.update(dispatch.summary(entity, operation, _write_entities(operation)))
            if entity == 'SetSessionFilterTags':
                out.update(blocker='session_identity_unverified', required_readonly=sorted(
                    k for k in schema.get('required', []) if schema['properties'].get(k, {}).get('readOnly')))
            if (connection_write or special_write) and supported and key_format == 'path':
                inputs = ('special_profile,fields' if special_write else 'connection_profile,fields') + (',instance_id,expected_name' if method == 'PUT' else '')
                out.update(preflight_supported=True, preflight_input=inputs)
                if preflight is not None:
                    handler = special if special_write else connections
                    out['preflight'] = await handler.change(entity, method, preflight, schema, preview=True)
                    if out['preflight']['status'] == 'blocked':
                        out['write_enabled'] = False
            if field_update and supported and key_format == 'path':
                inputs = 'instance_id,expected_name,fields' + (',expected_revision' if image_update else '')
                out.update(preflight_supported=True, preflight_input=inputs)
                if preflight is not None:
                    if (not isinstance(preflight, dict) or set(preflight) != set(inputs.split(','))
                            or not isinstance(preflight['fields'], dict)):
                        raise ValueError('须提供 instance_id、expected_name 和 fields。')
                    body = _body(entity, preflight['fields'], (method, path, op, schemas), require_fields=True)
                    expected = None
                    if image_update:
                        await image_revision.current(preflight['instance_id'], preflight['expected_name'],
                                                     preflight['expected_revision'])
                    else:
                        target = await _target(entity, preflight['instance_id'], preflight['expected_name'], None)
                        if entity in members.FIELDS:
                            expected = await members.prepare(entity, body, target)
                    out['preflight'] = dict(status='checks_passed', submission_state='not_submitted',
                                            write_permission='unverified', validated_fields=sorted(body),
                                            expected_counts={k: len(v) for k, v in (expected or {}).items()})
            if basic_create and supported and key_format == 'path':
                out.update(preflight_supported=True, preflight_input='fields')
                if preflight is not None:
                    body = _body(entity, preflight, (method, path, op, schemas), require_fields=True)
                    name = _nonempty(body.get('name'), 'name')
                    if entity == definitions.PORTAL:
                        await definitions.bind_labels(body)
                    if entity in members.FIELDS:
                        await members.prepare(entity, body)
                    if entity in catalog_changes.SPC:
                        spc.require_formal_target(entity, name)
                    report = await _write_preflight(entity, operation, {'name': name})
                    out['preflight'] = dict(report, validated_fields=sorted(body))
                    if report['status'] == 'blocked':
                        out['write_enabled'] = False
            return raw_json(out)
        if entity in review.REVIEW_SERVICES:
            if not maintenance or operation not in native.ROUTES:
                raise ValueError('按维护服务名查询须使用 maintenance=true 并指定原生操作。')
            service = native.MaintenanceService(entity, '', 'item')
            contract = json.loads(await native.get_contract(service, operation, keyed, key_format, schema_name))
            note = review.CONTRACT_ONLY.get(entity, '支持无上下文的 ObjectToChange 选择值。')
            if entity in context_choices.FIELDS:
                note = '仅支持经核实的字段候选。'
            return raw_json({**contract, 'write_enabled': False, 'selection_enabled': entity in review.SELECTION_TYPES,
                             **_selection_scope(entity, True, operation),
                             'support_note': note + '维护更新与事件请分别查询对应契约。'})
        if entity in READ_ONLY_NATIVE_CONTRACTS:
            if operation not in native.ROUTES:
                raise ValueError('该记录维护服务可核对 perform_event、advanced_event、update 或 selection_values 契约。')
            scope, note = READ_ONLY_NATIVE_CONTRACTS[entity]
            service = native.MaintenanceService(entity, entity.removesuffix('Maint'), 'item')
            contract = await native.get_contract(service, operation, keyed, key_format, schema_name)
            return raw_json({**json.loads(contract), **_selection_scope(entity, True, operation),
                             'write_enabled': False, 'scope': scope, 'support_note': note})
        if maintenance:
            contract = await native.get_contract(_native_service(entity), operation, keyed, key_format, schema_name)
            if entity in es.SERVICES:
                info = json.loads(contract)
                if 'error' in info:
                    return contract
                if operation in native.EVENT_OPERATIONS:
                    info['allowed_events'] = ['Load' if keyed else 'New']
                elif operation == 'update':
                    info['allowed_actions'] = ['changePackageToAssign', 'changePackagesToRemove']
                return raw_json({**info, **_selection_scope(entity, True, operation)})
            if choices:
                return raw_json({**json.loads(contract), 'concrete_entities': choices})
            if entity == 'SPCControls':
                return raw_json({**json.loads(contract), **_selection_scope(entity, True, operation),
                                 'write_enabled': False, 'support_note': spc.CONTROL_NOTE})
            if operation == 'selection_values':
                return raw_json({**json.loads(contract), **_selection_scope(entity, True, operation)})
            return contract
        method, path, op, schemas = await _contract(entity, operation, key_format)
        out = {'method': method, 'path': path, 'parameters': op.get('parameters', [])}
        out.update(_selection_scope(entity, False, operation))
        if supported and key_format == 'path':
            out['preflight_supported'] = True
            if entity in write_checks.WRITE_TYPES:
                out.update(concrete_entities=list(write_checks.WRITE_TYPES[entity]),
                           support_note='请将 entity 指定为实际具体类型并重新核对该类型的契约。不会自动改道。')
            elif entity in write_checks.WRITE_BASE:
                out.update(base_entity=write_checks.WRITE_BASE[entity], concrete_entity=entity)
            if preflight is not None:
                out['preflight'] = await _write_preflight(entity, operation, preflight)
                if entity in write_checks.WRITE_BASE:
                    out['preflight']['checked_entity'] = entity
                if out['preflight']['status'] == 'blocked':
                    out['write_enabled'] = False
        if choices:
            out['concrete_entities'] = choices
            if entity in catalog_reads.IDENTITY_TYPES:
                out['support_note'] = '请用 concrete_entity 明确选择实际类型。仅查该类型，不自动重试基类或其他类型。'
                if operation in ('get', 'list'):
                    out['concrete_fields'] = list(catalog_reads.identity_fields(choices[0]))
                if operation == 'selection_values':
                    out['concrete_selection_expression'] = 'ObjectToChange'
        if entity == 'ProcessObjectTemplates':
            out.update(write_enabled=False, support_note=quality_modeling.BASE_READ_ERROR)
            if base_write:
                out.update(dispatch.summary(entity, operation, _write_entities(operation)))
        if entity == 'SPCControls':
            out.update(write_enabled=False, support_note=spc.CONTROL_NOTE)
            if operation in ('create', 'update'):
                out.update(blocker='persistent_identity_unverified', native_error_code='2424886',
                           related_entities=['SPCChartDefs', 'SPCRules'])
            if operation in ('list', 'get', 'count'):
                out.update(read_enabled=True, native_query_required=True, read_tool=restricted_reads.SPC_TOOLS[operation],
                           site_verified=False, native_error_code='2424886')
        if entity == 'SPCConnections' and operation in ('create', 'update'):
            out['password_source'] = '使用目录工具参数 password_secret 选择服务端 SPC 口令别名。'
        if entity in site_policy.NUMBERING and operation in ('create', 'update'):
            out['counter_policy'] = '新建须显式提供契约所需初值，修改保留现有流水，分配状态由 MES 维护。'
        if entity == 'TrainingRecordStatuses' and operation in ('create', 'update'):
            out['permission_values'] = training_status.TRAINING_PERMISSION
        if operation == 'get' and entity in DETAIL_COLLECTIONS:
            out['detail_fields'] = list(DETAIL_COLLECTIONS[entity].values())
        if operation == 'get' and entity in SCOPED_COLLECTION_READS:
            out['detail_read_path'] = f'/api/{entity}'
            out['detail_lookup'] = '使用集合的 $filter 精确匹配 InstanceID 或 Name 和 Revision。'
        if entity in TYPED_CATALOG_ROWS:
            out['identity_scope'] = '按持久化 CDO 类型校验定义身份。'
        if entity == 'Sites' and operation in ('create', 'update'):
            out['password_source'] = '使用 password_secret 选择服务端 CAMSTAR_SITE_PASSWORD_ 前缀的站点口令别名。'
        if operation in ('create', 'update'):
            if entity in query_report.QUERY_TYPES:
                out['query_text_policy'] = '新增或更改 queryText 时使用单条只读 SELECT。'
            if entity == 'HistoryViews':
                out['ui_fields_policy'] = '主线和明细中的 uiFields 使用按显示顺序排列的完整字符串数组。'
            if entity == 'UserQueryGroups':
                out['entry_types'] = list(query_report.QUERY_REFERENCE_TYPES)
        if operation == 'get' and entity in IDENTITY_ENTITIES:
            out['detail_fields'] = [*IDENTITY_METADATA.values(), *IDENTITY_CONFIGURATION.get(entity, ()),
                                    *IDENTITY_COLLECTIONS.get(entity, {}).values()]
        if schema_name:
            if entity in QUALITY_TEMPLATES:
                schemas = _quality_schema(schemas)
            if entity in PROCESS_CONFIGURATION:
                schemas = _process_write_schemas(entity, schemas)
            out['schema'] = schemas[schema_name]
        elif 'requestBody' in op:
            out['schema'] = native.request_body_schema(op, schemas, method, path)
            if operation in ('create', 'update') and entity in site_policy.DEFECT_CATALOG:
                out['writable_fields'] = sorted(site_policy.defect_fields(entity, method) & out['schema']['properties'].keys())
            if operation in ('create', 'update') and entity in IDENTITY_ENTITIES:
                allowed = _managed_field_names(entity, creating=operation == 'create')
                out['writable_fields'] = [
                    key for key, schema in out['schema'].get('properties', {}).items()
                    if key.casefold() in allowed and not schema.get('readOnly')
                ]
            if operation in ('create', 'update') and entity in APPROVAL_COLLECTIONS:
                out['writable_fields'] = [
                    key for key, schema in out['schema'].get('properties', {}).items()
                    if key in _approval_write_fields(entity, method) and not schema.get('readOnly')
                ]
                out['detail_writable_fields'] = sorted(APPROVAL_DETAIL_FIELDS[entity])
            if ((operation == 'create' and entity in WRITABLE_CATALOG_ENTITIES
                 or operation == 'revise' and entity in get_args(RevisionEntity))
                    and out.get('write_enabled', True) and out['schema'].get('required')):
                out['write_requirements'] = write_requirements(
                    out['schema'], schemas, operation, DELTA_COLLECTIONS.get(entity, ()),
                    secret=entity in ('Sites', 'SPCConnections'),
                )
            if operation in ('create', 'update', 'revise') and entity in DELTA_COLLECTIONS:
                out['delta_fields'] = [
                    collection + '-Expanded' for collection in DELTA_COLLECTIONS[entity]
                    if collection + '-Expanded' in out['schema'].get('properties', {})
                ]
        return raw_json(out)
    except (ValueError, KeyError, TypeError) as exc:
        return _error(exc)


@mcp.tool
async def count_catalog_items(
    entity: catalog_reads.SupplementEntity | catalog_reads.ESReadBase | CountableEntity | ReadEntity | ReasonMaintenance | QualitySelection | DelegationReasonEntity | spc.Control,
    concrete_entity: str | None = None, native_query: bool = False,
) -> str:
    """可从契约 concrete_entities 选择 concrete_entity，仅查该具体类型。SPCControls 需 native_query=true，非持久化拒绝不返回零。读取 BOM、目录、计量单位、资源或采集定义的现场总数。基础目录如 PriorityCodes 直接查询 $count。采集定义按指定实体单独计数。"""
    try:
        if entity in catalog_reads.ES_READ_BASES and concrete_entity is None:
            return raw_json(dict(complete=False, error_code='2424886',
                                 error=f'{entity} 非持久化字段不可查询（2424886）。请指定 concrete_entity，结果仅限所选类型。',
                                 concrete_entities=list(catalog_reads.ES_READ_BASES[entity])))
        if native_query or entity == 'SPCControls':
            if entity != 'SPCControls' or not native_query or concrete_entity is not None:
                raise ValueError('仅 SPCControls 支持显式 native_query=true。')
            return raw_json(await restricted_reads.spc('count'))
        scoped = (entity in catalog_reads.SUPPLEMENT or
                  (entity in catalog_reads.IDENTITY_TYPES or entity in catalog_reads.ES_READ_BASES) and concrete_entity is not None)
        entity = catalog_reads.read_entity(entity, concrete_entity, 'count')
        if entity in query_report.QUERY_TYPES:
            return raw_json(await query_report.count_queries(entity))
        if entity in facility.NOTIFICATION_TYPES:
            return raw_json(await facility.count_notifications(entity))
        method, path, _, _ = await _contract(entity, 'count')
        raw = await request(method, path, response_formatter=raw_json)
        if raw.startswith('❌'):
            issue = catalog_reads.problem(entity, 'count', raw)
            if issue:
                return raw_json(issue)
        if not scoped and entity not in FORM_QUERY_ENTITIES and entity not in site_policy.DEFECT_CATALOG and entity not in FORM_PROJECTIONS and entity != 'DelegationReasonCodes':
            return raw
        # The deployed $count returns an integer despite an array schema.
        count = _query_result(raw, entity)
        if isinstance(count, str) and count.isascii() and count.isdecimal():
            count = int(count)
        if type(count) is not int or count < 0:
            raise ValueError(f'{entity} 计数响应不是非负整数。')
        return raw_json(count)
    except (ValueError, KeyError, TypeError) as exc:
        return _error(exc)


@mcp.tool
async def get_employee_training_records(employee_name: str, requirement_name: str, requirement_revision: str) -> str:
    """按明确员工和固定培训要求版本读取持久培训记录，最多100条。返回原状态和有效期资料。"""
    from tools.production_reporting import query_rows

    try:
        ctx = ReadContext(4)
        employee = await ctx.resolve('Employees', {'Name': _nonempty(employee_name, 'employee_name')}, revisioned=False)
        definition = await ctx.resolve('TrainingRequirements', {
            'Name': _nonempty(requirement_name, 'requirement_name'),
            'Revision': _nonempty(requirement_revision, 'requirement_revision'),
        })
        employee_id = identifier(employee['InstanceID'])
        requirement_id = identifier(definition['InstanceID'])
        rows = await query_rows(
            'SELECT TOP 101 TrainingRecordId,EmployeeId,TrainingRequirementId,StatusId,Permission,SetupAccessId,'
            'ExpirationDateGMT,IsFrozen FROM TrainingRecord '
            f"WHERE EmployeeId='{employee_id}' AND TrainingRequirementId='{requirement_id}' ORDER BY TrainingRecordId"
        )
        if any(row.get('EmployeeId') != employee_id or row.get('TrainingRequirementId') != requirement_id for row in rows):
            raise ValueError('培训记录与指定员工或培训要求版本不符。')
        return raw_json({'employee_id': employee_id, 'training_requirement_id': requirement_id,
                         'training_requirement_revision': definition['Revision'], 'rows': rows[:100],
                         'truncated': len(rows) > 100})
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        return raw_json({'error': str(exc), 'complete': False})


def _query_result(raw, entity):
    try:
        return json.loads(raw)
    except (ValueError, TypeError):
        if entity in FORM_PROJECTIONS or entity in catalog_reads.IDENTITY_CHILDREN or entity in catalog_reads.SUPPLEMENT or entity == 'DelegationReasonCodes':
            raise catalog_reads.read_error(entity, str(raw)) from None
        reason = str(raw).splitlines()[0] if raw and str(raw).startswith('❌ HTTP ') else '未取得有效 JSON 响应'
        raise ValueError(f'{entity} 查询失败，{reason}') from None


def _check_form_selection(raw, entity, expression):
    data = _query_result(raw, entity)
    if isinstance(data, dict) and not any(k in data for k in ('error', 'ErrorCode', 'errorCode')):
        parent = data if expression.casefold() == 'objecttochange' else data.get('ObjectChanges')
        field = _value(parent, expression) if isinstance(parent, dict) else None
        if isinstance(field, dict) and isinstance(field.get('SelectionValuesEx'), list):
            return raw
    raise ValueError(f'{entity} 未返回 {expression} 的选择值列表。')


async def _maintenance_choices(entity, *, identity=False, maintenance=True, offset=0, describe=False):
    method, suffix = native.ROUTES['selection_values']
    path = f'/api/{entity}{suffix}'
    op, schemas = await native.read_operation_contract(entity, method, path)
    schema = native.request_body_schema(op, schemas, method, path)
    target = schema.get('properties', {}).get('objectToChange', {})
    params = {'selectionValuesExpression': 'ObjectToChange'}
    reference = 'NamedObjectRef' if identity else review.SELECTION_TYPES[entity]
    # Ordinary forms share required fields with writes. Only the tested empty selection is allowed.
    required = set() if maintenance else (
        {'dsn', 'name', 'password', 'username'} if entity == 'SPCConnections' else {'name'})
    if entity in catalog_reads.SUPPLEMENT_FORMS:
        reference, required_fields, model = catalog_reads.SUPPLEMENT_FORMS[entity]
        required = set(required_fields)
        if op['requestBody']['content']['application/json']['schema'].get('$ref') != '#/components/schemas/'+model:
            raise ValueError('扩展候选请求模型已变化。')
    if (set(schema.get('required', [])) != required or target.get('$ref') != '#/components/schemas/' + reference
            or not any(p.get('name') in params and p.get('in') == 'query' for p in op.get('parameters', []))):
        raise ValueError('维护选择值契约已变化，请重新核对表单上下文。')
    if describe:
        return dict(entity=entity, method=method, path=path, write_enabled=False,
                    selection_scope=dict(selection_values_expression='ObjectToChange', fields={},
                                         columns=['Name', 'InstanceId']))
    raw = await request(method, path, body={}, params=params, response_formatter=raw_json)
    if identity:
        return catalog_reads.choice_page(catalog_reads.identity_choices(raw), offset)
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        raise catalog_reads.read_error(entity, str(raw)) from None
    return raw_json(catalog_reads.selection_result(data, 'ObjectToChange'))


@mcp.tool
async def request_catalog_selection_values(
    entity: catalog_reads.SupplementForm | es.Restricted | CatalogEntity | FormQueryEntity | ReadEntity | ReasonMaintenance | QualitySelection | review.SelectionService | context_choices.Service | maintenance_choices.Service | restricted_reads.Service,
    selection_values_expression: str | None = None, fields: dict | None = None,
    maintenance: bool = False,
    concrete_entity: str | None = None, choice_offset: int = 0,
) -> str:
    """V4 安全服务仅允许空表单 MaintenanceLevel 或 Factory。RolePermissionsMaint 需明确 objectToChange 和 permissionType。RolePermissionses 和 SPCControls 普通表单须传 name 查询 ObjectToChange。其他管理目录、SPCConnections 和站点原生选择值仅支持 ObjectToChange 和空表单，仅返回名称和实例 ID，超长时按 next_offset 传 choice_offset。可从契约 concrete_entities 选择 concrete_entity，仅查该具体类型。读取目录选择值。UserConstants 的 DataType、VariableUsage，Computations 的 ResultDataType、RoundingRule 和 PortalMessageCategories 的 CategoryNotificationMap.NotificationTypes 使用普通空表单，返回整数枚举。MaintenanceReqs、DataTransports 指定子类时仅支持 ObjectToChange 和空表单。按服务名查询须 maintenance=true。保养关联、培训、角色、委托、在制消息和班次使用 get_catalog_contract 返回的 selection_scope，父对象仅允许指定类型的 parentDataObject.instanceId，不保证按父对象过滤。基类维护服务按 allowed_expressions 选一个字段，使用空表单，不执行变更包操作。其他服务仅支持 ObjectToChange 和空表单。基础目录需指定 ObjectToChange 或契约中的对象引用字段，fields 仅接受名称、实例 ID 和适用版本。计量单位、资源及三类采集定义仅支持普通表单单个字段，例如资源 Factory、采集 SPCChartDefGroup、单位 WIPMsgDefMgr。产品及产品类型的普通表单沿用专用入口。"""
    try:
        if entity in catalog_reads.SUPPLEMENT_FORMS:
            if (selection_values_expression != 'ObjectToChange' or fields not in (None, {})
                    or maintenance != entity.endswith('Maint') or concrete_entity is not None
                    or type(choice_offset) is not int or choice_offset < 0):
                raise ValueError('扩展目录仅接受 ObjectToChange 和空表单。维护服务按服务名传 maintenance=true。')
            return await _maintenance_choices(entity, identity=True, maintenance=maintenance, offset=choice_offset)
        if entity in es.RESTRICTED and not (entity == 'ES_DictionaryMaintEx' and native_scope is not None):
            if fields not in (None, {}) or concrete_entity is not None or choice_offset:
                raise ValueError('受限候选仅支持空表单。')
            group = es.RESTRICTED[entity]
            if maintenance:
                if selection_values_expression != 'ObjectToChange':
                    raise ValueError('维护候选仅支持 ObjectToChange。')
            elif group == entity or selection_values_expression != 'SetupAccess':
                raise ValueError('仅基类实体支持 SetupAccess。')
            service = native.MaintenanceService(group if maintenance else entity, entity, 'item')
            return await native.invoke(service, 'selection_values', {}, selection_values_expression=selection_values_expression)
        if entity in es.SERVICES:
            if not selection_values_expression or not selection_values_expression.isidentifier() or es.sensitive(selection_values_expression):
                raise ValueError('须提供单个非敏感候选字段。')
            if maintenance and (selection_values_expression != 'ObjectToChange' or fields not in (None, {})):
                raise ValueError('电子套件维护候选仅接受 ObjectToChange 和空表单。')
        if entity in restricted_reads.GROUPS:
            return await restricted_reads.query(entity, selection_values_expression, fields, maintenance,
                                                concrete_entity, choice_offset)
        if entity in maintenance_choices.FIELDS:
            return await maintenance_choices.query(entity, selection_values_expression, fields, maintenance,
                                                   concrete_entity, choice_offset)
        scoped = entity in catalog_reads.IDENTITY_TYPES and concrete_entity is not None
        entity = catalog_reads.read_entity(entity, concrete_entity, 'selection_values', maintenance)
        if type(choice_offset) is not int or choice_offset < 0 or (choice_offset and not identity_selection(entity, maintenance)):
            raise ValueError('choice_offset 仅支持身份候选分页，须为非负整数。')
        if not maintenance and selection_values_expression in definitions.ENUMS.get(entity, {}):
            if fields not in (None, {}):
                raise ValueError('枚举查询仅支持空表单。')
            method, path, op, schemas = await _contract(entity, 'selection_values')
            schema = native.request_body_schema(op, schemas, method, path)
            expr = selection_values_expression
            field = expr.split('.')[0]
            if (field[0].lower() + field[1:] not in schema['properties']
                    or not any(p.get('name') == 'selectionValuesExpression' and p.get('in') == 'query'
                               for p in op.get('parameters', []))):
                raise ValueError('现场枚举契约已变化。')
            raw = await request(method, path, body={}, params={'selectionValuesExpression': expr},
                                response_formatter=raw_json)
            return raw_json(definitions.enum_result(entity, expr, raw))
        if entity in context_choices.FIELDS:
            return await context_choices.query(entity, selection_values_expression, fields, maintenance)
        if identity_selection(entity, maintenance):
            if selection_values_expression != 'ObjectToChange' or fields not in (None, {}):
                raise ValueError('仅支持 ObjectToChange 和空表单。')
            group = EntityService[entity] if maintenance else entity
            return await _maintenance_choices(group, identity=True, maintenance=maintenance, offset=choice_offset)
        if scoped and (selection_values_expression != 'ObjectToChange' or fields not in (None, {})):
            raise ValueError('此具体类型仅支持 ObjectToChange 和空表单。')
        if entity in review.REVIEW_SERVICES:
            if entity not in review.SELECTION_TYPES:
                raise ValueError(review.CONTRACT_ONLY[entity])
            if not maintenance or selection_values_expression != 'ObjectToChange' or fields not in (None, {}):
                raise ValueError('服务名仅支持 maintenance=true、ObjectToChange 和空表单。')
            return await _maintenance_choices(entity)
        projected = scoped or entity in FORM_PROJECTIONS
        form_query = (entity in FORM_QUERY_ENTITIES or projected
                      or (entity in site_policy.DEFECT_CATALOG and not maintenance))
        if form_query:
            if maintenance:
                raise ValueError('此实体不支持目录原生维护查询。')
            expression = _nonempty(selection_values_expression, 'selection_values_expression')
            if not expression.isascii() or not expression.isidentifier():
                raise ValueError('选择值表达式须为单个表单字段名。')
            if fields is None:
                fields = {}
            elif not isinstance(fields, dict):
                raise ValueError('fields 须为表单对象。')
        if entity in IDENTITY_ENTITIES:
            raise ValueError('管理目录的选择值请通过关联目录查询。')
        if entity in ('SPCControls', 'SPCConnections') or entity in READ_ONLY_NATIVE_CONTRACTS:
            raise ValueError('请使用 get_catalog_contract 核对该实体的配置契约。')
        if maintenance:
            if entity == 'Sites':
                raise ValueError('站点选择值使用普通目录契约。')
            if concrete_entity is not None and fields is None:
                fields = {}
            raw = await native.invoke(_native_service(entity), 'selection_values', {} if entity in es.SERVICES else fields,
                                      selection_values_expression=selection_values_expression)
            if entity in es.CONNECTORS:
                return raw_json(es.public(_query_result(raw, entity)))
            if raw.startswith('❌'):
                issue = catalog_reads.problem(entity, 'selection_values', raw, True)
                if issue:
                    return raw_json(issue)
            return raw
        existing = {'Products': 'request_product_selection_values', 'ProductTypes': 'request_producttype_selection_values',
                    'Workflows': 'request_workflow_selection_values'}
        if entity in existing:
            raise ValueError('请选择 ' + existing[entity] + '。')
        contract = await _contract(entity, 'selection_values')
        method, path, op, schemas = contract
        if entity in es.SERVICES:
            schema = native.request_body_schema(op, schemas, method, path)
            if selection_values_expression.casefold() not in {k.casefold() for k in schema.get('properties', {})}:
                raise ValueError('现场契约未声明该候选字段。')
        if form_query:
            schema = native.request_body_schema(op, schemas, method, path)
            if expression.casefold() not in {k.casefold() for k in schema.get('properties', {})}:
                raise ValueError('现场契约未声明该表单字段。')
            if projected:
                catalog_reads.check_selection(entity, expression, fields, schema)
        # MES rejects a missing JSON form even for an unfiltered selection.
        body = _body(entity, fields, contract) if fields is not None else ({} if 'requestBody' in op else None)
        params = None
        if selection_values_expression is not None:
            if not any(p.get('name') == 'selectionValuesExpression' and p.get('in') == 'query'
                       for p in op.get('parameters', [])):
                raise ValueError('现场契约未声明选择值表达式参数。')
            params = {'selectionValuesExpression': selection_values_expression}
        if entity == 'Sites':
            result = await request(method, path, body=body, params=params,
                                   response_formatter=lambda data: raw_json(_project_managed_values(data)))
            if result.startswith(('❌', 'Error')):
                raise ValueError('未能读取站点选择值。')
            return result
        raw = await request(method, path, body=body, params=params, response_formatter=raw_json)
        if raw.startswith('❌'):
            issue = catalog_reads.problem(entity, 'selection_values', raw)
            if issue:
                return raw_json(issue)
        if entity in es.CONNECTORS:
            return raw_json(es.public(_query_result(raw, entity)))
        if projected:
            return raw_json(catalog_reads.selection_result(_query_result(raw, entity), expression))
        return _check_form_selection(raw, entity, expression) if form_query else raw
    except (ValueError, KeyError, TypeError) as exc:
        return _error(exc)


async def _profile_write(entity, operation, args):
    method, path, op, schemas = await _contract(entity, operation)
    schema = native.request_body_schema(op, schemas, method, path)
    handler = special if special.handles(entity, method) else connections
    return raw_json(await handler.change(entity, method, args, schema, preview=False))


@mcp.tool
async def create_catalog_item(entity: approved.ExtraWrite | basic.Entity | approved.Create | WritableCatalogEntity | catalog_changes.Create | dispatch.Base, fields: dict,
                              password_secret: str | None = None, copy_from: dict | None = None,
                              connection_profile: str | None = None, concrete_entity: str | None = None,
                              special_profile: str | None = None, direct_definition: bool = False,
    approved_request: str | None = None,
) -> str:
    """扩展目录新增仅接受 name、description 和 notes，先查 get_catalog_contract。受限原路径须先用 get_catalog_contract 的 approved_request=describe 查契约，再传部署端一次性审批摘要。独立 DataCollectionDefs 传 direct_definition=true，fields 传 name、revision 和 description 或 notes。按现场契约创建目录实体。特殊定义需服务端 special_profile，fields 仅 name、可选 description 和 notes，外部图像还须 revision。基类须传 concrete_entity，使用该子类字段。标准 BOM 和采集定义子类仅生成计划，fields 传 name、revision、changes。连接及传输配置必须传服务端 connection_profile 别名，fields 仅 name 和可选 description、notes，不传地址、账号或口令。SPCChartDefGroups 和 SPCViolations 仅创建基础定义，传 name，可选 description、notes。用户常量、计算及门户分类请先查看 required_fields 和 selection_values；表达式不在本地执行，通知映射用消息分类标签名称。EMailMessages 传 name、sender、subject，可选 message，不发信。通用分组需按 entry_types 指定 entryType 和 entries，版本成员须明确 revision。EmailGroups 用 entries 指定员工，EMailDistributions 支持 employeeRecipients、roleRecipients 和 externalRecipients。不发信。基础字段复制用 get_catalog_item(view=copy_preview) 返回的 copy_from，fields 仅传新 name。版本化实体须提供版本。创建 SPC 连接或站点时使用服务端 password_secret 别名。"""
    try:
        if entity in basic.ENTITIES:
            if direct_definition or any(v is not None for v in (password_secret, copy_from, connection_profile,
                                                                concrete_entity, special_profile, approved_request)):
                raise ValueError('扩展目录新增不接受复制、凭据或其他写入模式。')
            contract = await _contract(entity, 'create')
            body = await basic.prepare(entity, contract, fields)
            return await _submit(entity, *contract[:2], body, name=body['name'])
        if approved_request is not None:
            if not isinstance(fields,dict) or set(fields) not in ({'name'},{'name','revision'}) or any(v is not None for v in (password_secret,copy_from,connection_profile,concrete_entity,special_profile)) or direct_definition:
                raise ValueError('审批请求不能混用普通写入参数。')
            return await approved.handle(entity,'create',False,approved_request,execute=True,
                                         name=fields['name'],revision=fields.get('revision'))
        if entity in approved.EXTRA_WRITE or entity in approved.ES_BASE_WRITE:
            raise ValueError('该扩展新增须提供 approved_request。')
        if direct_definition:
            if entity != base_definition.ENTITY or any(v is not None for v in (
                    concrete_entity, password_secret, copy_from, connection_profile, special_profile)):
                raise ValueError('独立定义创建不接受子类、复制或凭据。')
            return await base_definition.handle('create', dict(fields=fields))
        if entity in approved.CREATE-dispatch.BASES:
            raise ValueError('该新增路径仅接受已审批的单次请求。')
        if entity in special.CREATE:
            if any(v is not None for v in (concrete_entity, password_secret, copy_from, connection_profile)):
                raise ValueError('特殊定义仅支持直接实体和 special_profile。')
            return await _profile_write(entity, 'create', dict(fields=fields, special_profile=special_profile))
        if special_profile is not None:
            raise ValueError('该实体不适用 special_profile。')
        child = dispatch.resolve(entity, concrete_entity, 'create', _write_entities('create'))
        if child in dispatch.PLANS and concrete_entity is not None:
            if any(v is not None for v in (password_secret, copy_from, connection_profile)):
                raise ValueError('专用计划不接受复制或连接参数。')
            return await dispatch.prepare(entity, child, 'create', fields)
        entity = child
        if entity in connections.ENTITIES:
            if password_secret is not None or copy_from is not None:
                raise ValueError('连接配置不支持独立口令或复制。')
            return await _profile_write(entity, 'create', dict(fields=fields, connection_profile=connection_profile))
        if connection_profile is not None:
            raise ValueError('该实体不适用 connection_profile。')
        if copy_from is not None:
            if password_secret is not None or entity not in write_checks.COPYABLE:
                raise ValueError('此操作不能使用基础字段复制。')
            fields = await write_checks.copy_payload(entity, fields, copy_from)
        if entity in IDENTITY_ENTITIES:
            _identity_fields(entity, fields, creating=True)
        else:
            _require_writable_catalog(entity)
        contract = await _contract(entity, 'create')
        body = _body(entity, fields, contract, require_fields=True, password_secret=password_secret)
        name = _nonempty(_value(body, 'name'), 'name')
        if entity in spc.SERVICES or entity in catalog_changes.SPC:
            spc.require_formal_target(entity, name)
        revision = _nonempty(_value(body, 'revision'), 'revision') if entity in REVISIONED else None
        if entity in write_checks.GUARDED:
            if await _find(entity, name):
                raise write_checks.Blocked('duplicate', '目标名称已存在。')
            if entity == 'RolePermissionses':
                await _check_role_readback(body)
        if entity == definitions.PORTAL:
            await definitions.bind_labels(body)
        expected_members = await members.prepare(entity, body) if entity in members.FIELDS else None
        await _check_catalog_references(entity, body)
        if entity not in write_checks.GUARDED and await _find(entity, name):
            raise ValueError('目标名称已存在，请查询现有对象或使用显式升版。')
        method, path, _, _ = contract
        if copy_from is not None:
            fresh = await write_checks.copy_payload(entity, {'name': name}, copy_from)
            if body != fresh:
                raise ValueError('源字段或契约发生变化。')
            raw = await _submit(entity, method, path, body, name=name)
            return raw_json(write_checks.copy_result(raw, copy_from, body))
        if entity in IDENTITY_ENTITIES:
            await _check_personnel_references(entity, body)
            return await _submit_managed(entity, method, path, body, {'Name': name})
        if entity in ('SPCConnections', 'Sites'):
            return await _submit(entity, method, path, body, name=name, password_secret=password_secret)
        return await _submit(entity, method, path, body, name=name, revision=revision, expected_members=expected_members)
    except (ValueError, KeyError, TypeError) as exc:
        return _error(exc)


@mcp.tool
async def update_catalog_item(
    entity: approved.ExtraWrite | basic.Entity | approved.Update | WritableCatalogEntity | catalog_changes.Update | dispatch.Base, instance_id: str, expected_name: str, fields: dict, expected_revision: str | None = None,
    password_secret: str | None = None, connection_profile: str | None = None, concrete_entity: str | None = None,
    special_profile: str | None = None, direct_definition: bool = False, typed_base: bool = False,
    approved_request: str | None = None,
    history_view_path: Literal['modeling','HistoryViewTxn'] = 'modeling',
    original_ui_fields: list[str] | None = None,
) -> str:
    """HistoryViews 可选 history_view_path=HistoryViewTxn，须给 original_ui_fields 原顺序，fields 仅含 histViewHistMainlineDtl.uiFields 的重排。结果未知禁止重发。
    受限原路径须先用 get_catalog_contract 的 approved_request=describe 查契约，再传部署端一次性审批摘要。typed_base=true 时按契约指定 concrete_entity，原基类 PUT 仅修改 description、notes。独立 DataCollectionDefs 传 direct_definition=true、expected_revision 和 description 或 notes。按 ID 和预期名称修改目录并回读。特殊定义需目标绑定 special_profile，仅支持 description、notes。基类须传 concrete_entity。标准 BOM 和采集定义子类仅生成计划，fields 传 changes，另传 expected_revision。传输和连接配置须传绑定原目标的 connection_profile，fields 可为 {} 或仅 description、notes，仍会提交绑定配置和已启用的口令。SPCChartDefGroups、SPCViolations 和 isImages 仅支持 description、notes，外部图像须提供当前 expected_revision。组及邮件收件人用 -Expanded 增量，add 传 value，delete 传 key.instanceId；外部地址单独移除须传 index 和原地址 value。EMailMessages 可单独修改发件人、主题及正文，不发信。SPC 连接和站点通过 password_secret 选择服务端口令别名进行轮换。"""
    try:
        if entity in basic.ENTITIES:
            if (direct_definition or typed_base or history_view_path != 'modeling' or any(v is not None for v in (
                    password_secret, connection_profile, concrete_entity, special_profile, approved_request,
                    expected_revision, original_ui_fields))):
                raise ValueError('扩展目录修改仅支持精确身份和基础文本字段。')
            contract = await _contract(entity, 'update')
            body = await basic.prepare(entity, contract, fields, key=instance_id, name=expected_name)
            return await _submit(entity, contract[0], contract[1].format(key=instance_id), body,
                                 instance_id=instance_id, name=expected_name)
        if history_view_path != 'modeling' or original_ui_fields is not None:
            if (history_view_path != 'HistoryViewTxn' or entity != 'HistoryViews' or not original_ui_fields
                    or typed_base or direct_definition or any(v is not None for v in (
                        password_secret,connection_profile,concrete_entity,special_profile,approved_request,expected_revision))):
                raise ValueError('HistoryViewTxn 仅允许指定原显示列的独立历史视图修改。')
        if approved_request is not None:
            if fields!={} or any(v is not None for v in (password_secret,connection_profile,concrete_entity,special_profile)) or typed_base or direct_definition:
                raise ValueError('审批请求不能混用普通写入参数。')
            return await approved.handle(entity,'update',True,approved_request,
                                         execute=True,key=instance_id,name=expected_name,revision=expected_revision)
        if entity in approved.EXTRA_WRITE or entity in approved.ES_BASE_WRITE or entity in approved.UPDATE-dispatch.BASES:
            raise ValueError('该修改路径仅接受已审批的单次请求。')
        if typed_base:
            if direct_definition or any(v is not None for v in (password_secret,connection_profile,special_profile)):
                raise ValueError('基类直连不接受其他写入模式。')
            args=dict(fields=fields,instance_id=instance_id,expected_name=expected_name)
            if expected_revision is not None:
                args['expected_revision']=expected_revision
            return await typed.handle(entity,'update',concrete_entity,args)
        if direct_definition:
            if entity != base_definition.ENTITY or any(v is not None for v in (
                    concrete_entity, password_secret, connection_profile, special_profile)):
                raise ValueError('独立定义修改不接受子类或凭据。')
            return await base_definition.handle('update', dict(fields=fields, instance_id=instance_id,
                                                expected_name=expected_name, expected_revision=expected_revision))
        if entity in special.UPDATE:
            if any(v is not None for v in (concrete_entity, password_secret, expected_revision, connection_profile)):
                raise ValueError('特殊定义仅支持直接实体和 special_profile。')
            args = dict(fields=fields, special_profile=special_profile, instance_id=instance_id, expected_name=expected_name)
            return await _profile_write(entity, 'update', args)
        if special_profile is not None:
            raise ValueError('该实体不适用 special_profile。')
        child = dispatch.resolve(entity, concrete_entity, 'update', _write_entities('update'))
        if child in dispatch.PLANS and concrete_entity is not None:
            if password_secret is not None or connection_profile is not None:
                raise ValueError('专用计划不接受连接参数。')
            return await dispatch.prepare(entity, child, 'update', fields, key=instance_id,
                                          name=expected_name, revision=expected_revision)
        entity = child
        if entity in connections.ENTITIES:
            if password_secret is not None or expected_revision is not None:
                raise ValueError('连接配置不支持独立口令或版本。')
            args = dict(fields=fields, connection_profile=connection_profile,
                        instance_id=instance_id, expected_name=expected_name)
            return await _profile_write(entity, 'update', args)
        if connection_profile is not None:
            raise ValueError('该实体不适用 connection_profile。')
        if entity in IDENTITY_ENTITIES:
            if password_secret is not None:
                raise ValueError('password_secret 适用于 SPC 连接和站点。')
            return await _update_identity_item(entity, instance_id, expected_name, fields, expected_revision)
        _require_writable_catalog(entity)
        contract = await _contract(entity, 'update')
        body = _body(entity, fields, contract, require_fields=True, password_secret=password_secret)
        if entity == image_revision.ENTITY:
            return raw_json(await image_revision.update(instance_id, expected_name, expected_revision, body))
        target = await _target(entity, instance_id, expected_name, expected_revision)
        if any(key.casefold() in {'revision', 'isrevofrcd'} for key in body):
            raise ValueError('升版或 ROR 切换请使用 revise_catalog_item。')
        await _check_catalog_references(entity, body, target)
        if history_view_path == 'HistoryViewTxn':
            from tools.history_view_transaction import reorder
            return await reorder(instance_id, expected_name, original_ui_fields, body)
        if any(key.casefold() == 'name' for key in body):
            new_name = _nonempty(_value(body, 'name'), 'name')
            if entity in spc.SERVICES:
                spc.require_formal_target(entity, new_name)
            if new_name != target['Name'] and await _find(entity, new_name):
                raise ValueError('新名称已存在。')
        method, path, _, _ = contract
        if entity in members.FIELDS:
            expected = await members.prepare(entity, body, target)
            return await _submit(entity, method, path.format(key=instance_id), body, instance_id=instance_id,
                                 name=expected_name, expected_members=expected)
        if entity in ('SPCConnections', 'Sites'):
            return await _submit(entity, method, path.format(key=instance_id), body, instance_id=instance_id,
                                 name=body.get('name', expected_name), password_secret=password_secret)
        if entity in catalog_changes.SPC:
            body = dict(name=target['Name'], **body)
        if entity in CHECKED_DEFINITIONS:
            collections = DETAIL_COLLECTIONS.get(entity, {})
            edited = {
                key: field for key, field in collections.items()
                if (entity in site_policy.INCREMENTAL_GROUPS and key + '-Expanded' in body)
                or any((row.get('listItemAction') or 'change') != 'add' for row in body.get(key + '-Expanded') or ())
            }
            originals = {}
            if edited:
                before = await _expand_catalog_details(ReadContext(1), entity, target, tuple(edited.values()))
                for key, field in edited.items():
                    if entity in site_policy.INCREMENTAL_GROUPS:
                        if _has_next_link(before):
                            raise ValueError('组成员未完整读取。')
                        _check_reason_additions(body, key, before[field])
                    indexes = _catalog_delta_indexes(field, body[key + '-Expanded'], before)
                    originals[field] = {position: before[field][index] for position, index in indexes.items()}
                    if entity in APPROVAL_COLLECTIONS and any(
                        _value(row, 'IsFrozen') is True for row in originals[field].values()
                    ):
                        raise ValueError('审批定义明细已冻结。')
            return await _submit(entity, method, path.format(key=instance_id), body, instance_id=instance_id,
                                 name=body.get('name', expected_name), revision=expected_revision, originals=originals)
        return await _submit(entity, method, path.format(key=instance_id), body, instance_id=instance_id,
                             name=body.get('name', expected_name) if entity in write_checks.WRITE_BASE else None,
                             revision=expected_revision)
    except (ValueError, KeyError, TypeError) as exc:
        return _error(exc)


@mcp.tool
async def delete_catalog_item(
    entity: approved.ExtraDelete | approved.Delete | DeletableCatalogEntity | catalog_deletion.Deletable | catalog_deletion.guarded.Entity | typed_delete.Entity,
    instance_id: str, expected_name: str, expected_revision: str | None = None,
    typed_base: bool = False, concrete_entity: str | None = None,
    approved_request: str | None = None,
) -> str:
    """受限原路径须先用 get_catalog_contract 的 approved_request=describe 查契约，再传部署端一次性审批摘要。删除明确实例。基类路径须显式 typed_base=true 及 concrete_entity，双路径核对，禁止改道。deletion_profile_required=true 时须由部署端绑定目标并核实外部引用。抽检、采集定义仅支持显式 expected_revision 的非当前版。基础目录、抽检等级、质量原因及空组、SPC 违例与空图组、界面配置、KPI 矩阵、文档查看器、门户菜单、邮件模板、分发及邮件组先核实引用、锁定和冻结状态。可用 get_catalog_item(view=deletion_impact) 预查。仅限单实例。标准 BOM 整份删除使用 prepare_bom_change(action=delete)。"""
    try:
        if approved_request is not None:
            if typed_base or concrete_entity is not None:
                raise ValueError('审批请求不能混用普通写入参数。')
            return await approved.handle(entity,'delete',True,approved_request,
                                         execute=True,key=instance_id,name=expected_name,revision=expected_revision)
        if entity in approved.EXTRA_DELETE or entity in approved.ES_BASE_WRITE or entity in approved.DELETE:
            raise ValueError('该路径仅接受已审批的单次请求。')
        if typed_base:
            typed_delete.validate(entity,concrete_entity)
            return raw_json(await catalog_deletion.guarded.handle(concrete_entity,instance_id,expected_name,
                                                                  expected_revision,execute=True,base=entity))
        if concrete_entity is not None or entity in typed_delete.BASES:
            raise ValueError('基类删除需同时指定 typed_base=true 和 concrete_entity。')
        if entity in catalog_deletion.guarded.ENTITIES | typed_delete.DIRECT:
            return raw_json(await catalog_deletion.guarded.handle(entity,instance_id,expected_name,expected_revision,execute=True))
        method, path, op, _ = await _contract(entity, 'delete')
        if entity in catalog_deletion.ENABLED:
            if expected_revision is not None:
                raise ValueError('此删除入口不接受版本参数。')
            catalog_deletion.contract(entity, op)
            return raw_json(await catalog_deletion.delete(entity, instance_id, _nonempty(expected_name, 'expected_name'),
                                                           path.format(key=instance_id)))
        if entity in IDENTITY_ENTITIES:
            await _managed_target(entity, instance_id, expected_name, expected_revision)
        else:
            _require_writable_catalog(entity)
            await _target(entity, instance_id, expected_name, expected_revision)
        return await _submit(entity, method, path.format(key=instance_id), None, instance_id=instance_id)
    except (ValueError, KeyError, TypeError) as exc:
        return _error(exc)


@mcp.tool
async def revise_catalog_item(
    entity: RevisionEntity | Literal['isImages'] | dispatch.RevisionBase | approved.ExtraRevise, action: Literal['create_revision', 'set_current'], name: str, revision: str,
    instance_id: str, expected_revision: str, fields: dict | None = None,
    concrete_entity: str | None = None, direct_definition: bool = False, typed_base: bool = False,
    approved_request: str | None = None) -> str:
    """扩展升版须先用 get_catalog_contract 的 approved_request=describe 查契约，再传部署端一次性审批摘要，仅允许 create_revision 且 isRevOfRcd=false。typed_base=true 仅支持单一当前版空 ERPBOM 的基类升版，不切换 ROR。基类 create_revision 传 concrete_entity，计划子类 fields 仅传 changes。独立 DataCollectionDefs 传 direct_definition=true，仅 description、notes。显式创建后续版本或设为 ROR。创建时 instance_id 指当前源 ROR，fields 指新版本明确配置。isImages 仅允许外部图像 create_revision，fields 仅 description、notes，不传文件。用 revision_verified 核实回读身份和当前版本。切换时 ID 和版本指现有目标。"""
    try:
        if approved_request is not None:
            if (entity not in approved.EXTRA_REVISE | approved.ES_BASE_REVISE or action != 'create_revision'
                    or fields is not None or concrete_entity is not None or direct_definition or typed_base):
                raise ValueError('扩展审批升版仅支持指定实体的 create_revision，不接受额外字段或兼容模式。')
            return await approved.handle(entity, 'revise', False, approved_request, execute=True,
                                         key=None, name=name, revision=revision,
                                         source_key=instance_id, source_revision=expected_revision)
        if entity in approved.EXTRA_REVISE | approved.ES_BASE_REVISE:
            raise ValueError('该扩展升版须提供 approved_request。')
        if typed_base:
            if action!='create_revision' or direct_definition:
                raise ValueError('基类直连仅创建新版本。')
            return await typed.handle(entity,'revise',concrete_entity,dict(instance_id=instance_id,expected_name=name,
                                      expected_revision=expected_revision,revision=revision,fields=fields))
        if direct_definition:
            if entity != base_definition.ENTITY or action != 'create_revision' or concrete_entity is not None:
                raise ValueError('独立采集定义仅支持明确升版。')
            return await base_definition.handle('revise', dict(instance_id=instance_id, expected_name=name,
                                                expected_revision=expected_revision, revision=revision, fields=fields))
        if concrete_entity is not None or entity in dispatch.REVISION_BASES:
            if action != 'create_revision' or concrete_entity not in dispatch.revision_children(entity, REVISIONED):
                raise ValueError('基类仅允许指定具体类型创建新版本，不接受切换 ROR。')
            if concrete_entity in dispatch.PLANS:
                return await dispatch.prepare(entity, concrete_entity, 'revise', fields, key=instance_id,
                                              name=name, revision=revision, source_revision=expected_revision)
            entity = concrete_entity
        revision = _nonempty(revision, 'revision')
        if entity == image_revision.ENTITY:
            if action != 'create_revision':
                raise ValueError('图像只支持创建非当前版本，不切换 ROR。')
            options = dict(instance_id=instance_id, name=name, revision=expected_revision,
                           new_revision=revision, fields=fields)
            image_revision.validate(options)
            method, path, op, schemas = await _contract(entity, 'revise')
            schema = native.request_body_schema(op, schemas, method, path)
            return raw_json(await image_revision.revise(options, op, schema))
        if entity in PROJECTED:
            raise ValueError(catalog_deletion.REVISION_LIMITS.get(entity, '该目录不支持升版或切换 ROR。'))
        if action not in ('create_revision', 'set_current') or entity not in get_args(RevisionEntity):
            raise ValueError('未开放的版本操作或实体。')
        target = await _target(entity, instance_id, name, expected_revision)
        if action == 'create_revision':
            if target.get('IsRevOfRcd') is not True or revision.casefold() == expected_revision.casefold():
                raise ValueError('升版须指定现行 ROR 源及不同的目标版本。')
            if not fields or any(k.casefold() in {'name', 'revision', 'isrevofrcd'} for k in fields):
                raise ValueError('请提供明确的新版本配置，身份和 ROR 字段由工具设置。')
            contract = await _contract(entity, 'revise')
            payload = {'name': name, 'revision': revision, 'isRevOfRcd': False, **fields}
            if entity == 'Workflows':
                from tools.workflow_route_edit import normalize_workflow_revision, resolve_route_references
                body = normalize_workflow_revision(payload, contract)
                await resolve_route_references(ReadContext(), body)
            else:
                body = _body(entity, payload, contract, require_fields=True)
            await _check_catalog_references(entity, body)
            if await _find(entity, name, revision):
                raise ValueError('目标版本已存在。')
            method, path, _, _ = contract
            raw = await _submit(entity, method, path, body, name=name, revision=revision)
            return raw_json(await write_checks.revision_result(raw, entity, action, target, name, revision))
        if expected_revision != revision or fields is not None:
            raise ValueError('切换 ROR 时版本须与目标实例一致，fields 应省略。')
        if target.get('IsRevOfRcd') is True:
            return raw_json({'submission_state': 'not_needed', 'readback': target})
        if target.get('IsRevOfRcd') is not False:
            raise ValueError('目标当前版本状态不明确。')
        contract = await _contract(entity, 'update')
        body = _body(entity, {'isRevOfRcd': True}, contract, require_fields=True)
        method, path, _, _ = contract
        raw = await _submit(entity, method, path.format(key=instance_id), body, instance_id=instance_id, revision=revision)
        return raw_json(await write_checks.revision_result(raw, entity, action, target, name, revision))
    except (ValueError, KeyError, TypeError) as exc:
        return _error(exc)


@mcp.tool
async def update_catalog_maintenance(
    entity: extra.SupplementEvent | approved.Service | MaintenanceEntity | events.Entity | extra.PutEntity | extra.BasePutService | extra.PackageService, instance_id: str, expected_name: str, fields: dict,
    expected_revision: str | None = None, key_format: native.KeyFormat = 'path', special_profile: str | None = None,
    concrete_entity: str | None = None, native_scope: Literal["package"] | None = None, context: dict | None = None,
    approved_request: str | None = None,
) -> str:
    """受限原路径须先用 get_catalog_contract 的 approved_request=describe 查契约，再传部署端一次性审批摘要。受限服务名传 native_scope=package，仅单包关联或移除。子记录须传 context，expected_name 为父对象或受派员工名。按实体选择原生维护服务的 PUT，先查 get_catalog_contract(maintenance=true,operation='update')。按基类服务名提交时须指定 concrete_entity，仅支持单包操作。若有 allowed_actions，fields 需 comments，可带原始 dataVersion，并选一项 objectChanges（仅 metadata_fields）、changePackageToAssign（name 与 instanceId）或 changePackagesToRemove（单元素数组）。版本对象必传 expected_revision。special_profile_required 时传服务端绑定的 special_profile。普通 CRUD 沿用实体工具。"""
    try:
        if approved_request is not None:
            if fields!={} or key_format!='path' or any(v is not None for v in (special_profile,concrete_entity,native_scope,context)):
                raise ValueError('审批请求不能混用普通写入参数。')
            return await approved.handle(entity,'native_update',True,approved_request,
                                         execute=True,key=instance_id,name=expected_name,revision=expected_revision)
        if entity in approved.PUT:
            raise ValueError('该服务 PUT 仅接受已审批的单次请求。')
        if context is not None and (native_scope != 'package' or entity not in extra.ContextPackage):
            raise ValueError('此维护 PUT 不接受 context。')
        if native_scope is not None:
            if special_profile is not None or expected_revision is not None:
                raise ValueError('受限单包操作不接受版本和专用配置。')
            args = dict(instance_id=instance_id, expected_name=expected_name, fields=fields)
            if context is not None:
                args['context'] = context
            return await service_routes.route(entity,'update',True,key_format,native_scope,args,child=concrete_entity)
        if concrete_entity is not None and entity not in extra.BASE_PUT:
            raise ValueError('此服务不接受基类 PUT 分派。')
        if special_profile is not None and entity not in extra.PROFILE:
            raise ValueError('此维护服务不接受 special_profile。')
        if entity in extra.SUPPLEMENT_EVENTS or entity in events.ROUTES or entity in extra.PUT or entity in extra.BASE_PUT:
            args = dict(instance_id=instance_id, expected_name=expected_name, fields=fields)
            if special_profile is not None:
                args['special_profile'] = special_profile
            if expected_revision is not None:
                args['expected_revision'] = expected_revision
            return await maintenance_put.handle(entity, key_format, args=args, concrete_entity=concrete_entity)
        if entity not in {item for group in get_args(MaintenanceEntity) for item in get_args(group)}:
            raise ValueError('该实体未开放原生 PUT。')
        _check_specialized_actions(entity, fields)
        if entity in es.SERVICES:
            es.check_package(fields)
        return await native.update(_native_service(entity), instance_id, expected_name, fields, key_format,
                                   expected_revision)
    except (ValueError, KeyError, TypeError) as exc:
        return _error(exc)


@mcp.tool
async def perform_catalog_maintenance_event(
    entity: extra.SupplementEvent | approved.Event | MaintenanceEntity | events.Entity | extra.EventEntity | extra.ContextService | extra.BaseService | extra.SecurityService | extra.DraftService, event_name: str | None = None, parameters: list[dict] | None = None, fields: dict | None = None,
    instance_id: str | None = None, expected_name: str | None = None, expected_revision: str | None = None,
    key_format: native.EventKeyFormat = 'auto', advanced: bool = False, second_event_name: str | None = None,
    second_parameters: list[dict] | None = None, before_event_data: dict | None = None,
    after_event_data: dict | None = None, context: dict | None = None, concrete_entity: str | None = None,
    native_scope: service_routes.EventScope | None = None,
    approved_request: str | None = None,
) -> str:
    """扩展维护事件按实体名调用，集合 New 或指定实例 Load，可传 advanced=true，不保存。受限原路径须先用 get_catalog_contract 的 approved_request=describe 查契约，再传部署端一次性审批摘要。SetSessionFilterTagMaint 和 WIPMsgMaint 实例 Load 用 native_scope=bound_load，前者仅当前员工，后者需 context.parent_entity 和 parent_id，expected_name 为父对象名。受限服务名传 native_scope=draft 初始化空表单 New、identity 加载指定实例、collection_load 用高级集合路由加载明确实例。基类集合 New 初始化空表单，不传子类。基类实例 Load 须按契约传 concrete_entity。父子与班次服务用服务名作 entity，按 get_catalog_contract 返回的 context_fields 传 context，实例 Load 传子记录 ID 或日历 ID。按 allowed_events 选择事件。安全服务用服务名，V4 仅 advanced=true 的集合主体加载，RolePermissionsMaint 需 context.permission_type。受限服务禁止第二事件、变更和参数。New 不保存对象。指定实例时默认使用带引号的 OData 键，自动绑定 ObjectToChange。Load 可能伴随维护审计记录，不作只读探测。advanced=true 使用高级事件契约。已有专用流程的业务动作使用专用工具。"""
    try:
        if entity in extra.SUPPLEMENT_EVENTS and (approved_request is not None or native_scope is not None):
            raise ValueError('扩展维护服务仅支持固定 New 和 Load，不接受其他分派。')
        if approved_request is not None:
            if event_name!='Load' or key_format!='auto' or any(v is not None for v in (
                    parameters,fields,second_event_name,second_parameters,before_event_data,after_event_data,
                    context,concrete_entity,native_scope)):
                raise ValueError('审批请求不能混用普通写入参数。')
            return await approved.handle(entity,('advanced' if advanced else 'event'),instance_id is not None,approved_request,
                                         execute=True,key=instance_id,name=expected_name,revision=expected_revision)
        if native_scope is not None:
            if any(v is not None for v in (parameters, fields, expected_revision, second_event_name,
                                           second_parameters, before_event_data, after_event_data)):
                raise ValueError('受限事件仅允许单个 New 或 Load，不接受参数或变更。')
            args = dict(event_name=event_name)
            if instance_id is not None:
                args['instance_id'] = instance_id
            if expected_name is not None:
                args['expected_name'] = expected_name
            if context is not None:
                args['context'] = context
            return await service_routes.route(entity,'advanced_event' if advanced else 'perform_event',
                                              native_scope in ('identity','bound_load'),key_format,native_scope,args,child=concrete_entity)
        if concrete_entity is not None and entity not in extra.BASES:
            raise ValueError('此事件服务不接受 concrete_entity。')
        if entity in extra.SECURITY:
            if any(v is not None for v in (parameters, fields, expected_revision, second_event_name,
                                           second_parameters, before_event_data, after_event_data)):
                raise ValueError('安全事件不接受业务字段、事件参数或第二事件。')
            args = dict(event_name=event_name)
            if instance_id is not None:
                args['instance_id'] = instance_id
            if expected_name is not None:
                args['expected_name'] = expected_name
            if context is not None:
                args['context'] = context
            op = 'advanced_event' if advanced else 'perform_event'
            return await security_events.handle(entity, op, instance_id is not None, key_format, args=args)
        if entity in extra.CONTEXT:
            if any(v is not None for v in (parameters, fields, expected_name, expected_revision, second_event_name,
                                           second_parameters, before_event_data, after_event_data)):
                raise ValueError('上下文服务仅允许 context 及明确事件和实例键。')
            args = dict(event_name=event_name, context=context)
            if instance_id is not None:
                args['instance_id'] = instance_id
            op = 'advanced_event' if advanced else 'perform_event'
            return await context_events.handle(entity, op, instance_id is not None, key_format, args=args)
        if context is not None:
            raise ValueError('此服务不接受 context。')
        if entity in events.ALL_ROUTES or entity in extra.BASES:
            if any(v is not None for v in (parameters, fields, second_event_name, second_parameters,
                                           before_event_data, after_event_data)):
                raise ValueError('该服务只允许单个无参数 New 或 Load。')
            args = dict(event_name=event_name)
            if instance_id is not None:
                args['instance_id'] = instance_id
            if expected_name is not None:
                args['expected_name'] = expected_name
            if expected_revision is not None:
                args['expected_revision'] = expected_revision
            return await events.handle(entity, 'advanced_event' if advanced else 'perform_event',
                                       instance_id is not None, key_format, args=args, concrete_entity=concrete_entity)
        if entity not in {item for group in get_args(MaintenanceEntity) for item in get_args(group)}:
            raise ValueError('该实体未开放原生事件。')
        if entity in es.SERVICES:
            if event_name != ('Load' if instance_id is not None else 'New') or any(
                v is not None for v in (fields, parameters, second_event_name, second_parameters,
                                        before_event_data, after_event_data, context, concrete_entity)
            ):
                raise ValueError('电子套件仅支持集合 New 或实例 Load，不接受附加事件和参数。')
            if instance_id is None and (expected_name is not None or expected_revision is not None):
                raise ValueError('New 不接受已有目标。')
        service = _native_service(entity)
        for context in (fields, before_event_data, after_event_data):
            if context is not None:
                _check_specialized_actions(entity, context)
        if advanced:
            if fields is not None:
                raise ValueError('高级事件使用 before_event_data 或 after_event_data。')
            return await native.advanced_event(service, event_name, parameters, second_event_name, second_parameters,
                                               before_event_data, after_event_data, instance_id, expected_name,
                                               key_format, expected_revision)
        if any(value is not None for value in (second_event_name, second_parameters, before_event_data, after_event_data)):
            raise ValueError('高级事件参数须使用 advanced=true。')
        return await native.perform_event(service, event_name, parameters, fields, instance_id, expected_name,
                                          key_format, expected_revision)
    except (ValueError, KeyError, TypeError) as exc:
        return _error(exc)


def _check_specialized_actions(entity, fields):
    changes = _value(fields, 'objectChanges')
    if not changes:
        return
    if not isinstance(changes, dict):
        raise ValueError('objectChanges 须为 JSON 对象。')
    if entity == 'BOMs':
        raise ValueError('标准 BOM 内容维护使用 prepare_bom_change。')
    if entity == 'Workflows' and any(k.casefold() in {
        'steps', 'steps-expanded', 'gates', 'gates-expanded', 'firststep', 'schedulingroute', 'revision', 'isrevofrcd',
    } for k in changes):
        raise ValueError('Workflow 路线修改和版本维护分别使用其专用入口。')
    if entity == 'Products' and any(k.casefold() in ('bom', 'isrevofrcd', 'revision') for k in changes):
        raise ValueError('产品 BOM 关联及升版分别使用其专用工具。')
    if len(fields) == 1:
        raise ValueError('普通实体字段更新使用对应的实体更新工具。')
