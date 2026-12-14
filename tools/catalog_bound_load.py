"""Single Load of the authenticated employee or an explicitly linked WIP manager."""
from config import CAMSTAR_QUERY_BASE_URL
from core import http_client
from tools import catalog_connections as net, catalog_context_events as ctx
from tools.production_reporting import query_rows, sql_number

SESSION='SetSessionFilterTagMaint'
WIP='WIPMsgMaint'
GROUPS={SESSION,WIP}
# EDM entity set -> independent physical storage and CDO name.
PARENTS={'Operations':('Operation','Operation'),'Factories':('Factory','Factory'),
         'Resources':('ResourceDef','Resource'),'ContainerLevels':('ContainerLevel','ContainerLevel')}


def describe(group):
    info=dict(allowed_events=['Load'],preflight_fields=['instance_id','expected_name','event_name'],
              write_enabled=True,verified_tls_required=True,response_scope='identity_only')
    if group==SESSION:
        info.update(key_target='authenticated_employee',
                    support_note='仅当前连接登录名对应的员工，双集合核对。不设置标签，不保存。Load 可能产生审计。')
    else:
        info['preflight_fields'].append('context')
        info.update(key_target='WIPMsgDefMgr',context_fields={'parent_entity':sorted(PARENTS),'parent_id':'16 位实例 ID'},
                    support_note='instance_id 为管理记录 ID，expected_name 为父对象名称。仅加载管理对象，不指定消息类型或明细。')
    return info


def check(group,operation,op,root,schemas):
    slot,key,validate=ctx.check_envelope(group,operation,True,op,root,schemas,'Load')
    if group==SESSION:
        validate(schemas[group],dict(objectToChange='NamedObjectRef'))
        validate(schemas['NamedObjectRef'],dict(name='string',instanceId='string'))
    else:
        validate(schemas[group],dict(objectToChange='SubentityRef',objectWithWIPMsg='BaseObjectRef'))
        validate(schemas['SubentityRef'],dict(instanceId='string',parent='BaseObjectRef',cdoTypeName='string'))
        validate(schemas['BaseObjectRef'],dict(instanceId='string',cdoTypeName='string'))
    return slot,key


def prepare(group,args):
    if (not isinstance(args,dict) or set(args)!=set(describe(group)['preflight_fields'])
            or args['event_name']!='Load' or not net.text(args['expected_name'])):
        raise ValueError
    key=ctx.iid(args['instance_id'])
    if group==SESSION:
        if args['expected_name']!=http_client.CAMSTAR_USERNAME:
            raise ValueError
        return dict(objectToChange=dict(instanceId=key,name=args['expected_name']))
    context=args['context']
    if not isinstance(context,dict) or set(context)!={'parent_entity','parent_id'}:
        raise ValueError
    pid=ctx.iid(context['parent_id'])
    if pid==key:
        raise ValueError
    parent=dict(instanceId=pid,cdoTypeName=PARENTS[context['parent_entity']][1])
    return dict(objectWithWIPMsg=parent,objectToChange=dict(instanceId=key,parent=parent,cdoTypeName='WIPMsgDefMgr'))


def sql(entity,key=None,pid=None):
    count_only = key is None and pid is None
    condition = '1=1' if count_only else (
        f"m.WIPMsgDefMgrId='{ctx.iid(key)}' AND m.ParentId='{ctx.iid(pid)}'")
    table,cdo=PARENTS[entity]
    query = f"""SELECT m.WIPMsgDefMgrId AS ManagerId,m.ParentId AS ParentId,
        p.[{cdo}Name] AS ParentName,m.ChangeCount AS ManagerToken,p.ChangeCount AS ParentToken
        FROM WIPMsgDefMgr m JOIN [{table}] p ON p.WIPMsgDefMgrId=m.WIPMsgDefMgrId
        AND p.[{cdo}Id]=m.ParentId
        JOIN CDODefinition mc ON mc.CDODefID=m.CDOTypeId AND mc.CDOName='WIPMsgDefMgr'
        JOIN CDODefinition pc ON pc.CDODefID=p.CDOTypeId AND pc.CDOName='{cdo}'
        WHERE {condition}
        AND m.WIPMsgEntityId IS NULL AND m.WIPMsgType IS NULL
        AND m.IsFrozen=0 AND p.IsFrozen=0
        AND NOT EXISTS (SELECT 1 FROM ModelingInstanceLock l WHERE l.ParentId IN (m.WIPMsgDefMgrId,m.ParentId))"""
    return "SELECT COUNT_BIG(*) AS N FROM ("+query+") q" if count_only else query


async def snapshot(group,args):
    key=args['instance_id']
    name=args['expected_name']
    client=http_client.get_client()
    if group==SESSION:
        if (name!=http_client.CAMSTAR_USERNAME or not http_client.get_headers().get('Authorization')
                or client.cookies):
            raise ValueError
        for entity in ('Employees','SetSessionFilterTags'):
            path='/api/'+entity
            if await net.locate(client,path,name)!=key:
                raise ValueError
            row=await net.read(client,path+'/'+key,{'$select':'InstanceID,Name,CanLogin,InstanceLocked,IsFrozen'})
            if (row['InstanceID']!=key or row['Name']!=name or row['CanLogin'] is not True
                    or row['InstanceLocked'] is not False or row['IsFrozen'] is not False or client.cookies):
                raise ValueError
        return key,name
    if not net.https(CAMSTAR_QUERY_BASE_URL):
        raise ValueError
    entity=args['context']['parent_entity']
    pid=args['context']['parent_id']
    row=await net.read(client,f'/api/{entity}/{pid}',{'$select':'InstanceID,Name,InstanceLocked,IsFrozen'})
    if (row['Name']!=name or row['InstanceID']!=pid or row['InstanceLocked'] is not False
            or row['IsFrozen'] is not False):
        raise ValueError
    record,=await query_rows(sql(entity,key,pid))
    if record['ManagerId']!=key or record['ParentId']!=pid or record['ParentName']!=name:
        raise ValueError
    return tuple(sql_number(record[k],k,integer=True) for k in ('ManagerToken','ParentToken'))


def verify(group,response,data):
    changes=response.get('objectchanges')
    if changes is not None and ('error' in changes or 'errorcode' in changes or ctx._has_next_link(changes)):
        raise ValueError
    if group==SESSION:
        if changes and changes.get('name') not in (None,'',data['objectToChange']['name']):
            raise ValueError
        employee=response.get('employee')
        if employee is not None and (employee.get('instanceid')!=data['objectToChange']['instanceId']
                                     or employee.get('name')!=data['objectToChange']['name']):
            raise ValueError
    else:
        if response.get('detailtochange') or response.get('wipmsgtype') is not None:
            raise ValueError
        if changes:
            if changes.get('wipmsgtype') is not None:
                raise ValueError
            for k in ('parent','wipmsgentity'):
                obj=changes.get(k)
                if obj is not None and obj.get('instanceid')!=data['objectWithWIPMsg']['instanceId']:
                    raise ValueError
