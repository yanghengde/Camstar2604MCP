"""Bound control events for a unique local export/import job."""
import json
from datetime import datetime,timezone
import re

from core.modeling_payload import normalize_modeling_payload
from core.signature_channel import verified_channel
from tools import business_execution as bp, resource_operations as r, export_import_progress as jobs
from tools import quality_approval_authorization as auth
from tools.modeling_maintenance import request_body_schema
from tools.quality_event_update import parse_reply
from tools.quality_plans import wire_matches
from tools.quality import literal

SERVICE='ExportImportController'
BASE='/api/'+SERVICE
EVENTS={'stop':('StopProcess',1),'resume':('ResumeProcess',4),'restart':('RestartProcess',3)}
FIELDS='ExportImportName,ExportImportType,Employee,User,Comments,DeleteExportContent,CompletionMsg'


async def contract(body):
    raw=await r.request('GET','/swagger/'+SERVICE+'/swagger.json',base_url=r.CAMSTAR_SHOPFLOOR_BASE_URL,
                        response_formatter=r.raw_json)
    doc=json.loads(raw)
    schemas=doc['components']['schemas']
    root=schemas[SERVICE]
    typ=root['properties']['exportImportType']
    # EDM 7392/11597 is required and Designer allows client updates despite Swagger readOnly.
    if (root.get('required')!=['exportImportType'] or typ.get('type')!='integer' or typ.get('format')!='int32'
            or not typ.get('description','').startswith('CdoId: 7392; FieldId: 11597; Workspace: csi; Flags: Required;')):
        raise ValueError('控制器类型契约变化。')
    adjusted=dict(root,properties=dict(root['properties'],exportImportType=dict(typ,readOnly=False)))
    schemas=dict(schemas,ExportImportController=adjusted)
    for suffix,event,data,payload in (
            ('/PerformEvent','event','inputData',dict(event=dict(eventName='Load'),inputData=body['beforeEventData'])),
            ('/{key}/AdvancedPerformEvent','firstEvent','beforeEventData',body)):
        path=BASE+suffix
        op=doc['paths'][path]['post']
        schema=request_body_schema(op,schemas,'POST',path)
        props=schema['properties']
        if (props[event].get('$ref')!='#/components/schemas/EventToPerform'
                or props[data].get('$ref')!='#/components/schemas/'+SERVICE
                or ('{key}' in suffix and not any(p.get('name')=='key' and p.get('in')=='path'
                    and p['schema']['type']=='string' for p in op['parameters']))
                or normalize_modeling_payload(SERVICE,payload,schema,schemas,strict=True)!=payload):
            raise ValueError('控制器事件或输入契约变化。')


async def identity(name,kind,hid):
    # The native processor selects by type/name only. Never disambiguate writes using an ID filter.
    state=await jobs.observe(name,kind,None)
    h=state['header']
    if bp.number(h['ExportImportHeaderId'])!=hid:
        raise ValueError('任务头 ID 不匹配。')
    row=await bp.one("SELECT TOP 2 ExportImportUserId,GenerateExportFile,ExportDateGMT,"
        "CASE WHEN DocContentsId IS NULL THEN 0 ELSE 1 END AS HasDocument "
        f"FROM ExportImportHeader WHERE ExportImportHeaderId={hid} AND ExportImportType={jobs.TYPES[kind]} "
        "AND ExportImportName="+literal(name))
    return state,r.identifier(row['ExportImportUserId']),row


def timestamp(value):
    dt=datetime.fromisoformat(value)
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


