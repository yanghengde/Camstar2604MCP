"""Additional native services. Event eligibility never implies PUT eligibility."""
from contextlib import asynccontextmanager
from typing import Literal

from core import http_client
from tools import catalog_connections as connections

# Only named, persistent definitions with declared New and Load. No actor or service fields.
NAMES = {
    'Factories': 'FactoryMaint', 'Resources': 'ResourceMaint', 'Sites': 'SiteMaint',
    'SPCQueries': 'SPCQueryMaint', 'isImages': 'isImageMaint', 'SummaryTableDefs': 'SummaryTableDefMaint',
    'OperatorLogs': 'OperatorLogMaint', 'ShopFloorSettingses': 'ShopFloorSettingsMaint',
    'SPCConnections': 'SPCConnectionMaint', 'AIServers': 'AIServerMaint',
    'FTPTransports': 'FTPTransportMaint', 'MSMQTransports': 'MSMQTransportMaint',
    'SMTPTransports': 'SMTPTransportMaint', 'WebServiceTransports': 'WebServiceTransportMaint',
    'SignalRConfigurations': 'SignalRConfigurationMaint', 'TargetSystems': 'TargetSystemMaint',
    'EmployeeGroups': 'EmployeeGroupMaint', 'ESigMeanings': 'ESigMeaningMaint',
    'ESigRequirements': 'ESigRequirementMaint', 'ESigRoleGroups': 'ESigRoleGroupMaint',
    'ModelingESigReqs': 'ModelingESigReqMaint', 'SetupAccesses': 'SetupAccessMaint',
    'ExternalPermissions': 'ExternalPermissionMaint', 'V4_SystemSecurityGroups': 'V4_SystemSecurityGroupMaint',
}
ROUTES = {e: (n, 'RevisionedObjectRef' if e == 'isImages' else 'NamedObjectRef') for e, n in NAMES.items()}
BY_SERVICE = {n: e for e, n in NAMES.items()}
TEXT = frozenset({'Factories', 'Resources', 'isImages'})
PACKAGE = TEXT | {'Sites', 'SPCQueries', 'SummaryTableDefs'}
PROFILE = frozenset({'OperatorLogs', 'ModelingESigReqs', 'ExternalPermissions', 'V4_SystemSecurityGroups'})
PUT = PACKAGE | PROFILE
EventEntity = Literal[tuple(NAMES)]
PutEntity = Literal[tuple(sorted(PUT))]
Service = Literal[tuple(BY_SERVICE)]

# Preserve prior workflows for non-persistent bases, child records, sessions and security services.
BLOCKED = {
    **dict.fromkeys((
        'ApplicationMaint', 'BillMaint', 'DataCollectionDefMaint', 'DataTransportMaint', 'JobControlMaint',
        'MaintenanceReqMaint', 'NamedDataObjectMaint', 'ObjectGroupMaint', 'ProcessListMaint',
        'ProcessObjectTemplateMaint', 'ProductionProcessMaint', 'RevisionedObjectMaint',
        'UIProviderComponentMaint', 'UserCodeMaint', 'UserCodeWithWMMaint', 'Maintenance',
    ), 'base_or_abstract'),
    **dict.fromkeys((
        'AssignedMaintReqMaint', 'ResourceMaintReqMaint', 'MaintClassMaintReqMaint', 'EmployeeRoleMaint',
        'TrainingRecordMaint', 'DelegationTaskMaint', 'WIPMsgMaint', 'UIPersonalizationMaint',
        'SubentityMaintenance', 'MfgCalendarUpdateCalShiftMaint',
    ), 'parent_or_business_context'),
    **dict.fromkeys((
        'V4_InstanceSecurity', 'V4_ObjectTypeSecurity', 'V4_Security', 'V4_ServiceSecurity',
        'EmployeeMaint', 'RoleMaint', 'RolePermissionsMaint',
    ), 'security_context'),
    'ProcessTimerMaint': 'target_echo_unverified',
    'SPCControlMaint': 'persistent_identity_unverified',
    'SetSessionFilterTagMaint': 'session_target_unverified',
}


@asynccontextmanager
async def channel(entity, enabled):
    """Use the existing trusted Modeling CA for new service calls, including target checks."""
    if not enabled or entity not in ROUTES:
        yield
        return
    async with connections.client() as client:
        token = http_client._request_client.set(client)
        try:
            yield
        finally:
            http_client._request_client.reset(token)
