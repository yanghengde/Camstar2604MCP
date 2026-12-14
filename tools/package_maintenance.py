"""Bound native change package creation, ECO/ECN maintenance and modeling membership."""
import re

from core.modeling_payload import normalize_modeling_payload
from tools import resource_operations as r, business_execution as bp, package_status as cp
from tools.component_corrections import native_contract
from tools.quality import literal
from tools.quality_plans import wire_matches

SERVICES = {'create':'StartChangePkg','update':'UpdateChangePkg','add':'AssignSingleCPContent',
            'add_batch':'AssignChangePkgContent','detach':'DetachSingleCPContent'}
TYPES = {'Operation':1550,'WorkCenter':1500,'UOM':2270,'Factory':1250}
CONTENT = {'add','add_batch','detach'}
FIELDS = 'CPModelingInstanceId,ParentId,ObjectInstanceId,ObjectName,ObjectType,ObjectTypeName,Revision,IsReference,IsROR,Sequence,ChangeCount,CDOTypeId'


def validate(a):
    action = a['action']
    if action not in SERVICES or not r.text(a['comments'],'原因',180).strip():
        raise ValueError('需要明确动作和原因。')
    if r.name(a['package_name'])!=a['package_name']:
        raise ValueError('包名须精确。')
    for key in ('workflow_id','step_id','owner_id'):
        r.identifier(a[key])
    r.name(a['workflow_revision'])
    if (action=='create')!=(a['package_id'] is None):
        raise ValueError('仅创建不传包 ID。')
    if action!='create':
        r.identifier(a['package_id'])
    if action in CONTENT:
        items = a['items']
        if a['ecoecn'] is not None or not isinstance(items,list) or not (
                2<=len(items)<=10 if action=='add_batch' else len(items)==1):
            raise ValueError('批量添加要求 2 至 10 项，单项操作仅一项，不能混改 ECO/ECN。')
        if len({r.identifier(i['object_id']).lower() for i in items})!=len(items):
            raise ValueError('建模对象 ID 重复。')
        for item in items:
            if item['object_type'] not in TYPES or r.name(item['object_name'])!=item['object_name']:
                raise ValueError('建模类型或名称无效。')
    elif a['items'] is not None or not r.text(a['ecoecn'],'ECO/ECN',40).strip():
        raise ValueError('创建或更新须明确 ECO/ECN，不能同时修改内容。')


async def contents(oid):
    rows = await r.query_rows(f"SELECT TOP 21 {FIELDS} FROM CPModelingInstance WHERE ParentId='{r.identifier(oid)}' "
                              "ORDER BY Sequence,CPModelingInstanceId")
    if len(rows)>20:
        raise ValueError('包内容超过 20 项。')
    for row in rows:
        if (not set(FIELDS.split(','))<=row.keys() or row['ParentId']!=oid or bp.number(row['CDOTypeId'])!=8506
                or bp.number(row['ObjectType'])!=TYPES.get(row['ObjectTypeName']) or row['Revision']):
            raise ValueError('含不支持的版本、类型或归属。')
        bp.reject_flags(row,'IsReference','IsROR')
        r.name(row['ObjectName'])
        bp.number(row['ChangeCount'])
    for field in ('CPModelingInstanceId','ObjectInstanceId'):
        if len({r.identifier(row[field]).lower() for row in rows})!=len(rows):
            raise ValueError('变更包成员身份重复。')
    return rows


