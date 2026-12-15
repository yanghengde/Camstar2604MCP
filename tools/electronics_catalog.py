"""Electronics Suite catalog bindings and restricted maintenance operations."""
from typing import Literal

Restricted = Literal['ES_NDOses', 'ES_RDOses', 'ES_DictionaryMaintEx']
RESTRICTED = {
    'ES_NDOses': 'ES_NDOsMaint',
    'ES_RDOses': 'ES_RDOsMaint',
    'ES_DictionaryMaintEx': 'ES_DictionaryMaintEx',
}
ES02 = {
    'ES_Documents': 'ES_DocumentMaint',
    'ES_Images': 'ES_ImageMaint',
    'ES_Schematics': 'ES_SchematicMaint',
    'ES_CADDocuments': 'ES_CADDocumentMaint',
    'ES_CADPrimaries': 'ES_CADPrimaryMaint',
    'ES_CADLayerses': 'ES_CADLayersMaint',
    'ES_CADInstructionses': 'ES_CADInstructionsMaint',
    'ES_DisplayOptionses': 'ES_DisplayOptionsMaint',
    'ES_ProdClientUIConfigs': 'ES_ProdClientUIConfigMaint',
}
FILES = frozenset(ES02) - {'ES_DisplayOptionses', 'ES_ProdClientUIConfigs'}
Entity = Literal[
    'ES_Documents', 'ES_Images', 'ES_Schematics', 'ES_CADDocuments', 'ES_CADPrimaries',
    'ES_CADLayerses', 'ES_CADInstructionses', 'ES_DisplayOptionses', 'ES_ProdClientUIConfigs',
    'ES_BOMs', 'ES_ProductionBOMs', 'ES_JSONPanels', 'ES_AddressPools',
    'ES_ResourceCategories', 'ES_ToolPlanMatrixs', 'ES_YieldLimitses',
    'ES_MultiContainerDefectMatrixs', 'ES_MfgOrderReassignPlans', 'ES_NPIJobs',
    'ES_CIONPIAdapters', 'ES_OmlConnectorLists', 'ES_Settingses',
]
SERVICES = {
    **ES02,
    'ES_BOMs': 'ES_BOMMaint',
    'ES_ProductionBOMs': 'ES_ProductionBOMMaint',
    'ES_JSONPanels': 'ES_JSONPanelMaint',
    'ES_AddressPools': 'ES_AddressPoolMaint',
    'ES_ResourceCategories': 'ES_ResourceCategoryMaint',
    'ES_ToolPlanMatrixs': 'ES_ToolPlanMatrixMaint',
    'ES_YieldLimitses': 'ES_YieldLimitsMaint',
    'ES_MultiContainerDefectMatrixs': 'ES_MultiContainerDefectMatrixMaint',
    'ES_MfgOrderReassignPlans': 'ES_MfgOrderReassignPlanMaint',
    'ES_NPIJobs': 'ES_NPIJobMaint',
    'ES_CIONPIAdapters': 'ES_CIONPIAdapterMaint',
    'ES_OmlConnectorLists': 'ES_OmlConnectorListMaint',
    'ES_Settingses': 'ES_SettingsMaint',
}
CONNECTORS = {'ES_CIONPIAdapters', 'ES_OmlConnectorLists'}
COLLECTIONS = {
    'ES_ProdClientUIConfigs': ('eS_ProdClientUIConfigDetails',),
    'ES_BOMs': ('materialList', 'eS_MaterialList'),
    'ES_ProductionBOMs': ('materialList', 'eS_MaterialList'),
    'ES_AddressPools': ('eS_PhysicalAddresses',),
    'ES_ToolPlanMatrixs': ('details',),
    'ES_YieldLimitses': ('details',),
    'ES_MultiContainerDefectMatrixs': ('eS_DefectMatrixDetails',),
    'ES_MfgOrderReassignPlans': ('eS_MfgOrderReassignPlanDetails',),
    'ES_NPIJobs': ('eS_BOMs', 'eS_Documents', 'eS_Images', 'eS_PanelCfgExceptions', 'eS_PanelInformation'),
    'ES_CIONPIAdapters': ('cioInboundAdapterFilters', 'cioOutboundAdapterFilters'),
    'ES_OmlConnectorLists': ('eS_OmlConnector',),
}


def sensitive(key):
    return any(word in key.casefold() for word in ('password', 'passwd', 'token', 'credential', 'secret'))


def public(value, *, reject=False):
    if isinstance(value, dict):
        if reject and any(sensitive(k) for k in value):
            raise ValueError('电子套件目录不接收口令或令牌。')
        return {k: public(v, reject=reject) for k, v in value.items() if not sensitive(k)}
    if isinstance(value, list):
        return [public(v, reject=reject) for v in value]
    return value


def check_package(fields):
    actions = {'changePackageToAssign', 'changePackagesToRemove'} & fields.keys()
    if len(actions) != 1 or fields.keys() - actions - {'comments', 'dataVersion'}:
        raise ValueError('原生 PUT 仅接受单个变更包关联或移除，普通修改使用 update_catalog_item。')
    ref = fields.get('changePackageToAssign')
    if 'changePackagesToRemove' in actions:
        refs = fields['changePackagesToRemove']
        ref = refs[0] if isinstance(refs, list) and len(refs) == 1 else None
    if not isinstance(ref, dict) or not all(isinstance(ref.get(k), str) and ref[k].strip()
                                           for k in ('name', 'instanceId')):
        raise ValueError('须指定一个变更包的 name 和 instanceId。')
