"""Bounded Shopfloor dispatch lookup and read-only transaction evidence."""
import csv
import hashlib
import gzip
from functools import lru_cache
import json
from pathlib import Path
import re

import httpx

from config import CAMSTAR_SHOPFLOOR_BASE_URL
from core.http_client import build_url, get_client, get_headers
from core.tool_catalog import DISABLED_MODELING_PATCH_TOOLS, TOOL_POLICIES

DOCS = Path(__file__).resolve().parents[1] / 'docs'
SELECTION_SUPPLEMENT = json.loads((DOCS.parent/'core/shopfloor_selection_supplement.json').read_bytes())
from tools.shopfloor_events import INDEX
SELECTION_SUPPLEMENT.update({g: row.copy() for g, row in INDEX.items() if row.get('selection')})
BASES = {'抽象','框架父类'}


def records(filename):
    with (DOCS / filename).open(encoding='utf-8-sig', newline='') as stream:
        return list(csv.DictReader(stream))


PUT_REVIEW = {r['服务']: r for r in records('shopfloor-put-review.csv')}


def put_contract(service):
    from tools.shopfloor_keyed import REVIEWED
    row = PUT_REVIEW[service]
    if row['SHA256'] != INDEX[service]['sha256']:
        raise ValueError('实例契约与服务版本不一致。')
    if (row['EDM键'], row['EDM类型'], row['默认表编号'], row['维护类型编号']) != ('InstanceID', 'Edm.String', '0', '0'):
        raise ValueError('实例标识或持久化配置已变化。')
    info = dict(edm_key=row['EDM键'], edm_type=row['EDM类型'], designer_abstract=row['抽象']=='true',
                cdo_id=int(row['CDO编号']), default_table_id=0, maintenance_type_id=0,
                method='PUT', path='/api/' + service + '/{key}', key_type=row['key类型'],
                model=row['与根POST相同的模型'], required=row['根必填字段'].split(),
                instance_id_read_only=row['instanceID只读'] == 'True', source='snapshot',
                swagger_sha256=row['SHA256'], write_enabled=False,
                limitation='EDM 键为系统生成的 InstanceID，设计器无默认表和维护类型，未核实重入和回执。禁止切换根 POST 重发。')
    entry = REVIEWED.get(service)
    if entry is not None:
        info.update(
            approved_write_available=True,
            approved_tool='update_shopfloor_instance',
            approved_batch=entry['batch'],
            request_required=entry['request_required'],
            response_only_required=entry['response_only_required'],
            approval_note='仅用于带键实例 PUT（不替代已绑定的主事务提交流程）：默认只读 describe，写入须调用 update_shopfloor_instance 传入部署审批摘要 approved_request 与 confirm=true，单次提交并独立核实业务结果，禁止重发或切换根 POST。',
        )
    else:
        info.update(
            approved_write_available=False,
            approval_note='设计器抽象服务，不支持实例化或带键 PUT 审批提交。',
        )
    return info


def root_approval_contract(service):
    from tools.shopfloor_keyed import ROOT_REVIEWED
    entry = ROOT_REVIEWED.get(service)
    if entry is None:
        return None
    return dict(
        available=True,
        tool='execute_approved_shopfloor_transaction',
        route=f'POST /api/{service}',
        cdo_id=entry['cdo_id'],
        contract=entry['sha256'],
        request_required=entry['request_required'],
        response_only_required=entry['response_only_required'],
        limitation=entry['limitation'],
        note='受限非抽象根 POST 仅支持受控部署审批提交：默认只读 describe，写入须调用 execute_approved_shopfloor_transaction 传入部署审批摘要 approved_request 与 confirm=true，单次提交并独立核实业务历史，禁止重发。',
    )


@lru_cache(maxsize=1)
def put_models():
    saved = json.loads(gzip.decompress((DOCS/'shopfloor-put-models.json.gz').read_bytes()))
    if saved['digests'] != {g: r['SHA256'] for g, r in PUT_REVIEW.items()}:
        raise ValueError('实例请求模型和契约清单版本不一致。')
    return saved


