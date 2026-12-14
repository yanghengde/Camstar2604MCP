"""NCR labels share the NCR lock and use the original report's container."""
import re

from core.signature_channel import verified_channel
from tools import quality_event_labels as labels
from tools.quality_spc_annotations import iid

x = labels.x
SERVICES = {'print_label':'PrintNCRLabel','reprint_label':'ReprintNCRLabel'}


async def source(a):
    key,cid = iid(a['object_id']),iid(a['container_instance_id'])
    name = x.q.text(a['report_name'])
    row = await x.q.ncr_snapshot(name,key)
    if (not row or iid(row['NonconformanceReportId'])!=key or row['NonconformanceReportName']!=name
            or iid(row['ContainerId'])!=cid or x.life.iint(row['NCRStatus'])!=1
            or row['CloseDateGMT'] or row['EscalatedEventId']):
        raise ValueError('须为指定容器的未升级、未关闭 NCR。')
    container,status = await x.q.container_identity(a['container_name'],cid)
    if x.life.iint(status['Status'])!=1:
        raise ValueError('须为活动容器。')
    return dict(report=row,container=container)


def body_for(a,b,marker,refs,rows):
    q = refs['queue']
    body = dict(nonconformanceReport=dict(name=a['report_name'],instanceId=iid(a['object_id'])),
                container=b['container'],comments=marker+' '+a['comments'],
                printQueue=dict(name=q['Name'],instanceId=q['InstanceID']))
    # Both template and count are derived by the server for PrintNCRLabel.
    if a['action']=='reprint_label':
        body.update(labelCount=1,labelHistorySummary=dict(instanceId=iid(a['label_history_id'])),
                    selectedHistoryMainline=dict(instanceId=iid(rows[0]['HistoryMainlineId'])))
    return body


async def build(a,marker,binding):
    service = SERVICES[a['action']]
    for key in ('report_name','container_name','comments','label_definition','label_revision','print_queue'):
        if x.q.text(a[key],key)!=a[key]:
            raise ValueError('标签参数不能包含首尾空白。')
    if (a['action']=='reprint_label')!=(a['label_history_id'] is not None):
        raise ValueError('仅补印需要原标签历史 ID。')
    with verified_channel():
        before = await source(a)
        refs,rows = await labels.selections(a)
        body = body_for(a,before,marker,refs,rows)
        headers = x.auth.capture_headers(service)
        actor = await labels.preview(service,body,refs,before,headers)
        if await source(a)!=before or await labels.selections(a)!=(refs,rows):
            raise ValueError('NCR、容器、队列、模板或历史变化。')
        if binding is not None:
            binding.update(headers=headers,actor_id=actor)
    key = iid(a['object_id'])
    reads = set()
    for obj in refs.values():
        reads.update(x.resources(obj['entity'],obj))
    return dict(kind='ncr_label',service=service,action=a['action'],name=a['report_name'],target_id=key,
        scope_key='ncr:'+a['report_name'].casefold(),marker=marker,arguments=a,body=body,before=before,
        references=refs,original=rows,environment=x.plans.environment(),resource_reads=sorted(reads),
        resource_writes=['runtime:ncr:id:'+key],preview=dict(employee_id=actor,template=labels.template(refs),
            label_count=1,physical_print=True,verified_success=False,note='仅一张 NCR 标签。结果未知不得重发，请核对队列和实际出纸。'))


def validate_transport(s):
    a = s['arguments']
    if (s['kind']!='ncr_label' or s['service']!=SERVICES[a['action']] or s['action']!=a['action']
            or s['name']!=a['report_name'] or s['target_id']!=iid(a['object_id'])
            or not re.fullmatch('MCP-QUAL:[0-9a-f]{32}',s['marker'])
            or s['body']!=body_for(a,s['before'],s['marker'],s['references'],s['original'])):
        raise ValueError('NCR 标签计划不符。')


async def inspect(s):
    validate_transport(s)
    with verified_channel():
        rows = await labels.history(s['target_id'])
    matches = [r for r in rows if r['Comments']==s['body']['comments'] and r['TxnTypeName']==s['service']]
    return dict(history_candidates=matches,expected_template=labels.template(s['references']),
                verified_success=False,physical_print_verified=False,retry_allowed=False)
