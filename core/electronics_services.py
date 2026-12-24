"""Reviewed ES-03 and ES-04 execution scope."""
from typing import Literal, get_args

InitialService = Literal['ES_PanelPCBStart', 'ES_ComponentIssue', 'ES_AutoComponentIssue',
                  'ES_MaterialRequest', 'ES_Move', 'ES_CompleteFAI', 'ES_MultiContainerDefect']
Extension = Literal[
    'ES_MaterialRequestAcknowledge', 'ES_VerifyPanelPCB', 'ES_ComponentReplace',
    'ES_ParentChildIssue', 'ES_DefectNoFaultFound', 'ES_BulkStart', 'ES_BoardToTestIdTxn',
    'ES_MultiBoardToTestIdTxn', 'ES_AddressAssign', 'ES_ConfirmInstructionTxn',
    'ES_MultiContainerChangeQty', 'ES_Moves', 'ES_Suspend', 'ES_Suspends',
    'ES_PassThrough', 'ES_PassThroughs',
]
Service = Literal[InitialService, Extension]
EXTENDED = frozenset(get_args(Extension))
EXECUTABLE = frozenset(get_args(Service))

GUIDANCE = {
    'ES_CompoundTxn': ('仅检查组合草稿。没有核实子事务顺序和回滚语义，不自动拆单。', ()),
    'ES_ContainerTxn': ('按具体容器动作选择交易。', ('ES_Move', 'ES_Suspend', 'ES_PassThrough', 'ES_ComponentReplace')),
    'ES_ResourceTxn': ('按设备业务选择交易。', ('ES_MaterialRequest', 'ES_MaterialRequestAcknowledge')),
}


# Only these fields are usable in a confirmed plan. Other fields remain draft-only.
FIELDS = {
    'ES_MaterialRequestAcknowledge': 'resource serviceDetails',
    'ES_VerifyPanelPCB': 'eS_PanelContainer eS_PCBNumbers eS_PerformMove eS_PerformMoveIn',
    'ES_ComponentReplace': 'container eS_Product serviceDetails',
    'ES_ParentChildIssue': 'container resource eS_ChildIssues eS_ParentIssueActualDetails eS_PerformMove',
    'ES_DefectNoFaultFound': 'container resource serviceDetails',
    'ES_BulkStart': 'mfgOrder product workflow owner startReason uom qty eS_SerialNumbers',
    'ES_BoardToTestIdTxn': 'container resource eS_TestId eS_TestProgram',
    'ES_MultiBoardToTestIdTxn': 'resource serviceDetails',
    'ES_AddressAssign': 'container eS_MACAddressPool eS_MACAddressQty ignoreAlreadyAssigned',
    'ES_ConfirmInstructionTxn': 'containers instructionID product',
    'ES_MultiContainerChangeQty': 'serviceDetails eS_CloseParent',
    'ES_Moves': 'containers resource eS_PerformMove',
    'ES_Suspend': 'container resource',
    'ES_Suspends': 'containers resource',
    'ES_PassThrough': 'container resource',
    'ES_PassThroughs': 'containers resource',
    'ES_PanelPCBStart': 'containerName level owner startReason mfgOrder product workflow qty eS_SerialNumbers',
    'ES_ComponentIssue': 'containers resource processMaterialConsumption',
    'ES_AutoComponentIssue': 'container resource serviceDetails',
    'ES_MaterialRequest': 'resource serviceDetails',
    'ES_Move': 'container resource eS_PerformMove',
    'ES_CompleteFAI': 'container componentInspected',
    'ES_MultiContainerDefect': 'serviceDetails',
}

InventoryService = Literal['ContainerFeeder', 'isTransferInventory', 'isRemoveInventory',
                  'isLoadMaterialQueue', 'isUnloadMaterialQueue']
INVENTORY = frozenset(get_args(InventoryService))
INVENTORY_FIELDS = {
    'ContainerFeeder': 'container newFeeder',
    'isTransferInventory': 'isContainer isInventoryLocation isToInventoryLocation',
    'isRemoveInventory': 'isContainer isInventoryLocation',
    'isLoadMaterialQueue': 'isContainer isMaterialQueue',
    'isUnloadMaterialQueue': 'isContainer isMaterialQueue',
}

# Scheduling addresses a scheduled row, material requests address a queue (not ES resource orders).
OperationsService = Literal['FeederContainer', 'isAssignUnassignLocation', 'isOrderStatusChange',
                            'isDefect', 'isDefectUpdate', 'isDefectDelete', 'ProductConversion',
                            'isLoadUnloadCarrier', 'ResourceComponentSetup',
                            'isMaterialReqUpdateStatus', 'isOrderLineAssignment', 'isDefectReopen',
                            'isOrderChangeComments', 'isOrderChangeSequence', 'isMaterialRequest',
                            'isMaterialReqAcknowledge_v2', 'isDefectRepair']
OPERATIONS = frozenset(get_args(OperationsService))
OPERATIONS_FIELDS = {
    'FeederContainer': 'resource currentContainer',
    'isAssignUnassignLocation': 'container',
    'isOrderStatusChange': 'isSelectedOrder resourceStatusCode',
    'isDefect': 'container serviceDetails',
    'isDefectUpdate': 'container serviceDetails isTransactionType',
    'isDefectDelete': 'container serviceDetails',
    'ProductConversion': 'container productConversionPlan toProduct skipMove',
    'isLoadUnloadCarrier': 'isCarrier isCarrierLoadType',
    'ResourceComponentSetup': 'resource allowPartialSetup isUnload eS_ValidateOnly serviceDetails',
    'isMaterialReqUpdateStatus': 'isMaterialRequestStatusName isMaterialRequestState',
    'isOrderLineAssignment': 'isSelectedScheduledOrder lineAssignment',
    'isDefectReopen': 'container serviceDetails',
    'isOrderChangeComments': 'isSelectedScheduledOrder isComments isClearComments',
    'isOrderChangeSequence': 'serviceDetails',
    'isMaterialRequest': 'isMaterialQueue serviceDetails',
    'isMaterialReqAcknowledge_v2': 'isMaterialQueue serviceDetails',
    'isDefectRepair': 'container serviceDetails',
}