async def validate_put(service, instance_id, draft, live):
    from tools.electronics_transactions import reject_secrets
    from tools.shopfloor_request import check_draft
    if service not in PUT_REVIEW or not isinstance(instance_id, str) or not re.fullmatch(
            '[0-9a-fA-F]{16}', instance_id) or instance_id == '0'*16:
        raise ValueError('须指定已审核服务和非零的 16 位十六进制服务实例 ID。')
    info = put_contract(service)
    if not isinstance(draft, dict) or len(json.dumps(draft, allow_nan=False)) > 65536:
        raise ValueError('请提供受限的请求体。')
    reject_secrets(draft)
    if any(k.casefold() == 'instanceid' for k in draft):
        raise ValueError('InstanceID 为只读路径键，不得写入正文。')
    try:
        saved = put_models()
        models = saved['models'] | saved['overrides'][service]
        if live:
            url = build_url(f'/swagger/{service}/swagger.json', CAMSTAR_SHOPFLOOR_BASE_URL)
            response = await get_client().get(url, headers=get_headers(), follow_redirects=False, timeout=180)
            response.raise_for_status()
            if hashlib.sha256(response.content).hexdigest() != info['swagger_sha256']:
                raise ValueError('现场契约已变化，不能继续核对。')
            models = response.json()['components']['schemas']
            info['source'] = 'live_swagger'
        info['response_only_required'] = [field for field in info['required']
                                          if models[service]['properties'][field].get('readOnly')]
        info['request_required'] = [field for field in info['required'] if field not in info['response_only_required']]
        validation = check_draft(service, draft, models, keyed_put=True)
    except (httpx.HTTPError, OSError, RecursionError) as exc:
        raise ValueError('无法校验实例请求，未提交。') from exc
    info.update(instance_id=instance_id, instance_verified=False, validation=validation,
                route=info['path'].replace('{key}', instance_id))
    return dict(requested=service, keyed_put=info, submitted=False, ready_for_execution=False)


TYPES = json.loads((DOCS/'shopfloor-cdo-types.json').read_bytes())
REVIEW = {r['分组']:r for r in records('shopfloor-p6-39.csv')}
OPS = records('shopfloor-operations-review.csv')
PRIMARY = {r['分组']:r for r in OPS if r['类别']=='主事务'}
NAMES = {n.casefold():n for n in TYPES}


def canonical(value):
    name = NAMES.get(value.strip().casefold())
    if not name:
        raise ValueError('未知 Shopfloor 事务，须使用已核对的服务名。')
    return name


def lineage(name):
    path = []
    while name in TYPES:
        if name in path:
            raise ValueError('CDO 继承定义存在循环。')
        path.append(name)
        name = TYPES[name][1]
    return path


def route(service, registered):
    primary = PRIMARY[service]
    item = REVIEW.get(service)
    family = item and item['处理方式'] in BASES
    tools = primary['代表入口及执行链'] or (item['业务入口'] if item and not family else '')
    args = primary['参数或固定事件'] or (item['参数'] if item else '')
    names = tools.split()
    available = bool(names) and all(n in registered and n in TOOL_POLICIES
                                   and n not in DISABLED_MODELING_PATCH_TOOLS for n in names)
    return dict(service=service, kind=item['处理方式'] if item else '已有主事务调用链',
                primary_bound=bool(primary['代表入口及执行链']) and available,
                tools=names if available else [], parameters=args if available else '',
                groups=sorted({TOOL_POLICIES[n].group for n in names}) if available else [])


def describe_contract(service, model, models, fields, draft):
    schema = models[model]
    props = schema['properties']
    required = schema.get('required', [])
    if not isinstance(required,list) or not set(required).issubset(props):
        raise ValueError('必填字段不完整。')

    def describe(key):
        prop = props.get(key)
        if prop is None:
            return {'present':False}
        return dict(present=True, required=key in required, read_only=bool(prop.get('readOnly')),
                    type=prop.get('$ref',prop.get('type')), items=prop.get('items',{}).get('$ref'))

    result = dict(service=service, model=model, required=required, field_count=len(props),
                  fields={k:describe(k) for k in dict.fromkeys(required+fields)})
    if draft is not None:
        from tools.shopfloor_request import check_draft
        result['draft'] = check_draft(service,draft,models)
    return result


def snapshot_contract(service, fields, draft):
    saved = json.loads((DOCS/'shopfloor-p6-40-contract.json').read_bytes())
    digest = saved['digests'].get(service)
    if not digest or digest != PRIMARY[service]['Swagger SHA256']:
        raise ValueError('无对应版本的已审核请求快照。')
    result = describe_contract(service, service, saved['models'], fields, draft)
    return dict(result, source='snapshot', swagger_sha256=digest, live_verified=False)


