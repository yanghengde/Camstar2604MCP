"""Bound quality lifecycle plans with explicit native permissions and read-only Load."""
import re
import uuid
from typing import Literal

from pydantic import StrictInt
from config import CAMSTAR_SHOPFLOOR_BASE_URL
from core.http_client import request
from core.modeling_payload import normalize_modeling_payload
from core.signature_channel import verified_channel
from tools import mcp, quality as q, quality_plans as plans, quality_event_lifecycle as life
from tools import quality_event_triage as triage, quality_event_update as update
from tools import quality_event_data as data, quality_approval_authorization as auth
from tools.quality_definitions import resources
from tools.quality_spc_annotations import iid
from tools.component_corrections import native_contract
from tools.modeling_details import raw_json
from tools import quality_process_changes as changes



# Base_InSite ProcessObjectActionsEnum (8067), StageEnum (7663)
SERVICES = {
    'update_attachment': ('DocAttachmentsTxn',7531,None,(45,)),
    'collect_points': ('CollectDataPoints',8147,None,(45,)),
    'end_collaboration': ('EndCollaboration',8044,512,(25,)),
    'reassign': ('Assignment',7689,16,(20,45)),
    'reorder': ('ReorderProcessObject',8075,2,(20,)),
    'submit_activity': ('CompleteActivity', 8030, 32, (45,)),
    'investigate': ('CompleteActivityInvestigation', 8031, 32, (45,)),
    'disposition': ('CompleteActivityDisposition', 8039, 32, (45,)),
    'reprocess': ('ReprocessActivity', 8047, 2048, (50,)),
    'open': ('OpenProcessObject', 8045, 64, (50, 5)),
    'designate': ('DesignateProcessObject', 8043, 4, (20,)),
    'route': ('RouteProcessObject', 7742, 8, (20,)),
    'complete': ('CompleteProcessObject', 7851, 32, (45,)),
    'void': ('VoidProcessObject', 8048, 128, (20, 45)),
    'modify': ('ModifyProcessObject', 8046, 256, ()),
}
NAMES = {v[0] for v in SERVICES.values()}
# ProcessObjectActionsEnum edit flags: AssigneeReadOnly, AllReadOnly, OnHold
RESTRICTED = 33554432 | 67108864 | 134217728
CHAIN = [('Activity','Activity',7694), ('ActivityPlan','Plan',7696),
         ('Phase','Phase',7695), ('ProcessModel','ProcessModel',7697)]
ATTACHMENTS = ('ChecklistId','AttachmentsId','CompletionAttachmentsId','DataPointCollectionId','DocumentSetId')
EXTRA = 'AssigneeId,AssigneeRoleId,Designated,IsRequired,AutoExecute,'+','.join(ATTACHMENTS)


COMPLETIONS = {'submit_activity':7744,'investigate':8035,'disposition':8040}
SUBTYPES = {'investigate':7870,'disposition':7800}


async def chain(activity_id,action=None):
    result = {}
    key = iid(activity_id)
    for table, kind, typ in CHAIN:
        fields = kind+'Id,'+kind+'Name,ParentId,CDOTypeId,Stage,ChangeCount,IsFrozen,AutoStart,AutoComplete'
        if kind=='Activity':
            typ = SUBTYPES.get(action,typ)
            fields += ','+EXTRA
        if kind=='Activity' and action=='reassign':
            fields += ',AllowReassignment'
        if kind=='Activity' and action=='end_collaboration':
            fields += ',AssigneeOption'
        if kind=='Plan' and action in ('reorder','end_collaboration'):
            fields += ',AssigneeId,AssigneeRoleId'
        rows = await q.sql_rows(f"SELECT TOP 2 {fields} FROM {table} WHERE {kind}Id='{key}'",2)
        if len(rows)!=1 or not set(fields.split(','))<=rows[0].keys():
            raise ValueError('流程层级或字段不完整。')
        row = rows[0]
        if iid(row[kind+'Id'])!=key or life.iint(row['CDOTypeId'])!=typ:
            raise ValueError('流程对象身份不符。')
        row['Stage'] = life.iint(row['Stage'])
        row['ChangeCount'] = life.iint(row['ChangeCount'])
        result[kind] = row
        key = iid(row['ParentId'])
    return result


