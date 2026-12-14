"""One label for a triaged event, or one reprint tied to its only original."""
import hashlib
import json

from config import CAMSTAR_SHOPFLOOR_BASE_URL
from core.http_client import request
from core.modeling_payload import normalize_modeling_payload
from tools import quality_lifecycle_extensions as x
from tools.quality_spc_annotations import iid
from tools.modeling_details import raw_json, _has_next_link

COUNT_FIELDS = {'ReprintLabel':(7311,10960),'PrintPELabel':(8345,21195),'ReprintNCRLabel':(7311,10960),'PrintQualityObjectLabel':(8174,19403),'ReprintQualityObjectLabel':(7311,10960)}


async def reference(ctx,entity,name,revision=None):
    ref = dict(Name=name)
    if revision is not None:
        ref['Revision'] = revision
    row = await ctx.resolve(entity,ref,revisioned=revision is not None)
    if (any(row[k]!=v for k,v in ref.items()) or row['IsFrozen'] is not False
            or revision is not None and x.life.iint(row['Status'])!=1
            or revision is None and row['OutputToFile'] is not False):
        raise ValueError('须为活动固定模板及未冻结的非文件打印队列。')
    return dict(ref,entity=entity,InstanceID=iid(row['InstanceID']),ChangeCount=x.life.iint(row['ChangeCount']))


async def history(key):
    return await x.q.sql_rows("SELECT TOP 2 h.HistoryId,h.HistoryMainlineId,h.TxnId,h.TxnType,h.TxnTypeName,"
        "h.ReversalStatus,h.ContainerId,h.Comments,l.LabelHistorySummaryId,l.LabelCount,l.PrinterLabelDefinitionId,"
        "l.PrintQueueId FROM HistoryMainline h LEFT JOIN LabelHistorySummary l ON l.HistoryMainlineId=h.HistoryMainlineId "
        "AND l.TxnId=h.TxnId AND l.HistoryId=h.HistoryId "
        f"WHERE h.HistoryId='{iid(key)}' AND (h.TxnType IN (8174,8175,8345,8348,7310,7314,7311) OR l.LabelHistorySummaryId IS NOT NULL) "
        "ORDER BY h.TxnDateGMT DESC,h.HistoryMainlineId",2)