async def source(a):
    name,kind,hid=a['task_name'],a['task_type'],a['header_id']
    if (kind not in ('export','import') or type(hid) is not int or not 1<=hid<=2147483647
            or name!=r.name(name)):
        raise ValueError('请提供单一导入或导出名称及有效的整数头 ID。')
    state,actor,row=await identity(name,kind,hid)
    h=state['header']
    timestamp(a['expected_update_gmt'])
    action=a['action']
    total,done=bp.number(h['TotalObjectCount']),bp.number(h['ProcessedObjectCount'])
    if (bp.number(h['Status'])!=EVENTS[action][1] or not h['LastUpdateDateGMT']
            or h['LastUpdateDateGMT']!=a['expected_update_gmt'] or not 0<=done<total
            or h['TrackableObjectName'] or bp.number(h['TargetSystemCount'])!=0
            or await r.query_rows(f"SELECT TOP 1 ExportImportTargetId FROM ExportImportTarget WHERE ExportImportHeaderId={hid}")):
        raise ValueError('任务状态、时间或进度不符，或涉及关联对象及远程目标。')
    if action=='stop':
        if len(state['queue'])!=1 or not state['queue'][0]['has_lock']:
            raise ValueError('仅允许停止单一工作者持锁的处理中任务。')
        # Bind changes in lock ownership without returning a lock token to the client or plan.
        q=await bp.one("SELECT TOP 2 ExportImportQueueId,RequestAction,CreationDate,"
            "CONVERT(varchar(64),HASHBYTES('SHA2_256',NULLIF(CONVERT(varchar(100),LockGUID),'')),2) AS LockDigest "
            f"FROM ExportImportQueue WHERE ExportImportHeaderId={hid}")
        if (not re.fullmatch('[a-fA-F0-9]{64}',q['LockDigest'] or '')
                or q['RequestAction']!=state['queue'][0]['action'] or q['CreationDate']!=state['queue'][0]['created']):
            raise ValueError('无法绑定当前队列锁。')
        state['worker']=q
    else:
        if state['queue'] or r.sql_boolean(row['GenerateExportFile'],'生成文件') or bp.number(row['HasDocument']):
            raise ValueError('队列尚有记录或任务涉及文件，不允许恢复或重启。')
        if (action=='restart' or kind=='import') and done:
            raise ValueError('禁止重新处理已有进度的导入或从头重启部分完成的任务。')
        if not 1<=total<=100:
            raise ValueError('恢复或重启仅支持 1 至 100 个对象。')
        items=await r.query_rows("SELECT TOP 101 ExportImportDetailId,ExportImportSequence,ObjectTypeId,"
            "ObjectInstanceId,ObjectName,ObjectRevision,Status FROM ExportImportDetail "
            f"WHERE ExportImportHeaderId={hid} ORDER BY ExportImportSequence,ExportImportDetailId")
        codes=[bp.number(i['Status']) for i in items]
        if (len(items)!=total or len({bp.number(i['ExportImportDetailId']) for i in items})!=total
                or codes.count(1)!=done or any(c not in (0,1,2) for c in codes)
                or kind=='import' and await r.query_rows("SELECT TOP 1 ExportImportLogId FROM ExportImportLog "
                    f"WHERE ExportImportHeaderId={hid} AND (ImportedObjectId IS NOT NULL OR Status=1)")):
            raise ValueError('明细进度不一致或已有导入成功证据。')
        state['items']=items
    return dict(task=state,owner_id=actor,origin=row)


async def control_context(name,kind,hid,progress):
    # Only expose the local eligibility check. No Load, no control, no lock material.
    action={state:key for key,(_,state) in EVENTS.items()}.get(bp.number(progress['header']['Status']))
    if action is None or kind not in ('import','export'):
        return dict(candidate=None,reason='当前任务类型或状态无控制动作。')
    args=dict(action=action,task_name=name,task_type=kind,header_id=hid,
              expected_update_gmt=progress['header']['LastUpdateDateGMT'])
    try:
        checked=await source(args)
        if any(checked['task'][k]!=progress[k] for k in ('header','queue','detail_counts','log_counts')):
            raise ValueError('任务已变化。')
    except (ValueError,KeyError,TypeError,AttributeError):
        return dict(candidate=None,reason='本地范围、进度、锁或明细未通过控制条件。')
    return dict(candidate=action,expected_update_gmt=args['expected_update_gmt'],authorized=False,
                note='仅本地条件匹配，须另行核对原发起人和会话并确认。')


