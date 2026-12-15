"""Shopfloor Swagger inventory. Anonymous GET only, no business API calls."""
import asyncio
import csv
import hashlib
import json
from pathlib import Path
import re
import sys
from collections import Counter

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
DOCS = ROOT / 'docs'
CACHE = ROOT / 'tmp/shopfloor-review.json'


def parse(raw):
    doc = json.loads(raw)
    ops = []
    for path, methods in doc['paths'].items():
        if not re.fullmatch(r'/api/[\w.$/(){}-]+', path):
            raise ValueError('invalid path')
        for method, op in methods.items():
            if method not in {'post','get','put','patch','delete','head','options','trace'}:
                continue
            schema = op.get('requestBody', {}).get('content', {}).get('application/json', {}).get('schema', {})
            model = schema.get('$ref', '').split('/')[-1]
            if model and not re.fullmatch(r'[\w.-]+', model):
                raise ValueError('invalid model')
            ops.append([method.upper(), path, model])
    return dict(sha256=hashlib.sha256(raw).hexdigest(), operations=sorted(ops))


async def collect(verify=True):
    from config import CAMSTAR_SHOPFLOOR_BASE_URL, CAMSTAR_TRUST_ENV
    limit = asyncio.Semaphore(4)
    async with httpx.AsyncClient(base_url=CAMSTAR_SHOPFLOOR_BASE_URL.rstrip('/')+'/',
                                 trust_env=CAMSTAR_TRUST_ENV, verify=verify, timeout=30) as client:
        index = await client.get('swagger/index.html')
        index.raise_for_status()
        config = re.search(r"var configObject = JSON.parse\('(.*?)'\);", index.text)
        groups = sorted(item['name'] for item in json.loads(config[1])['urls'])
        if not groups or len(set(groups)) != len(groups) or not all(re.fullmatch(r'[A-Za-z_]\w*', g) for g in groups):
            raise ValueError('invalid index')

        async def fetch(g):
            async with limit:
                try:
                    r = await client.get(f'swagger/{g}/swagger.json')
                    if r.status_code != 200:
                        return dict(error=str(r.status_code))
                    return parse(r.content)
                except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError) as exc:
                    return dict(error=type(exc).__name__)

        results = dict(zip(groups, await asyncio.gather(*(fetch(g) for g in groups))))
        CACHE.parent.mkdir(exist_ok=True)
        CACHE.write_text(json.dumps(results, indent=2), encoding='utf8')
        print(len(results), Counter(x.get('error','ok') for x in results.values()))


# Manually traced service -> public entry chain. An inventory, not an execution allowlist.
DIRECT = {
    'ExecuteTask':'execute_container_task', 'ExecuteChecklist':'execute_checklist',
    'ComponentDefect':'component_defect',
    'Start':'container_start', 'MoveStd':'container_move', 'MoveIn':'container_move_in',
    'MoveOut':'container_move_out', 'Hold':'hold_container', 'Release':'release_container',
    'ChangeQty':'change_container_quantity', 'ContainerDefect':'container_defect', 'Rework':'rework',
    'CollectData':'preview_container_data_collection collect_container_data',
    'ExecuteMfgOrdertask':'prepare_mfgorder_task_result execute_mfgorder_task_result',
    'ComponentIssue':'prepare_component_issue issue_components',
    'ComponentDistribute':'preview_component_distribution issue_components',
    'ComponentRemove':'prepare_component_correction issue_components',
    'ComponentReplace':'prepare_component_correction issue_components',
}
EVENT_EXTENSIONS = ('UpdateEventFailureActions','UpdateEventFailureCauses','UpdateEventFailures',
                    'UpdateEventDispositions','UpdateEventLots','UpdateEventCrossRefs')