async def production_original(a,rows):
    """Bind the sole original and its stored tags, without persisting tag values."""
    if len(rows)!=1:
        raise ValueError('仅支持一次生产事件首印，已有补印或多条历史时停止。')
    h=rows[0]
    eid,cid=iid(a['object_id']),iid(a['container_instance_id'])
    sid,mid,tx=(iid(h[k]) for k in ('LabelHistorySummaryId','HistoryMainlineId','TxnId'))
    if (iid(h['HistoryId'])!=eid or h['TxnTypeName']!='PrintPELabel' or x.life.iint(h['TxnType'])!=8345
            or x.life.iint(h['ReversalStatus'])!=1 or x.life.iint(h['LabelCount'])!=1
            or h['ContainerId'] not in (None,'',cid)):
        raise ValueError('须为原生产事件及容器的有效单张首印。')
    template_id,queue_id=iid(h['PrinterLabelDefinitionId']),iid(h['PrintQueueId'])
    matches=await x.q.sql_rows("SELECT TOP 2 f.FactoryId,f.ChangeCount,f.IsFrozen,f.ReprintReasonRequired,"
        "b.PrinterLabelDefinitionName,d.Revision,q.PrintQueueName FROM HistoryMainline h "
        "JOIN Factory f ON f.FactoryId=h.FactoryId JOIN CurrentStatus cs ON cs.FactoryId=f.FactoryId "
        "JOIN Container c ON c.CurrentStatusId=cs.CurrentStatusId "
        f"JOIN PrinterLabelDefinition d ON d.PrinterLabelDefinitionId='{template_id}' "
        "JOIN PrinterLabelDefinitionBase b ON b.PrinterLabelDefinitionBaseId=d.PrinterLabelDefinitionBaseId "
        f"JOIN PrintQueue q ON q.PrintQueueId='{queue_id}' WHERE h.HistoryMainlineId='{mid}' "
        f"AND h.HistoryId='{eid}' AND h.TxnId='{tx}' AND c.ContainerId='{cid}'",2)
    if len(matches)!=1:
        raise ValueError('首印工厂、容器、版本或打印队列无法核实。')
    meta=matches[0]
    iid(meta['FactoryId'])
    if (x.update.i.wire_bool(meta['IsFrozen'],'工厂冻结')
            or x.update.i.wire_bool(meta['ReprintReasonRequired'],'补印原因码')):
        raise ValueError('冻结工厂或要求专用补印原因码时不可使用通用补印。')
    tags=await x.q.sql_rows("SELECT TOP 101 LabelHistoryDetailId,HistoryId,TxnId,ChangeCount,TagName,TagValue "
        f"FROM LabelHistoryDetail WHERE LabelHistorySummaryId='{sid}' ORDER BY LabelHistoryDetailId",101)
    if (not 1<=len(tags)<=100 or len({iid(t['LabelHistoryDetailId']) for t in tags})!=len(tags)
            or any(iid(t['HistoryId'])!=eid or iid(t['TxnId'])!=tx or not t['TagName'] for t in tags)):
        raise ValueError('原标签内容不完整或归属不符。')
    return dict(label_history_id=sid,original_mainline_id=mid,label_definition=meta['PrinterLabelDefinitionName'],
                label_revision=meta['Revision'],print_queue=meta['PrintQueueName'],factory_id=meta['FactoryId'],
                factory_version=meta['ChangeCount'],tag_count=len(tags),
                tag_digest=hashlib.sha256(json.dumps(tags,sort_keys=True).encode()).hexdigest())


async def selections(a):
    ctx = x.ReadContext(6)
    label = await reference(ctx,'PrinterLabelDefinitions',a['label_definition'],a['label_revision'])
    queue = await reference(ctx,'PrintQueues',a['print_queue'])
    rows = await history(a['object_id'])
    if a['action'] in ('print_label','print_production_label'):
        if rows:
            raise ValueError('已有标签历史，禁止再次首印。')
    elif a['action']=='reprint_production_label':
        original=await production_original(a,rows)
        if (any(a[k]!=original[k] for k in ('label_definition','label_revision','print_queue','label_history_id'))
                or iid(rows[0]['PrinterLabelDefinitionId'])!=label['InstanceID']
                or iid(rows[0]['PrintQueueId'])!=queue['InstanceID']):
            raise ValueError('原标签、模板或队列不匹配。')
        rows=[dict(rows[0],original=original)]
    else:
        if len(rows)!=1:
            raise ValueError('补印必须唯一定位首次打印且无后续补印。')
        h = rows[0]
        iid(h['TxnId'])
        iid(h['HistoryMainlineId'])
        ncr = 'report_name' in a
        service,typ = ('PrintNCRLabel',7310) if ncr else ('PrintQualityObjectLabel',8174)
        if (iid(h['HistoryId'])!=iid(a['object_id'])
                or (h['ContainerId'] not in (None,'') and (not ncr or iid(h['ContainerId'])!=iid(a['container_instance_id'])))
                or x.life.iint(h['TxnType'])!=typ or h['TxnTypeName']!=service
                or x.life.iint(h['ReversalStatus'])!=1 or x.life.iint(h['LabelCount'])!=1
                or iid(h['LabelHistorySummaryId'])!=iid(a['label_history_id'])
                or iid(h['PrinterLabelDefinitionId'])!=label['InstanceID'] or iid(h['PrintQueueId'])!=queue['InstanceID']):
            raise ValueError('原标签历史、模板、份数或打印队列不匹配。')
    return dict(label=label,queue=queue),rows


