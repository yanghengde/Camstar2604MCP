"""P3-3. Probe only existing reads. Do not persist business values or exceptions."""
import asyncio
from collections import Counter, defaultdict
import json
import logging
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import audit_modeling_p3 as audit
from tools import catalog_modeling as catalog, factory_modeling as factory

READS = ('list', 'get', 'count', 'selection_values')
WRITES = ('create', 'update', 'delete', 'revise')


def inventory():
    groups = defaultdict(dict)
    for r in audit.load_rows('modeling-p3-operations.csv'):
        if r['判定'] != '参数匹配':
            continue
        g, a = r['分组'], r['动作']
        if a not in READS + WRITES or r['工具'] not in (audit.CATALOG[a], audit.FACTORY.get(a)):
            raise ValueError((g, a))
        previous = groups[g].setdefault(a, r)
        if any(previous[k] != r[k] for k in ('归一化操作', '工具')):
            raise ValueError((g, a))
    return groups


def failure(value):
    msg = str(value).lower()
    for token, result in [('2424886', '非持久化字段'), ('non-persistent', '非持久化字段'),
                          ('权限不足', '权限不足'), ('not authorized', '权限不足'),
                          ('http 403', '权限不足'), ('http 401', '认证失败'),
                          ('http 400', '请求被拒'), ('http 404', '找不到目标')]:
        if token in msg:
            return result
    return '未核实'


async def invoke(fn, g, **kwargs):
    try:
        raw = await fn(g, **kwargs)
        try:
            data = raw if isinstance(raw, dict) else json.loads(raw)
        except ValueError:
            return None, failure(raw)
        if isinstance(data, dict) and (data.get('error') or data.get('warnings') or 'ErrorCode' in data):
            return None, failure(data)
        return data, ''
    except (ValueError, TypeError, KeyError, OSError) as exc:
        return None, failure(exc)


def selection(data):
    field = data.get('ObjectToChange') if isinstance(data, dict) else None
    values = field.get('SelectionValuesEx') if isinstance(field, dict) else None
    if not isinstance(values, list):
        return '缺少候选列表'
    count = field.get('RecordCount')
    if type(count) is int and count > len(values):
        return '候选分页'
    return '有候选' if values else '空候选'


async def reads(g, actions):
    status = {}
    def tool(a):
        module = factory if actions[a]['工具'] == audit.FACTORY.get(a) else catalog
        return getattr(module, actions[a]['工具'])

    sample = None
    if 'list' in actions or 'get' in actions:
        if 'list' in actions:
            page, err = await invoke(tool('list'), g, limit=1)
            rows = page.get('rows') if isinstance(page, dict) else None
        else:
            # Reason list has a presentation formatter. Request identity only for the detail probe.
            page, err = await invoke(catalog.ReadContext(1).get, g,
                                     params={'$top': 1, '$select': 'InstanceID,Name'})
            rows = page.get('value') if isinstance(page, dict) else None
        if isinstance(rows, list) and rows and isinstance(rows[0], dict):
            sample = rows[0]
        if 'list' in actions:
            status['list'] = err or ('有样本' if sample and sample.get('InstanceID') and sample.get('Name')
                                     else '空列表' if rows == [] and page.get('complete') else '未核实')
    if 'get' in actions:
        status['get'] = '无样本' if rows == [] else '取样失败'
        if sample and sample.get('InstanceID') and sample.get('Name'):
            data, err = await invoke(tool('get'), g, instance_id=sample['InstanceID'])
            row = data.get('data') if isinstance(data, dict) else None
            keys = ['InstanceID', 'Name'] + (['Revision'] if sample.get('Revision') else [])
            if not isinstance(row, dict) or not data.get('complete'):
                status['get'] = err or '详情不完整'
            elif any(row.get(k) != sample[k] for k in keys):
                status['get'] = '身份不一致'
            else:
                status['get'] = '身份一致'
    if 'count' in actions:
        n, err = await invoke(tool('count'), g)
        status['count'] = err or ('非负整数' if type(n) is int and n >= 0 else '计数格式异常')
    if 'selection_values' in actions:
        data, err = await invoke(tool('selection_values'), g, selection_values_expression='ObjectToChange')
        status['selection_values'] = err or selection(data)
    if status.get('list') == '非持久化字段' and 'create' in actions:
        try:
            await catalog._find(g, 'P33_READ_ONLY_SAMPLE')
            status['duplicate_check'] = '已响应'
        except ValueError as exc:
            status['duplicate_check'] = failure(exc)
    return status


