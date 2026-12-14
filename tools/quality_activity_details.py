"""Typed details for quality activity submission. No caller-provided native payload."""
import re
from decimal import Decimal

from tools import quality as q, quality_event_data as data, quality_event_triage as triage
from tools import quality_plans as plans, quality_event_update as update
from tools.quality_spc_annotations import iid

FIELDS = {'investigate':{'failure_mode','finding'},
          'disposition':{'disposition_name','assignment_id','event_lot_id','quantity','conforming'}}


def units(value):
    # SQL decimal and OData number fields may both arrive as strings.
    if not re.fullmatch(r'[0-9]{1,10}(?:[.]0+)?',str(value)):
        raise ValueError('仅支持明确非负整数数量。')
    return int(Decimal(str(value)))


def validate(a):
    supplied = {k for k in set.union(*FIELDS.values()) if a.get(k) is not None}
    if supplied != FIELDS.get(a['action'],set()):
        raise ValueError('必须且只能提供当前活动类型的明细。')
    if a['action']=='investigate':
        q.text(a['failure_mode'])
        update.text_value(a['finding'],'调查结果',200,True)
    if a['action']=='disposition':
        q.text(a['disposition_name'])
        iid(a['assignment_id'])
        iid(a['event_lot_id'])
        if (type(a['quantity']) is not int or type(a['conforming']) is not int
                or not 0<=a['conforming']<=a['quantity'] or not 1<=a['quantity']<=2147483647):
            raise ValueError('全额处置数量与合格数不符。')


async def details(a,b):
    key = iid(a['activity_id'])
    for table,fk in [('ActivityNewProcessObjects','ActivityId'),('ActivityEventFailures','ActivityId'),
                     ('FailureData','ParentId')]:
        if await q.sql_rows(f"SELECT TOP 1 {fk} FROM {table} WHERE {fk}='{key}'",1):
            raise ValueError('已有失效或新建流程关联，不覆盖。')
    rows = await q.sql_rows("SELECT TOP 2 DispositionDataId,ParentId,EventLotId,CDOTypeId,ChangeCount,"
        "QuantityAssigned,QuantityDispositioned,QuantityConforming,IsFrozen FROM DispositionData "
        f"WHERE ParentId='{key}'",2)
    if a['action']!='disposition':
        if rows:
            raise ValueError('存在处置分配。')
        if a.get('failure_mode') is not None and a['action']=='investigate':
            return dict(code=await triage.asset('failure_mode',name=a['failure_mode']))
        return {}
    if len(rows)!=1:
        raise ValueError('仅支持唯一分配。')
    row = rows[0]
    if (iid(row['ParentId'])!=key or update.i.wire_int(row['CDOTypeId'],'分配类型')!=7799
            or update.i.wire_bool(row['IsFrozen'],'冻结')
            or any(row[k] is not None and units(row[k])!=0 for k in ('QuantityDispositioned','QuantityConforming'))):
        raise ValueError('分配已处理、冻结或归属不符。')
    lot = iid(row['EventLotId'])
    event = iid(b['event']['EventId'])
    data_id = iid(b['event']['EventDataId'])
    links = await q.sql_rows("SELECT TOP 2 l.EventLotId,l.EventDataId,l.IsContainer,l.ContainerId,l.Qty,"
        "l.PlaceOnHold,l.ChangeCount,d.EventId,d.CDOTypeId,d.ChangeCount AS DataVersion "
        "FROM EventLot l JOIN EventData d ON d.EventDataId=l.EventDataId "
        f"WHERE l.EventLotId='{lot}'",2)
    if len(links)!=1:
        raise ValueError('未定位唯一原批次。')
    link = links[0]
    if (iid(link['EventId'])!=event or iid(link['EventLotId'])!=lot or iid(link['EventDataId'])!=data_id
            or update.i.wire_int(link['CDOTypeId'],'数据类型')!=data.DATA_TYPE or link['ContainerId']
            or any(update.i.wire_bool(link[k],k) for k in ('IsContainer','PlaceOnHold'))):
        raise ValueError('仅支持原事件的非容器、未挂起外部批次。')
    if (await q.sql_rows(f"SELECT TOP 1 EventDispositionId FROM EventDisposition WHERE ParentId='{lot}'",1)
            or await q.sql_rows("SELECT TOP 1 DispositionDataId FROM DispositionData "
                                f"WHERE EventLotId='{lot}' AND DispositionDataId<>'{iid(row['DispositionDataId'])}'",1)):
        raise ValueError('原批次已有处置或其他分配。')
    tasks = await q.sql_rows("SELECT TOP 1 DispositionId,DisplayConformingQuantity,ReconcileQuantity "
                             f"FROM Activity WHERE ActivityId='{key}'",1)
    if len(tasks)!=1 or not all(update.i.wire_bool(tasks[0][k],k)
                                for k in ('DisplayConformingQuantity','ReconcileQuantity')):
        raise ValueError('活动不支持数量核对和合格数。')
    code = await triage.asset('disposition',key=iid(tasks[0]['DispositionId']))
    return dict(assignment=row,lot=link,code=code)


def submit(body,a,b):
    body.update(submit=True,completionComments=a['comments'])
    if a['action']=='investigate':
        if b['code']['Name']!=a['failure_mode']:
            raise ValueError('失效模式不匹配。')
        body['failures'] = [dict(failureMode=triage.ref(b['code']),description=a['finding'])]
    if a['action']=='disposition':
        row = b['assignment']
        if (iid(a['assignment_id'])!=iid(row['DispositionDataId']) or iid(a['event_lot_id'])!=iid(row['EventLotId'])
                or b['code']['Name']!=a['disposition_name'] or a['quantity']!=units(row['QuantityAssigned'])
                or a['quantity']!=units(b['lot']['Qty'])):
            raise ValueError('只允许指定原分配及原批次全量处置。')
        body.update(disposition=triage.ref(b['code']),serviceDetails=[dict(
            dispositionData=dict(instanceId=iid(row['DispositionDataId'])),
            eventLot=dict(instanceId=iid(row['EventLotId'])),quantityDispositioned=a['quantity'],
            quantityConforming=a['conforming'])])


def verify(a,b,d):
    if (iid(q.identifier(d['Activity']))!=iid(a['activity_id']) or update.i.wire_bool(d['Submit'],'提交')
            or d['CompletionComments'] not in (None,'')):
        raise ValueError('活动回显不符、已提交或已有完成说明。')
    if a['action']=='investigate' and (d['Failures']!=[] or d['ServiceDetails']!=[]):
        raise ValueError('已有调查明细。')
    if a['action']=='disposition':
        row = b['assignment']
        items = d['ServiceDetails']
        if (not plans.wire_matches(triage.ref(b['code']),d['Disposition'])
                or not isinstance(items,list) or len(items)!=1
                or iid(q.identifier(items[0]['DispositionData']))!=iid(row['DispositionDataId'])
                or iid(q.identifier(items[0]['EventLot']))!=iid(row['EventLotId'])
                or units(items[0]['QuantityAssigned'])!=units(row['QuantityAssigned'])
                or any(items[0][k] is not None and units(items[0][k])!=0 for k in ('QuantityDispositioned','QuantityConforming'))):
            raise ValueError('原生处置分配不一致。')
