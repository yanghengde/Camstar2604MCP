"""Restricted base routes, selected explicitly. Never retry using a child endpoint."""
import httpx

from config import CAMSTAR_QUERY_BASE_URL
from core import http_client
from tools import catalog_connections as net, catalog_base_definition as direct
from tools import catalog_dispatch as dispatch, catalog_reads as reads, modeling_maintenance as native
from tools.modeling_details import raw_json
from tools.production_reporting import query_rows, sql_number, sql_boolean

VERSIONED = {'ERPBOMs','DateReqs','TaskLists'}
CHILDREN = {
    'ProcessLists': ('TaskLists',),
    'Applications': ('ChangeMgtApplications',),
    'Bills': ('ERPBOMs',),
    'MaintenanceReqs': ('DateReqs',),
    'NamedDataObjectEntitySubEntities': ('PriorityCodes','BonusReasons','Occupations','BillTypes'),
    'ObjectGroups': ('BonusReasonGroups',),
    'ProcessObjectTemplates': ('ActivityTemplates','PhaseTemplates','PlanTemplates'),
    'RevisionedObjectEntitySubEntities': ('ERPBOMs',),
    'UIProviderComponents': ('UIVirtualPages','WebParts'),
    'UserCodes': ('BonusReasons','Occupations','BillTypes','MaintenanceReasons'),
    'UserCodeWithWMs': ('PriorityCodes',),
}
REVISE = {'ProcessLists','MaintenanceReqs','Bills','RevisionedObjectEntitySubEntities'}
P535 = {
    ('ProcessLists','update'): '仅无任务和关联配置的 TaskLists 当前版，保留执行模式。',
    ('ProcessLists','revise'): '仅单版本空 TaskLists，保持执行模式和原当前版。',
    ('MaintenanceReqs','revise'): '仅单版本 DateReqs，无清单、分配、历史或提醒关联。核实原因、日期及原当前版。',
}
PREFIX = '#/components/schemas/'


def choices(g,action):
    if action=='update' or (action=='revise' and g in REVISE):
        return CHILDREN.get(g,())
    return ()


def reason(g,action):
    if g=='SetSessionFilterTags':
        return 'name 必填且只读，缺少会话目标绑定。'
    if g=='SPCControls':
        return '抽象类型，未取得可定位的持久实例。'
    if g=='DataTransports':
        return '基类要求凭据和传输类型，须使用已绑定的具体连接配置。'
    if g=='ProcessLists':
        return '须明确 executionMode、tasks 和 tasks-Expanded，未核实任务继承。'
    if action=='create':
        return '基类未声明可核实的新对象类型选择字段。请使用明确子类。'
    return '未核实保养周期、原因和清单的升版继承。'


