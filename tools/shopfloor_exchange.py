"""Fixed, single-object transfers and configured SignalR notifications."""
import json
import os
import re
from urllib.parse import urlsplit

from core.modeling_payload import normalize_modeling_payload
from core.signature_channel import verified_channel
from tools import business_execution as bp, package_maintenance as pm, resource_operations as r
from tools import quality_approval_authorization as auth
from tools.component_corrections import native_contract
from tools.quality import literal
from tools.quality_event_update import parse_reply
from tools.quality_plans import wire_matches


def exact(value):
    if r.name(value)!=value:
        raise ValueError('名称须精确匹配。')
    return value


async def event(service,name,inputs,fields,headers,expand=None):
    params={'$select':fields}
    if expand:
        params['$expand']=expand
    raw=await r.request('POST',f'/api/{service}/PerformEvent',base_url=r.CAMSTAR_SHOPFLOOR_BASE_URL,
        body=dict(event=dict(eventName=name),inputData=inputs),params=params,bound_headers=headers,
        require_stable_session=True,response_formatter=r.raw_json)
    return parse_reply(raw)


async def import_set(name,hid):
    # Both GetImportContents and GetImportSetStatus use LIKE, not equality.
    if not re.fullmatch('[A-Za-z0-9.-]{1,80}',name) or type(hid) is not int or not 0<hid<=2147483647:
        raise ValueError('导入集须使用精确名称，不支持通配符或重复名称。')
    head=await bp.one("SELECT TOP 2 ExportImportHeaderId,ExportImportName,ExportImportType,Status,ExportImportUserId,"
        "LastUpdateDateGMT,TotalObjectCount,TrackableObjectName FROM ExportImportHeader WHERE ExportImportName LIKE "+literal(name))
    if (bp.number(head['ExportImportHeaderId'])!=hid or head['ExportImportName']!=name
            or bp.number(head['ExportImportType'])!=3 or bp.number(head['Status'])!=2
            or bp.number(head['TotalObjectCount'])!=1 or head['TrackableObjectName']
            or await r.query_rows(f"SELECT TOP 1 ExportImportQueueId FROM ExportImportQueue WHERE ExportImportHeaderId={hid}")
            or await r.query_rows(f"SELECT TOP 1 ImportHeaderId FROM ImportHeaderData WHERE ImportSetHeaderId={hid}")):
        raise ValueError('仅支持已完成、未使用、无关联对象的单项导入集。')
    item=await bp.one("SELECT TOP 2 ImportContentsId,ObjectInstanceId,ObjectTypeName,ObjectTypeId,ObjectName,"
        "ObjectRevision,ObjectIsROR,ObjectAlreadyExists,ObjectIsModified,"
        "CONVERT(varchar(64),HASHBYTES('SHA2_256',CONVERT(varbinary(max),ImportData)),2) AS ContentDigest "
        f"FROM ImportContents WHERE ImportSetHeaderId={hid}")
    bp.reject_flags(item,'ObjectAlreadyExists','ObjectIsModified','ObjectIsROR')
    oid=r.identifier(item['ObjectInstanceId'])
    if (item['ObjectTypeName']!='UOM' or bp.number(item['ObjectTypeId'])!=2270 or item['ObjectRevision']
            or not re.fullmatch('[0-9A-Fa-f]{64}',item['ContentDigest'] or '')
            or await r.query_rows(f"SELECT TOP 1 UOMId FROM UOM WHERE UOMId='{oid}' OR UOMName="+literal(exact(item['ObjectName'])))):
        raise ValueError('仅支持新增单个 UOM，禁止覆盖、修改或重复 ID。')
    return dict(header=head,item=item)


