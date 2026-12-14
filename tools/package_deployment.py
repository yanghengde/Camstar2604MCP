"""Single-site change package deployment. Never claim work on behalf of a delivery worker."""
import hashlib
import re
from pathlib import PureWindowsPath

from core.modeling_payload import normalize_modeling_payload
from core.signature_channel import verified_channel
from tools import business_execution as bp, resource_operations as r, package_approval as approval
from tools import quality_approval_authorization as auth
from tools.component_corrections import native_contract
from tools.quality_event_update import parse_reply
from tools.quality_plans import wire_matches
from tools.quality import literal

SERVICES = {'deploy':('DeployChangePkg',8526),'activate':('ActivateChangePkg',8528),
            'reprocess':('TrackTargetDeployment',8507)}
INPUTS = {
    'deploy': {'workflow_id','workflow_revision','step_id','path_id','to_step_id','target_system_id'},
    'reprocess': {'target_system_id','deployment_id','header_id','detail_ids'},
    'activate': {'source_system_name','package_import_name','import_name','import_set_name'},
}


async def context(package_name,package_id):
    oid = r.identifier(package_id)
    row = await bp.one("SELECT TOP 2 ChangePackageId,Name,OwnerId,OwnerName,Status,ChangeCount,CDOTypeId,"
        "CPExportStatus,CPImportStatus,SourceSystemName,CollaboratorDataId,ExportCount,ExportRequestDateGMT,"
        "CASE WHEN ModelingImportFile IS NULL OR ModelingImportFile='' THEN 0 ELSE 1 END AS HasFile,"
        "CASE WHEN ModelingImportFile LIKE '%[:/\\]%' THEN NULL ELSE ModelingImportFile END AS FileName "
        f"FROM ChangePackage WHERE ChangePackageId='{oid}'")
    if row['ChangePackageId']!=oid or row['Name']!=r.name(package_name) or bp.number(row['CDOTypeId'])!=8477:
        raise ValueError('变更包身份不匹配。')
    deps = await r.query_rows("SELECT TOP 21 CPDeploymentId,ParentId,ChangeCount,Status,ChangePackageExportName,"
        "ModelingInstanceExportName,ExportRequestDateGMT,TargetDeploymentHeaderId,TargetDeploymentStatus "
        f"FROM CPDeployment WHERE ParentId='{oid}' ORDER BY CPDeploymentId")
    acts = await r.query_rows("SELECT TOP 21 CPActivationId,ParentId,ChangeCount,ImportName,ImportSetName,"
        f"ImportRequestDate,Status FROM CPActivation WHERE ParentId='{oid}' ORDER BY CPActivationId")
    targets = await r.query_rows("SELECT TOP 21 TargetSystemId,TargetSystemName FROM ChangePackageTarget "
        f"WHERE ParentId='{oid}' ORDER BY TargetSystemId")
    if max(map(len,(deps,acts,targets)))>20:
        raise ValueError('记录超过 20 条，拒绝截断。')
    for dep in deps:
        did = r.identifier(dep['CPDeploymentId'])
        if dep['ParentId']!=oid:
            raise ValueError('部署归属错误。')
        if not dep['TargetDeploymentHeaderId']:
            continue
        hid = r.identifier(dep['TargetDeploymentHeaderId'])
        h = await bp.one("SELECT TOP 2 TargetDeploymentHeaderId,ParentId,Status,Owner,ChangeCount,LastUpdatedDateGMT "
            f"FROM TargetDeploymentHeader WHERE TargetDeploymentHeaderId='{hid}'")
        items = await r.query_rows("SELECT TOP 21 TargetDeploymentId,ParentId,ChangeCount,TargetSystemId,"
            "TrackableObjectId,ExportHeaderId,ExportTargetId,ImportSequence,Owner,Status,LastUpdatedDateGMT "
            f"FROM TargetDeployment WHERE ParentId='{hid}' ORDER BY TargetDeploymentId")
        if (h['ParentId']!=did or h['TargetDeploymentHeaderId']!=hid or len(items)>20
                or any(i['ParentId']!=hid or i['TrackableObjectId']!=oid for i in items)):
            raise ValueError('部署头、明细归属或数量异常。')
        dep.update(header=h,details=items)
    return dict(package=row,targets=targets,deployments=deps,activations=acts,
                delivery_status={'1':'Locked','2':'Completed','3':'Error','4':'Reprocess','5':'Pending'},
                scope='仅本地记录，导出成功不代表目标已激活。')