LIFECYCLE = ('ChangeCategory','ChangeProcess','ResolveCAR','RecordDecisionTree','CreateRegulatoryReport')
QUALITY = {
    **{g:'quality_lifecycle_action' for g in LIFECYCLE},
    **{g:'quality_event_extension' for g in EVENT_EXTENSIONS},
    'PrintPELabels':'production_event_labels','HoldManagementTxn':'object_hold',
    'PrintNCRLabel':'nonconformance_report','ReprintNCRLabel':'nonconformance_report',
    'NCRCreate':'nonconformance_report', 'NCRUpdate':'nonconformance_report', 'NCRClose':'nonconformance_report',
    'NCRCloseQuality':'quality_ncr_closure', 'NCREscalate':'ncr_escalation',
    'CreateCAPA':'capa', 'UpdateCAPA':'capa', 'CloseQualityObject':'quality_event_closure',
    'CollectSamplingData':'container_inspection', 'CreateProductionEvent':'inspection_quality_event',
    'CreateSamplingLot':'sampling_lot_create', 'CollectLotSamplingData':'lot_inspection',
    'ExecuteSamplingLot':'sampling_lot_completion', 'UpdateSamplingLot':'sampling_lot_update',
    'CurrentSamplingStatusUpdate':'current_sampling_status_update', 'AddSPCAnnotation':'spc_annotation',
    'RecordSPCViolation':'spc_violation', 'TriageQualityObject':'quality_event_triage',
    'UpdateEvent':'quality_event_update', 'OpenQualityObject':'quality_event_open',
    'ChangeOwner':'quality_event_reassignment', 'CreateEvent':'quality_event_creation',
    'RouteApprovalSheet':'quality_approval_action', 'CancelApprovalSheet':'quality_approval_action',
    'SignApproval':'quality_approval_decision', 'AssignApprovalSheet':'quality_approval_assignment',
    'AssignChecklistToEvent':'quality_event_checklist_assignment', 'DeleteQualityObject':'quality_event_draft_deletion',
    'DelegateTask':'quality_approval_delegation', 'DelegateTasks':'quality_approval_delegation_batch',
    'UpdateEventData':'quality_event_data_update', 'UpdateEventLogs':'quality_event_log_append',
}
RESOURCE = {'HVResourceSetup':'hv_setup','MaintClassActivation':'class_activation','ResourceSetup':'setup', 'ResourceSetupTransition':'setup', 'ResourceActivation':'activation',
            'CompleteMaintenance':'maintenance_completion', 'ResourceThruput':'throughput',
            'CollectResourceData':'collection'}
ACTIVITIES = {'ActivityNext':'next','ActivitySetStatus':'set_pending','ActivityStart':'start','ActivityEndProcessing':'end_processing','ActivityComplete':'complete'}
PART_LIFECYCLE = {'PartCreate':'create','PartSetup':'setup','PartScrap':'scrap'}
FULFILMENT = {'PartRequestIssue':'issue','PartRequestComplete':'complete'}
PARTS = {'PartRequest':'create', 'PartRequestAcknowledge':'acknowledge', 'PartRequestAssign':'assign',
         'PartRequestUpdate':'update', 'PartRequestCancel':'cancel','PartRequestCancelAcknowledge':'cancel_acknowledge'}
JOBS = {'JobProgress':'progress', 'JobCancel':'cancel', 'JobCreate':'create', 'JobAssign':'assign', 'JobAcknowledge':'acknowledge',
        'JobClockOn':'clock_on', 'JobClockOff':'clock_off', 'JobComplete':'complete'}
AUX = {'ContainerMaint':'update_comments','XShareAttachDocument':'attach_xshare','Open':'reopen','ContainerRename':'rename','ContainerAttrMaint':'update_attribute',
       'Ship':'ship', 'PrintContainerLabel':'print_label', 'ReprintContainerLabel':'reprint_label',
       'StopTimer':'stop_timer', 'PauseTaskTimer':'pause_task_timer', 'AttachDocument':'attach_document',
       'DetachDocument':'detach_document'}
PROCESS_OBJECTS = {a.title()+'ProcessObject':a for a in ('open','designate','route','complete','void')}
PROCESS_OBJECTS.update(DocAttachmentsTxn='update_attachment',CollectDataPoints='collect_points',EndCollaboration='end_collaboration',Assignment='reassign',ReorderProcessObject='reorder',CompleteActivity='submit_activity',CompleteActivityInvestigation='investigate',
                       CompleteActivityDisposition='disposition',ReprocessActivity='reprocess')
PACKAGE_MAINTENANCE = {'StartChangePkg':'create','UpdateChangePkg':'update','AssignChangePkgContent':'add_batch',
                       'AssignSingleCPContent':'add','DetachSingleCPContent':'detach'}