def match(data,inputs,actor):
    return (wire_matches(inputs,data) and r.ref_id(data['Employee'])==actor
            and r.ref_id(data['User'])==actor)


async def snapshot(a,binding=None):
    action=a['action']
    if (a['allow_async_control'] is not True or not a['comments'].strip()
            or not re.fullmatch('MCP-RES:[a-f0-9]{32}',a['_marker'])):
        raise ValueError('请填写原因并明确允许异步控制。')
    event,status=EVENTS[action]
    with verified_channel():
        before=await source(a)
        inputs=dict(exportImportName=a['task_name'],exportImportType=jobs.TYPES[a['task_type']],
                    deleteExportContent=False,comments=a['_marker']+' '+r.text(a['comments'],'任务控制原因',120))
        body=dict(beforeEventData=inputs,firstEvent=dict(eventName=event))
        await contract(body)
        headers=auth.capture_headers(SERVICE)
        raw=await r.request('POST',BASE+'/PerformEvent',body=dict(event=dict(eventName='Load'),inputData=inputs),
            base_url=r.CAMSTAR_SHOPFLOOR_BASE_URL,params={'$select':FIELDS},bound_headers=headers,
            require_stable_session=True,response_formatter=r.raw_json)
        if not match(parse_reply(raw),inputs,before['owner_id']) or await source(a)!=before:
            raise ValueError('任务发起人、会话、任务或队列与预检不一致。')
        if binding is not None:
            binding['headers']=headers
    return dict(kind='export_control',action=action,service=SERVICE,name=a['task_name'],
        method='POST',path=BASE+'/Execute/AdvancedPerformEvent',execute_params={'$select':FIELDS},
        body=body,before=before,resources=['export-import-header:'+str(a['header_id']),
            'export-import-name:'+a['task_name'].casefold(),'package-import:'+a['task_name'].casefold()],
        native_preview=dict(employee_id=before['owner_id'],load_only=True),
        expected=dict(event=event,from_status=status,request_only=True,
            effect={'stop':'请求停止，不回滚已处理对象','resume':'请求从取消状态继续','restart':'请求重新处理失败任务'}[action]))


def acknowledged(snap,response):
    try:
        d=parse_reply(response.text)
        return (200<=response.status_code<300 and match(d,snap['body']['beforeEventData'],snap['before']['owner_id'])
                and isinstance(d.get('CompletionMsg'),str) and bool(d['CompletionMsg'].strip()))
    except (TypeError,KeyError,ValueError,AttributeError):
        return False


async def receipt(snap,outcome):
    b=snap['before']
    old=b['task']['header']
    hid=bp.number(old['ExportImportHeaderId'])
    kind='export' if bp.number(old['ExportImportType'])==1 else 'import'
    current,actor,row=await identity(snap['name'],kind,hid)
    h=current['header']
    state=bp.number(h['Status'])
    done=bp.number(h['ProcessedObjectCount'])
    result=dict(current=current,verified_success=False,retry_allowed=False,request_only=True,
                note='仅核对控制请求及后续状态，不证明所有对象成功或已回滚。')
    if (outcome.get('controller_ack') is not True or actor!=b['owner_id']
            or row!=b['origin'] or not h['LastUpdateDateGMT']
            or timestamp(h['LastUpdateDateGMT'])<=timestamp(old['LastUpdateDateGMT'])
            or any(h[k]!=old[k] for k in ('TotalObjectCount','TrackableObjectName','TargetSystemCount'))
            or not bp.number(old['ProcessedObjectCount'])<=done<=bp.number(h['TotalObjectCount'])):
        return result
    if snap['action']=='stop':
        ok=state==4 and not current['queue']
    else:
        ok=(state==1 and len(current['queue'])==1 and current['queue'][0]['has_lock']
            or state==2 and done==bp.number(h['TotalObjectCount']) and not current['queue'])
    if ok and await identity(snap['name'],kind,hid)==(current,actor,row):
        result['verified_success']=True
    return result
