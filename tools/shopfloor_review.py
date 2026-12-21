"""Fixed read events and selections for services with destructive or external effects."""
from core.signature_channel import verified_channel
from tools import business_execution as bp, resource_operations as r, package_approval as approval
from tools import quality_approval_authorization as auth, quality_spc_config as charts
from tools.shopfloor_exchange import event,exact
from tools.quality_event_update import parse_reply
from tools.quality import literal
from tools.modeling_details import _has_next_link


async def candidates(service,field,body):
    raw=await r.request('POST','/api/'+service+'/RequestSelectionValues',base_url=r.CAMSTAR_SHOPFLOOR_BASE_URL,
        body=body,params={'selectionValuesExpression':field},response_formatter=r.raw_json,
        bound_headers=auth.capture_headers(service),require_stable_session=True)
    data=parse_reply(raw)
    selection=data[field]
    rows=selection['SelectionValuesEx']
    if (not isinstance(rows,list) or len(rows)>100 or _has_next_link(data)
            or any(str(selection[k])!=str(len(rows)) for k in ('RecordCount','RowCount'))):
        raise ValueError('原生候选未完整返回。')
    ids=[r.ref_id(i) for i in rows]
    if len(set(ids))!=len(ids):
        raise ValueError('候选重复。')
    return rows


async def decisions(package,kind,entry_id):
    service={'signature':'SignatureApproval','plm':'PLMApprovePackage'}[kind]
    oid=r.identifier(package['ChangePackageId'])
    sheet=await approval.sheet_for(oid)
    sid=r.identifier(sheet['ApprovalSheetId'])
    eid=r.identifier(entry_id)
    entries=[e for e in sheet['entries'] if e['ApprovalSheetEntryId']==eid]
    if (sheet['IsFrozen'] or sheet['Status']!=10 or len(entries)!=1 or entries[0]['Status']!=10
            or entries[0]['IsFrozen'] or not sheet['decision_list'] or sheet['decision_list']['IsFrozen']):
        raise ValueError('必须指定当前路由中的有效审批表条目。')
    body=dict(trackableObject=dict(instanceId=oid,cdoTypeName='ChangePackage'),
              approvalSheet=dict(instanceId=sid,name=sheet['ApprovalSheetName']),
              approvalSheetEntry=dict(instanceId=eid))
    options=await candidates(service,'ApprovalDecision',body)
    allowed={i['ApprovalDecisionId']:i for i in sheet['allowed_decisions'] if not i['IsFrozen']}
    result=[]
    for i in options:
        key=r.ref_id(i)
        if key not in allowed or i['Name']!=allowed[key]['ApprovalDecisionName']:
            raise ValueError('原生决策与审批表不符。')
        result.append(allowed[key])
    if await approval.sheet_for(oid)!=sheet:
        raise ValueError('审批表已变化。')
    return dict(service=service,entry_id=eid,options=result,approval_authorized=False,
                note='仅返回候选，未签批、未代签或移站。')


