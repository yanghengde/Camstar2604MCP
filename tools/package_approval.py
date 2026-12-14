"""Change-package approval only. RouteApproval.PreValidate can clear approvals."""
import re

from core.modeling_payload import normalize_modeling_payload
from core.signature_channel import verified_channel
from tools import business_execution as bp, resource_operations as r
from tools import quality_approval_authorization as auth, quality_approvals as sheets
from tools.component_corrections import native_contract
from tools.quality_event_update import parse_reply
from tools.quality_plans import wire_matches
from tools.quality import literal

SERVICES = {'route':('RouteApproval',8567,0,10),'cancel':('CancelApproval',8566,10,0)}


async def sheet_for(oid):
    items = await sheets.sheets_for(r.identifier(oid))
    if len(items)!=1:
        raise ValueError('变更包须有且仅有一张直接审批表，不自动建表。')
    return items[0]


def validate_sheet(a,sheet):
    route = a['action']=='route'
    if (sheet['ApprovalSheetId']!=r.identifier(a['approval_sheet_id'])
            or sheet['Status']!=SERVICES[a['action']][2] or sheet['IsFrozen']
            or not sheet['ApprovalRequired'] or not sheet['decision_list'] or sheet['decision_list']['IsFrozen']
            or not sheet['allowed_decisions'] or any(d['IsFrozen'] for d in sheet['allowed_decisions'])
            or not 1<=len(sheet['entries'])<=20):
        raise ValueError('审批表、状态、决策列表或条目不符合要求。')
    cycle = sheet['LastApprovalCycleGMT']
    if route:
        if cycle or sheet['LastApprovalCycle'] or a['approval_cycle_gmt'] is not None:
            raise ValueError('仅允许无历史周期的首次路由。')
    elif not cycle or cycle!=a['approval_cycle_gmt']:
        raise ValueError('撤销须明确匹配当前审批周期。')
    for e in sheet['entries']:
        if (e['IsFrozen'] or e['SheetLevel']<1 or e['Status'] not in ((0,) if route else (0,10))
                or not e['ApproverId'] or not e['ApproverRoleId'] or e['SubstituteOption']!=1
                or e['AssignedApproverId'] not in (None,e['ApproverId']) or e['DecisionType'] not in (0,'0')
                or any(e[k] for k in ('ApprovalDecisionId','ApprovedById','LastDecisionId','LastCompletedOnGMT',
                                      'Comments','DelegationTaskId'))):
            raise ValueError('仅支持无决策、未委托的具名审批条目。')
    if not route and not any(e['Status']==10 for e in sheet['entries']):
        raise ValueError('未找到正在路由的审批条目。')


async def target_for(oid):
    target = await bp.one("SELECT TOP 2 t.ChangePackageTargetId,t.ParentId,t.TargetSystemId,t.TargetSystemName,"
        "t.ChangeCount,s.TargetSystemName AS SystemName,s.ChangeCount AS SystemVersion,s.IsFrozen "
        "FROM ChangePackageTarget t JOIN TargetSystem s ON s.TargetSystemId=t.TargetSystemId "
        f"WHERE t.ParentId='{r.identifier(oid)}'")
    r.identifier(target['ChangePackageTargetId'])
    r.identifier(target['TargetSystemId'])
    bp.reject_flags(target,'IsFrozen')
    if target['ParentId']!=oid or not target['SystemName'] or target['TargetSystemName']!=target['SystemName']:
        raise ValueError('变更包目标系统不明确。')
    return target