PACKAGE_DEPLOYMENT = {'TrackTargetDeployment':'reprocess','DeployChangePkg':'deploy','ActivateChangePkg':'activate'}
PACKAGE_APPROVAL = {'RouteApproval':'route','CancelApproval':'cancel'}
PACKAGE_BATCH = {'OpenCPStatuses':'reopen','CloseCPStatuses':'close','VoidCPStatuses':'void'}
PACKAGE_STATUS = {'OpenCPStatus':'reopen','CloseCPStatus':'close','VoidCPStatus':'void'}
RECIPES = {'ExecuteRecipeTask':'instruction','RecipeDispense':'dispense'}
PRIMARY = {
    'HistoryViewTxn':'update_catalog_item',
    'DBAssociate':'prepare_container_association execute_container_association',
    'DBClose':'prepare_production_station_transition execute_production_station_transition',
    'DBDisassociate':'prepare_container_disassociation execute_container_disassociation',
    'DBRPTControlLimitsUpdate':'prepare_rpt_control_limits_update execute_resource_change',
    'DBRenameContainers':'prepare_container_batch execute_production_station_transition',
    'DBStart':'prepare_container_start_extension execute_production_station_transition',
    'DBStartSimple':'prepare_container_start_extension execute_production_station_transition',
    **{g:'prepare_recipe_execution execute_production_station_transition' for g in RECIPES},
    **{g:'prepare_change_package execute_resource_change' for g in PACKAGE_MAINTENANCE},
    **{g:'prepare_change_package_deployment execute_resource_change' for g in PACKAGE_DEPLOYMENT},
    **{g:'prepare_change_package_approval execute_resource_change' for g in PACKAGE_APPROVAL},
    **{g:'prepare_change_package_status_batch execute_resource_change' for g in PACKAGE_BATCH},
    **{g:'prepare_change_package_status execute_resource_change' for g in PACKAGE_STATUS},
    **{g:'prepare_quality_lifecycle_action execute_quality_transaction' for g in ('PrintQualityObjectLabel','ReprintQualityObjectLabel','PrintPELabel','ReprintLabel')},
    'CompleteRiskAssessment':'prepare_quality_lifecycle_action execute_quality_transaction',
    **{g:'prepare_quality_process_object execute_quality_transaction' for g in PROCESS_OBJECTS},
    **{g:'prepare_container_relocation execute_production_station_transition' for g in ('Transfer','TransferRework','InventoryTransfer')},
    'Serialize':'prepare_container_serialization execute_production_station_transition',
    **{g:'prepare_component_issue issue_components' for g in ('BatchDispense','ComponentIssueR2')},
    **{g:'prepare_inventory_empty execute_production_station_transition' for g in ('EmptyCarrier','EmptyMaterialContainer')},
    **{g:'prepare_hv_component execute_production_station_transition' for g in ('HVComponentIssue','HVComponentRemove')},
    'AssignChecklist':'prepare_activity_checklist execute_resource_change',
    **{g:'prepare_business_process_move execute_resource_change' for g in ('BPMoveStd','BPMoveNonStd','MoveStdChangePkg','MoveNonStdChangePkg')},
    'Export':'prepare_model_transfer execute_resource_change','Import':'prepare_model_transfer execute_resource_change',
    'BroadcastMessageTxn':'prepare_signalr_broadcast execute_resource_change',
    'RPTControlLimitsUpdate':'prepare_rpt_control_limits_update execute_resource_change',
    'MfgOperation':'prepare_mfg_operation_comment execute_resource_change',
    'RecordLogEntry':'prepare_resource_log_entry execute_resource_change',
    'RenameContainers':'prepare_container_batch execute_production_station_transition',
    **{g:'prepare_production_activity execute_production_station_transition' for g in ACTIVITIES},
    **{g:'prepare_container_batch execute_production_station_transition' for g in ('Holds','Releases','Closes','Opens','Ships','MoveNonStds')},
    **{g:'prepare_container_start_extension execute_production_station_transition' for g in ('GroupStart','UnitStart','MaterialContainerStart')},
    **{g:'prepare_container_serialization execute_production_station_transition' for g in ('SerializePrimaryQty','SerializeSecondaryQty')},
    'Slitting':'prepare_container_slitting execute_production_station_transition',
    'Defect':'prepare_production_reject execute_production_reject',
    'BatchStart':'prepare_batch_start execute_production_station_transition',
    **DIRECT,
    **{g:'prepare_part_lifecycle execute_resource_change' for g in PART_LIFECYCLE},
    **{g:'prepare_resource_part_request execute_resource_change' for g in PARTS | FULFILMENT},
    **{g:'prepare_resource_repair execute_resource_change' for g in JOBS},
    **{g:f'prepare_{suffix} execute_quality_transaction' for g,suffix in QUALITY.items()},
    **{g:f'prepare_resource_{suffix} execute_resource_change' for g,suffix in RESOURCE.items()},
    **{g:'prepare_container_auxiliary_action execute_production_station_transition' for g in AUX},
    **{g:'prepare_production_station_transition execute_production_station_transition' for g in ('Close','MoveNonStd')},
    **{g:'prepare_container_throughput execute_container_throughput' for g in ('Thruput','MoveWithThruput')},
    **{g:f'prepare_container_{s} execute_container_{s}' for g,s in
       [('Combine','combination'), ('Split','split'), ('Associate','association'), ('Disassociate','disassociation')]},
}
NOTES = {
    'HistoryViewTxn':'entity=HistoryViews, history_view_path=HistoryViewTxn',
    'DBAssociate':'engine=hpe_exclusive',
    'DBClose':'engine=hpe_exclusive',
    'DBDisassociate':'engine=hpe_exclusive',
    'DBRPTControlLimitsUpdate':'engine=hpe_exclusive',
    'DBRenameContainers':'engine=hpe_exclusive',
    'DBStart':'engine=hpe_exclusive',
    'DBStartSimple':'engine=hpe_simple_exclusive',
    **{g:'action='+a for g,a in (PACKAGE_DEPLOYMENT | PACKAGE_APPROVAL | PACKAGE_STATUS | PACKAGE_BATCH | PACKAGE_MAINTENANCE).items()},
    'PrintPELabels':'2-8 events','HoldManagementTxn':'mfg_order/product hold,release',
    'ReprintLabel':'action=reprint_production_label','PrintPELabel':'action=print_production_label','PrintNCRLabel':'action=print_label','ReprintNCRLabel':'action=reprint_label',
    'PrintQualityObjectLabel':'action=print_label','ReprintQualityObjectLabel':'action=reprint_label',
    'Export':'action=export','Import':'action=import','BroadcastMessageTxn':'configured group only',
    'RPTControlLimitsUpdate':'monthly single existing limit',
    'MfgOperation':'append only',
    'CompleteRiskAssessment':'action=risk',
    **{g:'action='+a for g,a in PROCESS_OBJECTS.items()},
    'Transfer':'action=transfer','TransferRework':'action=transfer_rework','InventoryTransfer':'action=inventory_transfer',
    **{g:'action='+a for g,a in JOBS.items()},
    'MoveStdChangePkg':'action=package_standard','MoveNonStdChangePkg':'action=package_nonstandard',
    'BPMoveStd':'action=standard','BPMoveNonStd':'action=nonstandard',
    'RenameContainers':'action=rename',
    **{g:'action='+a for g,a in (ACTIVITIES | RECIPES).items()},
    **{g:'action='+a for g,a in (PARTS | FULFILMENT | PART_LIFECYCLE).items()},
    **{g:'action='+a for g,a in AUX.items()},
    'ComponentDistribute':'prepare_plan=true', 'ComponentRemove':'action=remove', 'ComponentReplace':'action=replace',
    'Close':'action=close', 'MoveNonStd':'action=nonstandard_move', 'ResourceSetup':'transition=false',
    'ResourceSetupTransition':'transition=true','NCRCreate':'action=create','NCRUpdate':'action=update',
    'NCRClose':'action=close','CreateCAPA':'action=create','UpdateCAPA':'action=update',
    'RouteApprovalSheet':'action=route','CancelApprovalSheet':'action=cancel',
    'Thruput':'service=Thruput','MoveWithThruput':'service=MoveWithThruput',
}
ADVANCED_KEYED = {
    'ExportImportController':('prepare_export_import_control execute_resource_change',
                              'Execute / StopProcess, ResumeProcess, RestartProcess'),
}
EVENTS = {
    'Export':('prepare_model_transfer','Load'),'Import':('prepare_model_transfer','GetImportContents, Load'),
    'BroadcastMessageTxn':('prepare_signalr_broadcast','Load'),
    'RemoteStart':('get_remote_start_context','Load'),'InlineSPCTxn':('get_inline_spc_context','Load'),
    **{g:('get_transaction_reversal_context','GetLastTxnHistory') for g in ('ContainerTxnRev','ResourceTxnRev')},
    'ExportImportController':('prepare_export_import_control','Load'),
    'ActivateChangePkg':('prepare_change_package_deployment','Load'),
    **{g:('prepare_change_package_approval','Load') for g in PACKAGE_APPROVAL},
    'CompleteRiskAssessment':('prepare_quality_lifecycle_action','Load'),
    **{g:('get_quality_process_object_context','Load') for g in [*PROCESS_OBJECTS,'ModifyProcessObject']},
    **{g:('prepare_quality_lifecycle_action','Load') for g in LIFECYCLE},
    **{g:('get_quality_event_extension_context','Load') for g in EVENT_EXTENSIONS},
    'ContainerAttrMaint':('prepare_container_auxiliary_action','GetAttributes, action=update_attribute'),
    'UpdateEventDetails':('get_quality_event_update_context','Load, purpose=verify_pending_details'),
    'UpdateEventChecklist':('get_quality_event_closure_context','Load, load_event_checklist=true'),
    'UpdateEvent':('get_quality_event_update_context','Load'),
    'UpdateEventLogs':('get_quality_event_log_context','Load'),
    'UpdateEventData':('get_quality_event_data_context','Load'),
    'NCRUpdate':('get_nonconformance_report','LoadESigDetails, include_native_signature_context=true'),
    'UpdateCAPA':('prepare_capa_approval_revision','Load'),
    'SignApproval':('prepare_quality_approval_decision','LoadESigDetails'),
    'ExecuteSamplingLot':('prepare_sampling_lot_scrap','Load'),
}
CONTEXT_SELECTIONS = json.loads((DOCS/'shopfloor-p6-40-selections.json').read_bytes())
SELECTION = {**dict.fromkeys(CONTEXT_SELECTIONS,'get_shopfloor_transaction_context'),
             'AssignPermissions':'get_page_role_permissions',
             'SignatureApproval':'get_change_package_context','PLMApprovePackage':'get_change_package_context',
             **dict.fromkeys(('QualityTxn','SamplingLotTxn','NCRTxn','UpdateEventDetails','UpdateEventChecklist'),'get_quality_transaction_candidates'),
             'ResolveCAR':'prepare_quality_lifecycle_action','Defect':'prepare_production_reject','Start':'request_container_start_selection_values',
             'ComponentIssue':'get_component_issue_difference_reasons',
             'CloseQualityObject':'get_quality_closure_options'}