async def source(a):
    if a['kind']=='broadcast':
        cid=r.identifier(a['configuration_id'])
        cfg=await bp.one("SELECT TOP 2 SignalRConfigurationId,SignalRConfigurationName,ChangeCount,HubName,"
            f"ServerURL,IsFrozen FROM SignalRConfiguration WHERE SignalRConfigurationId='{cid}'")
        bp.reject_flags(cfg,'IsFrozen')
        url=cfg['ServerURL']
        parsed=urlsplit(url)
        if (cfg['SignalRConfigurationId']!=cid or cfg['SignalRConfigurationName']!=exact(a['configuration_name'])
                or parsed.scheme!='https' or not parsed.hostname or parsed.username is not None
                or parsed.query or parsed.fragment or not re.fullmatch(r'https://[A-Za-z0-9.:-]+(?:/[\w/-]*)?',url)
                or not re.fullmatch(r'[A-Za-z0-9_.-]{1,80}',cfg['HubName'])
                or not re.fullmatch(r'[A-Za-z0-9_.-]{1,80}',a['group_name'])):
            raise ValueError('广播目标或组名无效。')
        allowed=json.loads(os.getenv('CAMSTAR_SIGNALR_TARGETS','[]'))
        if not isinstance(allowed,list) or [cid,url,cfg['HubName'],a['group_name']] not in allowed:
            raise ValueError('广播目标必须在部署端 CAMSTAR_SIGNALR_TARGETS 明确配置。')
        return cfg
    name=a['task_name']
    if not re.fullmatch('[A-Za-z0-9][A-Za-z0-9.-]{0,63}',name) or '..' in name or name.endswith('.'):
        raise ValueError('请使用不含通配符的任务名称。')
    if await r.query_rows("SELECT TOP 1 ExportImportHeaderId FROM ExportImportHeader WHERE ExportImportName="+literal(name)):
        raise ValueError('任务名已占用。')
    if a['action']=='export':
        if a['import_set_name'] is not None or a['import_set_id'] is not None or a['object_type'] not in pm.TYPES:
            raise ValueError('仅导出已支持的具名对象，不接收导入集。')
        return await pm.model(a)
    data=await import_set(a['import_set_name'],a['import_set_id'])
    item=data['item']
    if (a['object_type']!='UOM' or item['ObjectInstanceId']!=r.identifier(a['object_id'])
            or item['ObjectName']!=a['object_name'] or name.casefold()==a['import_set_name'].casefold()):
        raise ValueError('导入集与指定对象不符。')
    return data


def payload(a,b):
    note=a['_marker']+' '+r.text(a['comments'],'操作说明',120)
    if a['kind']=='broadcast':
        msg=r.text(a['message'],'消息',500)
        if not msg.strip() or any(ord(c)<32 for c in msg):
            raise ValueError('请提供单行非空通知。')
        return 'BroadcastMessageTxn',dict(groupName=a['group_name'],hubName=b['HubName'],serverURL=b['ServerURL'],
            message=msg,isFailureMessage=False,isEnableLog=False,comments=note)
    base=dict(exportImportName=a['task_name'],comments=note)
    if a['action']=='import':
        return 'Import',dict(base,importSetName=a['import_set_name'],autoBuildImportDetails=True,
                             importIfExists=False,importActionIfModified=1)
    location=os.getenv('CAMSTAR_EXPORT_LOCATION','')
    if not re.fullmatch(r'[A-Za-z]:[\\/](?:[A-Za-z0-9_-]+[\\/])*[A-Za-z0-9_-]+[\\/]?',location):
        raise ValueError('请在部署端设置 CAMSTAR_EXPORT_LOCATION 为专用本机目录。')
    return 'Export',dict(base,exportLocationURL=location,generateExportFile=False,encryptFile=False,
        details=[dict(objectInstanceId=b['ObjectInstanceId'],objectType=b['ObjectType'],
                      objectTypeName=b['ObjectTypeName'],objectName=b['ObjectName'],isROR=False)])


