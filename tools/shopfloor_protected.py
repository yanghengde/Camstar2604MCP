"""Protected Shopfloor preview and transport shared by object holds and PE label batches."""
import re

from core.modeling_payload import normalize_modeling_payload
from core.signature_channel import verified_channel
from core.http_client import request
from config import CAMSTAR_SHOPFLOOR_BASE_URL
from tools import object_hold, production_event_labels, quality_lifecycle_extensions as x
from tools.quality_spc_annotations import iid
from tools.modeling_details import raw_json, _has_next_link

MODULES = {'pe_labels':production_event_labels,'object_hold':object_hold}
SERVICES = {module.SERVICE for module in MODULES.values()}


async def preview(module,body,headers):
    service = module.SERVICE
    schema,schemas = await x.native_contract(service)
    field,prefix = ('serviceDetails','CdoId: 8348; FieldId: 20773;') if module is production_event_labels else (
        'holdAction','CdoId: 8972; FieldId: 28626;')
    if (not schema['properties'][field].get('description','').startswith(prefix)
            or set(schema.get('required',()))-body.keys()
            or normalize_modeling_payload(service,body,schema,schemas,strict=True)!=body):
        raise ValueError('服务请求契约不匹配。')
    empty = ['ESigRequirement','AdditionalESigReqs','ESigDetails','DataCollectionDef','EmailGroup']
    fields = [k[0].upper()+k[1:] for k in body]+empty+['Employee','User','ProcessESignatures']
    params = {'execute':'false','$select':','.join(fields)}
    if module is production_event_labels:
        params['$expand']='ServiceDetails'
    raw = await request('POST','/api/'+service,body=body,base_url=CAMSTAR_SHOPFLOOR_BASE_URL,
        bound_headers=headers,require_stable_session=True,response_formatter=raw_json,params=params)
    d = x.update.parse_reply(raw)
    actor = iid(x.q.identifier(d['Employee']))
    if (iid(x.q.identifier(d['User']))!=actor or not x.plans.wire_matches(body,d)
            or not x.update.i.wire_bool(d['ProcessESignatures'],'签名') or _has_next_link(d)
            or any(d[k] not in (None,[]) for k in empty)):
        raise ValueError('预检身份、请求明细、签名或联动配置不符。')
    return actor


async def build(kind,a,marker,binding):
    module = MODULES[kind]
    with verified_channel():
        before = await module.source(a)
        body = module.body_for(a,before,marker)
        headers = x.auth.capture_headers(module.SERVICE)
        actor = await preview(module,body,headers)
        info = dict(employee_id=actor,verified_success=False)
        if kind=='pe_labels':
            proof = await module.authorize(before,actor)
            info.update(physical_print=True,label_total=len(a['events']),authorization=proof,
                        note='每个事件一张。部分或未知结果均不得重发。')
            name,key = a['events'][0]['event_name'],iid(a['events'][0]['event_id'])
        else:
            name,key = a['object_name'],iid(a['object_id'])
            info.update(held_before=before['held'],held_after=a['action']=='hold',
                        note='涉及整个工单或产品版本的生产处理，请核实范围和原因。')
        if await module.source(a)!=before or (kind=='pe_labels' and await module.authorize(before,actor)!=proof):
            raise ValueError('原对象、配置或权限已变化。')
        if binding is not None:
            binding.update(headers=headers,actor_id=actor)
    reads,writes = module.scope(before)
    return dict(kind=kind,action=a['action'],service=module.SERVICE,name=name,target_id=key,
        scope_key=kind+':'+key,marker=marker,arguments=a,body=body,before=before,
        environment=x.plans.environment(),resource_reads=sorted(reads),resource_writes=sorted(writes),preview=info)


def validate_transport(s):
    a = s['arguments']
    module = MODULES[s['kind']]
    reads,writes = module.scope(s['before'])
    if (s['service']!=module.SERVICE or s['action']!=a['action']
            or not re.fullmatch('MCP-QUAL:[0-9a-f]{32}',s['marker'])
            or s['resource_reads']!=sorted(reads) or s['resource_writes']!=sorted(writes)
            or s['body']!=module.body_for(a,s['before'],s['marker'])):
        raise ValueError('原服务、动作、资源或请求明细不匹配。')


async def inspect(s):
    validate_transport(s)
    with verified_channel():
        return await MODULES[s['kind']].inspect(s)