def template(refs):
    r = refs['label']
    return dict(instanceId=r['InstanceID'],name=r['Name'],revision=r['Revision'],useROR=False)


def body_for(a,before,marker,refs,rows):
    body = x.data.root_body(before,marker,a['comments'])
    del body['organization']
    body.update(labelCount=1,printQueue=dict(name=refs['queue']['Name'],instanceId=refs['queue']['InstanceID']))
    if a['action']=='reprint_production_label':
        del body['qualityObject']
    if a['action']=='print_production_label':
        body['productionEvent'] = body.pop('qualityObject')
        body['container'] = before['production']['container']
    if a['action'] in ('print_label','print_production_label'):
        body['printerLabelDefinition'] = template(refs)
    else:
        body.update(labelHistorySummary=dict(instanceId=iid(a['label_history_id'])),
                    selectedHistoryMainline=dict(instanceId=iid(rows[0]['HistoryMainlineId'])))
    return body


async def preview(service,body,refs,before,headers):
    schema,schemas = await x.native_contract(service)
    props = schema['properties']
    count = props['labelCount']
    ncr = service in ('PrintNCRLabel','ReprintNCRLabel')
    first_ncr = service=='PrintNCRLabel'
    pe_reprint = service=='ReprintLabel'
    cdo,field = (7308,10943) if first_ncr else COUNT_FIELDS[service]
    flags = 'ReadOnly' if first_ncr else 'None'
    target = 'nonconformanceReport' if ncr else 'productionEvent' if service=='PrintPELabel' else 'qualityObject'
    # Only allow exact known writable EDM counts. NCR first print keeps the derived count read-only.
    if (count.get('type')!='integer' or count.get('format')!='int32'
            or not count.get('description','').startswith(f'CdoId: {cdo}; FieldId: {field}; Workspace: csi; Flags: {flags};')
            or (not pe_reprint and props[target].get('$ref')!='#/components/schemas/NamedObjectRef')
            or (pe_reprint and (set(schema.get('required',[]))!={'labelHistorySummary'}
                or props['historyId'].get('$ref')!='#/components/schemas/BaseObjectRef'
                or props['selectedHistoryMainline'].get('$ref')!='#/components/schemas/BaseObjectRef'
                or props['labelHistorySummary'].get('$ref')!='#/components/schemas/SubentityRef'))):
        raise ValueError('质量标签字段契约变化。')
    request_schema = schema if first_ncr else dict(schema,properties=dict(props,labelCount=dict(count,readOnly=False)))
    if (set(schema.get('required',()))-body.keys()
            or normalize_modeling_payload(service,body,request_schema,schemas,strict=True)!=body):
        raise ValueError('标签请求与原生契约不匹配。')
    expected = dict(body,labelCount=1,printerLabelDefinition=template(refs))
    empty = ['ESigRequirement','AdditionalESigReqs','ESigDetails','DataCollectionDef','EmailGroup']
    if pe_reprint:
        expected.update(historyId=dict(instanceId=iid(before['event']['EventId'])),
                        factory=dict(instanceId=before['original_label']['factory_id']))
    elif 'container' not in body:
        empty.append('Container')
    fields = [k[0].upper()+k[1:] for k in expected]+empty+['Employee','User','ProcessESignatures']
    raw = await request('POST','/api/'+service,body=body,base_url=CAMSTAR_SHOPFLOOR_BASE_URL,
        bound_headers=headers,require_stable_session=True,response_formatter=raw_json,
        params={'execute':'false','$select':','.join(fields)})
    d = x.update.parse_reply(raw)
    actor = iid(x.q.identifier(d['Employee']))
    if ((not ncr and actor!=iid(before['event']['OwnerId'])) or actor!=iid(x.q.identifier(d['User']))
            or not x.plans.wire_matches(expected,d) or _has_next_link(d)
            or not x.update.i.wire_bool(d['ProcessESignatures'],'签名') or any(d[k] not in (None,[]) for k in empty)):
        raise ValueError('标签预检未确认责任人、单张、固定模板和队列，或存在附加动作。')
    return actor