def check(g,action,op,schemas,path):
    method=direct.METHODS[action]
    schema=native.request_body_schema(op,schemas,method,path)
    keys=op.get('parameters',[])
    if '200' not in op['responses'] or len(keys)!=int(action=='update'):
        raise ValueError
    if keys and (keys[0]['name']!='key' or keys[0]['in']!='path' or keys[0].get('required') is not True
                 or keys[0]['schema']['type']!='string'):
        raise ValueError
    if not choices(g,action):
        return schema
    model={'NamedDataObjectEntitySubEntities':'NamedDataObject','RevisionedObjectEntitySubEntities':'RevisionedObject'}.get(g,g[:-1])
    if op['requestBody']['content']['application/json']['schema'].get('$ref')!=PREFIX+model+'Entity':
        raise ValueError
    rev=g in REVISE or g=='MaintenanceReqs'
    required={'name','revision'} if rev else {'name'}
    if g=='MaintenanceReqs':
        required.add('maintenanceReason')
    if g=='ProcessLists':
        required.update(('executionMode','tasks','tasks-Expanded'))
        for field,suffix in [('tasks',''),('tasks-Expanded','ExpandedListItem')]:
            prop=schema['properties'][field]
            if (prop.get('type')!='array' or prop.get('readOnly') or prop.get('minItems',0)!=0
                    or prop['items'].get('$ref')!=PREFIX+'ProcessItemChanges'+suffix):
                raise ValueError
    if set(schema.get('required',[]))!=required:
        raise ValueError
    types={'name':'string','description':'string','notes':'string',
           'objectToChange':'RevisionedObjectRef' if rev else 'NamedObjectRef'}
    if rev:
        types.update(revision='string',isRevOfRcd='boolean')
    if g=='MaintenanceReqs':
        types['maintenanceReason']='NamedObjectRef'
    if g=='ProcessLists':
        types['executionMode']='integer'
    def validate(root,fields):
        for k,typ in fields.items():
            p=root['properties'][k]
            if p.get('readOnly') or (p.get('$ref')!=PREFIX+typ if typ.endswith('Ref') else p.get('type')!=typ):
                raise ValueError
    validate(schema,types)
    for typ in set(types.values()):
        if typ.endswith('Ref'):
            attrs=dict(instanceId='string',cdoTypeName='string',name='string')
            if typ=='RevisionedObjectRef':
                attrs.update(revision='string',useROR='boolean')
            validate(schemas[typ],attrs)
    return schema


TASK_LINKS = ('PrerequisiteTaskListId','IconId','isImageId','Instruction','ReportInstruction','VariantExpression',
              'WIPMsgDefMgrId','WorkstationGroupId','WorkstationId','SetupAccessId','FilterTags','ECO')
DATE_FIELDS = ('ScheduleDate','ScheduleDateGMT','TimeZone','WarningPeriod','TolerancePeriod','EstimatedDuration',
               'FirstMaintDateDue','FirstMaintDateDueGMT','EnforceChecklistSequence')
DATE_LINKS = ('BOMId','BOMBaseId','DataCollectionDefId','DataCollectionDefBaseId','DocumentSetId','ESigRequirementId',
              'JobModelId','WIPMsgDefMgrId','SetupAccessId','IconId','FilterTags','ECO','Frequency','SeedDate','EndDate',
              'RecurringDatePattern','RecurringDateType','DueEmailText','PendingEmailText','PastDueEmailText',
              'Qty','Qty2','UOMId','UOM2Id','DayOfMonth','DayOfWeek','MonthOfYear','Occurrences','CalculatedEndDate',
              'CalculatedEndDateGMT','EndDateGMT','SeedDateGMT','ToleranceQty','ToleranceQty2','WarningQty','WarningQty2')
DATE_DEPENDENCIES = ('A_MaintenanceReqChecklist','AssignedMaintReq','CompleteMaintHistoryDetails',
                     'MaintReqDueEmailTarget','MaintReqPastDueEmailTarget','MaintReqPendingEmailTarget')