async def participants(sheet,step,owner):
    # No organization can be inferred from a package. Only accept direct global assignments.
    spec = r.identifier(step['SpecId'])
    allowed = await r.query_rows("SELECT TOP 51 AllowableRolesId FROM ChangeMgtSpecAllowableRoles "
                                 f"WHERE BusinessProcessSpecId='{spec}' ORDER BY Sequence")
    if len(allowed)>50:
        raise ValueError('审批步骤角色过多，不能以不完整清单判断。')
    roles = {r.identifier(v['AllowableRolesId']) for v in allowed}
    pairs = {(r.identifier(e['ApproverId']),r.identifier(e['ApproverRoleId'])) for e in sheet['entries']}
    if roles:
        owner_roles = await r.query_rows("SELECT TOP 101 RoleId FROM EmployeeRole WHERE EmployeeId="
            f"'{r.identifier(owner)}' AND OrganizationId IS NULL AND IsFrozen=0 ORDER BY RoleId")
        eligible = roles.intersection(r.identifier(v['RoleId']) for v in owner_roles)
        if len(owner_roles)>100 or not eligible:
            raise ValueError('包责任人缺少步骤允许的直接角色。')
        pairs.update((owner,role) for role in eligible)
    assignments = []
    for employee,role in sorted(pairs):
        row = await bp.one("SELECT TOP 2 a.EmployeeRoleId,a.EmployeeId,a.RoleId,a.ChangeCount,a.IsFrozen,"
            "e.EmployeeName,e.ChangeCount AS EmployeeVersion,e.IsFrozen AS EmployeeFrozen,"
            "d.RoleName,d.ChangeCount AS RoleVersion,d.IsFrozen AS RoleFrozen FROM EmployeeRole a "
            "JOIN Employee e ON e.EmployeeId=a.EmployeeId JOIN RoleDef d ON d.RoleId=a.RoleId "
            f"WHERE a.EmployeeId='{employee}' AND a.RoleId='{role}' AND a.OrganizationId IS NULL")
        bp.reject_flags(row,'IsFrozen','EmployeeFrozen','RoleFrozen')
        r.identifier(row['EmployeeRoleId'])
        if row['EmployeeId']!=employee or row['RoleId']!=role:
            raise ValueError('审批人员角色归属错误。')
        assignments.append(row)
    return dict(allowable_roles=sorted(roles),assignments=assignments)


async def source(a):
    row = await bp.package(a,allow_content=True,approval=True)
    oid,wid = row['ChangePackageId'],row['WorkflowId']
    if bp.number(row['Status'])!=1 or row['WorkflowStepId']!=r.identifier(a['step_id']):
        raise ValueError('原包不处于打开状态或步骤已变化。')
    meta = await bp.one("SELECT TOP 2 ChangePackageId,CDOTypeId,CollaboratorDataId,ExportRequestDateGMT,"
        f"ModelingImportFile,ExportCount FROM ChangePackage WHERE ChangePackageId='{oid}'")
    if (meta['ChangePackageId']!=oid or bp.number(meta['CDOTypeId'])!=8477 or meta['CollaboratorDataId']
            or meta['ExportRequestDateGMT'] or meta['ModelingImportFile'] or bp.number(meta['ExportCount'])):
        raise ValueError('变更包类型、协作、导入或导出范围不符。')
    wf = await bp.workflow(wid,a['workflow_revision'])
    step = await bp.step(wid,row['WorkflowStepId'],1,approval=True)
    dest = await bp.step(wid,a['to_step_id'],1,approval=True)
    if (step['SpecId']!=row['SpecId'] or step['DefaultPathId']!=r.identifier(a['path_id'])
            or bp.number(dest['Sequence'])<=bp.number(step['Sequence'])
            or not r.sql_boolean(step['AssignApprovers' if a['action']=='route' else 'RequiresApproval'],'审批步骤')
            or await r.query_rows(f"SELECT TOP 1 WorkflowStepId FROM WorkflowStepPathSelectors WHERE WorkflowStepId='{step['WorkflowStepId']}'")):
        raise ValueError('仅支持明确审批步骤及无选择器的前向默认路径。')
    path = await bp.one("SELECT TOP 2 PathId,FromStepId,ToStepId,ChangeCount,IsFrozen,TxnDetailsId,ReturnToStepId,"
        f"EndReworkStepId,ReEntryStepId FROM Path WHERE FromStepId='{step['WorkflowStepId']}'")
    bp.reject_flags(path,'IsFrozen')
    if (path['PathId']!=step['DefaultPathId'] or path['FromStepId']!=step['WorkflowStepId']
            or path['ToStepId']!=dest['WorkflowStepId']
            or any(path[k] for k in ('TxnDetailsId','ReturnToStepId','EndReworkStepId','ReEntryStepId'))):
        raise ValueError('自动移站路径不唯一、目标不符或有附加动作。')
    sheet = await sheet_for(oid)
    validate_sheet(a,sheet)
    sid = r.identifier(sheet['ApprovalSheetId'])
    if await r.query_rows(f"SELECT TOP 1 SignApprovalHistoryId FROM SignApprovalHistory WHERE ApprovalSheetId='{sid}'"):
        raise ValueError('已有签批历史，禁止清除或撤销。')
    target = await target_for(oid)
    if target['TargetSystemId']!=r.identifier(a['target_system_id']):
        raise ValueError('目标系统变化。')
    return dict(package=row,metadata=meta,workflow=wf,step=step,destination=dest,path=path,
                participants=await participants(sheet,step,row['OwnerId']),
                sheet=sheet,target=target,**await bp.package_members(row))


