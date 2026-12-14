"""Explicit process Activity checklist and same-workflow business moves."""
import re

from core.modeling_payload import normalize_modeling_payload
from tools import resource_operations as r
from tools.component_corrections import native_contract
from tools.quality_plans import wire_matches
from tools.quality import literal

PACKAGE_MOVES = {'package_standard':('MoveStdChangePkg',8536),'package_nonstandard':('MoveNonStdChangePkg',8564)}
MOVES = {'standard':'BPMoveStd','nonstandard':'BPMoveNonStd'}


async def one(sql):
    rows = await r.query_rows(sql)
    if len(rows)!=1:
        raise ValueError('流程对象、配置或历史记录未唯一匹配。')
    return rows[0]


def number(value):
    return r.sql_number(value,'流程状态或版本',integer=True)


def reject_flags(row, *keys):
    if any(r.sql_boolean(row[k],k) for k in keys):
        raise ValueError('流程含冻结、自动执行、审批、锁定或通知配置。')


async def activity(a):
    oid = r.identifier(a['activity_id'])
    row = await one('SELECT TOP 2 ActivityId,ActivityName,ParentId,ChangeCount,IsFrozen,AutoStart,AutoExecute,'
        'AutoComplete,FirstRoutedOnGMT,LastCompletedOnGMT,ChecklistId,AssigneeId,Stage '
        f"FROM Activity WHERE ActivityId='{oid}'")
    if (row['ActivityId']!=oid or row['ActivityName']!=r.name(a['activity_name'])
            or row['ParentId']!=r.identifier(a['parent_id']) or row['LastCompletedOnGMT'] or not row['FirstRoutedOnGMT']):
        raise ValueError('须明确已路由、未完成的流程活动及其父对象。')
    r.identifier(row['AssigneeId'])
    reject_flags(row,'IsFrozen','AutoStart','AutoExecute','AutoComplete')
    return row


async def entries(parent):
    rows = await r.query_rows('SELECT TOP 21 ChecklistEntryId,ParentId,ChangeCount,IsFrozen,ChecklistEntryName,'
        'ChecklistText,EntryRequired,Sequence,CommentsEntry,ResponseLayout,ResponseEntryControl,ResponseSetId,'
        f"UserComments,LastCompletedOnGMT FROM ChecklistEntry WHERE ParentId='{r.identifier(parent)}' ORDER BY Sequence,ChecklistEntryId")
    if not 1<=len(rows)<=20 or len({r.identifier(x['ChecklistEntryId']) for x in rows})!=len(rows):
        raise ValueError('检查表要求 1 至 20 个唯一条目。')
    result = []
    for row in rows:
        if (row['ParentId']!=parent or row['UserComments'] or row['LastCompletedOnGMT']
                or r.sql_boolean(row['IsFrozen'],'条目冻结')):
            raise ValueError('条目已有响应、被冻结或归属不符。')
        item = dict(name=r.name(row['ChecklistEntryName']),checklistText=r.text(row['ChecklistText'],'条目'),
                    entryRequired=r.sql_boolean(row['EntryRequired'],'必填'),sequence=number(row['Sequence']),
                    commentsEntry=number(row['CommentsEntry']),responseLayout=number(row['ResponseLayout']),
                    responseEntryControl=number(row['ResponseEntryControl']))
        if row['ResponseSetId']:
            item['responseSet'] = dict(instanceId=r.identifier(row['ResponseSetId']))
        result.append(item)
    if len({x['sequence'] for x in result})!=len(result):
        raise ValueError('检查表条目顺序重复。')
    return result