async def permissions(page_id,page_name,role_id,role_name):
    pid,rid=r.identifier(page_id),r.identifier(role_id)
    page=await bp.one("SELECT TOP 2 UIVirtualPageId,UIVirtualPageName,ChangeCount,IsFrozen FROM UIVirtualPage "
                      f"WHERE UIVirtualPageId='{pid}'")
    role=await bp.one(f"SELECT TOP 2 RoleId,RoleName,ChangeCount,IsFrozen FROM RoleDef WHERE RoleId='{rid}'")
    if (page['UIVirtualPageId']!=pid or role['RoleId']!=rid or role['RoleName']!=exact(role_name)
            or page['UIVirtualPageName']!=exact(page_name)):
        raise ValueError('门户页面或角色不匹配。')
    bp.reject_flags(page,'IsFrozen')
    bp.reject_flags(role,'IsFrozen')
    rows=await r.query_rows("SELECT TOP 2 RolePermissionId,RoleId,ObjectInstanceId,PermissionType,IsFrozen,ChangeCount "
        f"FROM RolePermission WHERE RoleId='{rid}' AND ObjectInstanceId='{pid}' AND PermissionType=200")
    if len(rows)>1:
        raise ValueError('直接权限不唯一。')
    modes=[]
    if rows:
        key=r.identifier(rows[0]['RolePermissionId'])
        modes=await r.query_rows("SELECT TOP 51 Sequence,Modes FROM RolePermissionModes "
                                 f"WHERE RolePermissionId='{key}' ORDER BY Sequence")
        if len(modes)>50:
            raise ValueError('权限模式超过上限。')
    options=await candidates('AssignPermissions','Role',dict(objectInstanceId=dict(instanceId=pid,name=page_name)))
    return dict(page=page,role=role,direct=rows,modes=modes,role_candidate=any(r.ref_id(i)==rid for i in options),
                note='仅门户页直接权限和角色候选，不推断有效权限，不授予或撤销。')


async def subject(kind,key,name):
    oid=r.identifier(key)
    if kind=='container':
        row=await bp.one("SELECT TOP 2 c.ContainerId AS ObjectId,c.ContainerName AS ObjectName,c.ChangeCount,"
            "c.LastRevTxnId,c.ParentContainerId,c.OriginalFactoryId,c.Status,c.CurrentStatusId,"
            "s.FactoryId,s.ResourceId,s.WorkflowStepId,s.StepEntryTxnId FROM Container c "
            f"JOIN CurrentStatus s ON c.CurrentStatusId=s.CurrentStatusId WHERE c.ContainerId='{oid}'")
    elif kind=='resource':
        row=await bp.one("SELECT TOP 2 r.ResourceId AS ObjectId,r.ResourceName AS ObjectName,r.ChangeCount,"
            "r.FactoryId,r.ProductionStatusId,p.LastRevTxnId,p.LastActivityDateGMT FROM ResourceDef r "
            "JOIN ProductionStatus p ON p.ProductionStatusId=r.ProductionStatusId AND p.ResourceId=r.ResourceId "
            f"WHERE r.ResourceId='{oid}'")
    else:
        raise ValueError('对象类型无效。')
    if row['ObjectId']!=oid or row['ObjectName']!=exact(name):
        raise ValueError('对象身份不符。')
    return row


async def reversal(kind,key,name):
    row=await subject(kind,key,name)
    service={'container':'ContainerTxnRev','resource':'ResourceTxnRev'}[kind]
    result=dict(service=service,subject=row,can_execute=False,
                note='仅核对最后可冲销事务及全部关联主历史。未还原或删除对象。')
    if kind=='container' and str(row.get('Status'))=='2':
        return dict(result,history=[],reversible=False,note='容器已关闭（Status=2），不支持冲销；无需重试。')
    if not row['LastRevTxnId']:
        return dict(result,history=[])
    tx=r.identifier(row['LastRevTxnId'])
    sql=("SELECT TOP 51 HistoryMainlineId,HistoryId,TxnId,TxnTypeName,TxnDateGMT,ContainerId,ResourceId,ReversalStatus "
         f"FROM HistoryMainline WHERE TxnId='{tx}' ORDER BY HistoryMainlineId")
    rows=await r.query_rows(sql)
    if (not 1<=len(rows)<=50 or any(i['TxnId']!=tx for i in rows)
            or not any(i[kind.title()+'Id']==key for i in rows)):
        raise ValueError('原事务及关联范围无法完整核对。')
    d=await event(service,'GetLastTxnHistory',{kind:dict(instanceId=key,name=name)},
                  kind.title()+',HistoryCDOs',auth.capture_headers(service))
    if (r.ref_id(d[kind.title()])!=key or not isinstance(d['HistoryCDOs'],list)
            or sorted(r.ref_id(i) for i in d['HistoryCDOs'])!=sorted(r.identifier(i['HistoryMainlineId']) for i in rows)
            or await subject(kind,key,name)!=row or await r.query_rows(sql)!=rows):
        raise ValueError('原生历史范围或当前对象已变化。')
    return dict(result,history=rows)


