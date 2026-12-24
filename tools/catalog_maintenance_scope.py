"""Additional native services. Event eligibility never implies PUT eligibility."""
import json
from pathlib import Path
from contextlib import asynccontextmanager
from typing import Literal

from core import http_client
from tools import catalog_connections as connections

# Only named, persistent definitions with declared New and Load. No actor or service fields.
NAMES = {
    'Factories': 'FactoryMaint', 'Sites': 'SiteMaint',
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
TEXT = frozenset({'Factories', 'isImages'})
PACKAGE = TEXT | {'Sites', 'SPCQueries', 'SummaryTableDefs', 'ShopFloorSettingses'}
PROFILE = frozenset({'OperatorLogs', 'ModelingESigReqs', 'ExternalPermissions', 'V4_SystemSecurityGroups'})
PUT = PACKAGE | PROFILE
# Event-only pairs do not grant native PUT or arbitrary maintenance operations.
SUPPLEMENT_EVENTS = json.loads((Path(__file__).resolve().parents[1]/'core/catalog_supplement_events.json').read_bytes())
SupplementEvent = Literal[tuple(SUPPLEMENT_EVENTS)]
EventEntity = Literal[tuple(NAMES)]
PutEntity = Literal[tuple(sorted(PUT))]

# Explicit service-to-entity mapping. Never infer a service name from user input.
BASES = {
    'ApplicationMaint': 'Applications', 'BillMaint': 'Bills', 'DataCollectionDefMaint': 'DataCollectionDefs',
    'DataTransportMaint': 'DataTransports', 'JobControlMaint': 'JobControls', 'MaintenanceReqMaint': 'MaintenanceReqs',
    'NamedDataObjectMaint': 'NamedDataObjectEntitySubEntities', 'ObjectGroupMaint': 'ObjectGroups',
    'ProcessListMaint': 'ProcessLists', 'ProcessObjectTemplateMaint': 'ProcessObjectTemplates',
    'ProductionProcessMaint': 'ProductionProcesses', 'RevisionedObjectMaint': 'RevisionedObjectEntitySubEntities',
    'UIProviderComponentMaint': 'UIProviderComponents', 'UserCodeMaint': 'UserCodes',
    'UserCodeWithWMMaint': 'UserCodeWithWMs', 'Maintenance': None,
    'ES_NDOsMaint': 'ES_NDOses', 'ES_RDOsMaint': 'ES_RDOses',
}
BASE_DRAFT = frozenset(BASES)
BASE_PUT = frozenset(BASES) - {'DataTransportMaint'}
BaseService = Literal[tuple(BASES)]
BasePutService = Literal[tuple(sorted(BASE_PUT))]

BLOCKED = {
    **dict.fromkeys((
        'WIPMsgMaint', 'SubentityMaintenance',
    ), 'parent_or_business_context'),
    'ResourceMaint': 'dedicated_resource_plan',
    'ProcessTimerMaint': 'target_echo_unverified',
    'SPCControlMaint': 'persistent_identity_unverified',
    'SetSessionFilterTagMaint': 'session_target_unverified',
    'CIOUserQueryMaint': 'shared_user_query_target',
    'ES_DictionaryMaintEx': 'extended_dictionary_service',
}


CONTEXT = frozenset({
    'AssignedMaintReqMaint', 'ResourceMaintReqMaint', 'MaintClassMaintReqMaint', 'EmployeeRoleMaint',
    'TrainingRecordMaint', 'DelegationTaskMaint', 'UIPersonalizationMaint', 'MfgCalendarUpdateCalShiftMaint',
})
SECURITY = frozenset({
    'V4_InstanceSecurity', 'V4_ObjectTypeSecurity', 'V4_Security', 'V4_ServiceSecurity',
    'EmployeeMaint', 'RoleMaint', 'RolePermissionsMaint',
})
SecurityService = Literal[tuple(sorted(SECURITY))]
ContextService = Literal[tuple(sorted(CONTEXT))]
Service = Literal[tuple((*BY_SERVICE, *BLOCKED, *BASES, *sorted(CONTEXT), *sorted(SECURITY)))]


# Service-name-only entry points. Never expose the generic objectChanges branch.
PACKAGE_TARGETS = {
    **{name: BY_SERVICE[name] for name in (
        'AIServerMaint','ESigMeaningMaint','ESigRequirementMaint','ESigRoleGroupMaint',
        'EmployeeGroupMaint','FTPTransportMaint','MSMQTransportMaint','SMTPTransportMaint',
        'SPCConnectionMaint','SetupAccessMaint','SignalRConfigurationMaint','TargetSystemMaint',
        'WebServiceTransportMaint',
    )},
    'EmployeeMaint':'Employees', 'RoleMaint':'Roles',
    'ResourceMaint':'Resources', 'SPCControlMaint':'SPCControls',
    'CIOUserQueryMaint':'UserQueries', 'ES_DictionaryMaintEx':'Dictionaries',
}
PACKAGE_SERVICES = frozenset(PACKAGE_TARGETS) | {'DataTransportMaint'}
ContextPackage = CONTEXT | {'SubentityMaintenance'}
PackageService = Literal[tuple(sorted(PACKAGE_SERVICES | ContextPackage))]
DraftService = Literal[tuple(BLOCKED)]


class ChannelError(ValueError):
    pass


def channel_failure(*, preview=False, certificate=False):
    code = 'certificate_verify_failed' if certificate else 'tls_configuration'
    reason = 'HTTPS 证书验证失败' if certificate else '受信任 HTTPS 通道初始化失败'
    result = dict(stage='tls', submission_state='not_submitted', write_enabled=False, error_code=code,
                  effect_verified=False, error=reason + '。请核对服务证书链与 CAMSTAR_CONNECTION_CA_FILE。')
    if preview:
        result['preflight'] = dict(status='blocked', submission_state='not_submitted', stage='tls')
    return result


@asynccontextmanager
async def channel(entity, enabled):
    """Use the existing trusted Modeling CA for new service calls, including target checks."""
    if not enabled or (entity not in SUPPLEMENT_EVENTS and entity not in ROUTES and entity not in CONTEXT and entity not in BASES
                       and entity not in BLOCKED and entity not in PACKAGE_SERVICES and entity not in SECURITY):
        yield
        return
    try:
        channel_client = connections.client()
    except (OSError, ValueError) as exc:
        raise ChannelError from exc
    async with channel_client as client:
        token = http_client._request_client.set(client)
        try:
            yield
        finally:
            http_client._request_client.reset(token)