async def checklist(a):
    row = await activity(a)
    if row['ChecklistId']:
        raise ValueError('活动已有检查表，禁止覆盖。')
    tid = r.identifier(a['template_id'])
    tpl = await one('SELECT TOP 2 t.ChecklistTemplateId,b.ChecklistTemplateName,t.ChangeCount,t.Revision,'
        't.Status,t.IsFrozen,t.ChecklistInstructions FROM ChecklistTemplate t JOIN ChecklistTemplateBase b '
        f"ON t.ChecklistTemplateBaseId=b.ChecklistTemplateBaseId WHERE t.ChecklistTemplateId='{tid}'")
    if (tpl['ChecklistTemplateId']!=tid or tpl['ChecklistTemplateName']!=r.name(a['template_name'])
            or tpl['Revision']!=r.name(a['template_revision']) or number(tpl['Status'])!=1):
        raise ValueError('模板名称、固定版本、ID 或有效状态不符。')
    reject_flags(tpl,'IsFrozen')
    body = dict(trackableObject=dict(instanceId=row['ActivityId']),
                checklistTemplate=dict(name=tpl['ChecklistTemplateName'],revision=tpl['Revision'],instanceId=tid,useROR=False),
                serviceDetails=await entries(tid))
    if tpl['ChecklistInstructions']:
        body['checklistInstructions']=r.text(tpl['ChecklistInstructions'],'检查表说明')
    return dict(activity=row,template=tpl),body


async def package(a,*,allow_content=False,approval=False):
    oid = r.identifier(a['package_id'])
    row = await one('SELECT TOP 2 p.ChangePackageId,p.Name,p.OwnerId,p.ChangeCount,p.Status,p.CurrentStatusId,'
        'p.LockAllModelingInstances,p.Locklnstances,p.NotifyOwnerRoleAllStateChgs,p.NotifyOwnerAllStateChanges,'
        's.TrackableObjectCurrentStatusId,s.WorkflowId,s.WorkflowStepId,s.SpecId,s.ChangeCount AS StatusVersion,'
        's.LastMoveDateGMT FROM ChangePackage p JOIN TrackableObjectCurrentStatus s '
        f"ON p.CurrentStatusId=s.TrackableObjectCurrentStatusId WHERE p.ChangePackageId='{oid}'")
    if (row['ChangePackageId']!=oid or row['Name']!=r.name(a['package_name'])
            or row['CurrentStatusId']!=r.identifier(row['TrackableObjectCurrentStatusId'])
            or row['WorkflowId']!=r.identifier(a['workflow_id'])):
        raise ValueError('变更包名称、ID 或流程身份不符。')
    r.identifier(row['OwnerId'])
    reject_flags(row,'LockAllModelingInstances','Locklnstances','NotifyOwnerRoleAllStateChgs','NotifyOwnerAllStateChanges')
    checks = [('ApprovalSheet','ParentId'),('CPModelingInstance','ParentId'),('ChangePackageTarget','ParentId'),
              ('ModelingInstanceLock','ChangePackageId'),('CPDeployment','ParentId'),('CPActivation','ParentId'),
              ('ChangePackagePreReqChangePkgs','ChangePackageId')]
    if allow_content:
        checks.remove(('CPModelingInstance','ParentId'))
    if approval:
        checks.remove(('ApprovalSheet','ParentId'))
        checks.remove(('ChangePackageTarget','ParentId'))
    if approval or a.get('kind')=='package_status':
        checks.append(('ChangePackagePreReqChangePkgs','PreReqChangePkgs'))
    blocked = [f"EXISTS (SELECT 1 FROM {t} WHERE {k}='{oid}')" for t,k in checks]
    blocked.append(f"EXISTS (SELECT 1 FROM TrackObjCurrentStatusWFStack WHERE TrackableObjectCurrentStatusId='{row['CurrentStatusId']}')")
    if await r.query_rows('SELECT 1 AS Blocked WHERE '+' OR '.join(blocked)):
        raise ValueError('仅支持无内容、审批、锁、部署、激活及子流程栈的变更包。')
    return row