async def contract(service, fields, *, draft=None, include_candidates=False, container_id=None, offset=0, selection_context=None):
    url = build_url(f'/swagger/{service}/swagger.json', CAMSTAR_SHOPFLOOR_BASE_URL)
    response = await get_client().get(url, headers=get_headers(), follow_redirects=False, timeout=180)
    response.raise_for_status()
    doc = response.json()
    path = '/api/'+service
    op = doc['paths'][path]['post']
    model = PRIMARY[service]['请求模型']
    ref = op['requestBody']['content']['application/json']['schema']['$ref']
    if ref != '#/components/schemas/'+model:
        raise ValueError('部署请求模型已变化。')
    stamp = hashlib.sha256(response.content).hexdigest()
    matches = stamp == PRIMARY[service]['Swagger SHA256']
    extra = SELECTION_SUPPLEMENT.get(service, {})
    # Only the read-only candidate path can use the supplemental contract.
    if include_candidates and draft is None and stamp == extra.get('sha256'):
        matches = True
    if include_candidates and extra.get('selection') and stamp != extra['sha256']:
        raise ValueError('新增候选须匹配已复核的现场契约。')
    if (draft is not None or include_candidates) and (not matches or model!=service):
        raise ValueError('现场契约与核对版本不一致。')
    result = describe_contract(service, model, doc['components']['schemas'], fields, draft)
    result.update(source='live',matches_snapshot=matches)
    if include_candidates:
        from tools.shopfloor_request import candidates
        result['selection'] = await candidates(service, doc, container_id, offset, selection_context,
                                               selection=extra.get('selection'))
    return result


async def history(service, txn_id):
    from tools import production_reporting as p
    key = p.identifier(txn_id)
    fields = ('HistoryMainlineId','TxnId','TxnType','TxnTypeName','TxnServiceName','TxnParentTypeName',
              'ContainerId','ResourceId','FactoryId','TxnDateGMT','ReversalStatus','isFailed')
    rows = await p.query_rows(f"SELECT TOP 51 {','.join(fields)} FROM HistoryMainline "
                              f"WHERE TxnId='{key}' ORDER BY HistoryMainlineId")
    if not rows or len(rows)>50:
        raise ValueError('未查到主历史或超过 50 条。')
    seen = set()
    matches = []
    for row in rows:
        mid = p.identifier(row['HistoryMainlineId']).lower()
        if mid in seen or p.identifier(row['TxnId']).lower()!=key.lower():
            raise ValueError('事务 ID 不匹配或主历史重复。')
        seen.add(mid)
        kind = row['TxnTypeName']
        if kind not in TYPES or service not in lineage(kind):
            continue
        if p.sql_number(row['TxnType'],'事务类型',integer=True)!=TYPES[kind][0]:
            raise ValueError('事务类型与 Designer 快照不一致。')
        matches.append({field:row[field] for field in fields})
    if not matches:
        raise ValueError('没有与该服务或其子类匹配的事务历史。')
    return dict(rows=matches, other_rows=len(rows)-len(matches), verified_success=False,
                note='仅匹配主历史类型，保留失败与冲销标志。不能据此认定执行成功、解除占用或重发。')


