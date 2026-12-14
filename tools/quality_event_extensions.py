"""Bound, first-entry EventData maintenance. Never replace a populated target list."""
import json
import re
from typing import Literal

from pydantic import StrictBool, StrictInt

from config import CAMSTAR_SHOPFLOOR_BASE_URL
from core.http_client import request
from core.modeling_payload import normalize_modeling_payload
from core.signature_channel import verified_channel
from tools import mcp, quality as q, quality_plans as p, quality_event_data as e
from tools import quality_event_logs as logs, quality_event_update as u, quality_approval_authorization as auth
from tools.quality_definitions import resources
from tools.quality_spc_annotations import iid, schema_check
from tools.component_issue_receipts import number
from tools.modeling_details import raw_json, _has_next_link

Action = Literal['failure','cause','action','lot','disposition','cross_reference']
SERVICES = {'failure':'UpdateEventFailures','cause':'UpdateEventFailureCauses',
            'action':'UpdateEventFailureActions','lot':'UpdateEventLots',
            'disposition':'UpdateEventDispositions','cross_reference':'UpdateEventCrossRefs'}
TYPES = {'UpdateEventFailures':8760,'UpdateEventFailureCauses':8766,'UpdateEventFailureActions':8767,
         'UpdateEventLots':8759,'UpdateEventDispositions':8765,'UpdateEventCrossRefs':8763}
FIELDS = {'failure':'EventFailureDetails','cause':'EventFailureDetails','action':'EventFailureActionDetails',
          'lot':'EventLotDetails','disposition':'EventLotDetails','cross_reference':'QualityCrossReferences'}
CODES = {'failure':'failure_mode','cause':'cause_code','action':'failure_action','disposition':'disposition'}
PARAMS = {'failure':{'code_name','description'},'cause':{'code_name','parent_id','is_root_cause'},
          'action':{'code_name'},'lot':{'lot_name','qty','defective_qty'},
          'disposition':{'parent_id','code_name','qty'},'cross_reference':{'related_event_name','related_event_id'}}
TABLES = {
    'failure':('EventFailure','EventDataId','EventFailureId,EventDataId,Description,Comments,FailureModeId'),
    'cause':('EventFailureCause','ParentId','EventFailureCauseId,ParentId,CauseCodeId,IsRootCause,Comments'),
    'action':('EventFailureAction','ParentId','EventFailureActionId,ParentId,ActionTypeId,Comments'),
    'lot':('EventLot','EventDataId','EventLotId,EventDataId,Lot,ContainerId,IsContainer,PlaceOnHold,Qty,QtyDefective,QtySampled'),
    'disposition':('EventDisposition','ParentId','EventDispositionId,ParentId,Qty,DispositionId'),
    'cross_reference':('QualityCrossReference','TrackingId','QualityCrossReferenceId,TrackingId,CrossReferenceId')}
PARENTS = {'cause':'failure','disposition':'lot'}


def validate_args(a):
    action = a['action']
    all_params = set.union(*PARAMS.values())
    if {k for k in all_params if a.get(k) is not None} != PARAMS[action]:
        raise ValueError('请仅提供当前操作所需的参数。')
    for k in PARAMS[action]:
        value = a[k]
        if k.endswith('_id'):
            iid(value)
        elif k.endswith('qty'):
            if type(value) is not int or not 1<=value<=2147483647:
                raise ValueError('批次与处置数量须为正整数。')
        elif k=='is_root_cause':
            if type(value) is not bool:
                raise ValueError('须明确是否为根因。')
        else:
            u.text_value(value,k,1000 if k=='description' else 100,True)
    if action=='lot' and a['defective_qty']>a['qty']:
        raise ValueError('不良数不能超过批量。')
    u.text_value(a['comments'],'变更说明',200,True)