async def reprocess(a,b):
    row = b['package']
    if len(b['deployments'])!=1:
        raise ValueError('仅支持唯一部署。')
    dep = b['deployments'][0]
    h,items = dep['header'],dep['details']
    ids = [r.identifier(i['TargetDeploymentId']) for i in items]
    owner = r.name(row['OwnerName'])
    if (bp.number(row['Status'])!=2 or dep['CPDeploymentId']!=r.identifier(a['deployment_id'])
            or h['TargetDeploymentHeaderId']!=r.identifier(a['header_id'])
            or not ids or len(set(ids))!=len(ids) or sorted(ids)!=sorted(a['detail_ids'])
            or any(bp.number(i['Status'])!=3 or i['Owner'] not in (None,'',owner) for i in [h,*items])):
        raise ValueError('仅允许完整、无其他所有者的全失败部署头。')
    for item in items:
        eid,tid = (bp.number(item[k]) for k in ('ExportHeaderId','ExportTargetId'))
        if not (0<eid<=2147483647 and 0<tid<=2147483647 and item['TargetSystemId']==a['target_system_id']):
            raise ValueError('导出键或目标错误。')
        match = await bp.one("SELECT TOP 2 TargetDeploymentId FROM TargetDeployment "
            f"WHERE ExportHeaderId={eid} AND ExportTargetId={tid}")
        export = await bp.one("SELECT TOP 2 t.TargetSystemId,t.TrackableObjectId,h.ExportImportName,h.Status,"
            "h.ExportImportType FROM ExportImportTarget t JOIN ExportImportHeader h "
            "ON h.ExportImportHeaderId=t.ExportImportHeaderId "
            f"WHERE t.ExportImportHeaderId={eid} AND t.ExportImportTargetId={tid}")
        if (match['TargetDeploymentId']!=item['TargetDeploymentId'] or export['TargetSystemId']!=item['TargetSystemId']
                or export['TrackableObjectId']!=row['ChangePackageId'] or bp.number(export['ExportImportType'])!=1
                or bp.number(export['Status'])!=2 or not export['ExportImportName']
                or export['ExportImportName'] not in (dep['ChangePackageExportName'],dep['ModelingInstanceExportName'])):
            raise ValueError('未匹配原包已完成导出。')
        item['export']=export


async def activate(a,b):
    row = b['package']
    names = [r.name(a[k]) for k in ('import_name','import_set_name')]
    if (bp.number(row['HasFile'])!=1 or any(n!=a[k] for n,k in zip(names,('import_name','import_set_name')))
            or bp.number(row['CPImportStatus'])!=1 or row['SourceSystemName']!=r.name(a['source_system_name'])
            or not re.fullmatch(r'[A-Za-z0-9_-][A-Za-z0-9_.-]*[.]xml',row['FileName'] or '',re.I)
            or b['deployments'] or len({n.casefold() for n in names})!=2):
        raise ValueError('需要本地待激活包、安全文件名和两个不同的新名称。')
    oid = row['ChangePackageId']
    if await r.query_rows("SELECT 1 AS Blocked WHERE EXISTS (SELECT 1 FROM ChangePackagePreReqChangePkgs "
            f"WHERE ChangePackageId='{oid}') OR EXISTS (SELECT 1 FROM ModelingInstanceLock WHERE ChangePackageId='{oid}')"):
        raise ValueError('存在前置包或锁定。')
    prev = await bp.one("SELECT TOP 2 ExportImportHeaderId,ExportImportName,ExportImportType,Status,ExportSiteName,"
        "TrackableObjectName,LastUpdateDateGMT FROM ExportImportHeader WHERE ExportImportName="+literal(r.name(a['package_import_name'])))
    values = ','.join(map(literal,names))
    if (prev['TrackableObjectName']!=row['Name'] or prev['ExportSiteName']!=row['SourceSystemName']
            or bp.number(prev['ExportImportType'])!=2 or bp.number(prev['Status'])!=2
            or await r.query_rows(f"SELECT TOP 1 ExportImportName FROM ExportImportHeader WHERE ExportImportName IN ({values})")
            or await r.query_rows(f"SELECT TOP 1 CPActivationId FROM CPActivation WHERE ImportName IN ({values}) OR ImportSetName IN ({values})")):
        raise ValueError('原导入证据不匹配或新名称已占用。')
    b['original_import']=prev