async def build(a,marker,binding):
    service = x.SERVICES[a['action']][0]
    before = await x.source(a)
    if iid(before['event']['EventId'])!=iid(a['object_id']) or before['event']['EventName']!=a['object_name']:
        raise ValueError('质量事件名称和 ID 不一致。')
    refs,rows = await selections(a)
    if service=='ReprintLabel':
        before['original_label']=rows[0]['original']
    body = body_for(a,before,marker,refs,rows)
    headers = x.auth.capture_headers(service)
    actor = await preview(service,body,refs,before,headers)
    proof = await x.auth.membership(actor,before['organization'],before['role'])
    refreshed=await x.source(a)
    refreshed_refs,refreshed_rows=await selections(a)
    if service=='ReprintLabel':
        refreshed['original_label']=refreshed_rows[0]['original']
    if (refreshed!=before or (refreshed_refs,refreshed_rows)!=(refs,rows)
            or await x.auth.membership(actor,before['organization'],before['role'])!=proof):
        raise ValueError('事件、配置或打印历史变化。')
    if binding is not None:
        binding.update(headers=headers,actor_id=actor)
    reads = set()
    for obj in [before[k] for k in ('organization','owner','role','priority')]+list(refs.values()):
        reads.update(x.resources(obj['entity'],obj))
    row = before['event']
    return dict(kind='event_lifecycle_extension',action=a['action'],service=service,name=row['EventName'],
        target_id=row['EventId'],scope_key='quality-event:id:'+row['EventId'],arguments=a,body=body,
        marker=marker,environment=x.plans.environment(),before=before,references=refs,close_option=rows,
        resource_reads=sorted(reads),resource_writes=['runtime:quality-event:id:'+row['EventId']],
        actor_authorization=proof,preview=dict(employee_id=actor,template=template(refs),physical_print=True,
            verified_success=False,note='确认将向指定队列发送一张标签。MES 历史不能证明实际出纸，结果未知禁止重发。'))


async def production_context(a,row):
    eid,did,cid = iid(row['EventId']),iid(row['EventDataId']),iid(a['container_instance_id'])
    rows = await x.q.sql_rows("SELECT TOP 2 e.EventId,e.EventDataId,l.EventLotId,l.ContainerId,l.Lot,l.IsContainer,"
        "c.ContainerName,c.ChangeCount,c.Status FROM EventData e JOIN EventLot l ON e.EventDataId=l.EventDataId "
        f"LEFT JOIN Container c ON c.ContainerId=l.ContainerId WHERE e.EventDataId='{did}'",2)
    roots = await x.q.sql_rows("SELECT TOP 2 HistoryMainlineId,HistoryId,TxnId,TxnTypeName,ReversalStatus "
        f"FROM HistoryMainline WHERE HistoryId='{eid}' AND TxnType=8341",2)
    if len(rows)!=1 or len(roots)!=1 or row['Category']!=3:
        raise ValueError('仅支持单容器且具有唯一生产事件创建历史的类别 3 事件。')
    lot,root = rows[0],roots[0]
    iid(lot['EventLotId'])
    iid(root['HistoryMainlineId'])
    iid(root['TxnId'])
    if (iid(lot['EventId'])!=eid or iid(lot['EventDataId'])!=did or iid(lot['ContainerId'])!=cid
            or not x.update.i.wire_bool(lot['IsContainer'],'容器') or x.life.iint(lot['Status'])!=1
            or not lot['ContainerName'] or lot['Lot']!=lot['ContainerName'] or iid(root['HistoryId'])!=eid
            or root['TxnTypeName']!='CreateProductionEvent' or x.life.iint(root['ReversalStatus'])!=1):
        raise ValueError('创建历史或事件关联容器不符。')
    return dict(container=dict(instanceId=cid,name=lot['ContainerName']),lot=lot,creation=root)