async def remote(key,name):
    row=await subject('container',key,name)
    factory=r.identifier(row['FactoryId'])
    origin=r.identifier(row['OriginalFactoryId'])
    roots=await r.query_rows("SELECT TOP 21 HistoryMainlineId,TxnId,TxnTypeName,FactoryId,TxnDateGMT,ReversalStatus "
        f"FROM HistoryMainline WHERE ContainerId='{key}' AND TxnType IN (2400,6963) ORDER BY TxnDateGMT DESC")
    if len(roots)>20:
        raise ValueError('开工历史超过上限。')
    d=await event('RemoteStart','Load',dict(container=dict(instanceId=key,name=name)),
                  'Container,IsRemoteService',auth.capture_headers('RemoteStart'))
    if r.ref_id(d['Container'])!=key or await subject('container',key,name)!=row:
        raise ValueError('远端开工上下文不符。')
    return dict(subject=row,start_history=roots,factory_changed=factory!=origin,
                remote_service=r.sql_boolean(d['IsRemoteService'],'远端服务'),
                note='仅本地容器及开工历史，未核实对端接收或调用开工。')


async def inline_spc(definition_id,container_id,container_name):
    did=r.identifier(definition_id)
    row=await subject('container',container_id,container_name)
    sql=("SELECT TOP 2 d.DataCollectionDefId,d.DataCollectionDefRevision,b.DataCollectionDefName,"
         "d.SPCChartDefGroupId,d.ChangeCount,d.UseSPCMatrix FROM DataCollectionDef d JOIN DataCollectionDefBase b "
         f"ON b.DataCollectionDefBaseId=d.DataCollectionDefBaseId WHERE d.DataCollectionDefId='{did}'")
    definition=await bp.one(sql)
    bp.reject_flags(definition,'UseSPCMatrix')
    gid=r.identifier(definition['SPCChartDefGroupId'])
    async def group():
        g=await r.ReadContext(4).get('SPCChartDefGroups',gid,{'$expand':'ResolvedEntries'})
        entries=g['ResolvedEntries']
        if (r.ref_id(g)!=gid or _has_next_link(g) or not isinstance(entries,list) or not 1<=len(entries)<=10
                or len({r.ref_id(i) for i in entries})!=len(entries)):
            raise ValueError('仅支持完整的 1 至 10 个直接解析图成员。')
        return [(r.ref_id(i),i['Name']) for i in entries]
    items=await group()
    body=dict(container=dict(instanceId=container_id,name=container_name),
              dataCollectionDef=dict(instanceId=did,name=definition['DataCollectionDefName'],
                                     revision=definition['DataCollectionDefRevision'],useROR=False))
    d=await event('InlineSPCTxn','Load',body,'Container,DataCollectionDef,Resource',auth.capture_headers('InlineSPCTxn'))
    if (r.ref_id(d['Container'])!=container_id or r.ref_id(d['DataCollectionDef'])!=did
            or d.get('Resource') and r.ref_id(d['Resource'])!=row['ResourceId']):
        raise ValueError('原生容器、采集定义或资源不符。')
    members=[]
    for cid,name in items:
        chart=await charts.read_chart(name,cid)
        if not chart:
            raise ValueError('图成员不存在。')
        members.append(dict(id=cid,name=name,flags=chart['flags']))
    if await group()!=items or await bp.one(sql)!=definition or await subject('container',container_id,container_name)!=row:
        raise ValueError('读取期间采集上下文变化。')
    return dict(definition=definition,charts=members,resource_id=row['ResourceId'],execution_enabled=False,
                note='按组列出副作用配置，不执行引擎、挂起、资源状态变更或通知。')
