"""First standalone submission to the DataPointCollection attached to a quality Activity."""
import json

from config import CAMSTAR_SHOPFLOOR_BASE_URL
from core.http_client import request
from tools import quality as q, quality_plans as plans, quality_event_update as update
from tools.collection_submission import serialize
from tools.modeling_details import raw_json, _has_next_link
from tools.quality_spc_annotations import iid


def integer(v):
    n = update.i.wire_int(v,'采集配置')
    if n<0:
        raise ValueError('负数配置无效。')
    return n


def identity(row,kind,typ):
    if integer(row['CDOTypeId'])!=typ or update.i.wire_bool(row['IsFrozen'],'冻结'):
        raise ValueError('采集配置类型不符或冻结。')
    integer(row['ChangeCount'])
    return dict(instanceId=iid(row[kind+'Id']),name=q.text(row[kind+'Name']))


async def source(task):
    key = iid(task['DataPointCollectionId'])
    rows = await q.sql_rows("SELECT TOP 2 DataPointCollectionId,DataPointCollectionName,ParentId,CDOTypeId,"
        f"IsFrozen,ChangeCount FROM DataPointCollection WHERE DataPointCollectionId='{key}'",2)
    if (len(rows)!=1 or iid(rows[0]['ParentId'])!=iid(task['ActivityId'])
            or identity(rows[0],'DataPointCollection',8131)['instanceId']!=key):
        raise ValueError('未找到活动的原始采集表。')
    groups = await q.sql_rows("SELECT TOP 11 DataPointCollectionGroupId,DataPointCollectionGroupName,"
        "DataPointCollectionId,CDOTypeId,ChangeCount,IsFrozen,MinimumSamples,Sequence,LastEnteredById,LastEnteredOnGMT "
        f"FROM DataPointCollectionGroup WHERE DataPointCollectionId='{key}' ORDER BY Sequence,DataPointCollectionGroupId",11)
    if (not 1<=len(groups)<=10 or await q.sql_rows("SELECT TOP 1 TxnId FROM CollectDataPointsHistory "
            f"WHERE DataPointCollectionId='{key}'",1)):
        raise ValueError('仅支持 1 至 10 组首次采集。')
    seen = set()
    for group in groups:
        gid = identity(group,'DataPointCollectionGroup',8125)['instanceId']
        if (gid in seen or iid(group['DataPointCollectionId'])!=key or group['LastEnteredById']
                or group['LastEnteredOnGMT']):
            raise ValueError('采集组重复、归属不符或已有记录。')
        seen.add(gid)
        points = await q.sql_rows("SELECT TOP 21 DataPointId,DataPointName,DataCollectionDefId,DataType,Sequence,"
            "MinimumSamples,CDOTypeId,ChangeCount,IsFrozen,UOMId,OuterLowerLimit,OuterUpperLimit,InnerLowerLimit,"
            f"InnerUpperLimit FROM DataPoint WHERE DataCollectionDefId='{gid}' ORDER BY Sequence,DataPointId",21)
        if not 1<=len(points)<=20:
            raise ValueError('每组仅支持 1 至 20 个点。')
        for point in points:
            pid = identity(point,'DataPoint',8128)['instanceId']
            if pid in seen or iid(point['DataCollectionDefId'])!=gid or integer(point['DataType']) not in (1,4,6,7,9):
                raise ValueError('采集点重复、类型或归属不符。')
            seen.add(pid)
        keys = ','.join("'"+iid(p['DataPointId'])+"'" for p in points)
        if await q.sql_rows("SELECT TOP 1 DPCollectionPointSampleId FROM DPCollectionPointSample "
                            f"WHERE DataPointCollectionPointId IN ({keys})",1):
            raise ValueError('已有样本，禁止覆盖。')
        group['points'] = points
    return dict(collection=rows[0],groups=groups)


def root(b,marker):
    return dict(trackableObject=dict(instanceId=iid(b['chain']['Activity']['ActivityId'])),
                dataPointCollection=identity(b['points']['collection'],'DataPointCollection',8131),comments=marker)


