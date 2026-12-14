"""Single empty change package status changes, without workflow movement."""
import re

from core.modeling_payload import normalize_modeling_payload
from tools import business_execution as bp, resource_operations as r
from tools.component_corrections import native_contract
from tools.quality import literal
from tools.quality_plans import wire_matches

# Service, CDO, source, target. PackageStatusEnum 8627.
TRANSITIONS = {'reopen':('OpenCPStatus',8735,0,1),
               'close':('CloseCPStatus',8709,1,0),
               'void':('VoidCPStatus',8710,1,4)}


async def source(a,*,allow_content=False):
    row = await bp.package(a,allow_content=allow_content)
    oid = r.identifier(row['ChangePackageId'])
    if (bp.number(row['Status'])!=TRANSITIONS[a['action']][2]
            or row['WorkflowStepId']!=r.identifier(a['step_id'])):
        raise ValueError('原变更包状态或当前步骤不符。')
    meta = await bp.one("SELECT TOP 2 ChangePackageId,CollaboratorDataId,ExportRequestDateGMT,"
        f"ModelingImportFile,ExportCount FROM ChangePackage WHERE ChangePackageId='{oid}'")
    if (meta['ChangePackageId']!=oid or meta['CollaboratorDataId'] or meta['ExportRequestDateGMT']
            or meta['ModelingImportFile'] or bp.number(meta['ExportCount'])!=0):
        raise ValueError('存在协作、导入或导出记录。')
    wf = await bp.workflow(row['WorkflowId'],a['workflow_revision'])
    # Reopening derives its target from the current spec. Require an Open step for all three.
    step = await bp.step(row['WorkflowId'],row['WorkflowStepId'],1)
    if row['SpecId']!=step['SpecId']:
        raise ValueError('当前规范与流程步骤不一致。')
    return dict(package=row,workflow=wf,step=step,metadata=meta)


async def preview_member(action,body,row):
    service = TRANSITIONS[action][0]
    fields = ('ChangePackage','PrintLabels','Status','Employee','EmailGroup','DataCollectionDef',
              'IsApprovalRequired','IsRouteRequired','IsCollaborator','LockInstances')
    d = await r.guarded_preview(service,body,fields)
    bp.reject_flags(d,'IsApprovalRequired','IsRouteRequired','IsCollaborator')
    if (not wire_matches(body,d) or r.ref_id(d['Employee'])!=row['OwnerId']
            or r.sql_boolean(d['LockInstances'],'实例锁')!=(action=='reopen')
            or any(d[k] not in (None,[]) for k in ('EmailGroup','DataCollectionDef','ESigRequirement','AdditionalESigReqs'))):
        raise ValueError('预检身份、状态、锁、通知、签名或采集要求不符。')
    return d['LockInstances']


async def snapshot(a):
    service,typ,old,new = TRANSITIONS[a['action']]
    marker = a['_marker']
    note = r.text(a['comments'],'原因',180)
    if not note.strip() or not re.fullmatch('MCP-RES:[0-9a-f]{32}',marker):
        raise ValueError('请提供明确原因。')
    before = await source(a)
    row = before['package']
    oid = row['ChangePackageId']
    body = dict(changePackage=dict(instanceId=oid,name=row['Name']),comments=marker+' '+note,
                printLabels=False,status=new)
    schema,schemas = await native_contract(service)
    prop = schema['properties']['status']
    if (not prop['description'].startswith(f'CdoId: {typ};') or prop.get('readOnly')
            or set(schema['required'])!={'changePackage'}
            or normalize_modeling_payload(service,body,schema,schemas,strict=True)!=body):
        raise ValueError('变更包服务契约与目标状态不符。')
    lock = await preview_member(a['action'],body,row)
    if await source(a)!=before:
        raise ValueError('预检期间变更包或流程发生变化。')
    return dict(kind='package_status',action=a['action'],service=service,name=row['Name'],
                resources=['trackable:'+oid],method='POST',path='/api/'+service,execute_params={'execute':'true'},
                body=body,before=before,expected=dict(from_status=old,to_status=new,step_id=row['WorkflowStepId']),
                native_preview=dict(employee_id=row['OwnerId'],echo_verified=True,lock_instances=lock))


async def receipt(snap):
    service,_,_,target = TRANSITIONS[snap['action']]
    prev = snap['before']['package']
    comment = snap['body']['comments']
    header = await bp.one('SELECT TOP 2 HistoryMainlineId,HistoryId,TxnId,EmployeeId,Comments,TxnTypeName,'
        'TxnServiceName,TxnParentTypeName,ReversalStatus FROM HistoryMainline WHERE Comments='+literal(comment))
    return await verify_member(prev,header,comment,service,target)


async def verify_member(prev,header,comment,service,target,parent=None):
    oid = r.identifier(prev['ChangePackageId'])
    mid,txn = r.identifier(header['HistoryMainlineId']),r.identifier(header['TxnId'])
    if parent:
        valid_type = ((header['TxnTypeName']==service and header['TxnParentTypeName']==parent
                       and header['TxnServiceName'] in (parent,service))
                      or (header['TxnTypeName']==parent and header['TxnServiceName']==parent
                          and not header['TxnParentTypeName']))
    else:
        valid_type = (header['TxnTypeName']==service and header['TxnServiceName']==service
                      and not header['TxnParentTypeName'])
    if (header['HistoryId']!=oid or header['Comments']!=comment or header['EmployeeId']!=prev['OwnerId']
            or not valid_type or bp.number(header['ReversalStatus'])!=1):
        raise ValueError('主历史身份、员工、事务类型或冲销状态不符。')
    detail = await bp.one('SELECT TOP 2 ChangePackageStatusHistoryId,HistoryMainlineId,HistoryId,TxnId,ToStatus '
                          f"FROM ChangePackageStatusHistory WHERE HistoryMainlineId='{mid}'")
    r.identifier(detail['ChangePackageStatusHistoryId'])
    if (detail['HistoryMainlineId']!=mid or detail['HistoryId']!=oid or detail['TxnId']!=txn
            or bp.number(detail['ToStatus'])!=target):
        raise ValueError('状态历史与原事务不符。')
    after = await bp.package(dict(kind='package_status',package_id=oid,package_name=prev['Name'],
                                  workflow_id=prev['WorkflowId']))
    if (bp.number(after['Status'])!=target or bp.number(after['ChangeCount'])<=bp.number(prev['ChangeCount'])
            or any(after[k]!=prev[k] for k in ('CurrentStatusId','WorkflowStepId','SpecId','OwnerId','LastMoveDateGMT'))):
        raise ValueError('变更包状态、版本或流程位置不符。')
    return dict(verified_success=True,transaction_id=txn,object_id=oid,service=service,
                verification_basis='package_status_history_and_state',
                evidence=dict(header=header,detail=detail,after=after))