async def inspect(service, concrete_service, txn_id, live_contract, fields, registered, *, draft=None, include_candidates=False, container_id=None, offset=0, selection_context=None, offline=False):
    from tools.electronics_transactions import context, supplement
    if service.startswith('ES_') or service in supplement()['digests']:
        return await context(service, concrete_service, txn_id, live_contract, fields, draft, include_candidates,
                             container_id, offset, selection_context, offline)
    root = canonical(service)
    target = canonical(concrete_service) if concrete_service else root
    if root not in lineage(target):
        raise ValueError('指定服务不属于该 CDO 继承链。')
    if not include_candidates and (container_id is not None or offset or selection_context is not None):
        raise ValueError('提供候选参数须明确 include_candidates=true。')
    if offline and (live_contract or include_candidates or txn_id is not None):
        raise ValueError('离线快照不能与现场契约、事务历史或候选查询混用。')
    live_contract = live_contract or draft is not None or include_candidates or offline
    if fields is not None and (not live_contract or not 1<=len(fields)<=20 or
            any(not re.fullmatch('[A-Za-z_][A-Za-z_0-9]{0,95}', f) for f in fields)):
        raise ValueError('仅现场契约核对支持 1 至 20 个根字段名。')
    item = REVIEW.get(target, {})
    result = dict(requested=root, lineage=lineage(target), cdo_id=TYPES[target][0],
                  designer_abstract=TYPES[target][2], route=route(target,registered),
                  limitation=item.get('限制','以具体工具参数及确认策略为准。'),
                  children=[route(n,registered) for n,t in TYPES.items() if t[1]==target],
                  restricted_calls=[], submitted=False, ready_for_execution=False)
    result['keyed_put'] = put_contract(target)
    if root_info := root_approval_contract(target):
        result['root_approval'] = root_info
    result['form_actions'] = INDEX.get(target, {}).get('actions', [])
    for op in OPS:
        if op['分组']!=target or op['类别']=='主事务' or not op['代表入口及执行链']:
            continue
        tools = op['代表入口及执行链'].split()
        if all(n in registered and n in TOOL_POLICIES and n not in DISABLED_MODELING_PATCH_TOOLS for n in tools):
            result['restricted_calls'].append(dict(operation=op['归一化操作'], tools=tools,
                                                   scope=op['参数或固定事件']))
    from tools.shopfloor_request import SELECTIONS, SPECIAL
    if target in SPECIAL:
        result['selection_context_fields'] = list(SPECIAL[target])
    if target in SELECTIONS:
        result['selection_field'] = SELECTIONS[target][0]
    elif selection := SELECTION_SUPPLEMENT.get(target, {}).get('selection'):
        result['selection_field'] = selection[0]
        result['restricted_calls'].append(dict(operation=f'POST /api/{target}/RequestSelectionValues',
                                                tools=['get_shopfloor_transaction_context'],
                                                scope=selection[0] + ', include_candidates=true'))
    if item.get('处理方式') in BASES:
        result['concrete_routes'] = [r for name in TYPES if name!=target and target in lineage(name)
                                     and (r:=route(name,registered))['primary_bound']]
    if item:
        result['snapshot_required'] = [] if item['根必填']=='未声明' else item['根必填'].split(' | ')
    if txn_id is not None:
        try:
            result['history'] = await history(target,txn_id)
        except (KeyError,TypeError,ValueError,TimeoutError) as exc:
            raise ValueError('事务 ID、主历史完整性或服务类型未通过核对。') from exc
    if live_contract:
        try:
            if offline:
                result['contract'] = snapshot_contract(target, fields or [], draft)
            else:
                result['contract'] = await contract(target, fields or [],draft=draft,include_candidates=include_candidates,
                                                    container_id=container_id,offset=offset,selection_context=selection_context)
        except httpx.TimeoutException as exc:
            raise ValueError('现场 Swagger 读取超时，未自动切换快照。离线草稿可显式使用 offline=true。') from exc
        except (httpx.HTTPError,json.JSONDecodeError,TypeError,KeyError,AttributeError,RecursionError,OSError) as exc:
            raise ValueError('现场 Swagger 读取失败或请求模型已变化。') from exc
    return result


def entry_binding(route_info, registered):
    """Bind reviewed discriminators only. Writes remain on the original confirmed tool."""
    from tools.container_batch import SERVICES
    entry = route_info['tools'][0]
    target = route_info['service']
    schema = registered[entry].parameters
    props = schema.get('properties',{})
    fixed = {}
    for part in route_info['parameters'].split(', '):
        key,sep,value = part.partition('=')
        if sep and key in props and value in props[key].get('enum',[]):
            fixed[key] = value
    if entry=='prepare_container_batch':
        actions = {service:action for action,service in SERVICES.items()}
        fixed['action'] = actions['RenameContainers' if target=='DBRenameContainers' else target]
    if target in ('DBStart','DBStartSimple'):
        fixed['action'] = 'group'
    if target=='DBClose':
        fixed['action'] = 'close'
    return dict(tool=entry, fixed_arguments=fixed,
                required_inputs=[k for k in schema.get('required',[]) if k not in fixed],
                effect=TOOL_POLICIES[entry].effect, always_confirm=TOOL_POLICIES[entry].always_confirm,
                subsequent_tools=route_info['tools'][1:], executed=False)
