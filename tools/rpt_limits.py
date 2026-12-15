"""Factory-scoped RPT queue inspection and single existing-limit monthly refresh."""
import hashlib
import json
import re
from datetime import datetime
from decimal import Decimal, InvalidOperation

from core.modeling_payload import normalize_modeling_payload
from core.signature_channel import verified_channel
from tools import business_execution as bp, resource_operations as r, quality_approval_authorization as auth
from tools.component_corrections import native_contract
from tools.quality_event_update import parse_reply
from tools.quality_plans import wire_matches
from tools.quality import literal

SERVICE='RPTControlLimitsUpdate'
KEYS=('ProductId','WorkflowId','StepId')
LIMITS=('LowerLimit','MeanRPT','UpperLimit')


def values(row):
    try:
        nums=tuple(Decimal(str(row[k])) for k in LIMITS)
    except InvalidOperation:
        raise ValueError('控制限缺失或不是数值。') from None
    if not all(n.is_finite() for n in nums) or not nums[0]<nums[1]<nums[2]:
        raise ValueError('控制限须为有限值且下限小于均值、均值小于上限。')
    return nums


async def context(factory_name,factory_id,product_id=None,workflow_id=None,step_id=None):
    fid=r.identifier(factory_id)
    factory=await bp.one("SELECT TOP 2 FactoryId,FactoryName,ChangeCount,IsFrozen,RemainingProcessTimeEnabled,"
        "LastRPTWeekly,LastRPTMonthly,LastRPTQuarterly,RPTMinLimitNumberLots,RPTMaxLimitNumberLots,"
        "CONVERT(char(6),GETDATE(),112) AS CurrentMonth FROM Factory WHERE FactoryName="+literal(r.name(factory_name)))
    if factory['FactoryId']!=fid or factory['FactoryName']!=factory_name:
        raise ValueError('工厂身份不符。')
    # A filtered limit view must never hide other queued combinations.
    queue=await r.query_rows("SELECT TOP 51 RPTControlLimitsToUpdateId,FactoryId,ProductId,WorkflowId,StepId,"
        "ChangeCount,RPTUpdateOccurrencePattern FROM RPTControlLimitsToUpdate "
        f"WHERE FactoryId='{fid}' ORDER BY RPTControlLimitsToUpdateId")
    filtered=any(v is not None for v in (product_id,workflow_id,step_id))
    where=''
    if filtered:
        where=''.join(f" AND {key}='{r.identifier(value)}'" for key,value in zip(KEYS,(product_id,workflow_id,step_id)))
    rows=await r.query_rows("SELECT TOP 51 RPTControlLimitsId,FactoryId,ProductId,WorkflowId,StepId,"
        f"ChangeCount,LowerLimit,MeanRPT,UpperLimit FROM RPTControlLimits WHERE FactoryId='{fid}'{where} "
        "ORDER BY RPTControlLimitsId")
    if any(i['FactoryId']!=fid for i in queue+rows):
        raise ValueError('工厂关联异常。')
    return dict(factory=factory,queue=queue[:50],queue_has_more=len(queue)>50,limits=rows[:50],
        limits_have_more=len(rows)>50,filtered=filtered,patterns={'1':'周','2':'月','3':'季'},
        scope='队列按全厂列出。控制限适用于剩余加工时间，不代表 SPC 图引擎判定。')