async def snapshot(a,binding=None):
    service,typ,old,new = SERVICES[a['action']]
    if a['allow_notifications'] is not True or not re.fullmatch('MCP-RES:[0-9a-f]{32}',a['_marker']):
        raise ValueError('请明确允许原生审批通知并核对自动移站范围。')
    note = r.text(a['comments'],'审批操作说明',150)
    if not note.strip():
        raise ValueError('请填写审批操作说明。')
    with verified_channel():
        before = await source(a)
        row,sheet = before['package'],before['sheet']
        oid,sid = row['ChangePackageId'],sheet['ApprovalSheetId']
        body = dict(trackableObject=dict(instanceId=oid,cdoTypeName='ChangePackage'),
                    approvalSheet=dict(instanceId=sid,name=sheet['ApprovalSheetName']),
                    comments=a['_marker']+' '+note)
        schema,schemas = await native_contract(service)
        props = schema['properties']
        if (set(schema.get('required',[]))!={'trackableObject'}
                or props['trackableObject']['$ref']!='#/components/schemas/BaseObjectRef'
                or props['approvalSheet']['$ref']!='#/components/schemas/NamedSubentityRef'
                or normalize_modeling_payload(service,body,schema,schemas,strict=True)!=body):
            raise ValueError('变更包审批契约不符。')
        headers = auth.capture_headers(service)
        fields = ['Employee','User','TrackableObject','ApprovalSheet','ChangePackageHeader','ProcessESignatures',
                  'ESigRequirement','ESigDetails','AdditionalESigReqs','DataCollectionDef','EmailGroup']
        if a['action']=='route':
            fields.append('HasSpecApprovals')
        # Never use execute=false here. PreValidate calls ClearApprovals.
        raw = await r.request('POST','/api/'+service+'/PerformEvent',base_url=r.CAMSTAR_SHOPFLOOR_BASE_URL,
            body=dict(event=dict(eventName='Load'),inputData=dict(trackableObject=body['trackableObject'])),
            params={'$select':','.join(fields),'$expand':'ChangePackageHeader'},bound_headers=headers,
            require_stable_session=True,response_formatter=r.raw_json)
        d = parse_reply(raw)
        if (r.ref_id(d['Employee'])!=row['OwnerId'] or r.ref_id(d['User'])!=row['OwnerId']
                or r.ref_id(d['ChangePackageHeader']['ChangePackage'])!=oid
                or r.ref_id(d['TrackableObject'])!=oid or not wire_matches(body['approvalSheet'],d['ApprovalSheet'])
                or not r.sql_boolean(d['ProcessESignatures'],'签名')
                or any(d[k] not in (None,[]) for k in ('ESigRequirement','ESigDetails','AdditionalESigReqs','DataCollectionDef','EmailGroup'))
                or a['action']=='route' and not r.sql_boolean(d['HasSpecApprovals'],'规范审批')):
            raise ValueError('包责任人、审批表、规范审批或签名要求不匹配。')
        if await source(a)!=before:
            raise ValueError('审批准备期间对象或流程变化。')
        if binding is not None:
            binding['headers']=headers
    return dict(kind='package_approval',action=a['action'],service=service,name=row['Name'],
        resources=['trackable:'+oid,'approval-sheet:'+sid]+
                  ['package-object:'+item['ObjectInstanceId'].lower() for item in before['models']],
        method='POST',path='/api/'+service,
        execute_params={'execute':'true'},body=body,before=before,
        expected=dict(from_status=old,to_status=new,to_step_id=a['to_step_id'],automatic_move=True,
                      native_notifications_possible=True),
        native_preview=dict(employee_id=row['OwnerId'],load_only=True,transaction_type=typ))


