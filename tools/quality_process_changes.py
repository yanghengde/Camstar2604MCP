"""Same-role reassignment and complete sibling ordering within an ActivityPlan."""
from tools import quality as q, quality_event_triage as triage, quality_event_update as update
from tools import quality_approval_authorization as auth, quality_plans as plans
from tools.quality_spc_annotations import iid

PARAMS = {'reassign':{'new_assignee_name','new_assignee_id'},'reorder':{'activity_plan_id','ordered_activity_ids'}}
COLUMNS = ('ActivityId,ActivityName,ParentId,Sequence,ChangeCount,CDOTypeId,Stage,IsFrozen,AutoStart,'
           'AutoComplete,AutoExecute,AssigneeId,AssigneeRoleId,FirstRoutedOnGMT,LastCompletedOnGMT')


def validate(a):
    keys = {k for k in set.union(*PARAMS.values()) if a.get(k) is not None}
    if keys!=PARAMS.get(a['action'],set()):
        raise ValueError('改派和排序参数不能缺失或混用。')


def check_contract(action,schema,schemas):
    props = schema['properties']
    if action=='reassign':
        if any(props[k].get('readOnly') or props[k].get('$ref')!='#/components/schemas/NamedObjectRef'
               for k in ('assignee','assigneeRole')):
            raise ValueError('原生改派字段不可写或引用类型变化。')
    if action=='reorder':
        items = props['serviceDetails']
        detail = schemas['ReorderProcessObjectDetail']
        if (items.get('readOnly') or items['type']!='array'
                or items['items']['$ref']!='#/components/schemas/ReorderProcessObjectDetail'
                or set(detail['required'])!={'processObject','sequence'}
                or detail['properties']['processObject']['$ref']!='#/components/schemas/NamedSubentityRef'
                or detail['properties']['sequence']['type']!='integer'
                or any(detail['properties'][k].get('readOnly') for k in ('processObject','sequence'))):
            raise ValueError('原生排序明细字段或类型变化。')


async def siblings(plan_id):
    plan_id = iid(plan_id)
    rows = await q.sql_rows(f"SELECT TOP 21 {COLUMNS} FROM Activity WHERE ParentId='{plan_id}' "
                            "ORDER BY Sequence,ActivityId",21)
    if not 2<=len(rows)<=20:
        raise ValueError('仅支持 2 至 20 项完整同级活动。')
    for row in rows:
        if (not set(COLUMNS.split(','))<=row.keys() or iid(row['ParentId'])!=plan_id
                or update.i.wire_int(row['CDOTypeId'],'类型')!=7694):
            raise ValueError('不允许缺失、跨计划或特殊类型的活动。')
        row['ActivityId'] = iid(row['ActivityId'])
        q.text(row['ActivityName'])
        row['Sequence'] = update.i.wire_int(row['Sequence'],'序号')
        row['ChangeCount'] = update.i.wire_int(row['ChangeCount'],'版本')
    numbers = [r['Sequence'] for r in rows]
    if (len({r['ActivityId'] for r in rows})!=len(rows) or numbers!=sorted(set(numbers))
            or min(numbers)<0 or len({r['ActivityName'].casefold() for r in rows})!=len(rows)):
        raise ValueError('活动名称、ID 或原序号不唯一。')
    return rows


def lines(rows,ids):
    by_id = {r['ActivityId']:r for r in rows}
    if len(ids)!=len(rows) or set(ids)!=by_id.keys():
        raise ValueError('排序必须逐项指定全部原始活动 ID。')
    return [dict(processObject=dict(name=by_id[key]['ActivityName'],instanceId=key),
                 sequence=row['Sequence']) for row,key in zip(rows,ids)]


async def enrich(a,b):
    task = b['chain']['Activity']
    if a['action']=='reassign':
        if not update.i.wire_bool(task['AllowReassignment'],'允许改派'):
            raise ValueError('活动不允许改派。')
        if a.get('new_assignee_id') is not None:
            key = iid(a['new_assignee_id'])
            if key==iid(task['AssigneeId']):
                raise ValueError('新受派人与原受派人相同。')
            b['recipient'] = await auth.membership(key,b['organization'],b['role'])
        return
    plan = b['chain']['Plan']
    key = iid(plan['PlanId'])
    rows = await siblings(key)
    if (iid(plan['AssigneeId'])!=b['event']['OwnerId'] or iid(plan['AssigneeRoleId'])!=b['event']['RoleId']
            or not any(r['ActivityId']==iid(task['ActivityId']) and r['ActivityName']==task['ActivityName']
                       and r['ChangeCount']==task['ChangeCount'] for r in rows)):
        raise ValueError('活动计划归属或锚点版本不符。')
    for row in rows:
        if (update.i.wire_int(row['Stage'],'阶段')!=20 or row['FirstRoutedOnGMT'] or row['LastCompletedOnGMT']
                or iid(row['AssigneeId'])!=b['event']['OwnerId'] or iid(row['AssigneeRoleId'])!=b['event']['RoleId']
                or any(update.i.wire_bool(row[k],k) for k in ('IsFrozen','AutoStart','AutoExecute','AutoComplete'))):
            raise ValueError('仅支持相同责任人、未路由且无自动动作的待处理活动。')
    keys = ','.join("'"+r['ActivityId']+"'" for r in rows)
    if await q.sql_rows(f"SELECT TOP 1 ActivityId FROM ActivityPrerequisites WHERE ActivityId IN ({keys}) "
                        f"OR PrerequisitesId IN ({keys})",1):
        raise ValueError('活动存在前置依赖。')
    b['siblings'] = rows


def apply(body,a,b):
    if a['action']=='reassign':
        actor = b['recipient']['actor']
        if actor['Name']!=a['new_assignee_name'] or iid(actor['InstanceID'])!=iid(a['new_assignee_id']):
            raise ValueError('受派人名称与授权身份不符。')
        body.update(assignee=triage.ref(actor),assigneeRole=triage.ref(b['role']))
    else:
        ids = [iid(key) for key in a['ordered_activity_ids']]
        if (iid(a['activity_plan_id'])!=body['processObject']['instanceId']
                or ids==[r['ActivityId'] for r in b['siblings']]):
            raise ValueError('排序未变化或父计划不匹配。')
        body['serviceDetails'] = lines(b['siblings'],ids)


def verify(a,b,d):
    if a['action']=='reassign':
        if (iid(q.identifier(d['CurrentAssignee']))!=iid(b['chain']['Activity']['AssigneeId'])
                or iid(q.identifier(d['CurrentRole']))!=iid(b['chain']['Activity']['AssigneeRoleId'])):
            raise ValueError('原始受派人或角色回显不符。')
    else:
        rows = b['siblings']
        if not plans.wire_matches(lines(rows,[r['ActivityId'] for r in rows]),d['ServiceDetails']):
            raise ValueError('原生同级活动顺序与数据库不符。')