async def step(wid,sid,status,*,approval=False):
    sid = r.identifier(sid)
    row = await one('SELECT TOP 2 w.WorkflowId,w.WorkflowStepId,w.WorkflowStepName,w.DefaultPathId,w.Sequence,'
        'w.IsFrozen,w.ChangeCount,w.SpecId,w.SubWorkflowId,w.SubWorkflowBaseId,s.BusinessProcessSpecId,'
        's.Status,s.PackageStatus,s.RequiresApproval,s.AssignApprovers,s.ResetApprovals,s.LockInstances,'
        's.MoveStdValidationId,s.IsFrozen AS SpecFrozen,s.ChangeCount AS SpecVersion FROM WorkflowStep w '
        f"JOIN BusinessProcessSpec s ON w.SpecId=s.BusinessProcessSpecId WHERE w.WorkflowStepId='{sid}' AND w.WorkflowId='{wid}'")
    if (row['WorkflowId']!=wid or row['WorkflowStepId']!=sid or row['SpecId']!=r.identifier(row['BusinessProcessSpecId'])
            or row['SubWorkflowId'] or row['SubWorkflowBaseId'] or number(row['Status'])!=1
            or number(row['PackageStatus'])!=number(status) or row['MoveStdValidationId']):
        raise ValueError('仅支持固定有效规范、同包状态、无子流程和附加校验的步骤。')
    reject_flags(row,'IsFrozen','SpecFrozen','ResetApprovals','LockInstances')
    if not approval:
        reject_flags(row,'RequiresApproval','AssignApprovers')
    if await r.query_rows(f"SELECT TOP 1 BusinessRuleId FROM BPSpecBizRuleTxnMap WHERE BusinessProcessSpecId='{row['SpecId']}'"):
        raise ValueError('步骤含业务规则映射。')
    return row


async def workflow(wid,revision):
    wid = r.identifier(wid)
    wf = await one('SELECT TOP 2 BusinessProcessWorkflowId,Status,Revision,ChangeCount,IsFrozen '
                   f"FROM BusinessProcessWorkflow WHERE BusinessProcessWorkflowId='{wid}'")
    reject_flags(wf,'IsFrozen')
    if wf['BusinessProcessWorkflowId']!=wid or number(wf['Status'])!=1 or wf['Revision']!=r.name(revision):
        raise ValueError('流程版本不匹配或未启用。')
    return wf


async def package_members(row):
    from tools.package_maintenance import contents, model
    members = await contents(row['ChangePackageId'])
    if not members:
        raise ValueError('专用变更包流转要求已有直接成员。')
    models = []
    for member in members:
        models.append(await model(dict(object_type=member['ObjectTypeName'],object_name=member['ObjectName'],
                                       object_id=member['ObjectInstanceId'])))
    return dict(members=members,models=models)


async def move(a):
    dedicated = a['action'] in PACKAGE_MOVES
    if dedicated:
        from tools.package_status import source as status_source
        state = await status_source(dict(a,kind='package_status',action='close',step_id=a['from_step_id']),
                                    allow_content=True)
        row = state['package']
        state.update(await package_members(row))
    else:
        row = await package(a)
    wid = row['WorkflowId']
    if row['WorkflowStepId']!=r.identifier(a['from_step_id']):
        raise ValueError('业务流程源步骤变化。')
    wf = state['workflow'] if dedicated else await workflow(wid,a['workflow_revision'])
    source = state['step'] if dedicated else await step(wid,row['WorkflowStepId'],row['Status'])
    dest = await step(wid,a['to_step_id'],row['Status'])
    if (row['SpecId']!=source['SpecId'] or number(dest['Sequence'])<=number(source['Sequence'])
            or await r.query_rows(f"SELECT TOP 1 WorkflowStepId FROM WorkflowStepPathSelectors WHERE WorkflowStepId='{row['WorkflowStepId']}'")):
        raise ValueError('不允许后退、跨流程或路径选择器。')
    path = await one('SELECT TOP 2 PathId,FromStepId,ToStepId,ChangeCount,IsFrozen,TxnDetailsId,ReturnToStepId,'
        f"EndReworkStepId,ReEntryStepId FROM Path WHERE FromStepId='{row['WorkflowStepId']}' AND ToStepId='{dest['WorkflowStepId']}'")
    reject_flags(path,'IsFrozen')
    standard = a['action'] in ('standard','package_standard')
    if (path['PathId']!=r.identifier(a['path_id']) or path['FromStepId']!=row['WorkflowStepId']
            or path['ToStepId']!=dest['WorkflowStepId'] or (path['PathId']==r.identifier(source['DefaultPathId']))!=standard
            or any(path[k] for k in ('TxnDetailsId','ReturnToStepId','EndReworkStepId','ReEntryStepId'))):
        raise ValueError('标准移站须走默认路径，非标准移站须明确相邻的其他正常路径。')
    body = dict(trackableObject=dict(instanceId=row['ChangePackageId']),navigationMode=1,clearToWorkflowStack=False,
                fromStep=dict(instanceId=row['WorkflowStepId']),toWorkflow=dict(instanceId=wid,revision=wf['Revision'],useROR=False))
    if standard:
        body['path']=dict(instanceId=path['PathId'])
    else:
        body['toStep']=dict(instanceId=dest['WorkflowStepId'])
    before = dict(package=row,workflow=wf,source=source,destination=dest,path=path)
    if dedicated:
        before.update(metadata=state['metadata'],members=state['members'],models=state['models'])
    return before,body