async def source(a):
    _,typ,_,_ = SERVICES[a['action']]
    args = dict(event_name=a['event_name'], event_instance_id=iid(a['event_id']),
                organization_name=a['organization_name'])
    b = await life.source(args,typ,1,complex_context=True)
    event = b['event']
    if (not b['process'] or event['EventId']!=args['event_instance_id'] or event['EventName']!=args['event_name']
            or event['Category']!=1 or event['CloseDateGMT'] or event['IsCARRequiredToClose']
            or b['approvals'] or b['linked_ncrs'] or b['cross_references']):
        raise ValueError('仅支持无审批、关联或关闭要求的活动类别1事件。')
    b['chain'] = await chain(a['activity_id'],a['action'])
    model = b['chain']['ProcessModel']
    if (iid(model['ProcessModelId'])!=event['ProcessModelId'] or iid(model['ParentId'])!=event['EventId']
            or model['Stage']!=b['process']['Stage'] or model['ChangeCount']!=b['process']['ChangeCount']):
        raise ValueError('任务不属于该事件的当前流程或版本变化。')
    if a['action'] in ('collect_points','update_attachment'):
        from tools.activity_points import source as point_source
        task = b['chain']['Activity']
        if (task['Stage']!=45 or iid(task['AssigneeId'])!=event['OwnerId']
                or iid(task['AssigneeRoleId'])!=event['RoleId']):
            raise ValueError('须为当前责任人正在处理的活动。')
        if a['action']=='update_attachment':
            from tools.activity_attachments import source as attachment_source
            b['attachments'] = await attachment_source(task)
        else:
            b['points'] = await point_source(task)
    if a['action']=='end_collaboration':
        task,plan = b['chain']['Activity'],b['chain']['Plan']
        if (task['Stage']!=25 or life.iint(task['AssigneeOption'])!=3
                or iid(task['AssigneeId'])==event['OwnerId'] or iid(task['AssigneeRoleId'])!=event['RoleId']
                or iid(plan['AssigneeId'])!=event['OwnerId'] or iid(plan['AssigneeRoleId'])!=event['RoleId']):
            raise ValueError('须为同角色协作中的原活动，父计划责任人须为事件所有者。')
        b['collaborator'] = await auth.membership(iid(task['AssigneeId']),b['organization'],b['role'])
    if a['action'] in changes.PARAMS:
        await changes.enrich(a,b)
    if a['action'] in COMPLETIONS or a['action']=='reprocess':
        from tools.quality_activity_details import details
        b.update(await details(a,b))
    b['disallowed'] = await data.disallowed(event['EventId'],typ)
    if a['action'] in SUBTYPES:
        if 8030 in b['organization']['QualityESigTxns']:
            raise ValueError('基础活动提交要求签名。')
        await data.disallowed(event['EventId'],8030)
    b['notification_policy'] = await life.creation.notification_policy(b['organization'])
    return b


def root(b,marker,comments=''):
    body = data.root_body(b,marker,comments)
    task = b['chain']['Activity']
    body['processObject'] = dict(name=task['ActivityName'],instanceId=iid(task['ActivityId']))
    if 'siblings' in b:
        plan = b['chain']['Plan']
        body['processObject'] = dict(name=plan['PlanName'],instanceId=iid(plan['PlanId']))
    return body


def body_for(a,b,marker):
    action = a['action']
    from tools.quality_activity_details import validate
    validate(a)
    changes.validate(a)
    task = b['chain']['Activity']
    event = b['event']
    policy = b['notification_policy']
    q.text(a['activity_name'])
    if (action=='modify' or type(a['expected_stage']) is not int
            or task['Stage'] not in SERVICES[action][3] or task['Stage']!=a['expected_stage']
            or iid(a['activity_id'])!=iid(task['ActivityId']) or a['activity_name']!=task['ActivityName']
            or iid(task['AssigneeId'])!=(iid(b['collaborator']['actor']['InstanceID'])
                if action=='end_collaboration' else event['OwnerId'])
            or iid(task['AssigneeRoleId'])!=event['RoleId']
            or (policy['smtp_configured'] and policy['entries'])):
        raise ValueError('任务阶段、身份、受派人、角色或通知策略不满足要求。')
    for kind,row in b['chain'].items():
        if kind!='Activity' and row['Stage']!=45:
            raise ValueError('上级流程未在处理中。')
        for field in ('IsFrozen','AutoStart','AutoComplete'):
            if update.i.wire_bool(row[field],field):
                raise ValueError('冻结或自动流转暂不支持。')
    if (update.i.wire_bool(task['AutoExecute'],'AutoExecute')
            or any(task[k] for k in ATTACHMENTS if k!={'collect_points':'DataPointCollectionId','update_attachment':'AttachmentsId'}.get(action))
            or action=='void' and update.i.wire_bool(task['IsRequired'],'IsRequired')
            or action=='designate' and update.i.wire_bool(task['Designated'],'Designated')):
        raise ValueError('禁止自动执行、附加资料、作废必做任务或重复指定。')
    update.text_value(a['comments'],'处置说明',150,required=True)
    if action!='update_attachment' and any(a.get(k) is not None for k in ('attachment_id','expected_description','new_description')):
        raise ValueError('附件参数仅用于修改说明。')
    if action=='collect_points':
        from tools.activity_points import body as point_body
        return point_body(a,b,marker)
    if a.get('point_values') is not None or a.get('collection_id') is not None:
        raise ValueError('仅采集动作允许样本。')
    if action=='update_attachment':
        from tools.activity_attachments import body as attachment_body
        return attachment_body(a,b,marker)
    body = root(b,marker,a['comments'])
    if action in changes.PARAMS:
        changes.apply(body,a,b)
    elif action=='open':
        body['childOpenOption'] = 2
    elif action=='route':
        body.update(assignee=triage.ref(b['owner']),childRoutingOption=1)
    elif action in COMPLETIONS:
        from tools.quality_activity_details import submit
        submit(body,a,b)
    elif action=='complete':
        body['completionComments'] = a['comments']
    return body


