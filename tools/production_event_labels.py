"""Multi-event label plans. Every member is an original, single-container production event."""
from typing import Annotated
from pydantic import BaseModel, ConfigDict, Field
from tools import mcp, quality_event_labels as labels
from tools.quality_spc_annotations import iid

x = labels.x
SERVICE = 'PrintPELabels'


class EventLabel(BaseModel):
    model_config = ConfigDict(extra='forbid',strict=True)
    event_name: str
    event_id: str
    container_instance_id: str


async def source(a):
    if not 2<=len(a['events'])<=8:
        raise ValueError('批量打印需要 2 至 8 个不同事件。')
    for k in ('organization_name','label_definition','label_revision','print_queue','comments'):
        if x.q.text(a[k],k)!=a[k]:
            raise ValueError('参数不能有首尾空白。')
    ctx = x.ReadContext(6)
    refs = dict(label=await labels.reference(ctx,'PrinterLabelDefinitions',a['label_definition'],a['label_revision']),
                queue=await labels.reference(ctx,'PrintQueues',a['print_queue']))
    members = []
    names,ids,containers = set(),set(),set()
    for item in a['events']:
        member = EventLabel.model_validate(item)
        name = x.q.text(member.event_name)
        eid,cid = iid(member.event_id),iid(member.container_instance_id)
        if name!=member.event_name or name.casefold() in names or eid in ids or cid in containers:
            raise ValueError('事件名称、ID 和容器不可重复。')
        names.add(name.casefold())
        ids.add(eid)
        containers.add(cid)
        b = await x.source(dict(action='print_production_label',object_name=name,object_id=eid,
                                organization_name=a['organization_name'],container_instance_id=cid))
        row = b['event']
        if (iid(row['EventId'])!=eid or row['EventName']!=name or 8348 in b['organization']['QualityESigTxns']
                or await labels.history(eid)):
            raise ValueError('批次存在身份不符、强制签名或已打印事件。')
        await x.data.disallowed(eid,8348)
        if members and any(b[k]!=members[0][k] for k in ('organization','owner','role')):
            raise ValueError('仅限同组织、同责任人和角色。')
        members.append(b)
    return dict(members=members,refs=refs)


def body_for(a,b,marker):
    queue = b['refs']['queue']
    return dict(comments=marker+' '+a['comments'],labelCount=1,
        printerLabelDefinition=labels.template(b['refs']),printQueue=dict(instanceId=queue['InstanceID'],name=queue['Name']),
        serviceDetails=[dict(productionEvent=dict(instanceId=m['event']['EventId'],name=m['event']['EventName']),
                             container=m['production']['container']) for m in b['members']])


async def authorize(b,actor):
    first = b['members'][0]
    if actor!=iid(first['event']['OwnerId']):
        raise ValueError('登录员工不是事件责任人。')
    return await x.auth.membership(actor,first['organization'],first['role'])


def scope(b):
    reads,writes = set(),set()
    for ref in b['refs'].values():
        reads.update(x.resources(ref['entity'],ref))
    for m in b['members']:
        for k in ('organization','owner','role','priority'):
            reads.update(x.resources(m[k]['entity'],m[k]))
        reads.add('runtime:quality-event:org:'+iid(m['event']['OrganizationId']))
        writes.add('runtime:quality-event:id:'+iid(m['event']['EventId']))
        writes.add('runtime:container:id:'+iid(m['production']['container']['instanceId']))
    return reads,writes


def matches(r,eid,cid,body):
    try:
        iid(r['HistoryMainlineId'])
        iid(r['TxnId'])
        iid(r['LabelHistorySummaryId'])
        return (r['Comments']==body['comments'] and iid(r['HistoryId'])==eid and iid(r['ContainerId'])==cid
                and (x.life.iint(r['TxnType']),r['TxnTypeName']) in ((8345,'PrintPELabel'),(8348,SERVICE))
                and x.life.iint(r['ReversalStatus'])==1
                and iid(r['PrinterLabelDefinitionId'])==body['printerLabelDefinition']['instanceId']
                and iid(r['PrintQueueId'])==body['printQueue']['instanceId'] and x.life.iint(r['LabelCount'])==1)
    except (KeyError,TypeError,ValueError):
        return False


async def inspect(s):
    results = []
    body = s['body']
    for detail in body['serviceDetails']:
        eid,cid = iid(detail['productionEvent']['instanceId']),iid(detail['container']['instanceId'])
        try:
            rows = await labels.history(eid)
        except (ValueError,KeyError,TypeError):
            results.append(dict(event_id=eid,container_id=cid,history_candidates=[],unique_match=False,
                                error='无法读取该事件的完整历史。'))
            continue
        candidates = [r for r in rows if matches(r,eid,cid,body)]
        results.append(dict(event_id=eid,container_id=cid,history_candidates=candidates,
                            unique_match=len(rows)==len(candidates)==1))
    return dict(members=results,physical_print_verified=False,verified_success=False,retry_allowed=False)


@mcp.tool
async def prepare_production_event_labels(events:Annotated[list[EventLabel],Field(min_length=2,max_length=8)],
        organization_name:str,label_definition:str,label_revision:str,print_queue:str,comments:str)->str:
    """准备同组织同责任人 2 至 8 个生产事件批量首印，每个事件一张。逐行传 event_name、event_id 和 container_instance_id。
    单项使用 prepare_quality_lifecycle_action 的 print_production_label。确认后 execute_quality_transaction，
    inspect_quality_transaction 逐项核对，未知或部分出纸不得整批或单项重发。"""
    try:
        rows = [EventLabel.model_validate(item).model_dump() for item in events]
    except (ValueError,TypeError):
        return x.plans.encode(dict(error='批量标签明细不合法。',submitted=False))
    return await x.plans.prepare('pe_labels',dict(action='print_labels',events=rows,organization_name=organization_name,
        label_definition=label_definition,label_revision=label_revision,print_queue=print_queue,comments=comments))