async def context(package_name,package_id):
    name = r.name(package_name)
    sql = ("SELECT TOP 2 p.ChangePackageId,p.Name,p.CDOTypeId,p.ChangeCount,p.Status,p.OwnerId,p.OwnerName,"
           "p.CurrentStatusId,p.ECOECN,s.WorkflowId,s.WorkflowStepId,w.Revision,b.BusinessProcessWorkflowName "
           "FROM ChangePackage p JOIN TrackableObjectCurrentStatus s ON p.CurrentStatusId=s.TrackableObjectCurrentStatusId "
           "JOIN BusinessProcessWorkflow w ON w.BusinessProcessWorkflowId=s.WorkflowId "
           "JOIN BusinessProcessWorkflowBase b ON b.BusinessProcessWorkflowBaseId=w.BusinessProcessWorkflowBaseId "
           "WHERE p.Name="+literal(name))
    row = await bp.one(sql)
    oid = r.identifier(row['ChangePackageId'])
    if (row['Name']!=name or bp.number(row['CDOTypeId'])!=8477
            or package_id is not None and oid!=r.identifier(package_id)):
        raise ValueError('原变更包名称、ID 或类型不符。')
    members = await contents(oid)
    if await bp.one(sql)!=row or await contents(oid)!=members:
        raise ValueError('读取期间变更包或成员变化。')
    return dict(complete=True,package=row,members=members,member_count=len(members),execution_ready=False,
                identity=dict(package_id=oid,package_name=name,owner_id=r.identifier(row['OwnerId']),
                    workflow_id=r.identifier(row['WorkflowId']),workflow_revision=r.name(row['Revision']),
                    step_id=r.identifier(row['WorkflowStepId'])))


async def model(item):
    kind = item['object_type']
    typ = TYPES[kind]
    key = r.identifier(item['object_id'])
    row = await bp.one(f"SELECT TOP 2 {kind}Id AS ObjectInstanceId,{kind}Name AS ObjectName,CDOTypeId,"
                       f"ChangeCount,IsFrozen FROM {kind} WHERE {kind}Id='{key}'")
    if (row['ObjectInstanceId']!=key or row['ObjectName']!=item['object_name'] or bp.number(row['CDOTypeId'])!=typ
            or await r.query_rows(f"SELECT TOP 1 ModelingInstanceLockId FROM ModelingInstanceLock WHERE ParentId='{key}'")):
        raise ValueError('建模对象身份不符或已锁定。')
    bp.reject_flags(row,'IsFrozen')
    bp.number(row['ChangeCount'])
    return dict(row,ObjectTypeName=kind,ObjectType=typ)


async def binding(a):
    key = r.identifier(a['owner_id'])
    owner = await bp.one("SELECT TOP 2 EmployeeId,EmployeeName,ChangeCount,IsFrozen FROM Employee "
                         f"WHERE EmployeeId='{key}'")
    if owner['EmployeeId']!=key:
        raise ValueError('责任人不匹配。')
    bp.reject_flags(owner,'IsFrozen')
    r.name(owner['EmployeeName'])
    return owner


async def existing(a):
    # Reuse all status guards except the empty-package constraint for content reconciliation.
    args = dict(a,kind='package_status',action='close')
    state = await cp.source(args,allow_content=True)
    row = state['package']
    oid = r.identifier(a['package_id'])
    meta = await bp.one("SELECT TOP 2 ChangePackageId,CDOTypeId,ECOECN,OwnerRoleId,ReasonId,PriorityId,"
        f"PackageTypeId,PackageCreationTemplateId,RecommendedDeploymentDate FROM ChangePackage WHERE ChangePackageId='{oid}'")
    if (row['OwnerId']!=a['owner_id'] or meta['ChangePackageId']!=oid or bp.number(meta['CDOTypeId'])!=8477):
        raise ValueError('责任人或变更包类型不符。')
    state.update(attributes=meta,contents=await contents(oid))
    return state