def detail_rows(b,values=None):
    result = []
    total = 0
    for group in b['points']['groups']:
        ref = identity(group,'DataPointCollectionGroup',8125)
        details = []
        counts = set()
        for point in group['points']:
            item = identity(point,'DataPoint',8128)
            row = dict(point=item)
            if values is not None:
                samples = values[item['instanceId']]
                dtype = integer(point['DataType'])
                if (not isinstance(samples,list) or not max(1,integer(point['MinimumSamples']),
                        integer(group['MinimumSamples']))<=len(samples)<=20):
                    raise ValueError('样本数量不足或超过 20 个。')
                counts.add(len(samples))
                total += len(samples)
                row['samples'] = []
                for index,value in enumerate(samples,1):
                    text = serialize(dict(value=value,data_type=dtype))
                    update.text_value(text,'样本',500,True)
                    row['samples'].append(dict(cellName=str(index),dataValue=text))
            details.append(row)
        if len(counts)>1 or total>200:
            raise ValueError('同组样本须等长，单次最多 200 个样本。')
        result.append(dict(group=ref,serviceDetails=details))
    return result


def body(a,b,marker):
    values = a['point_values']
    if (iid(a['collection_id'])!=iid(b['points']['collection']['DataPointCollectionId'])
            or not isinstance(values,dict) or len(json.dumps(values,allow_nan=False))>100000
            or set(values)!={iid(p['DataPointId']) for g in b['points']['groups'] for p in g['points']}):
        raise ValueError('须绑定采集表并按原采集点 ID 提供完整样本。')
    return dict(root(b,marker+' '+a['comments']),submit=True,serviceDetails=detail_rows(b,values))


async def load(b,marker,headers):
    payload = root(b,marker)
    raw = await request('POST','/api/CollectDataPoints/PerformEvent',base_url=CAMSTAR_SHOPFLOOR_BASE_URL,
        body={'event':{'eventName':'Load'},'inputData':payload},bound_headers=headers,require_stable_session=True,
        params={'$select':'TrackableObject,DataPointCollection,Comments,Employee,User,Submit,ProcessESignatures,'
                'ESigRequirement,AdditionalESigReqs,ESigDetails,EmailGroup,ServiceDetails',
                '$expand':'ServiceDetails($expand=ServiceDetails($expand=Samples))'},response_formatter=raw_json)
    d = update.parse_reply(raw)
    actor = iid(q.identifier(d['Employee']))
    if (actor!=b['event']['OwnerId'] or iid(q.identifier(d['User']))!=actor
            or not plans.wire_matches(dict(payload,serviceDetails=detail_rows(b)),d)
            or not update.i.wire_bool(d['ProcessESignatures'],'签名') or update.i.wire_bool(d['Submit'],'提交')
            or any(d[k] not in (None,[]) for k in ('ESigRequirement','AdditionalESigReqs','ESigDetails','EmailGroup'))
            or _has_next_link(d)):
        raise ValueError('原生采集回显、员工或签名不符。')
    for g,group in zip(d['ServiceDetails'],b['points']['groups']):
        if _has_next_link(g) or integer(g['MinimumSamples'])!=integer(group['MinimumSamples']):
            raise ValueError('原生组配置不符。')
        for p,point in zip(g['ServiceDetails'],group['points']):
            if (p['Samples']!=[] or _has_next_link(p) or integer(p['DataType'])!=integer(point['DataType'])
                    or integer(p['MinimumSamples'])!=integer(point['MinimumSamples'])):
                raise ValueError('原生点配置不符或已有样本。')
    return actor,None


async def inspect(s):
    cid = iid(s['body']['dataPointCollection']['instanceId'])
    history = await q.sql_rows("SELECT TOP 201 h.HistoryMainlineId,h.TxnId,g.GroupId,p.PointId,s.CellName,s.DataValue "
        "FROM CollectDataPointsHistory h JOIN DPCollectionGroupHistory g ON g.CollectDataPointsHistoryId=h.CollectDataPointsHistoryId "
        "AND g.TxnId=h.TxnId JOIN DPCollectionPointHistory p ON p.DPCollectionGroupHistoryId=g.DPCollectionGroupHistoryId "
        "AND p.TxnId=g.TxnId JOIN DPCollectionSampleHistory s ON s.DPCollectionPointsHistoryId=p.DPCollectionPointHistoryId "
        "AND s.TxnId=p.TxnId JOIN HistoryMainline m ON h.HistoryMainlineId=m.HistoryMainlineId AND m.TxnId=h.TxnId "
        f"WHERE h.DataPointCollectionId='{cid}' AND m.Comments="+q.literal(s['body']['comments']),201)
    return dict(collection_id=cid,history_candidates=history[:200],truncated=len(history)>200,
                verified_success=False,retry_allowed=False,quality_verdict=None)