async def load(a,before,marker,headers):
    service,_,mask,_ = SERVICES[a['action']]
    if a['action']=='update_attachment':
        from tools.activity_attachments import load as attachment_load
        return await attachment_load(before,marker,headers)
    if a['action']=='collect_points':
        from tools.activity_points import load as point_load
        return await point_load(before,marker,headers)
    payload = root(before,marker)
    select = ('ProcessObject,ProcessObjectDetails,ApprovalSheetDetails,QualityObject,Organization,Comments,AvailableActions,IgnoreProcessModel,Employee,User,'
              'ProcessESignatures,ESigRequirement,AdditionalESigReqs,ESigDetails,QualityESigDetail,'
              'DataCollectionDef,ParametricData,QualityObjectDetail')
    if a['action']=='end_collaboration':
        select += ',Collaborator,CollaboratorRole'
    if a['action']=='reassign':
        select += ',CurrentAssignee,CurrentRole'
    if a['action']=='reorder':
        select += ',ServiceDetails'
    if a['action'] in COMPLETIONS:
        select += ',Activity,Submit,CompletionComments'
        if a['action']=='investigate':
            select += ',Failures,ServiceDetails'
        elif a['action']=='disposition':
            select += ',Disposition,ServiceDetails'
    expand = life.close.EXPAND
    raw = await request('POST','/api/'+service+'/PerformEvent',base_url=CAMSTAR_SHOPFLOOR_BASE_URL,
        body={'event':{'eventName':'Load'},'inputData':payload},params={'$select':select,'$expand':expand},
        bound_headers=headers,require_stable_session=True,response_formatter=raw_json)
    d = update.parse_reply(raw)
    proof = life.verify(d,payload,before,mask,complex_context=True)
    if a['action'] in COMPLETIONS:
        from tools.quality_activity_details import verify
        verify(a,before,d)
    if a['action']=='end_collaboration':
        task = before['chain']['Activity']
        if (iid(q.identifier(d['Collaborator']))!=iid(task['AssigneeId'])
                or iid(q.identifier(d['CollaboratorRole']))!=iid(task['AssigneeRoleId'])):
            raise ValueError('原生协作者或角色不一致。')
    if a['action'] in changes.PARAMS:
        changes.verify(a,before,d)
    actor = iid(q.identifier(d['Employee']))
    if (proof['available_actions_raw']<0 or actor!=before['event']['OwnerId'] or iid(q.identifier(d['User']))!=actor
            or not update.i.wire_bool(d['ProcessESignatures'],'签名校验') or d['ESigDetails'] not in ([],None)
            or any(d[k] is not None for k in ('QualityESigDetail','DataCollectionDef','ParametricData'))):
        raise ValueError('原生权限、签名或数据采集上下文不符。')
    if (proof['available_actions_raw'] & RESTRICTED or d['ApprovalSheetDetails'] not in (None,[])
            or iid(q.identifier(d['ProcessObjectDetails']))!=payload['processObject']['instanceId']):
        raise ValueError('流程受限、存在审批或任务回显不符。')
    return actor,proof['available_actions_raw']