async def receipt(snap):
    b = snap['before']
    oid,sid = b['package']['ChangePackageId'],b['sheet']['ApprovalSheetId']
    service,typ,_,new = SERVICES[snap['action']]
    header = await bp.one("SELECT TOP 2 HistoryMainlineId,HistoryId,TxnId,EmployeeId,Comments,TxnType,TxnTypeName,"
        "ReversalStatus FROM HistoryMainline WHERE Comments="+literal(snap['body']['comments'])+f" AND TxnType={typ}")
    if (header['HistoryId']!=oid or header['EmployeeId']!=b['package']['OwnerId']
            or header['Comments']!=snap['body']['comments'] or bp.number(header['TxnType'])!=typ
            or header['TxnTypeName']!=service or bp.number(header['ReversalStatus'])!=1):
        raise ValueError('主历史未匹配原变更包审批。')
    mid,txn = r.identifier(header['HistoryMainlineId']),r.identifier(header['TxnId'])
    details = await r.query_rows("SELECT TOP 21 ApprovalSheetId,TrackableObjectId,ApprovalCycleGMT,Status,TxnId "
        f"FROM ApprovalSheetHistory WHERE HistoryMainlineId='{mid}' AND TxnId='{txn}'")
    decisions = await r.query_rows("SELECT TOP 21 ApprovalSheetId,TrackableObjectId,ApprovalSheetEntryId,"
        "ApprovalCycleGMT,DecisionType,TxnId FROM SignApprovalHistory "
        f"WHERE ApprovalSheetId='{sid}' AND TxnId='{txn}'")
    current = await sheet_for(oid)
    step = await bp.one("SELECT TOP 2 s.WorkflowId,s.WorkflowStepId,s.SpecId,p.Status FROM ChangePackage p JOIN "
        f"TrackableObjectCurrentStatus s ON p.CurrentStatusId=s.TrackableObjectCurrentStatusId WHERE p.ChangePackageId='{oid}'")
    cycle = b['sheet']['LastApprovalCycleGMT'] if snap['action']=='cancel' else current['LastApprovalCycleGMT']
    matched = bool(cycle) and len(details)==1 and all(
        d['ApprovalSheetId']==sid and d['TrackableObjectId']==oid and d['ApprovalCycleGMT']==cycle
        and d['TxnId']==txn and bp.number(d['Status'])==new for d in details)
    canceled = {d['ApprovalSheetEntryId'] for d in decisions if d['ApprovalSheetId']==sid
        and d['TrackableObjectId']==oid and d['ApprovalCycleGMT']==cycle and d['TxnId']==txn
        and bp.number(d['DecisionType'])==30}
    return dict(verified_success=False,retry_allowed=False,mainline=header,history_candidates=details,
                cycle_history_matches=matched,decision_history=decisions,
                canceled_entry_ids=sorted(canceled),
                current_sheet=current,current_step=step,sheet_matches=current['ApprovalSheetId']==sid and current['Status']==new,
                step_matches=step['WorkflowStepId']==b['destination']['WorkflowStepId'] and step['WorkflowId']==b['package']['WorkflowId']
                    and step['SpecId']==b['destination']['SpecId'] and bp.number(step['Status'])==1,
                note='请人工核对原审批周期、条目、自动移站及通知，禁止重发。')