async def source(a):
    b = await context(a['package_name'],a['package_id'])
    row = b['package']
    oid = row['ChangePackageId']
    r.identifier(row['OwnerId'])
    if (b['activations'] or row['CollaboratorDataId'] or await r.query_rows(
            f"SELECT TOP 1 ApprovalSheetId FROM ApprovalSheet WHERE ParentId='{oid}'")):
        raise ValueError('不支持已有激活、协作或审批的包。')
    if a['action']=='activate':
        await activate(a,b)
        return b
    target = await approval.target_for(oid)
    tid = r.identifier(a['target_system_id'])
    if target['TargetSystemId']!=tid or len(b['targets'])!=1:
        raise ValueError('仅允许指定的单一目标。')
    bp.reject_flags(await bp.one(f"SELECT TOP 2 IsSourceSystem FROM TargetSystem WHERE TargetSystemId='{tid}'"),'IsSourceSystem')
    b['target']=target
    if a['action']=='reprocess':
        await reprocess(a,b)
        return b
    if (b['deployments'] or row['ExportRequestDateGMT'] or row['SourceSystemName'] or bp.number(row['HasFile'])
            or any(bp.number(row[k] or 0) for k in ('ExportCount','CPExportStatus','CPImportStatus'))
            or bp.number(row['Status'])!=1):
        raise ValueError('只支持首次部署打开的本地原包。')
    p = await bp.package(a,allow_content=True,approval=True)
    if p['WorkflowStepId']!=r.identifier(a['step_id']) or p['OwnerId']!=row['OwnerId']:
        raise ValueError('当前步骤或所有者变化。')
    wid=p['WorkflowId']
    b.update(current=p,workflow=await bp.workflow(wid,a['workflow_revision']),**await bp.package_members(p))
    b.update(await forward_path(a,p,wid))
    return b


async def forward_path(a,row,wid):
    step = await bp.step(wid,row['WorkflowStepId'],1)
    dest = await bp.step(wid,a['to_step_id'],1)
    if (step['SpecId']!=row['SpecId'] or step['DefaultPathId']!=r.identifier(a['path_id'])
            or bp.number(dest['Sequence'])<=bp.number(step['Sequence'])
            or await r.query_rows(f"SELECT TOP 1 WorkflowStepId FROM WorkflowStepPathSelectors WHERE WorkflowStepId='{step['WorkflowStepId']}'")):
        raise ValueError('仅支持无选择器的前向默认路径。')
    path = await bp.one("SELECT TOP 2 PathId,FromStepId,ToStepId,ChangeCount,IsFrozen,TxnDetailsId,ReturnToStepId,"
        f"EndReworkStepId,ReEntryStepId FROM Path WHERE FromStepId='{step['WorkflowStepId']}'")
    bp.reject_flags(path,'IsFrozen')
    if (path['PathId']!=step['DefaultPathId'] or path['FromStepId']!=step['WorkflowStepId']
            or path['ToStepId']!=dest['WorkflowStepId']
            or any(path[k] for k in ('TxnDetailsId','ReturnToStepId','EndReworkStepId','ReEntryStepId'))):
        raise ValueError('自动移站路径不唯一、目标不符或有附加动作。')
    return dict(step=step,destination=dest,path=path)


def payload(a,b):
    row = b['package']
    ref = dict(instanceId=row['ChangePackageId'],name=row['Name'])
    note = a['_marker']+' '+r.text(a['comments'],'部署说明',120)
    if a['action']=='activate':
        return dict(changePackage=ref,comments=note,exportImportName=a['import_name'],
                    importSetName=a['import_set_name'],importAction=1,overrideExecuted=False)
    t=b['target']
    target=dict(instanceId=t['TargetSystemId'],name=t['SystemName'])
    if a['action']=='deploy':
        return dict(changePackage=ref,comments=note,serviceDetail=dict(targetSystems=[
            dict(targetSystem=target,targetSystemName=target['name'],isTargetSelected=True)]))
    state=dict(status=4,owner=row['OwnerName'],message=note)
    return dict(**state,comments=note,serviceDetails=[
        dict(**state,targetDeployment=dict(instanceId=i['TargetDeploymentId']),targetSystem=target,
             trackableObject=dict(instanceId=row['ChangePackageId'],cdoTypeName='ChangePackage'),
             exportHeaderId=bp.number(i['ExportHeaderId']),exportTargetId=bp.number(i['ExportTargetId']))
        for i in b['deployments'][0]['details']])