async def batch(groups, check):
    limit = asyncio.Semaphore(3)
    async def one(g):
        async with limit:
            return await check(g, groups[g])
    return dict(zip(groups, await asyncio.gather(*(one(g) for g in groups))))



def readback(g, action, is_factory):
    if action == 'delete':
        return '原ID及名称复核' if g in catalog.PROJECTED else '原ID返回404'
    if is_factory:
        return '按目标匹配提交字段'
    if g in catalog.IDENTITY_ENTITIES:
        return '管理字段及集合核对'
    if g in catalog.CHECKED_DEFINITIONS:
        return '定义字段及明细核对'
    return '指定字段核对'


def probe_fields(g, a, contract, is_factory):
    method, path, op, schemas = contract
    schema = (factory._body_schema(op, schemas) if is_factory
              else catalog.native.request_body_schema(op, schemas, method, path))
    props = schema['properties']
    required = set(schema.get('required', [])) if a != 'update' else set()
    fields = {'description': 'P33'}
    if a != 'update':
        fields['name'] = 'P33'
        if g in catalog.REVISIONED or a == 'revise':
            fields['revision'] = '2'
        if a == 'revise':
            fields['isRevOfRcd'] = False
        if g in catalog.catalog_changes.LABELS:
            fields['labelValue'] = 'P33'
    if 'description' not in props:
        fields.pop('description')
    allowed = ''
    if g in catalog.PROJECTED:
        scope = catalog.catalog_changes.scope(g, method, schema, schemas)
        if not scope['write_enabled']:
            raise ValueError('未开放')
        allowed = ' '.join(scope['writable_fields'])
    try:
        if not fields or required - fields.keys():
            raise ValueError('需专用参数')
        if is_factory:
            body = factory._payload(g, fields, op, schemas, create=a == 'create')
        else:
            if g in catalog.IDENTITY_ENTITIES:
                catalog._identity_fields(g, fields, creating=a == 'create')
            elif a != 'revise':
                catalog._require_writable_catalog(g)
            if g == 'Workflows' and a == 'revise':
                from tools.workflow_route_edit import normalize_workflow_revision
                body = normalize_workflow_revision(fields, contract)
            else:
                body = catalog._body(g, fields, contract, require_fields=True)
        if any(body.get(k) != v for k, v in fields.items()):
            raise ValueError('字段不一致')
        result = '基础字段通过'
    except (ValueError, KeyError, TypeError):
        result = '需专用参数复核'
    return result, ' '.join(sorted(fields)), ' '.join(sorted(required)), allowed


async def contracts(g, actions):
    result = {}
    for a, row in actions.items():
        if a not in WRITES:
            continue
        is_factory = row['工具'] == audit.FACTORY.get(a)
        mode = readback(g, a, is_factory)
        try:
            fn = factory._contract if is_factory else catalog._contract
            contract = (await fn(g, a))[:4]
            method, path, op, _ = contract
            if f'{method} {path}' != row['归一化操作']:
                raise ValueError('路径不匹配')
            if a in ('update', 'delete') and not any(
                p.get('in') == 'path' and p.get('name') == 'key' and p.get('required') is True
                for p in op.get('parameters', [])
            ):
                raise ValueError('缺少实例键')
            if a == 'delete':
                if g in catalog.PROJECTED:
                    if not catalog.catalog_deletion.contract(g, op)['write_enabled']:
                        raise ValueError('未开放')
                elif not is_factory and g not in catalog.IDENTITY_ENTITIES:
                    catalog._require_writable_catalog(g)
                if 'requestBody' in op:
                    raise ValueError('额外请求体')
                result[a] = ('单实例契约通过', '', '', '', mode)
            else:
                result[a] = (*probe_fields(g, a, contract, is_factory), mode)
        except (KeyError, ValueError, TypeError, OSError):
            result[a] = ('契约待复核', '', '', '', mode)
    return result