async def records(action,key):
    table,fk,columns = TABLES[action]
    await schema_check({table:columns})
    pk = columns.split(',')[0]
    rows = await q.sql_rows(f"SELECT TOP 21 {columns} FROM {table} WHERE {fk}='{iid(key)}' ORDER BY {pk}",21)
    if (len(rows)>20 or any(not set(columns.split(','))<=r.keys() or iid(r[fk])!=iid(key) for r in rows)
            or len({iid(r[pk]) for r in rows})!=len(rows)):
        raise ValueError('明细清单超限、归属不符或不完整。')
    if action=='disposition':
        fields = 'DispositionsId,EventLotId,FieldId,Sequence'
        await schema_check({'EventLotEventDispositions':fields})
        links = await q.sql_rows('SELECT TOP 21 '+fields+' FROM EventLotEventDispositions '
                                  f"WHERE EventLotId='{iid(key)}' ORDER BY Sequence,DispositionsId",21)
        if (len(links)!=len(rows) or any(iid(r['EventLotId'])!=iid(key)
                or u.i.wire_int(r['FieldId'],'处置关联字段')!=21122 for r in links)
                or {iid(r['DispositionsId']) for r in links}!={iid(r[pk]) for r in rows}):
            raise ValueError('批次处置关联表与原处置明细不一致。')
    return rows


async def source(a):
    action = a['action']
    before = await e.source(a,detail_service=SERVICES[action])
    key = before['data']['EventDataId']
    if action in PARENTS:
        parent = PARENTS[action]
        rows = await records(parent,key)
        if len(rows)!=1:
            raise ValueError('仅支持唯一原失效或外部批次。')
        before['parent'] = rows[0]
        key = iid(rows[0][TABLES[parent][2].split(',')[0]])
    elif action=='cross_reference':
        key = before['event']['EventId']
    before['detail_key'] = key
    before['existing'] = await records(action,key)
    return before


async def contract(service):
    raw = await request('GET','/swagger/'+service+'/swagger.json',
                        base_url=CAMSTAR_SHOPFLOOR_BASE_URL,response_formatter=raw_json)
    doc = json.loads(raw)
    schemas = doc['components']['schemas']
    model = service+'ShopfloorPerformEventModel'
    for path,expected in [('',service),('/PerformEvent',model)]:
        post = doc['paths']['/api/'+service+path]['post']
        if post['requestBody']['content']['application/json']['schema']['$ref'].split('/')[-1]!=expected:
            raise ValueError('事件主事务或 Load 契约变化。')
    root = schemas[service]['properties']
    field = e.wire(FIELDS[next(k for k,v in SERVICES.items() if v==service)])
    if (root[field]['type']!='array' or root[field].get('readOnly')
            or not root[field].get('description','').startswith(f'CdoId: {TYPES[service]};')):
        raise ValueError('事件服务类型或明细契约变化。')
    if schemas[model]['properties']['inputData']['$ref'].split('/')[-1]!=service:
        raise ValueError('Load 输入类型不匹配。')
    return schemas


async def load(before,action,marker,headers):
    service = SERVICES[action]
    root = e.root_body(before,marker)
    field = FIELDS[action]
    expand = 'QualityObjectDetail($select='+u.CURRENT_FIELDS+'),'+field
    if action=='cause':
        expand += '($expand=EventFailureCauseDetails)'
    if action=='disposition':
        expand += '($expand=EventDispositionDetails)'
    if action=='action':
        expand += ',EventFailureDetails'
    raw = await request('POST','/api/'+service+'/PerformEvent',base_url=CAMSTAR_SHOPFLOOR_BASE_URL,
        body={'event':{'eventName':'Load'},'inputData':root},
        params={'$select':logs.SELECT.split(',EventLogDetails')[0]+',ProcessESignatures','$expand':expand},
        bound_headers=headers,require_stable_session=True,response_formatter=raw_json)
    data = u.parse_reply(raw)
    actor = e.verify_context(data,before,root,check_regulatory=False)
    if (iid(q.identifier(data['User']))!=actor or not u.i.wire_bool(data['ProcessESignatures'],'签名校验')
            or _has_next_link(data) or action=='action' and data['EventFailureDetails']!=[]):
        raise ValueError('原生员工、签名校验或关联清单不符。')
    items = data[field]
    if not isinstance(items,list) or len(items)>20 or any(not isinstance(x,dict) or _has_next_link(x) for x in items):
        raise ValueError('Load 未返回完整清单。')
    return actor,items