KINDS = {('POST',''):'主事务', ('POST','/PerformEvent'):'普通事件',
         ('POST','/AdvancedPerformEvent'):'高级事件', ('POST','/{key}/AdvancedPerformEvent'):'带键高级事件',
         ('POST','/RequestSelectionValues'):'候选值', ('POST','/Download'):'附件下载',
         ('PUT','/{key}'):'带键更新'}


def rows_for(group, record):
    prefix = '/api/' + group
    seen = {}
    for method, path, model in record['operations']:
        normalized = path.replace('({key})','/{key}')
        if not normalized.startswith(prefix):
            raise ValueError(path)
        kind = KINDS[method, normalized[len(prefix):]]
        key = method, normalized
        if key in seen:
            if seen[key][0] != model or path in seen[key][1]:
                raise ValueError(path)
            seen[key][1].append(path)
        else:
            seen[key] = model, [path], kind
    for (method,path), (model,variants,kind) in sorted(seen.items()):
        tools, note = '', ''
        if kind == '主事务':
            tools, note = PRIMARY.get(group,''), NOTES.get(group,'')
        elif kind == '普通事件':
            tools, note = EVENTS.get(group, ('',''))
        elif kind == '带键高级事件':
            tools, note = ADVANCED_KEYED.get(group, ('',''))
        elif kind == '候选值':
            tools = SELECTION.get(group,'')
            if group in CONTEXT_SELECTIONS:
                note = CONTEXT_SELECTIONS[group][0] + ', include_candidates=true'
        if tools and (path not in variants or not model):
            raise ValueError(path)
        status = ('主事务已接入' if kind == '主事务' else '限定调用') if tools else '未发现封装'
        yield [group,kind,method+' '+path,status,tools,note,model,' '.join(variants),record['sha256']]