async def source(a):
    owner = await binding(a)
    action = a['action']
    if action=='create':
        if await r.query_rows('SELECT TOP 1 ChangePackageId FROM ChangePackage WHERE Name='+literal(a['package_name'])):
            raise ValueError('包名已存在。')
        wid = r.identifier(a['workflow_id'])
        wf = await bp.workflow(wid,a['workflow_revision'])
        base = await bp.one("SELECT TOP 2 w.BusinessProcessWorkflowId,w.FirstStepId,b.BusinessProcessWorkflowName,"
            "b.ChangeCount AS BaseVersion FROM BusinessProcessWorkflow w JOIN BusinessProcessWorkflowBase b "
            f"ON w.BusinessProcessWorkflowBaseId=b.BusinessProcessWorkflowBaseId WHERE w.BusinessProcessWorkflowId='{wid}'")
        if base['BusinessProcessWorkflowId']!=wid or base['FirstStepId']!=a['step_id']:
            raise ValueError('须指定有效工作流的首步骤。')
        r.name(base['BusinessProcessWorkflowName'])
        return dict(owner=owner,workflow=wf,base=base,step=await bp.step(wid,a['step_id'],1),contents=[])
    state = await existing(a)
    state['owner'] = owner
    rows = state['contents']
    if action=='update':
        meta = state['attributes']
        if rows or meta['ECOECN']==a['ecoecn'] or any(meta[k] for k in (
                'OwnerRoleId','ReasonId','PriorityId','PackageTypeId','PackageCreationTemplateId','RecommendedDeploymentDate')):
            raise ValueError('只更新无附加配置空包的 ECO/ECN，禁止同值或覆盖配置。')
        return state
    if (action=='add_batch' and rows) or (action=='add' and len(rows)>=20):
        raise ValueError('批量分配仅允许空包，单项追加后最多 20 项。')
    models = [await model(i) for i in a['items']]
    for obj in models:
        key = obj['ObjectInstanceId']
        links = await r.query_rows("SELECT TOP 2 CPModelingInstanceId,ParentId FROM CPModelingInstance "
                                   f"WHERE ObjectInstanceId='{key}'")
        found = [row for row in rows if row['ObjectInstanceId']==key]
        if action=='detach':
            if (len(links)!=1 or len(found)!=1 or links[0]['ParentId']!=a['package_id']
                    or links[0]['CPModelingInstanceId']!=found[0]['CPModelingInstanceId']
                    or not matches(found[0],obj)):
                raise ValueError('只能移除唯一关联到当前包的原始直接成员。')
        elif links or found:
            raise ValueError('建模对象已有变更包关联。')
    state['models'] = models
    return state


def matches(row,obj):
    return (row['ObjectInstanceId']==obj['ObjectInstanceId'] and row['ObjectName']==obj['ObjectName']
            and row['ObjectTypeName']==obj['ObjectTypeName'] and bp.number(row['ObjectType'])==obj['ObjectType'])


def payload(a,b):
    action = a['action']
    marker = a['_marker']
    if not re.fullmatch('MCP-RES:[0-9a-f]{32}',marker):
        raise ValueError('事务标记不符。')
    body = dict(comments=marker+' '+a['comments'],printLabels=False)
    if action=='create':
        body.update(trackableName=a['package_name'],trackableObject=dict(name=a['package_name']),
                    workflow=dict(instanceId=a['workflow_id'],name=b['base']['BusinessProcessWorkflowName'],
                                  revision=a['workflow_revision']))
    else:
        body['changePackage'] = dict(name=a['package_name'],instanceId=a['package_id'])
    if action not in CONTENT:
        body.update(owner=dict(name=b['owner']['EmployeeName'],instanceId=a['owner_id']),ecoecn=a['ecoecn'],
                    lockInstances=False,notifyOwnerAllStateChanges=False,notifyOwnerRoleAllStateChgs=False)
    elif action=='add_batch':
        body['serviceDetail'] = dict(instances=[dict(objectName=m['ObjectName'],objectInstanceId=m['ObjectInstanceId'],
            objectType=m['ObjectType'],objectTypeName=m['ObjectTypeName'],isReference=False,isROR=False,sequence=i)
            for i,m in enumerate(b['models'],1)])
    else:
        body['serviceDetail'] = dict(modelingInstanceID=dict(instanceId=b['models'][0]['ObjectInstanceId']))
        if action=='detach':
            body['serviceDetail']['changePackages'] = [body['changePackage']]
    return body