def original(action,before,items):
    if before['existing']:
        raise ValueError('目标明细已有记录，不以新清单替换。')
    if action not in PARENTS:
        if items!=[]:
            raise ValueError('Load 与空清单不一致。')
        return None
    if len(items)!=1:
        raise ValueError('原生父明细不唯一。')
    item = items[0]
    saved = before['parent']
    key = before['detail_key']
    if action=='cause':
        if (iid(q.identifier(item['EventFailure']))!=key or item['EventFailureCauseDetails']!=[]
                or item['Description']!=saved['Description'] or item['Comments']!=saved['Comments']
                or iid(q.identifier(item['FailureMode']))!=iid(saved['FailureModeId'])):
            raise ValueError('失效原值或原因清单不匹配。')
        result = dict(eventFailure={'instanceId':key},description=item['Description'],comments=item['Comments'],
                      failureMode=dict(name=q.text(item['FailureMode']['Name']),instanceId=iid(saved['FailureModeId'])))
        allowed = {'EventFailure','Description','Comments','FailureMode','EventFailureCauseDetails'}
    else:
        if (iid(q.identifier(item['EventLot']))!=key or item['EventDispositionDetails']!=[]
                or item['Lot']!=saved['Lot'] or saved['ContainerId'] or item.get('Container')
                or any(u.i.wire_bool(row[k],k) for k in ('IsContainer','PlaceOnHold') for row in (saved,item))
                or any(number(item[k])!=number(saved[k]) for k in ('Qty','QtySampled','QtyDefective'))
                or not 0<number(item['QtyDefective'])<=number(item['QtySampled'])<=number(item['Qty'])
                or number(item['QtyPendingDisp'])!=number(item['QtyDefective'])):
            raise ValueError('外部批次、抽样数、不良数或待处置余额不匹配。')
        result = dict(eventLot={'instanceId':key},lot=item['Lot'],isContainer=False,placeOnHold=False)
        for k in ('Qty','QtySampled','QtyDefective','QtyPendingDisp'):
            if int(number(item[k]))!=number(item[k]):
                raise ValueError('不支持小数批次。')
            result[e.wire(k)] = int(number(item[k]))
        allowed = {'EventLot','Lot','IsContainer','PlaceOnHold','Qty','QtySampled','QtyDefective',
                   'QtyPendingDisp','EventDispositionDetails','LotDispositionStatus'}
    allowed.update(('InstanceID','InstanceId','DisplayName','CDOTypeId','Parent','@odata.type'))
    if any(k not in allowed and v not in (None,'',[]) for k,v in item.items()):
        raise ValueError('原父明细包含额外业务字段，禁止省略后保存。')
    return result


def body_for(a,before,marker,old,code,related):
    validate_args(a)
    action = a['action']
    body = e.root_body(before,marker,a['comments'])
    comment = a['comments']
    ref = e.t.ref(code) if code else None
    if action=='failure':
        line = dict(failureMode=ref,description=a['description'],comments=comment)
    elif action=='cause':
        line = dict(old,eventFailureCauseDetails=[dict(causeCode=ref,isRootCause=a['is_root_cause'],comments=comment)])
    elif action=='action':
        line = dict(actionType=ref,comments=comment)
    elif action=='lot':
        line = dict(lot=a['lot_name'],isContainer=False,placeOnHold=False,qty=a['qty'],
                    qtySampled=a['qty'],qtyDefective=a['defective_qty'])
    elif action=='disposition':
        if a['qty']!=old['qtyPendingDisp']:
            raise ValueError('处置数量须等于全部待处置余额。')
        line = dict(old,eventDispositionDetails=[dict(disposition=ref,qty=a['qty'],applyEntireQty=True,comments=comment)])
    else:
        line = dict(trackingId=body['qualityObject'],
                    crossReference=dict(name=related['EventName'],instanceId=related['EventId']))
    body[e.wire(FIELDS[action])] = [line]
    return body