async def build(a,marker,execution_binding=None):
    service = SERVICES[a['action']][0]
    with verified_channel():
        changes.validate(a)
        before = await source(a)
        body = body_for(a,before,marker)
        headers = auth.capture_headers(service)
        actor,mask = await load(a,before,marker,headers)
        proof = await auth.membership(actor,before['organization'],before['role'])
        schema,schemas = await native_contract(service)
        if a['action'] in changes.PARAMS:
            changes.check_contract(a['action'],schema,schemas)
        if a['action'] in COMPLETIONS:
            field = {'submit_activity':'submit','investigate':'failures','disposition':'serviceDetails'}[a['action']]
            prop = schema['properties'][field]
            if prop.get('readOnly') or not prop.get('description','').startswith(f"CdoId: {SERVICES[a['action']][1]};"):
                raise ValueError('活动提交明细契约不匹配。')
        target = ('trackableObject','BaseObjectRef') if a['action']=='collect_points' else ('processObject','NamedSubentityRef')
        if a['action']=='update_attachment':
            target = ('attachments','SubentityRef')
        if (schema['properties'][target[0]]['$ref']!='#/components/schemas/'+target[1]
                or set(schema.get('required',[]))-body.keys()
                or normalize_modeling_payload(service,body,schema,schemas,strict=True)!=body):
            raise ValueError('流程服务契约不匹配。')
        if (await source(a)!=before or await load(a,before,marker,headers)!=(actor,mask)
                or await auth.membership(actor,before['organization'],before['role'])!=proof):
            raise ValueError('对象或权限变化。')
        if execution_binding is not None:
            execution_binding.update(headers=headers,actor_id=actor)
        row = before['event']
        reads = set()
        for k in ('organization','owner','role','priority'):
            reads.update(resources(before[k]['entity'],before[k]))
        if 'collaborator' in before:
            reads.update(resources('Employees',before['collaborator']['actor']))
        if 'recipient' in before:
            reads.update(resources('Employees',before['recipient']['actor']))
        if 'code' in before:
            reads.update(resources(before['code']['entity'],before['code']))
        writes = ['runtime:quality-event:id:'+row['EventId']]
        writes.extend('runtime:quality-activity:id:'+iid(item['ActivityId'])
                      for item in before.get('siblings',[before['chain']['Activity']]))
        if 'siblings' in before:
            writes.append('runtime:quality-plan:id:'+iid(before['chain']['Plan']['PlanId']))
        return dict(kind='process_object',action=a['action'],service=service,name=row['EventName'],
            target_id=row['EventId'],scope_key='quality-event:id:'+row['EventId'],arguments=a,body=body,
            marker=marker,environment=plans.environment(),before=before,resource_reads=sorted(reads),
            resource_writes=writes,
            actor_authorization=proof,preview=dict(employee_id=actor,available_actions_raw=mask,
                static_preview_only=True,verified_success=False,note='仅固定 Load 与静态契约校验。未知结果须人工核实。'))


def validate_transport(s):
    a = s['arguments']
    row = s['before']['event']
    if (s['kind']!='process_object' or s['service']!=SERVICES[a['action']][0] or s['action']!=a['action']
            or s['name']!=row['EventName'] or row['EventName']!=a['event_name']
            or row['EventId']!=iid(a['event_id']) or row['EventId']!=s['target_id']
            or not re.fullmatch('MCP-QUAL:[0-9a-f]{32}',s['marker'])
            or s['body']!=body_for(a,s['before'],s['marker'])):
        raise ValueError('流程计划与原始身份或允许字段不符。')


async def inspect(s):
    validate_transport(s)
    if s['action']=='update_attachment':
        from tools.activity_attachments import inspect as attachment_inspect
        return await attachment_inspect(s)
    if s['action']=='collect_points':
        from tools.activity_points import inspect as point_inspect
        return await point_inspect(s)
    key = iid(s['arguments']['activity_id'])
    event = iid(s['target_id'])
    table = 'RoutingHistory' if s['action']=='route' else s['service']+'History'
    subtype = ''
    if s['action'] in COMPLETIONS:
        table = 'CompleteActivityHistory'
        subtype = f" AND CDOTypeId={COMPLETIONS[s['action']]}"
    target = iid(s['body']['processObject']['instanceId'])
    fields = ',AssigneeId,AssigneeRoleId' if s['action']=='reassign' else ''
    if s['action']=='end_collaboration':
        fields = ',FromUserId,FromRoleId,ToUserId,ToRoleId'
    history = await q.sql_rows(f"SELECT TOP 10 HistoryMainlineId,EmployeeId,TxnId,HistoryId{fields} FROM {table} "
        f"WHERE ProcessObjectId='{target}' AND QualityObjectId='{event}'{subtype} ORDER BY TxnId DESC",10)
    current = await chain(key,s['action'])
    if s['action']=='reorder':
        current['siblings'] = await changes.siblings(target)
    return dict(activity_id=key,event_id=event,current=current,history_candidates=history,
                verified_success=False,retry_allowed=False,note='同对象历史无法单独证明本次成功，请人工对账。')


