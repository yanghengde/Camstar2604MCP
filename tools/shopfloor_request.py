"""Shopfloor request shape checks and bounded, fixed-field selection queries."""
import json
import re
from pathlib import Path

from config import CAMSTAR_SHOPFLOOR_BASE_URL
from core.http_client import request
from core.modeling_payload import normalize_modeling_payload
from tools.modeling_details import raw_json

SELECTIONS = json.loads((Path(__file__).resolve().parents[1]/'docs/shopfloor-p6-40-selections.json').read_bytes())


def check_required(value, schema, models, path, depth=0):
    if depth > 12:
        raise ValueError('请求嵌套过深。')
    if value is None:
        return
    ref = schema.get('$ref','').split('/')[-1]
    if ref:
        schema = models[ref]
    if isinstance(value, list):
        if len(value)>100:
            raise ValueError('单个明细列表最多 100 项。')
        for index, item in enumerate(value):
            check_required(item,schema['items'],models,f'{path}[{index}]',depth+1)
    elif isinstance(value, dict):
        for key in schema.get('required',[]):
            if value.get(key) in (None,'',[],{}):
                raise ValueError(f'{path}.{key} 缺少必填值。')
        if ref.endswith('Ref'):
            if not any(isinstance(value.get(k),str) and value[k].strip() for k in ('name','instanceId')):
                raise ValueError(f'{path} 须提供引用名称或 ID。')
            if 'instanceId' in value and not re.fullmatch('[0-9a-fA-F]{16}',value['instanceId'] or ''):
                raise ValueError(f'{path} 引用 ID 无效。')
        for key,item in value.items():
            check_required(item,schema['properties'][key],models,path+'.'+key,depth+1)


def check_draft(service, draft, models, *, keyed_put=False):
    if not isinstance(draft,dict) or len(json.dumps(draft,ensure_ascii=False))>65536:
        raise ValueError('仅接受有限长度的对象草稿。')
    root = models[service]
    if keyed_put:
        # In OpenAPI 3 required + readOnly applies to responses only.
        models = {name: dict(schema, required=[k for k in schema['required']
                   if not schema['properties'][k].get('readOnly')]) if schema.get('required') else schema
                  for name, schema in models.items()}
        root = models[service]
    elif service=='ExportImportController':
        # Same field override as the existing fixed controller events (Designer 7392/11597).
        field = root['properties']['exportImportType']
        if (field.get('type')!='integer' or field.get('format')!='int32'
                or not field.get('description','').startswith('CdoId: 7392; FieldId: 11597; Workspace: csi; Flags: Required;')):
            raise ValueError('任务类型契约已变化。')
        root = dict(root,properties=dict(root['properties'],exportImportType=dict(field,readOnly=False)))
    normalized = normalize_modeling_payload(service,draft,root,models,strict=True)
    check_required(normalized,root,models,service)
    return dict(shape_checked=True, fields=sorted(normalized), submitted=False,
                note='仅检查字段、类型、必填值和引用格式，未验证身份、业务权限或可执行性。')


SPECIAL = {
    'AssignPermissions': ('page_id','page_name','role_id','role_name'),
    'SignatureApproval': ('package_name','package_id','approval_entry_id'),
    'PLMApprovePackage': ('package_name','package_id','approval_entry_id'),
    'NCRTxn': ('object_name','object_id'),
    'UpdateEventDetails': ('object_name','object_id'),
    'QualityTxn': (), 'SamplingLotTxn': (), 'UpdateEventChecklist': (),
}


async def specialized(service, inputs):
    from tools import quality, resource_operations as resource
    required = SPECIAL[service]
    if set(inputs)!=set(required) or any(not isinstance(v,str) or not v.strip()
            or (k.endswith('_id') and not re.fullmatch('[0-9a-fA-F]{16}',v)) for k,v in inputs.items()):
        raise ValueError('selection_context 仅接受以下非空参数，ID 为 16 位十六进制。'+', '.join(required))
    if service=='AssignPermissions':
        raw = await resource.get_page_role_permissions(**inputs)
    elif service in ('PLMApprovePackage','SignatureApproval'):
        source = 'plm' if service=='PLMApprovePackage' else 'signature'
        raw = await resource.get_change_package_context(decision_source=source, **inputs)
    else:
        raw = await quality.get_quality_transaction_candidates(service, **inputs)
    result = json.loads(raw)
    if not isinstance(result,dict) or result.get('error') or result.get('complete') is False:
        raise ValueError('专用业务上下文或候选未通过核对。')
    if service in ('PLMApprovePackage','SignatureApproval'):
        return result['decision_context']
    return result


async def candidates(service, doc, container_id=None, offset=0, inputs=None, *, selection=None):
    from tools.quality import transaction_candidates
    if service in SPECIAL:
        if container_id is not None or offset:
            raise ValueError('专用查询不接受活动容器和分页参数。')
        return await specialized(service, inputs if inputs is not None else {})
    if inputs is not None:
        raise ValueError('该服务不接受 selection_context。')
    if selection is None and service not in SELECTIONS:
        raise ValueError('该服务须使用 restricted_calls 中带业务上下文的专用候选入口。')
    body = {}
    if service=='ActivityTxn':
        if not isinstance(container_id,str) or not re.fullmatch('[0-9a-fA-F]{16}',container_id):
            raise ValueError('ActivityTxn 候选查询必须提供 selection_container_id。')
        body = {'container':{'instanceId':container_id}}
    elif container_id is not None:
        raise ValueError('仅 ActivityTxn 接受容器上下文。')
    if type(offset) is not int or not 0<=offset<500:
        raise ValueError('候选起始位置必须在 0 至 499 之间。')
    field,mode,ref = selection or SELECTIONS[service]
    path = '/api/'+service+'/RequestSelectionValues'
    op = doc['paths'][path]['post']
    body_schema = op['requestBody']['content']['application/json']['schema']
    prop = doc['components']['schemas'][service]['properties'][field[0].lower()+field[1:]]
    if (body_schema.get('$ref')!='#/components/schemas/'+service or prop.get('$ref')!='#/components/schemas/'+ref
            or not any(p.get('name')=='selectionValuesExpression' and p.get('in')=='query'
                       for p in op.get('parameters',[]))):
        raise ValueError('候选请求模型、字段或查询参数发生变化。')
    raw = await request('POST',path,base_url=CAMSTAR_SHOPFLOOR_BASE_URL,body=body,
                        params={'selectionValuesExpression':field},response_formatter=raw_json)
    try:
        rows = transaction_candidates(raw,field,row_limit=500,
            extra_name=field if field in ('Container','MfgOrder') else None)
    except json.JSONDecodeError as exc:
        raise ValueError('现场未返回有效候选 JSON，不能据此判断候选为空。') from exc
    if offset and offset>=len(rows):
        raise ValueError('候选起始位置超过当前结果。')
    end = offset+50
    return dict(field=field, mode=mode, candidates=rows[offset:end], total=len(rows), offset=offset,
                next_offset=end if end<len(rows) else None, complete=offset==0 and end>=len(rows),
                context='container' if body else 'empty_form',
                note='每次重查现场，最多返回 50 项。仅列名称与 ID，不自动选择对象或版本。')