async def validate(service,body):
    schema,schemas=await native_contract(service)
    required={'Export':{'exportImportName','exportLocationURL'},'Import':{'exportImportName','importSetName'},
              'BroadcastMessageTxn':{'groupName','message'}}
    if service=='Export':
        # Designer 7383 and the field annotations allow these detail fields, despite Swagger readOnly.
        item=schemas['ExportImportItem']
        props=item['properties'].copy()
        for key,field in zip(('objectInstanceId','objectTypeName','objectType','objectName','isROR'),(11553,11554,11555,11556,11558)):
            if not props[key]['description'].startswith(f'CdoId: 7383; FieldId: {field}; Workspace: csi; Flags: None;'):
                raise ValueError('导出明细字段变化。')
            props[key]=dict(props[key],readOnly=False)
        schemas=dict(schemas,ExportImportItem=dict(item,properties=props))
    if (set(schema.get('required',[]))!=required[service]
            or normalize_modeling_payload(service,body,schema,schemas,strict=True)!=body):
        raise ValueError('任务提交契约变化。')


async def snapshot(a,binding=None):
    if (a['allow_external_effects'] is not True or not a['comments'].strip()
            or not re.fullmatch('MCP-RES:[0-9a-f]{32}',a['_marker'])):
        raise ValueError('须明确允许任务影响并填写说明。')
    with verified_channel():
        b=await source(a)
        service,body=payload(a,b)
        await validate(service,body)
        headers=auth.capture_headers(service)
        # Never run BroadcastMessage_Execution or Import_BeforeExecute when preparing.
        fields='Employee,User,Comments'
        if service=='Import':
            contents=await event(service,'GetImportContents',dict(exportImportName=a['task_name'],importSetName=a['import_set_name']),
                'ImportContents,Employee,User,ImportSetName',headers,'ImportContents')
            item=b['item']
            expected=dict(objectInstanceId=item['ObjectInstanceId'],objectName=item['ObjectName'],
                          objectTypeName='UOM',objectType=2270,objectAlreadyExists=False,objectIsModified=False,isROR=False)
            if (contents['ImportSetName']!=a['import_set_name']
                    or not wire_matches([expected],contents['ImportContents'])
                    or r.ref_id(contents['Employee'])!=r.ref_id(contents['User'])
                    or r.ref_id(contents['User'])!=r.identifier(b['header']['ExportImportUserId'])):
                raise ValueError('导入集原生明细与本地记录不符。')
        if service=='BroadcastMessageTxn':
            fields+=',GroupName,HubName,ServerURL,Message,IsFailureMessage,IsEnableLog,ProcessESignatures,ESigRequirement,ESigDetails,AdditionalESigReqs,EmailGroup,DataCollectionDef'
        else:
            fields+=',ExportImportName,ExportImportType'
            fields+=',Details,ExportLocationURL,GenerateExportFile,EncryptFile' if service=='Export' else ',ImportSetName,AutoBuildImportDetails,ImportIfExists,ImportActionIfModified'
        d=await event(service,'Load',body,fields,headers,'Details' if service=='Export' else None)
        actor=r.ref_id(d['Employee'])
        if actor!=r.ref_id(d['User']) or not wire_matches(body,d):
            raise ValueError('身份或任务回显不一致。')
        if service=='BroadcastMessageTxn':
            if not r.sql_boolean(d['ProcessESignatures'],'签名') or any(d[k] not in (None,[]) for k in
                    ('ESigRequirement','ESigDetails','AdditionalESigReqs','EmailGroup','DataCollectionDef')):
                raise ValueError('存在签名或其他附加动作。')
            resources=['broadcast:'+a['configuration_id']+':'+a['group_name'].casefold()]
            name=a['group_name']
        else:
            if bp.number(d['ExportImportType'])!=({'Export':1,'Import':2}[service]):
                raise ValueError('任务类型错配。')
            name=a['task_name']
            resources=['export-import-name:'+name.casefold(),'package-import:'+name.casefold(),
                       'package-object:'+a['object_id'].lower()]
            if service=='Import':
                if actor!=r.identifier(b['header']['ExportImportUserId']):
                    raise ValueError('只允许原导入集创建人提交。')
                resources.extend(['export-import-header:'+str(a['import_set_id']),'export-import-name:'+a['import_set_name'].casefold(),'uom-name:'+a['object_name'].casefold()])
        if await source(a)!=b:
            raise ValueError('准备期间任务来源发生变化。')
        if binding is not None:
            binding['headers']=headers
    return dict(kind=a['kind'],name=name,service=service,method='POST',path='/api/'+service,
        resources=resources,execute_params={'execute':'true','$select':'Employee,User,Comments,CompletionMsg'},
        body=body,before=b,native_preview=dict(employee_id=actor,load_only=True),
        expected=dict(request_only=True,effect={'Export':'单对象本地导出，不生成文件','Import':'异步新增 UOM，冲突中止',
                        'BroadcastMessageTxn':'向指定 SignalR 组发送消息，不能撤回'}[service]))