async def snapshot(a):
    validate(a)
    action = a['action']
    service = SERVICES[action]
    before = await source(a)
    body = payload(a,before)
    schema,schemas = await native_contract(service)
    required = {'trackableObject','trackableName','workflow'} if action=='create' else {'changePackage'}
    if (set(schema['required'])!=required or any(schema['properties'][k].get('readOnly') for k in body)
            or normalize_modeling_payload(service,body,schema,schemas,strict=True)!=body):
        raise ValueError('变更包服务契约不匹配。')
    fields = ['Employee','EmailGroup','DataCollectionDef','PrintLabels']
    if action!='create':
        fields += ['ChangePackage','IsApprovalRequired','IsRouteRequired','IsCollaborator']
    if action in CONTENT:
        fields += ['ServiceDetail','IsPackageOwner']
    else:
        fields += ['Owner','ECOECN','LockInstances','NotifyOwnerAllStateChanges','NotifyOwnerRoleAllStateChgs',
                   'OwnerRole','PackageType','Priority','Reason','PackageCreationTemplate','PreReqChangePkgs',
                   'RecommendedDeploymentDate','Workflow']
        fields += ['TrackableName','TrackableObject'] if action=='create' else [
            'IsUpdateChangePkg','HasSpecApprovals','UseContentCollaborators']
    d = await r.guarded_preview(service,body,fields,expand='ServiceDetail' if action in CONTENT else None)
    if (not wire_matches(body,d) or r.ref_id(d['Employee'])!=a['owner_id']
            or any(d[k] not in (None,[]) for k in ('EmailGroup','DataCollectionDef','ESigRequirement','AdditionalESigReqs'))):
        raise ValueError('预检未回显原对象、员工或存在通知、采集、签名。')
    if action!='create':
        bp.reject_flags(d,'IsApprovalRequired','IsRouteRequired','IsCollaborator')
    if action in CONTENT:
        detail = d['ServiceDetail']
        if action=='add_batch' and any(line.get('IsBadReference') in (True,'true') or line.get('ErrorMessage')
                                       for line in detail['Instances']):
            raise ValueError('批量预检包含失效引用或成员错误。')
        if not r.sql_boolean(d['IsPackageOwner'],'变更包所有者') or detail.get('TargetSystems'):
            raise ValueError('不是包所有者或包含目标系统。')
        if action!='add_batch' and detail.get('Instances'):
            raise ValueError('单项预检派生额外明细。')
    else:
        if any(d[k] not in (None,[]) for k in ('OwnerRole','PackageType','Priority','Reason',
                'PackageCreationTemplate','PreReqChangePkgs','RecommendedDeploymentDate')):
            raise ValueError('出现额外模板或计划配置。')
        if action=='update':
            bp.reject_flags(d,'HasSpecApprovals','UseContentCollaborators')
            if not r.sql_boolean(d['IsUpdateChangePkg'],'更新权限') or r.ref_id(d['Workflow'])!=a['workflow_id']:
                raise ValueError('缺少更新权限或流程不符。')
    if await source(a)!=before:
        raise ValueError('原生预检期间变更包、对象或流程变化。')
    resources = ['package-name:'+a['package_name'].casefold()]
    if a['package_id']:
        resources.append('trackable:'+a['package_id'])
    resources.extend('package-object:'+obj['ObjectInstanceId'].lower() for obj in before.get('models',[]))
    return dict(kind='package_maintenance',service=service,action=action,name=a['package_name'],resources=resources,
        method='POST',path='/api/'+service,execute_params={'execute':'true'},body=body,before=before,
        expected={k:a[k] for k in ('workflow_id','workflow_revision','owner_id','step_id','package_id','package_name')},
        native_preview=dict(employee_id=a['owner_id'],echo_verified=True))