def sql(child,key,revision_copy=False):
    reads.instance(key)
    if not any(child in group for group in CHILDREN.values()):
        raise ValueError
    cdo=child[:-1]
    table='MaintenanceReq' if child=='DateReqs' else cdo
    cols=['d.ChangeCount','d.IsFrozen','c.CDOName',f'd.[{table}Id] AS TargetId']
    source=f'[{table}] d'
    conditions=[f"d.[{table}Id]='{key}'",f"c.CDOName='{cdo}'",'c.IsAbstract=0',
                f"NOT EXISTS (SELECT 1 FROM ModelingInstanceLock l WHERE l.ParentId='{key}')",
                f"NOT EXISTS (SELECT 1 FROM CPModelingInstance p WHERE p.ObjectInstanceId='{key}')"]
    if child in VERSIONED:
        source+=f' JOIN [{table}Base] b ON b.[{table}BaseId]=d.[{table}BaseId]'
        cols.extend([f'b.[{table}Name] AS TargetName','b.RevOfRcdId AS CurrentId', 'd.Status',
                     f'd.{table}Revision AS Rev' if child in ('ERPBOMs','TaskLists') else 'd.Revision AS Rev'])
        if child=='DateReqs':
            source+=' JOIN MaintenanceReason m ON m.MaintenanceReasonId=d.MaintenanceReasonId'
            cols.extend(['m.MaintenanceReasonName AS ReasonName','d.MaintenanceReasonId AS ReasonId'])
            if revision_copy:
                cols.append('(SELECT COUNT_BIG(*) FROM MaintenanceReq v WHERE v.MaintenanceReqBaseId=d.MaintenanceReqBaseId) AS VersionCount')
                cols.extend('d.'+field for field in DATE_FIELDS)
                conditions.extend('d.'+field+' IS NULL' for field in DATE_LINKS)
                conditions.extend('NOT EXISTS (SELECT 1 FROM '+table_name+' x WHERE x.MaintenanceReqId=d.MaintenanceReqId)'
                                  for table_name in DATE_DEPENDENCIES)
        elif child=='TaskLists':
            cols.extend(['d.ExecutionMode','(SELECT COUNT_BIG(*) FROM TaskList v WHERE v.TaskListBaseId=d.TaskListBaseId) AS VersionCount'])
            conditions.append('NOT EXISTS (SELECT 1 FROM TaskItem i WHERE i.TaskListId=d.TaskListId)')
            conditions.extend('d.'+field+' IS NULL' for field in TASK_LINKS)
        else:
            cols.append('(SELECT COUNT_BIG(*) FROM ERPBOM v WHERE v.ERPBOMBaseId=d.ERPBOMBaseId) AS VersionCount')
            conditions.extend(['d.ExternallyControlled=0','d.ERPRouteId IS NULL','d.ERPRouteBaseId IS NULL',
                               'd.BillTypeId IS NULL','d.WIPMsgDefMgrId IS NULL',
                               'NOT EXISTS (SELECT 1 FROM BOMMaterialListItem i WHERE i.ERPBOMId=d.ERPBOMId)'])
    else:
        cols.append(f'd.[{table}Name] AS TargetName')
    if child in ('WebParts','UIVirtualPages'):
        conditions.append('d.DeveloperPersonalizationId IS NULL')
    if child=='BonusReasonGroups':
        conditions.extend(f"NOT EXISTS (SELECT 1 FROM {t} x WHERE x.NamedObjectGroupId='{key}')"
                          for t in ('NamedObjectGroupGroups','NamedObjectGroupEntries','NamedObjGrpDftForObjTypes'))
    return (f"SELECT {','.join(cols)} FROM {source} JOIN CDODefinition c ON c.CDODefID=d.CDOTypeId WHERE "
            +' AND '.join(conditions))


async def inspect(client,child,key,name,rev,current,revision_copy=False):
    versioned=child in VERSIONED
    path='/api/'+child
    cols='InstanceID,Name,IsFrozen,InstanceLocked,Description,Notes'
    if versioned:
        cols+=',Revision,IsRevOfRcd'
    if child=='TaskLists':
        cols+=',ExecutionMode,Tasks'
    row=await net.read(client,path+'/'+key,{'$select':cols})
    if (row['InstanceID']!=key or row['Name']!=name or row['InstanceLocked'] is not False or row['IsFrozen'] is not False
            or any(row[k] is not None and not isinstance(row[k],str) for k in ('Description','Notes'))):
        raise ValueError
    db,=await query_rows(sql(child,key,revision_copy))
    if child=='TaskLists' and (row['Tasks']!=[] or type(row['ExecutionMode']) is not int
            or row['ExecutionMode'] not in (1,2) or sql_number(db['ExecutionMode'],'mode',integer=True)!=row['ExecutionMode']):
        raise ValueError
    if revision_copy and child=='DateReqs' and not set(DATE_FIELDS)<=db.keys():
        raise ValueError
    if (db['TargetId']!=key or db['TargetName']!=name or db['CDOName']!=child[:-1] or sql_boolean(db['IsFrozen'],'frozen')):
        raise ValueError
    sql_number(db['ChangeCount'],'change_count',integer=True)
    if versioned:
        if (row['Revision']!=rev or db['Rev']!=rev or db['CurrentId']!=current or row['IsRevOfRcd'] is not (key==current)):
            raise ValueError
    elif await net.locate(client,path,name)!=key:
        raise ValueError
    if child=='DateReqs' and await net.locate(client,'/api/MaintenanceReasons',direct.text(db['ReasonName']))!=reads.instance(db['ReasonId']):
        raise ValueError
    return {k:row[k] for k in cols.split(',')},db