async def load_activation(body,row,headers):
    # Load computes both values on the server. Keep its local path out of persisted plans.
    raw=await r.request('POST','/api/ActivateChangePkg/PerformEvent',base_url=r.CAMSTAR_SHOPFLOOR_BASE_URL,
        body=dict(event=dict(eventName='Load'),inputData=dict(changePackage=body['changePackage'])),
        params={'$select':'Employee,User,ChangePackage,PreReqsActivatedFlag,ModelingImportFile'},
        bound_headers=headers,require_stable_session=True,response_formatter=r.raw_json)
    d=parse_reply(raw)
    file=d['ModelingImportFile']
    if (not isinstance(file,str) or not re.fullmatch(r'[A-Za-z]:[\\/][^:*?"<>|\x00-\x1f]+',file)
            or '..' in PureWindowsPath(file).parts or PureWindowsPath(file).name!=row['FileName']
            or r.ref_id(d['Employee'])!=row['OwnerId'] or r.ref_id(d['User'])!=row['OwnerId']
            or r.ref_id(d['ChangePackage'])!=row['ChangePackageId']
            or not r.sql_boolean(d['PreReqsActivatedFlag'],'前置激活')):
        raise ValueError('Load 未确认本地导入文件、责任人或前置状态。')
    return file


async def preview(service,body,b,headers):
    fields=['Employee','User','ProcessESignatures','ESigRequirement','ESigDetails','AdditionalESigReqs',
            'DataCollectionDef','EmailGroup']+[k[0].upper()+k[1:] for k in body]
    expand='ServiceDetails'
    if service!='TrackTargetDeployment':
        fields.extend(['ChangePackageHeader','IsApprovalRequired','IsRouteRequired','IsCollaborator'])
        expand='ChangePackageHeader'
        if service=='DeployChangePkg':
            expand+=',ServiceDetail($expand=TargetSystems)'

    raw=await r.request('POST','/api/'+service,base_url=r.CAMSTAR_SHOPFLOOR_BASE_URL,body=body,
        params={'execute':'false','$select':','.join(fields),'$expand':expand},
        bound_headers=headers,require_stable_session=True,response_formatter=r.raw_json)
    d=parse_reply(raw)
    row=b['package']
    if (not wire_matches(body,d) or r.ref_id(d['Employee'])!=row['OwnerId'] or r.ref_id(d['User'])!=row['OwnerId']
            or not r.sql_boolean(d['ProcessESignatures'],'签名')
            or any(d[k] not in (None,[]) for k in ('ESigRequirement','ESigDetails','AdditionalESigReqs',
                                                   'DataCollectionDef','EmailGroup'))):
        raise ValueError('原生回显、当前所有者、签名、采集或通知不符。')
    if service!='TrackTargetDeployment':
        bp.reject_flags(d,'IsApprovalRequired','IsRouteRequired','IsCollaborator')
        if r.ref_id(d['ChangePackageHeader']['ChangePackage'])!=row['ChangePackageId']:
            raise ValueError('包头不匹配。')



async def snapshot(a,binding=None):
    action=a['action']
    service,typ=SERVICES[action]
    supplied={k for k in set.union(*INPUTS.values()) if a.get(k) is not None}
    if (supplied!=INPUTS[action] or a['allow_async_effects'] is not True or not a['comments'].strip()
            or not re.fullmatch('MCP-RES:[0-9a-f]{32}',a['_marker'])):
        raise ValueError('请仅提供该操作的完整参数、说明，并明确允许异步影响。')
    with verified_channel():
        b=await source(a)
        body=payload(a,b)
        headers=auth.capture_headers(service)
        file_hash=None
        if action=='activate':
            file=await load_activation(body,b['package'],headers)
            body.update(modelingImportFile=file,preReqsActivatedFlag=True)
            file_hash=hashlib.sha256(file.encode()).hexdigest()
        schema,schemas=await native_contract(service)
        required='status' if action=='reprocess' else 'changePackage'
        if (set(schema.get('required',[]))!={required}
                or normalize_modeling_payload(service,body,schema,schemas,strict=True)!=body):
            raise ValueError('部署契约不符。')
        await preview(service,body,b,headers)
        if action=='activate':
            body.pop('modelingImportFile')
            if binding is not None:
                binding['activation_file']=file
        if await source(a)!=b:
            raise ValueError('部署范围或状态已变化。')
        if binding is not None:
            binding['headers']=headers
    row=b['package']
    resources=['trackable:'+row['ChangePackageId']]
    resources.extend('package-object:'+m['ObjectInstanceId'].lower() for m in b.get('members',[]))
    if action=='activate':
        resources.extend('package-import:'+a[k].casefold() for k in ('import_name','import_set_name'))
    return dict(kind='package_deployment',action=action,service=service,name=row['Name'],resources=resources,
        method='POST',path='/api/'+service,execute_params={'execute':'true'},body=body,before=b,
        expected=dict(request_only=True,automatic_move=action=='deploy',to_step_id=a.get('to_step_id'),
                      effects={'deploy':'导出包及成员并可能远程交付','activate':'异步导入，冲突中止',
                               'reprocess':'整头请求重新交付'}[action]),
        native_preview=dict(employee_id=row['OwnerId'],transaction_type=typ,activation_file_sha256=file_hash))


