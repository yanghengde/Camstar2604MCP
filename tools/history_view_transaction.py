"""HistoryViewTxn CLF 3186, limited to reordering existing mainline columns."""
import json
from uuid import uuid4

from config import CAMSTAR_SHOPFLOOR_BASE_URL
from core.http_client import request
from core.modeling_payload import normalize_modeling_payload
from tools.component_corrections import native_contract
from tools.modeling_details import raw_json, _has_next_link

SERVICE = 'HistoryViewTxn'


async def current(key, name):
    from tools import catalog_modeling as catalog
    target = await catalog._target('HistoryViews', key, name, None)
    if target['InstanceID'] != key or target['Name'] != name:
        raise ValueError('历史视图身份不匹配。')
    data = await catalog._expand_catalog_details(catalog.ReadContext(1), 'HistoryViews', target,
                                                ('HistViewHistMainlineDtl',))
    detail = data['HistViewHistMainlineDtl']
    if not detail or _has_next_link(data) or _has_next_link(detail):
        raise ValueError('主历史明细不完整。')
    return detail['UIFields']


async def reorder(key, name, before, body):
    if (set(body) != {'histViewHistMainlineDtl'} or not isinstance(body['histViewHistMainlineDtl'],dict)
            or set(body['histViewHistMainlineDtl']) != {'uiFields'}):
        raise ValueError('HistoryViewTxn 仅允许 histViewHistMainlineDtl.uiFields。')
    after = body['histViewHistMainlineDtl']['uiFields']
    for cols in (before, after):
        if (not isinstance(cols,list) or not 2 <= len(cols) <= 100
                or any(not isinstance(c,str) or not c or c.strip()!=c for c in cols)
                or len({c.casefold() for c in cols})!=len(cols)):
            raise ValueError('须提供完整、无重复的原列和目标列。')
    if set(before)!=set(after) or before==after:
        raise ValueError('仅允许重排现有列，不能增删或原样提交。')
    marker = 'MCP-HIST:'+uuid4().hex
    wire = dict(historyView=dict(name=name,instanceId=key),historyMainlineFields=after,comments=marker)
    schema,schemas = await native_contract(SERVICE)
    if (set(schema.get('required',()))-wire.keys()
            or normalize_modeling_payload(SERVICE,wire,schema,schemas,strict=True)!=wire):
        raise ValueError('HistoryViewTxn 请求契约不一致。')
    if await current(key,name)!=before:
        raise ValueError('原显示列顺序已变化，请重新核对。')
    result = dict(service=SERVICE,instance_id=key,marker=marker,submission_attempted=True,
                  retry_allowed=False,state='unknown',readback_matches=False)
    try:
        raw = await request('POST','/api/'+SERVICE,base_url=CAMSTAR_SHOPFLOOR_BASE_URL,
                            body=wire,params={'execute':'true'},response_formatter=raw_json)
        reply = json.loads(raw)
        data = reply.get('data', reply)
        result['readback_matches'] = await current(key,name)==after
        if (result['readback_matches'] and isinstance(data,dict) and data.get('Comments')==marker
                and not any(part.get(k) for part in (reply,data)
                            for k in ('error','Error','Errors','errors','ErrorCode','errorCode'))):
            result['state'] = 'response_and_readback_matched'
    except Exception:
        result['note'] = '响应或回读无法确认，请核查原请求，禁止重发。'
    return raw_json(result)
