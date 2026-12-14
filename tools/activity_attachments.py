"""Description-only update of an existing attachment on an assigned Activity."""
from config import CAMSTAR_SHOPFLOOR_BASE_URL
from core.http_client import request
from tools import quality as q, quality_plans as plans, quality_event_update as update
from tools.modeling_details import raw_json, _has_next_link
from tools.quality_spc_annotations import iid


async def source(task):
    key = iid(task['AttachmentsId'])
    rows = await q.sql_rows("SELECT TOP 21 a.DocAttachmentsId,a.ParentId,a.ChangeCount AS SetVersion,"
        "a.CDOTypeId AS SetType,a.IsFrozen AS SetFrozen,d.AttachedDocId,d.DocumentName,d.Description,"
        "d.Version,d.DocContentsId,d.ChangeCount,d.IsFrozen,d.CDOTypeId FROM DocAttachments a "
        "JOIN AttachedDocs d ON d.DocAttachmentsId=a.DocAttachmentsId "
        f"WHERE a.DocAttachmentsId='{key}' ORDER BY d.AttachedDocId",21)
    if not 1<=len(rows)<=20 or len({iid(r['AttachedDocId']) for r in rows})!=len(rows):
        raise ValueError('要求 1 至 20 个可唯一定位的附件。')
    for r in rows:
        if (iid(r['DocAttachmentsId'])!=key or iid(r['ParentId'])!=iid(task['ActivityId'])
                or update.i.wire_int(r['SetType'],'集合类型')!=7532 or update.i.wire_int(r['CDOTypeId'],'附件类型')!=7535
                or any(update.i.wire_bool(r[k],k) for k in ('SetFrozen','IsFrozen'))
                or any(update.i.wire_int(r[k],k)<0 for k in ('SetVersion','ChangeCount'))
                or not r['DocumentName'] or not r['Version'] or update.i.wire_int(r['DocContentsId'],'内容')<=0):
            raise ValueError('活动附件归属、冻结状态或版本不符。')
    return rows


def root(b,comments):
    return dict(attachments=dict(instanceId=iid(b['chain']['Activity']['AttachmentsId'])),
                trackableOwner=dict(instanceId=iid(b['event']['EventId'])),comments=comments)


def body(a,b,marker):
    key = iid(a['attachment_id'])
    matches = [r for r in b['attachments'] if iid(r['AttachedDocId'])==key]
    old,new = a['expected_description'],a['new_description']
    update.text_value(new,'附件说明',255,required=True)
    if len(matches)!=1 or not isinstance(old,str) or old!=(matches[0]['Description'] or '') or old==new:
        raise ValueError('附件或原说明不匹配，或未发生变化。')
    r = matches[0]
    detail = dict(action=3,attachedDocRef=dict(instanceId=key,name=r['DocumentName']),
                  name=r['DocumentName'],version=r['Version'],description=new,
                  docContentsId=update.i.wire_int(r['DocContentsId'],'内容'))
    return dict(root(b,marker+' '+a['comments']),docDetail=detail)


async def load(b,marker,headers):
    payload = root(b,marker)
    raw = await request('POST','/api/DocAttachmentsTxn/PerformEvent',base_url=CAMSTAR_SHOPFLOOR_BASE_URL,
        body={'event':{'eventName':'Load'},'inputData':payload},bound_headers=headers,require_stable_session=True,
        params={'$select':'Attachments,AttachmentsOwner,TrackableOwner,Comments,Employee,User,ProcessESignatures,'
                'ESigRequirement,AdditionalESigReqs,ESigDetails,EmailGroup,DataCollectionDef'},response_formatter=raw_json)
    d = update.parse_reply(raw)
    actor = iid(q.identifier(d['Employee']))
    if (actor!=b['event']['OwnerId'] or iid(q.identifier(d['User']))!=actor
            or iid(q.identifier(d['AttachmentsOwner']))!=iid(b['chain']['Activity']['ActivityId'])
            or not plans.wire_matches(payload,d) or not update.i.wire_bool(d['ProcessESignatures'],'签名')
            or any(d[k] not in (None,[]) for k in ('ESigRequirement','AdditionalESigReqs','ESigDetails','EmailGroup','DataCollectionDef'))
            or _has_next_link(d)):
        raise ValueError('附件归属、登录员工或签名预检不符。')
    return actor,None


async def inspect(s):
    owner = iid(s['arguments']['activity_id'])
    history = await q.sql_rows("SELECT TOP 2 h.HistoryMainlineId,h.TxnId,d.DocumentName,d.Version,d.DocContentsId,"
        "d.Description,d.DocAttachmentsAction FROM DocAttachmentsHistory h JOIN DocAttachmentsHistoryDetails d "
        "ON d.DocAttachmentsHistoryId=h.DocAttachmentsHistoryId AND d.TxnId=h.TxnId JOIN HistoryMainline m "
        "ON h.HistoryMainlineId=m.HistoryMainlineId AND m.TxnId=h.TxnId "
        f"WHERE h.AttachmentsOwnerId='{owner}' AND m.Comments="+q.literal(s['body']['comments']),2)
    return dict(history_candidates=history,verified_success=False,retry_allowed=False)