async def selections(a,before):
    if a['action'] in CODES:
        return await e.t.asset(CODES[a['action']],name=a['code_name']),None
    if a['action']!='cross_reference':
        return None,None
    row = await e.t.event_record(a['related_event_name'],iid(a['related_event_id']))
    event = before['event']
    if (not row or row['EventId']==event['EventId'] or row['EventName']!=a['related_event_name']
            or row['EventId']!=iid(a['related_event_id']) or row['OrganizationId']!=event['OrganizationId']
            or row['CDOTypeId']!=7489 or row['Status']!=1 or not row['IsSubmitted'] or row['IsFrozen']):
        raise ValueError('仅允许同一组织的另一已提交活动事件。')
    return None,{k:row[k] for k in ('EventId','EventName','OrganizationId','ChangeCount')}


async def build(args,marker,execution_binding=None):
    validate_args(args)
    action = args['action']
    service = SERVICES[action]
    with verified_channel():
        before = await source(args)
        if action in PARENTS and iid(args['parent_id'])!=before['detail_key']:
            raise ValueError('指定的原明细 ID 不匹配。')
        schemas = await contract(service)
        headers = auth.capture_headers(service)
        actor,items = await load(before,action,marker,headers)
        old = original(action,before,items)
        code,related = await selections(args,before)
        proof = await auth.membership(actor,before['organization'],before['role'])
        body = body_for(args,before,marker,old,code,related)
        if (set(schemas[service].get('required',[]))-body.keys()
                or normalize_modeling_payload(service,body,schemas[service],schemas,strict=True)!=body):
            raise ValueError('事件明细写入字段与当前契约不符。')
        actor2,items2 = await load(before,action,marker,headers)
        if (actor!=actor2 or original(action,before,items2)!=old or await source(args)!=before
                or await selections(args,before)!=(code,related)
                or await auth.membership(actor,before['organization'],before['role'])!=proof):
            raise ValueError('事件、原明细、配置或当前授权发生变化。')
        if execution_binding is not None:
            execution_binding.update(headers=headers,actor_id=actor)
        reads = set(e.c.read_resources(before['classification_configuration']))
        for obj in [before[k] for k in ('organization','owner','role','priority')]+([code] if code else []):
            reads.update(resources(obj['entity'],obj))
        if related:
            reads.add('runtime:quality-event:id:'+related['EventId'])
        row = before['event']
        return dict(kind='event_extension',action=action,service=service,name=row['EventName'],target_id=row['EventId'],
            scope_key='quality-event:id:'+row['EventId'],before=before,original=old,code=code,related=related,
            actor_authorization=proof,body=body,arguments=args,marker=marker,environment=p.environment(),
            resource_reads=sorted(reads),resource_writes=['runtime:quality-event:id:'+row['EventId'],
                'runtime:event-data:id:'+before['data']['EventDataId']],
            preview=dict(employee_id=actor,static_preview_only=True,ordinary_preview_requested=False,
                         parent_id=before['detail_key'],append_count=1,verified_success=False,
                         note='首条明细，固定 Load 和持久记录复核。原生执行后保留未知状态，须核对历史。'))


def validate_transport(snap):
    a = snap['arguments']
    before = snap['before']
    row = before['event']
    if (snap['kind']!='event_extension' or snap['service']!=SERVICES[a['action']] or snap['action']!=a['action']
            or row['EventId']!=snap['target_id'] or row['EventName']!=snap['name']
            or before['data']['EventId']!=row['EventId'] or before['data']['EventDataId']!=row['EventDataId']
            or before['existing'] or row['Status']!=1 or not row['IsSubmitted'] or row['IsFrozen']
            or not re.fullmatch(r'MCP-QUAL:[0-9a-f]{32}',snap['marker'])
            or snap['body']!=body_for(a,before,snap['marker'],snap['original'],snap['code'],snap['related'])):
        raise ValueError('质量事件明细服务、原身份或保存内容不符。')