async def snapshot(a):
    assign = a['kind']=='activity_checklist'
    dedicated = a['action'] in PACKAGE_MOVES
    service = 'AssignChecklist' if assign else (PACKAGE_MOVES[a['action']][0] if dedicated else MOVES[a['action']])
    source = checklist if assign else move
    before,inputs = await source(a)
    oid = inputs['trackableObject']['instanceId']
    marker = a['_marker']
    note = r.text(a['comments'],'备注',180)
    if not re.fullmatch(r'MCP-RES:[0-9a-f]{32}',marker) or (dedicated or service=='BPMoveNonStd') and not note.strip():
        raise ValueError('标记不符或非标准流转缺少原因。')
    body = dict(inputs,comments=marker+(' '+note if note else ''),printLabels=False)
    schema,schemas = await native_contract(service)
    if (set(schema.get('required',[]))-body.keys()
            or normalize_modeling_payload(service,body,schema,schemas,strict=True)!=body):
        raise ValueError('业务流程请求契约变化。')
    if dedicated and (set(schema.get('required',[]))!={'trackableObject'}
            or schema['properties']['changePackageHeader']['$ref']!='#/components/schemas/ChangePackageHeader'):
        raise ValueError('未核实变更包专用流转契约。')
    fields = [k[0].upper()+k[1:] for k in body if k!='comments']
    fields += ['Employee','EmailGroup','DataCollectionDef']
    if assign:
        actor = before['activity']['AssigneeId']
        expected = dict(template_id=a['template_id'],entry_count=len(inputs['serviceDetails']))
        name = a['activity_name']
    else:
        actor = before['package']['OwnerId']
        fields += ['ToStep','WorkflowStack','ToWorkflowStack']
        expected = dict(from_step=a['from_step_id'],to_step=a['to_step_id'],path_id=a['path_id'])
        name = a['package_name']
    expand = 'ServiceDetails' if assign else None
    if dedicated:
        fields += ['ChangePackageHeader']
        expand = 'ChangePackageHeader'
        expected['member_count'] = len(before['members'])
    data = await r.guarded_preview(service,body,tuple(dict.fromkeys(fields)),expand=expand)
    if dedicated and r.ref_id(data['ChangePackageHeader']['ChangePackage'])!=oid:
        raise ValueError('预检包头与原变更包不符。')
    if (not wire_matches(body,data) or r.ref_id(data['Employee'])!=actor or any(data[k] not in (None,[])
            for k in ('EmailGroup','DataCollectionDef','AdditionalESigReqs','ESigRequirement'))):
        raise ValueError('原生预检数据、责任人、通知或签名不符。')
    if assign:
        if any(item.get('UserComments') for item in data['ServiceDetails']):
            raise ValueError('不接受自动填答的检查表。')
    elif (r.ref_id(data['ToStep'])!=a['to_step_id'] or data['WorkflowStack'] not in (None,[])
            or data['ToWorkflowStack'] not in (None,[])):
        raise ValueError('原生目标步骤或流程栈不一致。')
    if await source(a)!=(before,inputs):
        raise ValueError('原生预检期间对象或流程配置变化。')
    resources = ['trackable:'+oid]
    if dedicated:
        resources.extend('package-object:'+m['ObjectInstanceId'].lower() for m in before['members'])
    return dict(kind=a['kind'],action=a['action'],service=service,name=name,resources=resources,
                method='POST',path='/api/'+service,execute_params={'execute':'true'},body=body,
                before=before,expected=expected,native_preview=dict(employee_id=actor,echo_verified=True))