def report(data, registry):
    if not data or any(not r.get('operations') for r in data.values()):
        raise ValueError('Incomplete Swagger inventory')
    rows = [row for g,r in sorted(data.items()) for row in rows_for(g,r)]
    if {r[0] for r in rows if r[1]=='主事务'} != data.keys() or (PRIMARY.keys() | ADVANCED_KEYED.keys() | EVENTS.keys() | SELECTION.keys()) - data.keys():
        raise ValueError('Service list changed')
    for row in rows:
        for tool in row[4].split():
            schema = registry[tool]
            if '=' in row[5] and tool == row[4].split()[0]:
                field, value = row[5].split(', ')[-1].split('=')
                param = schema['properties'][field]
                if 'enum' in param and value not in param['enum']:
                    raise ValueError(row)
    return rows


def review_area(g):
    if g.startswith(('Job','Part','Maint','Resource','HVResource')):
        return '设备与维修'
    if 'ProcessObject' in g or g.startswith(('Activity','Complete','Execute','BP','BusinessProcess','Recipe','AssignChecklist','ReprocessActivity')):
        return '作业与流程'
    if g.startswith(('UpdateEvent','ChangeCategory','ChangeProcess','Quality','NCR','ResolveCAR','CreateRegulatory','Defect','SamplingLot','RecordDecision')):
        return '质量与事件'
    if 'SPC' in g or 'ControlLimits' in g:
        return 'SPC'
    if 'Approval' in g or 'Permission' in g:
        return '审批与权限'
    if 'ChangePkg' in g or 'ChangeMgt' in g or 'CP' in g or 'Deploy' in g or 'Package' in g:
        return '变更管理'
    if 'Label' in g or 'Document' in g or 'Attachments' in g:
        return '打印与文档'
    if g.startswith(('Component','HVComponent','Inventory','Empty','BatchDispense')):
        return '物料与库存'
    if any(s in g for s in ('Container','Start','Move','Transfer','Hold','Release','Serialize','Ship','Open','Close','Slitting','Receive','Associate','Disassociate')):
        return '容器与生产'
    return '其他或需辨明语义'