def matches_intent(snap,row):
    action = snap['action']
    args = snap['arguments']
    key = (snap['code'] or {}).get('InstanceID')
    if action=='lot':
        return (row['Lot']==args['lot_name'] and not row['ContainerId']
                and not any(u.i.wire_bool(row[k],k) for k in ('PlaceOnHold','IsContainer'))
                and number(row['Qty'])==number(row['QtySampled'])==args['qty']
                and number(row['QtyDefective'])==args['defective_qty'])
    if action=='disposition':
        return iid(row['DispositionId'])==key and number(row['Qty'])==args['qty']
    if action=='cross_reference':
        return iid(row['CrossReferenceId'])==snap['related']['EventId']
    if row['Comments']!=args['comments']:
        return False
    if action=='action':
        return iid(row['ActionTypeId'])==key
    if action=='cause':
        return iid(row['CauseCodeId'])==key and u.i.wire_bool(row['IsRootCause'],'根因') is args['is_root_cause']
    return iid(row['FailureModeId'])==key and row['Description']==args['description']


async def inspect(snap):
    validate_transport(snap)
    action = snap['action']
    before = snap['before']
    with verified_channel():
        row = await u.event_record(instance_id=snap['target_id'])
        if not row or row['EventDataId']!=before['data']['EventDataId']:
            raise ValueError('原事件资料关联变化，不跟随替代对象。')
        if action in PARENTS:
            parent = PARENTS[action]
            if await records(parent,row['EventDataId'])!=[before['parent']]:
                raise ValueError('原父明细发生变化，须人工核对。')
        rows = await records(action,before['detail_key'])
        history = await logs.history_candidates(snap,TYPES[snap['service']])
        if rows!=await records(action,before['detail_key']) or row!=await u.event_record(instance_id=snap['target_id']):
            raise ValueError('证据读取期间记录发生变化。')
        return dict(complete=True,original_event_id=snap['target_id'],parent_id=before['detail_key'],
            current_rows=rows,matching_ids=[r[TABLES[action][2].split(',')[0]] for r in rows if matches_intent(snap,r)],
            expected=snap['body'][e.wire(FIELDS[action])],history_candidates=history,
            verified_success=False,retry_allowed=False,note='仅提供原 ID 明细与历史候选，最终事务须人工核实。')


@mcp.tool
async def get_quality_event_extension_context(event_name:str,organization_name:str,action:Action,
                                              event_instance_id:str|None=None)->str:
    """读取受限事件明细的原始 ID、目标清单及原生 Load 上下文。cause、disposition 可取得唯一原父明细 ID。"""
    args = dict(locals())
    try:
        with verified_channel():
            before = await source(args)
            service = SERVICES[action]
            await contract(service)
            actor,items = await load(before,action,'MCP-QUAL:'+'0'*32,auth.capture_headers(service))
            await auth.membership(actor,before['organization'],before['role'])
            if await source(args)!=before:
                raise ValueError('读取期间事件发生变化。')
            return raw_json(dict(service=service,event_id=before['event']['EventId'],parent_id=before['detail_key'],
                original_parent=before.get('parent'),existing=before['existing'],loaded_count=len(items),writes_executed=False))
    except (ValueError,TypeError,KeyError,AttributeError,TimeoutError):
        return raw_json(dict(complete=False,error='事件范围、完整明细、服务契约或当前授权未核实。'))


@mcp.tool
async def prepare_quality_event_extension(event_name:str,organization_name:str,action:Action,comments:str,
        event_instance_id:str|None=None,code_name:str|None=None,description:str|None=None,
        parent_id:str|None=None,is_root_cause:StrictBool|None=None,lot_name:str|None=None,
        qty:StrictInt|None=None,defective_qty:StrictInt|None=None,related_event_name:str|None=None,
        related_event_id:str|None=None)->str:
    """准备活动事件首条明细。failure 传 code_name、description；cause 传 parent_id、code_name、is_root_cause；
    action 传 code_name 登记事件级措施；lot 传 lot_name、qty、defective_qty 登记全检外部批次；
    disposition 传 parent_id、code_name、qty 全量处置；cross_reference 传 related_event_name、related_event_id。
    需确认后 execute_quality_transaction，未知结果用 inspect_quality_transaction 取证，禁止重发。"""
    args = dict(locals())
    try:
        validate_args(args)
    except (TypeError,KeyError,ValueError) as exc:
        return raw_json({'submitted':False,'error':str(exc)})
    return await p.prepare('event_extension',args)