def verify_scope(mapper, groups):
    from core.tool_catalog import TOOL_POLICIES
    from tools import get_tool_func

    for g, actions in groups.items():
        for a, r in actions.items():
            name = r['工具']
            if (mapper.match(g, r['归一化操作'], a)[:2] != ('参数匹配', name)
                    or not mapper.accepts(name, g) or not get_tool_func(name)
                    or not TOOL_POLICIES[name].default_visible):
                raise ValueError(f'请重建或检查工具映射 {g} {a}')
    restricted = [r for r in audit.load_rows('modeling-p3-review.csv') if r['判定'] == '受限']
    for r in restricted:
        decision = mapper.match(r['分组'], r['归一化操作'], r['动作'])
        if decision[0]=='原生入口' and 'native_scope=' in decision[2]:
            continue
        if mapper.catalog.typed.choices(r['分组'],r['动作']) and decision[1]==r['动作']+'_catalog_item':
            continue
        reads = mapper.catalog.restricted_reads
        if (r['分组'] in reads.GROUPS and r['动作'] == 'selection_values'
                and decision[0] in audit.ENTRY and decision[1] == 'request_catalog_selection_values'):
            continue
        if (r['分组'] == reads.SPC and r['动作'] in reads.SPC_TOOLS
                and decision[1] == reads.SPC_TOOLS[r['动作']]):
            continue
        if (r['动作'] in ('service_download', 'service_create')
                and decision[1] == ('download_document_file' if r['动作']=='service_download' else 'create_document_with_file')):
            continue
        if (r['分组'] == mapper.catalog.base_definition.ENTITY and r['动作'] in mapper.catalog.base_definition.METHODS
                and decision[:2] == ('参数匹配', r['动作'] + '_catalog_item')):
            continue
        if (r['动作'] in ('create', 'update') and mapper.catalog.catalog_changes.special.handles(
                r['分组'], 'POST' if r['动作'] == 'create' else 'PUT')
                and decision[:2] == ('参数匹配', r['动作'] + '_catalog_item')):
            continue
        if (r['分组'] in mapper.catalog.catalog_changes.connections.ENTITIES and r['动作'] in ('create', 'update')
                and decision[:2] == ('参数匹配', r['动作'] + '_catalog_item')):
            continue
        if (r['动作'] == 'delete' and r['分组'] in mapper.catalog.catalog_deletion.ENABLED | mapper.catalog.catalog_deletion.guarded.ENTITIES | mapper.catalog.typed_delete.ROUTES
                and decision[:2] == ('参数匹配', 'delete_catalog_item')):
            continue
        if (r['动作'] == 'revise' and r['分组'] == 'isImages'
                and decision[:2] == ('参数匹配', 'revise_catalog_item')):
            continue
        if (r['分组'] in mapper.catalog.catalog_changes.SPC | {'EmailGroups', 'isImages'} and r['动作'] == 'update'
                and decision[:2] == ('参数匹配', 'update_catalog_item')):
            continue
        if (r['动作'] == 'create' and r['分组'] in mapper.catalog.catalog_changes.PREFLIGHT_CREATE
                and decision[:2] == ('参数匹配', 'create_catalog_item')):
            continue
        if r['动作'] == 'selection_values':
            if (r['分组'] in mapper.catalog.maintenance_choices.FIELDS
                    and decision[:2] == ('原生入口', 'request_catalog_selection_values')):
                continue
            native = r['分组'] in mapper.services
            entity = mapper.services.get(r['分组'], r['分组'])
            if (mapper.catalog.identity_selection(entity, native)
                    and decision[:2] == ('原生入口' if native else '参数匹配', 'request_catalog_selection_values')):
                continue
        if decision != ('受限', '', r['依据']):
            raise ValueError(f"限制发生变化 {r['归一化操作']}")
    return len(restricted)


def report(groups, queries, writes):
    rows = []
    for g, actions in groups.items():
        for a, r in actions.items():
            if a in READS:
                evidence = [queries[g][a], '', '', '', '']
            else:
                evidence = writes[g][a]
            warning = ''
            if a in WRITES:
                if queries[g].get('list') == '非持久化字段':
                    warning = '列表报非持久化字段错误，须核实目标定位'
                    if a in ('create', 'revise') and 'duplicate_check' in queries[g]:
                        warning += '。按名称查重' + queries[g]['duplicate_check']
                elif queries[g].get('get') == '权限不足':
                    warning = '样本详情权限不足，须核实目标读取与回读权限'
            rows.append([g, r['归一化操作'], a, r['工具'], *evidence, warning])
    return rows


async def main():
    from agent.llm_client import register_tools

    groups = inventory()
    print('复核受限', verify_scope(audit.Mapper(await register_tools()), groups))
    queries = await batch(groups, reads)
    writes = await batch(groups, contracts)
    save(report(groups, queries, writes))


def save(rows):
    print(Counter((r[2], r[4]) for r in rows))
    audit.write_csv('modeling-p3-3-review.csv',
                    ['分组', '归一化操作', '动作', '工具', '核对结果', '离线样例字段',
                     '创建或升版契约必填', '基础目录开放字段', '回读逻辑', '关联查询风险'], rows)


if __name__ == '__main__':
    logging.disable(logging.INFO)
    asyncio.run(main())