async def main():
    from agent.llm_client import register_tools
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument('--refresh',action='store_true')
    parser.add_argument('--anonymous-unverified',action='store_true')
    args = parser.parse_args()
    if args.refresh:
        await collect(not args.anonymous_unverified)
    data = json.loads(CACHE.read_text(encoding='utf8'))
    registry = {t['function']['name']:t['function']['parameters'] for t in await register_tools()}
    rows = report(data, registry)
    from tools import get_tool_func
    for row in rows:
        for tool in row[4].split():
            if not callable(get_tool_func(tool)):
                print('Check Agent callable:', tool)
                row[5] = (row[5] + ' Agent 函数查找异常，MCP 已注册').strip()
    with (DOCS/'shopfloor-primary-gaps.csv').open('w',encoding='utf-8-sig',newline='') as f:
        writer = csv.writer(f,lineterminator='\n')
        writer.writerow(['初筛领域','分组','主事务','请求模型','Swagger 相对路径'])
        writer.writerows(sorted([review_area(g),g,op,model,f'/swagger/{g}/swagger.json']
                                for g,kind,op,status,tools,note,model,paths,digest in rows
                                if kind == '主事务' and not tools))
    with (DOCS/'shopfloor-operations-review.csv').open('w',encoding='utf-8-sig',newline='') as f:
        writer = csv.writer(f,lineterminator='\n')
        writer.writerow(['分组','类别','归一化操作','状态','代表入口及执行链','参数或固定事件','请求模型','原始路径','Swagger SHA256'])
        writer.writerows(rows)
    print(len(registry),len(data),sum(len(r['operations']) for r in data.values()),len(rows))
    print(Counter(r[3] for r in rows))
    print(' '.join(sorted(data.keys()-PRIMARY.keys())))


if __name__ == '__main__':
    asyncio.run(main())