async def estimate(fid,entry,low,high,minimum,maximum):
    # Designer RPTControlLimitsInquiry_GetFinalDetailRecord (SQL Server).
    # Select latest lots BEFORE filtering. Existing limits have no date predicate.
    fid=r.identifier(fid)
    pid,wid,sid=(r.identifier(entry[k]) for k in KEYS)
    if not 2<=minimum<=maximum<=500 or max(abs(low),abs(high))>10**12 or min(low.as_tuple().exponent,high.as_tuple().exponent)<-12:
        raise ValueError('批次数须在 2 至 500 内且上下限有效。')
    sql=f"""WITH recent AS (
        SELECT TOP ({maximum}) h.HistoryMainlineId,h.TxnDate,c.ContainerName,h.RemainingProcessTime,
          ROUND(h.RemainingProcessTime*((cd.TotalProcessTimeBulk/NULLIF(cd.TotalProcessTimeBulk+cd.TotalProcessTimeUnit,0))
          +((cd.TotalProcessTimeUnit/NULLIF(cd.TotalProcessTimeBulk+cd.TotalProcessTimeUnit,0))
          *(cd.StdStartQty/NULLIF(mh.Qty,0)))),2) AS Normalized
        FROM MoveHistory mh JOIN HistoryMainline h ON mh.HistoryMainlineId=h.HistoryMainlineId
        JOIN Container c ON h.ContainerId=c.ContainerId JOIN ContainerDetail cd ON c.ContainerId=cd.ContainerId
        JOIN CurrentStatus cs ON c.CurrentStatusId=cs.CurrentStatusId
        JOIN Product p ON mh.ProductId=p.ProductId JOIN ProductBase pb ON p.ProductBaseId=pb.ProductBaseId
        JOIN WorkflowStep ws ON mh.StepId=ws.WorkflowStepId JOIN Workflow w ON ws.WorkflowId=w.WorkflowId
        JOIN WorkflowBase wb ON w.WorkflowBaseId=wb.WorkflowBaseId
        WHERE p.ProductId='{pid}' AND w.WorkflowId='{wid}' AND ws.WorkflowStepId='{sid}'
          AND c.OriginalFactoryId='{fid}' AND h.RemainingProcessTime IS NOT NULL
        ORDER BY h.TxnDate DESC,c.ContainerName
    ), samples AS (
        SELECT *,CASE WHEN Normalized BETWEEN {low} AND {high} THEN RemainingProcessTime END AS Accepted
        FROM recent
    )
    SELECT HistoryMainlineId,TxnDate,ContainerName,RemainingProcessTime,Normalized,
        COUNT(Accepted) OVER () AS SampleCount,ROUND(AVG(Accepted) OVER (),2) AS MeanRPT,
        ROUND(AVG(Accepted) OVER ()-3*STDEV(Accepted) OVER (),2) AS LowerLimit,
        ROUND(AVG(Accepted) OVER ()+3*STDEV(Accepted) OVER (),2) AS UpperLimit
    FROM samples ORDER BY TxnDate DESC,ContainerName"""
    rows=await r.query_rows(sql)
    if (not minimum<=len(rows)<=maximum or not minimum<=bp.number(rows[0]['SampleCount'])<=len(rows)
            or any(i['Normalized'] in (None,'') or not i['TxnDate'] for i in rows)
            or len({r.identifier(i['HistoryMainlineId']) for i in rows})!=len(rows)
            or len({(i['TxnDate'],i['ContainerName']) for i in rows})!=len(rows)):
        raise ValueError('有效样本不足、历史重复或归一化无效。')
    values(rows[0])
    return dict(candidate={k:rows[0][k] for k in LIMITS},accepted=bp.number(rows[0]['SampleCount']),
        sampled=len(rows),oldest=rows[-1]['TxnDate'],newest=rows[0]['TxnDate'],
        sample_digest=hashlib.sha256(json.dumps(rows,sort_keys=True).encode()).hexdigest())


async def source(a):
    fid=a['factory_id']
    b=await context(a['factory_name'],fid,a['product_id'],a['workflow_id'],a['step_id'])
    f=b['factory']
    bp.reject_flags(f,'IsFrozen')
    if (not r.sql_boolean(f['RemainingProcessTimeEnabled'],'剩余加工时间')
            or str(f['LastRPTMonthly'])!=f['CurrentMonth'] or f['CurrentMonth']!=a['month']
            or len(b['queue'])!=1 or len(b['limits'])!=1):
        raise ValueError('仅支持已开启 RPT、本月已初始化、全厂唯一待处理项及唯一已有控制限。')
    q,old=b['queue'][0],b['limits'][0]
    if (bp.number(q['RPTUpdateOccurrencePattern'])!=2 or q['RPTControlLimitsToUpdateId']!=r.identifier(a['queue_id'])
            or old['RPTControlLimitsId']!=r.identifier(a['limit_id'])
            or any(q[k]!=v or old[k]!=v for k,v in zip(KEYS,(a['product_id'],a['workflow_id'],a['step_id'])))):
        raise ValueError('队列、周期或控制限与指定产品、流程、步骤不符。')
    low,_,high=values(old)
    b['estimate']=await estimate(fid,q,low,high,bp.number(f['RPTMinLimitNumberLots']),bp.number(f['RPTMaxLimitNumberLots']))
    if values(b['estimate']['candidate'])==values(old):
        raise ValueError('预计控制限未变化，不消耗队列。')
    return b


