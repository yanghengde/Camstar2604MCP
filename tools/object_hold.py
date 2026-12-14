"""Native hold/release on a single MfgOrder or fixed Product revision."""
from typing import Literal
from tools import mcp, quality_lifecycle_extensions as x
from tools.quality_spc_annotations import iid

SERVICE = 'HoldManagementTxn'
TARGETS = {'mfg_order':('MfgOrders','mfgOrder',2,1620),'product':('Products','product',3,1580)}
ACTIONS = {'hold':1,'release':2}


async def state(a):
    entity,field,_,typ = TARGETS[a['target']]
    key = iid(a['object_id'])
    if field=='product':
        query = ("SELECT TOP 2 t.ProductId AS ObjectId,b.ProductName AS ObjectName,t.ProductRevision AS Revision,"
                 "t.Status,t.CDOTypeId,t.ChangeCount,t.IsFrozen,t.HoldStatusId FROM Product t "
                 "JOIN ProductBase b ON b.ProductBaseId=t.ProductBaseId WHERE t.ProductId=")
    else:
        query = ("SELECT TOP 2 MfgOrderId AS ObjectId,MfgOrderName AS ObjectName,CDOTypeId,ChangeCount,IsFrozen,"
                 "ExternallyControlled,OrderStatusId,ProductionCompleteDateGMT,HoldStatusId FROM MfgOrder WHERE MfgOrderId=")
    rows = await x.q.sql_rows(query+f"'{key}'",2)
    if len(rows)!=1:
        raise ValueError('无法唯一定位挂起对象。')
    r = rows[0]
    if (iid(r['ObjectId'])!=key or r['ObjectName']!=a['object_name'] or x.life.iint(r['CDOTypeId'])!=typ
            or x.update.i.wire_bool(r['IsFrozen'],'冻结') or r.get('Revision')!=a['revision']):
        raise ValueError('挂起对象、类型、版本或冻结状态不匹配。')
    x.life.iint(r['ChangeCount'])
    if field=='product':
        if not a['revision'] or x.life.iint(r['Status'])!=1:
            raise ValueError('只支持明确活动产品版本。')
    elif x.update.i.wire_bool(r['ExternallyControlled'],'外部控制') or r['ProductionCompleteDateGMT']:
        raise ValueError('不支持外部控制或已完工工单。')
    status = await x.q.sql_rows("SELECT TOP 2 HoldStatusId,ParentId,ChangeCount,CDOTypeId,OnHold,HoldReasonId,"
        f"HoldMessage,OnHoldDateGMT FROM HoldStatus WHERE ParentId='{key}'",2)
    if not status and r['HoldStatusId'] in (None,''):
        return dict(target=r,status=None,held=False)
    if len(status)!=1:
        raise ValueError('挂起状态缺失或不唯一。')
    h = status[0]
    if (iid(h['HoldStatusId'])!=iid(r['HoldStatusId']) or iid(h['ParentId'])!=key
            or x.life.iint(h['CDOTypeId'])!=8969):
        raise ValueError('挂起状态不属于当前对象。')
    x.life.iint(h['ChangeCount'])
    held = x.update.i.wire_bool(h['OnHold'],'挂起')
    if held:
        iid(h['HoldReasonId'])
        if not h['OnHoldDateGMT']:
            raise ValueError('缺少原挂起时间。')
    return dict(target=r,status=h,held=held)


async def source(a):
    for k in ('object_name','reason_name','comments'):
        if x.q.text(a[k],k)!=a[k]:
            raise ValueError('名称和说明不能有首尾空白。')
    b = await state(a)
    if b['held']!=(a['action']=='release'):
        raise ValueError('拒绝重复挂起或解除未挂起对象。')
    entity = {'hold':'HoldReasons','release':'ReleaseReasons'}[a['action']]
    r = await x.ReadContext(3).resolve(entity,dict(Name=a['reason_name']),revisioned=False)
    if r['Name']!=a['reason_name'] or r['IsFrozen'] is not False:
        raise ValueError('原因未匹配或已冻结。')
    b['reason'] = dict(entity=entity,Name=r['Name'],InstanceID=iid(r['InstanceID']),ChangeCount=x.life.iint(r['ChangeCount']))
    b['entity'] = TARGETS[a['target']][0]
    return b


def body_for(a,b,marker):
    _,field,code,_ = TARGETS[a['target']]
    action = a['action']
    body = dict(holdAction=ACTIONS[action],onHoldObjectType=code,onHoldObjectName=a['object_name'],
                comments=marker+' '+a['comments'])
    body[field] = dict(instanceId=iid(a['object_id']),name=a['object_name'])
    if field=='product':
        body[field].update(revision=a['revision'],useROR=False)
        body['onHoldObjectRevision'] = a['revision']
    body[action+'Reason'] = dict(name=a['reason_name'],instanceId=b['reason']['InstanceID'])
    body[action+'Message'] = a['comments']
    return body


def scope(b):
    r = b['target']
    return (x.resources(b['reason']['entity'],b['reason']),
            x.resources(b['entity'],dict(Name=r['ObjectName'],InstanceID=iid(r['ObjectId']))))


async def inspect(s):
    a = s['arguments']
    current = await state(a)
    key = iid(a['object_id'])
    obj = 'Product' if a['target']=='product' else 'MfgOrder'
    rows = await x.q.sql_rows("SELECT TOP 2 h.HistoryMainlineId,h.TxnId,h.HoldReasonId,h.ReleaseReasonId,"
        "h.HoldMessage,h.ReleaseMessage,d.ProductId,d.MfgOrderId,d.ProductReleasedId,d.MfgOrderReleasedId "
        "FROM HoldManagementTxnHistory h JOIN HoldManagementTxnHistDtl d ON d.HoldManagementTxnHistoryId=h.HoldManagementTxnHistoryId "
        "AND d.TxnId=h.TxnId JOIN HistoryMainline m ON m.HistoryMainlineId=h.HistoryMainlineId AND m.TxnId=h.TxnId "
        f"WHERE m.TxnType=8972 AND m.ReversalStatus=1 AND (d.{obj}Id='{key}' OR d.{obj}ReleasedId='{key}') "
        "AND m.Comments="+x.q.literal(s['body']['comments']),2)
    action = a['action'].title()
    matches = [r for r in rows if r[action+'ReasonId']==s['before']['reason']['InstanceID']
               and r[action+'Message']==a['comments'] and r[obj+('ReleasedId' if action=='Release' else 'Id')]==key]
    state_matches = current['held']==(action=='Hold')
    if state_matches and action=='Hold':
        state_matches = (iid(current['status']['HoldReasonId'])==s['before']['reason']['InstanceID']
                         and current['status']['HoldMessage']==a['comments'])
    return dict(current=current,state_matches=state_matches,history_candidates=rows,unique_detail_match=len(rows)==len(matches)==1,
                verified_success=False,retry_allowed=False)


@mcp.tool
async def prepare_object_hold(action:Literal['hold','release'],target:Literal['mfg_order','product'],
        object_name:str,object_id:str,reason_name:str,comments:str,revision:str|None=None)->str:
    """准备单工单或固定产品版本的挂起/解除。product 必须给 revision，工单不得提供版本。
    影响对象相关生产处理，非容器挂起。核实原状态及原因后 execute_quality_transaction 单次执行，
    inspect_quality_transaction 核对状态及事务历史，未知禁止重发。"""
    return await x.plans.prepare('object_hold',dict(locals()))