async def receipt(snap):
    body,service,before = snap['body'],snap['service'],snap['before']
    oid = r.identifier(body['trackableObject']['instanceId'])
    header = await one('SELECT TOP 2 HistoryMainlineId,HistoryId,TxnId,EmployeeId,Comments,TxnTypeName,'
        'TxnServiceName,TxnParentTypeName,ReversalStatus FROM HistoryMainline WHERE Comments='+literal(body['comments']))
    mid,txn = r.identifier(header['HistoryMainlineId']),r.identifier(header['TxnId'])
    if (header['HistoryId']!=oid or header['Comments']!=body['comments'] or header['TxnTypeName']!=service
            or header['TxnServiceName']!=service or header['TxnParentTypeName'] or number(header['ReversalStatus'])!=1
            or header['EmployeeId']!=snap['native_preview']['employee_id']):
        raise ValueError('业务流程主历史归属、责任人或冲销状态不符。')
    if service=='AssignChecklist':
        prev = before['activity']
        after = await activity(dict(activity_id=oid,activity_name=prev['ActivityName'],parent_id=prev['ParentId']))
        cid = r.identifier(after['ChecklistId'])
        detail = await one('SELECT TOP 2 AssignChecklistHistoryId,HistoryMainlineId,HistoryId,TxnId,ChecklistId '
                           f"FROM AssignChecklistHistory WHERE HistoryMainlineId='{mid}'")
        r.identifier(detail['AssignChecklistHistoryId'])
        linked = await one(f"SELECT TOP 2 ChecklistId,ParentId,ChecklistInstructions,IsFrozen FROM Checklist WHERE ChecklistId='{cid}'")
        if (detail['HistoryMainlineId']!=mid or detail['ChecklistId']!=cid or linked['ParentId']!=oid
                or linked['ChecklistId']!=cid or r.sql_boolean(linked['IsFrozen'],'检查表冻结')
                or (linked['ChecklistInstructions'] or '')!=body.get('checklistInstructions','')
                or number(after['ChangeCount'])<=number(prev['ChangeCount']) or after['Stage']!=prev['Stage']
                or after['AssigneeId']!=prev['AssigneeId'] or await entries(cid)!=body['serviceDetails']):
            raise ValueError('检查表活动归属、条目或版本变化不匹配。')
    else:
        prev = before['package']
        args = dict(package_id=oid,package_name=prev['Name'],workflow_id=prev['WorkflowId'])
        dedicated = snap['action'] in PACKAGE_MOVES
        if dedicated:
            from tools.package_status import source as status_source
            state = await status_source(dict(args,kind='package_status',action='close',
                workflow_revision=before['workflow']['Revision'],step_id=before['destination']['WorkflowStepId']),
                allow_content=True)
            after = state['package']
            if (state['metadata']!=before['metadata'] or state['workflow']!=before['workflow']
                    or state['step']!=before['destination']
                    or await package_members(after)!=dict(members=before['members'],models=before['models'])):
                raise ValueError('包内容、锁、对象版本或流程配置与原计划不符。')
        else:
            after = await package(args)
        detail = await one('SELECT TOP 2 ChangePackageMoveHistoryId,CDOTypeId,ParentId,HistoryId,TxnId,StepId,ToStepId,'
                           f"ToWorkflowId,PathId FROM ChangePackageMoveHistory WHERE ParentId='{mid}'")
        r.identifier(detail['ChangePackageMoveHistoryId'])
        if dedicated and number(detail['CDOTypeId'])!=PACKAGE_MOVES[snap['action']][1]:
            raise ValueError('专用移站历史类型不符。')
        dest = before['destination']
        if (detail['ParentId']!=mid or detail['StepId']!=prev['WorkflowStepId']
                or detail['ToStepId']!=dest['WorkflowStepId'] or detail['ToWorkflowId']!=prev['WorkflowId']
                or detail['PathId']!=before['path']['PathId'] or after['WorkflowStepId']!=dest['WorkflowStepId']
                or after['SpecId']!=dest['SpecId'] or number(after['StatusVersion'])<=number(prev['StatusVersion'])
                or any(after[k]!=prev[k] for k in ('OwnerId','Status','CurrentStatusId'))):
            raise ValueError('源、目标、路径或当前流程状态未核实。')
    if detail['HistoryId']!=oid or detail['TxnId']!=txn:
        raise ValueError('明细历史未关联原事务。')
    return dict(verified_success=True,transaction_id=txn,object_id=oid,service=service,
                verification_basis='native_history_and_trackable_state',evidence=dict(header=header,detail=detail,after=after))