async def versions(client,name,child):
    expr="Name eq '"+name.replace("'","''")+"'"
    page=await net.read(client,'/api/'+child,{'$select':'InstanceID,Name,Revision,IsRevOfRcd','$filter':expr,'$top':3})
    rows=page['value']
    if not isinstance(rows,list) or len(rows)>2 or any(r['Name']!=name or type(r['IsRevOfRcd']) is not bool for r in rows):
        raise ValueError
    return [(reads.instance(r['InstanceID']),direct.text(r['Revision']),r['IsRevOfRcd']) for r in rows]


async def handle(g,action,child,args,*,preview=False):
    result=dict(entity=g,typed_base=True,submission_state='not_submitted',write_enabled=False)
    stage='contract'
    try:
        if g not in (dispatch.BASES-{'DataCollectionDefs'}) | {'SPCControls','SetSessionFilterTags'} or (
                action not in direct.METHODS or (action=='revise' and g not in dispatch.REVISION_BASES)):
            raise ValueError
        allowed=choices(g,action)
        if child is not None and child not in allowed:
            raise ValueError
        method=direct.METHODS[action]
        template='/api/'+g+('/{key}' if action=='update' else '')
        if preview and args is None:
            op,schemas=await native.read_operation_contract(g,method,template)
            root=check(g,action,op,schemas,template)
            result.update(method=method,path=template,schema=root,concrete_entities=list(allowed),
                          concrete_entity_required=bool(allowed),write_enabled=bool(child),verified_tls_required=True,
                          writable_fields=list(direct.TEXT) if allowed else [],preflight_supported=bool(child),
                          support_note=P535.get((g,action),'仅核对具体实例后通过原基类路径提交描述或备注，禁止自动改道。' if allowed else reason(g,action)))
            if child:
                result.update(concrete_entity=child,expected_revision_required=child in VERSIONED,
                              preflight_fields=['instance_id','expected_name','fields']+
                              (['expected_revision'] if child in VERSIONED else [])+
                              (['revision'] if action=='revise' else []))
            return raw_json(result)
        stage='arguments'
        if child not in allowed or not isinstance(args,dict):
            raise ValueError
        revise=action=='revise'
        required={'fields','instance_id','expected_name'}
        if child in VERSIONED:
            required.add('expected_revision')
        if revise:
            required.add('revision')
        if set(args)!=required or not isinstance(args['fields'],dict) or not args['fields'] or args['fields'].keys()-direct.TEXT.keys():
            raise ValueError
        changes={k:direct.text(v) for k,v in args['fields'].items()}
        key=reads.instance(args['instance_id'])
        name=direct.text(args['expected_name'])
        rev=direct.text(args['expected_revision']) if child in VERSIONED else None
        dest=direct.text(args['revision']) if revise else rev
        if revise and rev.casefold()==dest.casefold():
            raise ValueError
        stage='tls'
        if not net.https(CAMSTAR_QUERY_BASE_URL):
            raise ValueError
        async with net.client() as client:
            token=http_client._request_client.set(client)
            try:
                stage='contract'
                op,schemas=await native.read_operation_contract(g,method,template)
                root=check(g,action,op,schemas,template)
                stage='identity'
                row,db=await inspect(client,child,key,name,rev,key,revise)
                if revise and (sql_number(db['VersionCount'],'versions',integer=True)!=1
                               or await versions(client,name,child)!=[(key,rev,True)]):
                    raise ValueError
                if not revise and all(row[direct.TEXT[k]]==v for k,v in changes.items()):
                    raise ValueError
                ref=dict(name=name,instanceId=key,cdoTypeName=child[:-1])
                body=dict(name=name,objectToChange=ref,**changes)
                if rev:
                    ref.update(revision=rev,useROR=False)
                    body.update(revision=dest,isRevOfRcd=not revise)
                if child=='TaskLists':
                    body.update(executionMode=row['ExecutionMode'],tasks=[])
                if child=='DateReqs':
                    body['maintenanceReason']=dict(name=db['ReasonName'],instanceId=db['ReasonId'])
                if native.normalize_modeling_payload(g,body,root,schemas,strict=True,allow_object_to_change=True)!=body:
                    raise ValueError
                if child=='TaskLists':
                    # Required by ProcessListEntity. Never accept expanded data from a caller.
                    body['tasks-Expanded']=[]
                if preview:
                    result.update(method=method,path=template,write_enabled=True,concrete_entity=child,
                                  preflight=dict(status='checks_passed',submission_state='not_submitted',write_permission='unverified'))
                    return raw_json(result)
                stage='recheck'
                if (await inspect(client,child,key,name,rev,key,revise)!=(row,db)
                        or (revise and await versions(client,name,child)!=[(key,rev,True)])):
                    raise ValueError
                stage='submission'
                result.update(submission_state='unknown',request_evidence={},readback_required=True)
                reply=await native.request(method,template.format(key=key),body=body,response_formatter=raw_json,
                                           request_evidence=result['request_evidence'])
                if result['request_evidence'].get('http_status')!=200 or not native._acknowledged(reply,method,strict=True):
                    raise ValueError
                stage='readback'
                target=key
                if revise:
                    items=await versions(client,name,child)
                    original,source=await inspect(client,child,key,name,rev,key,revise)
                    if (len(items)!=2 or (key,rev,True) not in items or original!=row
                            or sql_number(source['VersionCount'],'versions',integer=True)!=2
                            or any(source[k]!=v for k,v in db.items() if k!='VersionCount')):
                        raise ValueError
                    target,=[i for i,r,current in items if i!=key and r==dest and not current]
                after,post=await inspect(client,child,target,name,dest,key,revise)
                if ((revise and sql_number(post['VersionCount'],'versions',integer=True)!=2)
                        or any(after[col]!=changes.get(k,row[col]) for k,col in direct.TEXT.items())
                        or (child=='TaskLists' and after['ExecutionMode']!=row['ExecutionMode'])
                        or (revise and child=='DateReqs' and any(post[k]!=db[k] for k in DATE_FIELDS))
                        or any(post[k]!=db[k] for k in ('ReasonId','ReasonName','Status') if k in db)
                        or (not revise and int(post['ChangeCount'])<=int(db['ChangeCount']))):
                    raise ValueError
                result.update(submission_state='acknowledged',readback_required=False,instance_id=target,
                              verified_fields=list(changes),revision_verified=bool(rev),concrete_entity=child)
            finally:
                http_client._request_client.reset(token)
    except (*direct.ERRORS,httpx.HTTPError,OverflowError):
        result['stage']=stage
        if result['submission_state']=='unknown':
            result['warning']='未确认回执或具体实例回读，请按原请求核查，禁止改道或重发。'
        else:
            result['error']='请核实基类契约、具体类型、目标身份、锁定、版本与依赖。'
            if preview and args is not None:
                result['preflight']=dict(status='blocked',stage=stage,submission_state='not_submitted')
    return raw_json(result)