def verify_contents(action,before,after):
    old = {i['ObjectInstanceId']:i for i in before['contents']}
    current = {i['ObjectInstanceId']:i for i in after['contents']}
    changes = {m['ObjectInstanceId']:m for m in before['models']}
    expected = old.keys()-changes.keys() if action=='detach' else old.keys()|changes.keys()
    if current.keys()!=expected:
        raise ValueError('实际成员增删范围不符。')
    for key,row in current.items():
        if key in old:
            if row!=old[key]:
                raise ValueError('其他原始成员已变化。')
        elif not matches(row,changes[key]):
            raise ValueError('新增成员身份不符。')


async def receipt(snap):
    action = snap['action']
    service = SERVICES[action]
    a = dict(snap['expected'])
    before = snap['before']
    comment = snap['body']['comments']
    header = await bp.one('SELECT TOP 2 HistoryMainlineId,HistoryId,TxnId,EmployeeId,Comments,TxnTypeName,'
        'TxnServiceName,TxnParentTypeName,ReversalStatus FROM HistoryMainline WHERE Comments='+literal(comment))
    mid,txn = r.identifier(header['HistoryMainlineId']),r.identifier(header['TxnId'])
    oid = r.identifier(header['HistoryId'])
    if (header['Comments']!=comment or header['EmployeeId']!=a['owner_id'] or header['TxnTypeName']!=service
            or header['TxnServiceName']!=service or header['TxnParentTypeName'] or bp.number(header['ReversalStatus'])!=1):
        raise ValueError('主历史标记、责任人或事务类型不符。')
    if action=='create':
        found = await bp.one('SELECT TOP 2 ChangePackageId,Name FROM ChangePackage WHERE Name='+literal(a['package_name']))
        if found['Name']!=a['package_name'] or found['ChangePackageId']!=oid:
            raise ValueError('同名包与创建历史不符。')
        a['package_id'] = oid
    elif oid!=a['package_id']:
        raise ValueError('历史属于其他包。')
    table = 'AssignChangePkgContentHistory' if action in CONTENT else service+'History'
    pk = 'AssignChangePkgContentHistorId' if action in CONTENT else table+'Id'
    extra = '' if action in CONTENT else ',ECOECN,OwnerId'
    detail = await bp.one(f"SELECT TOP 2 {pk},ChangePackageName,ParentId,HistoryId,TxnId{extra} "
                          f"FROM {table} WHERE ParentId='{mid}'")
    r.identifier(detail[pk])
    if (detail['ParentId']!=mid or detail['HistoryId']!=oid or detail['TxnId']!=txn
            or detail['ChangePackageName']!=a['package_name']):
        raise ValueError('变更包明细与原事务不符。')
    after = await existing(a)
    if action!='create':
        prev,row = before['package'],after['package']
        if (bp.number(row['ChangeCount'])<=bp.number(prev['ChangeCount'])
                or any(row[k]!=prev[k] for k in ('CurrentStatusId','SpecId','LastMoveDateGMT'))):
            raise ValueError('包版本未推进或流程发生变化。')
    if action in CONTENT:
        if before['attributes']!=after['attributes']:
            raise ValueError('包属性发生变化。')
        verify_contents(action,before,after)
    else:
        if (after['contents'] or detail['OwnerId']!=a['owner_id'] or detail['ECOECN']!=snap['body']['ecoecn']
                or after['attributes']['ECOECN']!=detail['ECOECN']
                or action=='update' and after['attributes']!=dict(before['attributes'],ECOECN=detail['ECOECN'])):
            raise ValueError('包属性、内容或变更单号与计划不符。')
    return dict(verified_success=True,transaction_id=txn,object_id=oid,service=service,
                verification_basis='package_history_and_membership',member_count=len(after['contents']),
                evidence=dict(header=header,detail=detail,after=after))
