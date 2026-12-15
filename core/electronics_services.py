"""Reviewed ES-03 execution scope."""
from typing import Literal, get_args

Service = Literal['ES_PanelPCBStart', 'ES_ComponentIssue', 'ES_AutoComponentIssue',
                  'ES_MaterialRequest', 'ES_Move', 'ES_CompleteFAI', 'ES_MultiContainerDefect']
EXECUTABLE = frozenset(get_args(Service))


# Only these fields are usable in a confirmed plan. Other fields remain draft-only.
FIELDS = {
    'ES_PanelPCBStart': 'containerName level owner startReason mfgOrder product workflow qty eS_SerialNumbers',
    'ES_ComponentIssue': 'containers resource processMaterialConsumption',
    'ES_AutoComponentIssue': 'container resource serviceDetails',
    'ES_MaterialRequest': 'resource serviceDetails',
    'ES_Move': 'container resource eS_PerformMove',
    'ES_CompleteFAI': 'container componentInspected',
    'ES_MultiContainerDefect': 'serviceDetails',
}