async def receipt(snap,outcome):
    service=snap['service']
    actor=snap['native_preview']['employee_id']
    result=dict(verified_success=False,retry_allowed=False,request_only=True)
    if service=='BroadcastMessageTxn':
        result['note']='只能核对提交历史，无法确认客户端收件。'
        rows=await r.query_rows("SELECT TOP 2 HistoryMainlineId,TxnType,TxnTypeName,EmployeeId,ReversalStatus "
            "FROM HistoryMainline WHERE Comments="+literal(snap['body']['comments']))
        if len(rows)==1:
            h=rows[0]
            if (bp.number(h['TxnType'])==8955 and h['TxnTypeName']==service and h['EmployeeId']==actor
                    and bp.number(h['ReversalStatus'])==1 and outcome.get('native_ack') is True):
                result.update(verified_success=True,history_id=r.identifier(h['HistoryMainlineId']))
        return result
    rows=await r.query_rows("SELECT TOP 2 ExportImportHeaderId,ExportImportType,ExportImportUserId,TotalObjectCount,"
        "TargetSystemCount,Status,GenerateExportFile FROM ExportImportHeader WHERE ExportImportName="+literal(snap['name']))
    if len(rows)!=1:
        return result
    h=rows[0]
    hid=bp.number(h['ExportImportHeaderId'])
    result.update(header_id=hid,status=h['Status'],note='仅确认异步请求，不证明处理成功。')
    if (outcome.get('native_ack') is not True or h['ExportImportUserId']!=actor
            or bp.number(h['ExportImportType'])!=({'Export':1,'Import':2}[service])
            or bp.number(h['TotalObjectCount'])!=1 or bp.number(h['TargetSystemCount'])!=0
            or bp.number(h['Status']) not in (0,1,2)):
        return result
    item=await bp.one("SELECT TOP 2 ObjectTypeId,ObjectInstanceId,ObjectName FROM ExportImportDetail "
                      f"WHERE ExportImportHeaderId={hid}")
    b=snap['before']
    if service=='Import':
        policy=await bp.one("SELECT TOP 2 ImportSetHeaderId,ImportIfExists,ImportActionIfModified FROM ImportHeaderData "
                            f"WHERE ImportHeaderId={hid}")
        if (bp.number(policy['ImportSetHeaderId'])!=bp.number(b['header']['ExportImportHeaderId'])
                or r.sql_boolean(policy['ImportIfExists'],'覆盖') or bp.number(policy['ImportActionIfModified'])!=1):
            return result
        b=b['item']
    elif r.sql_boolean(h['GenerateExportFile'],'生成文件'):
        return result
    result['verified_success']=(item['ObjectName']==b['ObjectName'] and item['ObjectInstanceId']==b['ObjectInstanceId']
        and bp.number(item['ObjectTypeId'])==bp.number(b.get('ObjectTypeId',b.get('ObjectType'))))
    return result


def acknowledged(snap,response):
    try:
        d=parse_reply(response.text)
        return (200<=response.status_code<300 and d['Comments']==snap['body']['comments']
                and r.ref_id(d['Employee'])==r.ref_id(d['User'])==snap['native_preview']['employee_id']
                and isinstance(d['CompletionMsg'],str) and bool(d['CompletionMsg'].strip()))
    except (ValueError,KeyError,TypeError,AttributeError):
        return False