async def snapshot(a,binding=None):
    if (a['allow_queue_consumption'] is not True or not re.fullmatch('[0-9]{6}',a['month'])
            or not re.fullmatch('MCP-RES:[0-9a-f]{32}',a['_marker']) or not a['comments'].strip()):
        raise ValueError('请确认消耗队列，填写 YYYYMM 月份和说明。')
    with verified_channel():
        before=await source(a)
        body=dict(factory=dict(instanceId=a['factory_id'],name=a['factory_name']),
                  rptUpdateOccurrencePattern=2,noOfRPTCombinations=1,isDBTxn=False,
                  comments=a['_marker']+' '+r.text(a['comments'],'更新说明',120))
        schema,schemas=await native_contract(SERVICE)
        if schema.get('required') or normalize_modeling_payload(SERVICE,body,schema,schemas,strict=True)!=body:
            raise ValueError('RPT 控制限更新契约不符。')
        headers=auth.capture_headers(SERVICE)
        fields='Factory,Employee,User,TxnDate,Comments,RPTUpdateOccurrencePattern,NoOfRPTCombinations,IsDBTxn,' \
               'RPTControlLimitsToUpdate,ProcessESignatures,ESigRequirement,ESigDetails,AdditionalESigReqs,DataCollectionDef,EmailGroup'
        raw=await r.request('POST','/api/'+SERVICE,base_url=r.CAMSTAR_SHOPFLOOR_BASE_URL,body=body,
            params={'execute':'false','$select':fields},bound_headers=headers,
            require_stable_session=True,response_formatter=r.raw_json)
        d=parse_reply(raw)
        actor=r.identifier(r.ref_id(d['Employee']))
        when=datetime.fromisoformat(d['TxnDate'])
        refs=d['RPTControlLimitsToUpdate']
        expected={('RPTUpdateOccurrencePattern' if k=='rptUpdateOccurrencePattern' else k):v for k,v in body.items()}
        if (not wire_matches(expected,d) or r.ref_id(d['User'])!=actor or when.strftime('%Y%m')!=a['month']
                or not 2<=when.day<=27 or not isinstance(refs,list) or len(refs)!=1
                or r.ref_id(refs[0])!=a['queue_id'] or not r.sql_boolean(d['ProcessESignatures'],'签名')
                or any(d[k] not in (None,[]) for k in ('ESigRequirement','ESigDetails','AdditionalESigReqs',
                                                       'DataCollectionDef','EmailGroup'))):
            raise ValueError('原生队列、工厂、身份、月中窗口或签名要求不匹配。')
        if await source(a)!=before:
            raise ValueError('预检期间队列、控制限或样本变化。')
        service = SERVICE
        if a.get('engine','standard') != 'standard':
            from tools.shopfloor_hpe import guard
            service = 'DBRPTControlLimitsUpdate'
            if a['engine'] != 'hpe_exclusive' or auth.capture_headers(service) != headers:
                raise ValueError('HPE 选择或身份不一致。')
            body = dict(body, isDBTxn=True)
            await guard(service, body)
        if binding is not None:
            binding['headers']=headers
    return dict(kind='rpt_update',name=a['factory_name'],service=service,method='POST',path='/api/'+service,
        resources=['rpt-factory:'+a['factory_id'].lower()],execute_params={'execute':'true'},body=body,
        before=before,expected=dict(limits=before['estimate']['candidate'],consume_queue_id=a['queue_id'],
        scope='按工厂月度队列处理一个组合。服务执行时重新选取样本，不支持按 ID 原子锁定。'),
        native_preview=dict(employee_id=actor,month=a['month']))


async def receipt(snap):
    b=snap['before']
    f=b['factory']
    old=b['limits'][0]
    now=await context(f['FactoryName'],f['FactoryId'],*(old[k] for k in KEYS))
    history=await r.query_rows("SELECT TOP 2 HistoryMainlineId,TxnId,TxnType,TxnTypeName,EmployeeId,FactoryId,"
        "Comments,ReversalStatus FROM HistoryMainline WHERE Comments="+literal(snap['body']['comments']))
    result=dict(verified_success=False,retry_allowed=False,current=now)
    if len(history)!=1 or now['queue'] or len(now['limits'])!=1:
        return result
    h,updated=history[0],now['limits'][0]
    if (h['Comments']!=snap['body']['comments'] or h['EmployeeId']!=snap['native_preview']['employee_id']
            or bp.number(h['TxnType'])!=(8963 if snap['service'].startswith('DB') else 8961) or h['TxnTypeName']!=snap['service'] or bp.number(h['ReversalStatus'])!=1
            or h['FactoryId']!=f['FactoryId'] or now['factory']['LastRPTMonthly']!=f['LastRPTMonthly']
            or updated['RPTControlLimitsId']!=old['RPTControlLimitsId'] or any(updated[k]!=old[k] for k in KEYS)
            or bp.number(updated['ChangeCount'])!=bp.number(old['ChangeCount'])+1
            or values(updated)!=values(snap['expected']['limits'])):
        return result
    return dict(result,verified_success=True,history_id=r.identifier(h['HistoryMainlineId']),txn_id=r.identifier(h['TxnId']))