async def receipt(snap):
    action,body=snap['action'],snap['body']
    service,typ=SERVICES[action]
    b=snap['before']
    row=b['package']
    oid=row['ChangePackageId']
    now=await context(row['Name'],oid)
    result=dict(verified_success=False,retry_allowed=False,current=now,request_only=True,
                note='仅核验请求，不推断目标交付或激活完成。')
    history=await r.query_rows("SELECT TOP 2 HistoryMainlineId,HistoryId,TxnId,EmployeeId,Comments,TxnType,"
        "TxnTypeName,ReversalStatus FROM HistoryMainline WHERE Comments="+literal(body['comments'])+f" AND TxnType={typ}")
    if len(history)!=1:
        return result
    h=history[0]
    if (h['EmployeeId']!=row['OwnerId'] or h['Comments']!=body['comments'] or bp.number(h['TxnType'])!=typ
            or h['TxnTypeName']!=service or bp.number(h['ReversalStatus'])!=1):
        return result
    mid,txn=r.identifier(h['HistoryMainlineId']),r.identifier(h['TxnId'])
    if action=='reprocess':
        rows=await r.query_rows("SELECT TOP 21 ExportHeaderId,ExportTargetId,Message,Owner,Status "
            f"FROM TrackTargetDeploymentHistory WHERE HistoryMainlineId='{mid}' AND TxnId='{txn}'")
        expected=sorted((i['exportHeaderId'],i['exportTargetId']) for i in body['serviceDetails'])
        deps=now['deployments']
        old=b['deployments'][0]
        if (len(deps)!=1 or deps[0]['CPDeploymentId']!=old['CPDeploymentId']
                or deps[0]['TargetDeploymentHeaderId']!=old['TargetDeploymentHeaderId']
                or bp.number(deps[0]['header']['Status'])!=4
                or sorted((bp.number(i['ExportHeaderId']),bp.number(i['ExportTargetId'])) for i in rows)!=expected
                or any(i['Message']!=body['message'] or i['Owner']!=body['owner'] or bp.number(i['Status'])!=4 for i in rows)
                or [i['TargetDeploymentId'] for i in deps[0]['details']]!=[i['TargetDeploymentId'] for i in old['details']]
                or any(bp.number(i['Status'])!=4 for i in deps[0]['details'])):
            return result
    else:
        extra=',ExportImportName,ImportAction,OverrideExecuted' if action=='activate' else ''
        rows=await r.query_rows(f"SELECT TOP 2 ChangePackageName{extra} FROM {service}History "
            f"WHERE ParentId='{mid}' AND TxnId='{txn}' AND HistoryId='{oid}'")
        if h['HistoryId']!=oid or len(rows)!=1 or rows[0]['ChangePackageName']!=row['Name']:
            return result
        if action=='activate':
            acts=now['activations']
            if (len(acts)!=1 or acts[0]['ParentId']!=oid or not acts[0]['ImportRequestDate']
                    or acts[0]['ImportName']!=body['exportImportName'] or acts[0]['ImportSetName']!=body['importSetName']
                    or rows[0]['ExportImportName']!=body['exportImportName'] or bp.number(rows[0]['ImportAction'])!=1
                    or r.sql_boolean(rows[0]['OverrideExecuted'],'覆盖')):
                return result
        else:
            deps=now['deployments']
            if len(deps)!=1 or not all(deps[0][k] for k in ('ChangePackageExportName','ModelingInstanceExportName','ExportRequestDateGMT')):
                return result
            did=r.identifier(deps[0]['CPDeploymentId'])
            targets=await r.query_rows(f"SELECT TOP 2 TargetSystemId FROM DeployToTargets WHERE ParentId='{did}'")
            step=await bp.one("SELECT TOP 2 s.WorkflowStepId FROM ChangePackage p JOIN TrackableObjectCurrentStatus s "
                f"ON s.TrackableObjectCurrentStatusId=p.CurrentStatusId WHERE p.ChangePackageId='{oid}'")
            if targets!=[dict(TargetSystemId=b['target']['TargetSystemId'])] or step['WorkflowStepId']!=snap['expected']['to_step_id']:
                return result
    return dict(result,verified_success=True,history_id=mid)