@mcp.tool
async def get_quality_process_object_context(action:Literal['update_attachment','collect_points','end_collaboration','reassign','reorder','submit_activity','investigate','disposition','reprocess','open','designate','modify','route','complete','void'],
        event_name:str,event_id:str,organization_name:str,activity_id:str,include_contract_evidence:bool=False,
        download_attachment_id:str|None=None)->str:
    """核对质量事件流程活动层级、阶段和指定动作权限。modify 仅查询。include_contract_evidence 核对 Swagger 和 EDM 的流程明细引用。update_attachment 可传 download_attachment_id 读取单个活动附件，返回最多 256 KiB 的 PDF、PNG 或 JPEG 的 Base64 和摘要。"""
    a = dict(locals())
    try:
        if download_attachment_id is not None and (action != 'update_attachment' or include_contract_evidence):
            raise ValueError('附件读取仅限指定活动。')
        with verified_channel() as client:
            b = await source(a)
            headers = auth.capture_headers(SERVICES[action][0])
            actor,mask = await load(a,b,'MCP-QUAL:'+uuid.uuid4().hex,headers)
            await auth.membership(actor,b['organization'],b['role'])
            extra = {}
            if download_attachment_id is not None:
                from tools.activity_attachments import download
                extra['download'] = await download(client, b, download_attachment_id, headers)
                if headers != auth.capture_headers('DocAttachmentsTxn') or await source(a) != b:
                    raise ValueError('附件或会话已变化。')
                await auth.membership(actor,b['organization'],b['role'])
            if include_contract_evidence:
                if action != 'modify':
                    raise ValueError('仅 modify 支持契约核对。')
                from tools.quality_contract_evidence import evidence
                extra['contract_evidence'] = await evidence('ModifyProcessObject')
            return raw_json(dict(**extra,action=action,employee_id=actor,available_actions_raw=mask,
                hierarchy=b['chain'],attachments=b.get('attachments'),points=b.get('points'),siblings=b.get('siblings'),assignment=b.get('assignment'),disposition=b.get('code'),submitted=False,write_supported=action!='modify'))
    except Exception:
        return raw_json(dict(submitted=False,error='无法核实事件、流程层级或当前动作权限。'))


@mcp.tool
async def prepare_quality_process_object(action:Literal['update_attachment','collect_points','end_collaboration','reassign','reorder','submit_activity','investigate','disposition','reprocess','open','designate','route','complete','void'],
        event_name:str,event_id:str,organization_name:str,activity_id:str,activity_name:str,
        expected_stage:StrictInt,comments:str,failure_mode:str|None=None,finding:str|None=None,
        disposition_name:str|None=None,assignment_id:str|None=None,event_lot_id:str|None=None,
        quantity:StrictInt|None=None,conforming:StrictInt|None=None,
        new_assignee_name:str|None=None,new_assignee_id:str|None=None,
        activity_plan_id:str|None=None,ordered_activity_ids:list[str]|None=None,
        collection_id:str|None=None,point_values:dict[str,list]|None=None,
        attachment_id:str|None=None,expected_description:str|None=None,new_description:str|None=None)->str:
    """准备质量事件叶活动重开、指定、路由至现受派人、完成或作废。传原始阶段与说明。
    update_attachment 仅修改活动已有附件说明，传 attachment_id、expected_description 和 new_description。
    collect_points 仅首次采集，传 collection_id 和以原采集点 ID 为键的完整样本列表字典 point_values。
    end_collaboration 仅结束质量活动协作，阶段 25，回到待处理，不操作变更包协作。
    reassign 需 new_assignee_name 和 new_assignee_id，保持角色。reorder 以一个原活动定位父计划，
    需 activity_plan_id 和完整目标顺序 ordered_activity_ids，仅同计划 2 至 20 个待处理普通活动。
    submit_activity 正式提交活动，investigate 需 failure_mode、finding，disposition 需 disposition_name、
    assignment_id、event_lot_id、全额 quantity 及合格数 conforming。reprocess 仅限已完成普通活动。
    确认后 execute_quality_transaction 单次提交，未知结果用 inspect_quality_transaction 核实。"""
    return await plans.prepare('process_object',dict(locals()))
