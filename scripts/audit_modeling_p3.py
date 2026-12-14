"""GET-only Modeling Swagger inventory. Cache endpoint metadata, never bodies or credentials."""
import argparse
import asyncio
from collections import Counter
import csv
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import sys

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.audit_modeling_p0 import index_diff
from config import CAMSTAR_BASE_URL, CAMSTAR_TRUST_ENV
from core.http_client import get_headers
from core import maintenance_catalog as scope

DOCS = ROOT / 'docs'
CACHE = ROOT / 'tmp/mreview/p3.json'
METHODS = {'get', 'post', 'put', 'patch', 'delete', 'options', 'head', 'trace'}


def parse(group, raw):
    doc = json.loads(raw)
    ops = []
    for path, methods in doc['paths'].items():
        if not re.fullmatch(r'/api/[\w.$/(){}-]+', path):
            raise ValueError('unexpected path')
        for method, op in methods.items():
            if method not in METHODS:
                continue
            schema = op.get('requestBody', {}).get('content', {}).get('application/json', {}).get('schema', {})
            model = schema.get('$ref', '').split('/')[-1]
            if model and not re.fullmatch(r'[\w.-]+', model):
                raise ValueError('unexpected schema')
            ops.append([method.upper(), path, model])
    if not ops or not any(re.match('/api/' + re.escape(group) + r'($|/|\()', p) for _, p, _ in ops):
        raise ValueError('missing group')
    return dict(sha256=hashlib.sha256(raw).hexdigest(), operations=sorted(ops))


async def collect(client):
    index = await client.get('swagger/index.html')
    index.raise_for_status()
    groups = index_diff(index, set())['added']
    limit = asyncio.Semaphore(4)

    async def fetch(group):
        if not re.fullmatch(r'[a-zA-Z_]\w*', group):
            raise ValueError('invalid group')
        for attempt in range(3):
            try:
                async with limit:
                    response = await client.get(f'swagger/{group}/swagger.json')
                if response.status_code == 200:
                    return parse(group, response.content)
                error = str(response.status_code)
                if response.status_code < 500 and response.status_code != 429:
                    break
            except httpx.HTTPError as exc:
                error = type(exc).__name__
            except (KeyError, ValueError, TypeError, AttributeError) as exc:
                return {'error': type(exc).__name__}
            if attempt < 2:
                await asyncio.sleep(2 ** attempt)
        return {'error': error}

    data = await asyncio.gather(*(fetch(g) for g in groups))
    return dict(checked_at=datetime.now(timezone.utc).isoformat(timespec='seconds'),
                groups=dict(zip(groups, data)))


async def inventory():
    async with httpx.AsyncClient(base_url=CAMSTAR_BASE_URL.rstrip('/') + '/', headers=get_headers(),
                                 timeout=20, trust_env=CAMSTAR_TRUST_ENV, verify=False) as client:
        data = await collect(client)
    CACHE.parent.mkdir(exist_ok=True, parents=True)
    CACHE.write_text(json.dumps(data), encoding='utf-8')
    return data


def action_of(group, method, path, native=None):
    path = path.replace('({key})', '/{key}')
    root = '/api/' + group
    if not path.startswith(root):
        return 'other'
    suffix = path[len(root):]
    if group == 'Download' and method == 'GET':
        if suffix.startswith('/Service/'):
            return 'service_download'
        return 'download' if suffix == '/{documentName}/{revision}' else 'download_by_name'
    if group == 'CreateDocuments' and suffix == '/Service/{serviceName}':
        return 'service_create'
    if group == 'Upload' and method == 'POST':
        return 'upload'
    if native is None:
        native = group.endswith('Maint')
    if native and method == 'POST':
        for name, action in [('PerformEvent', 'event'), ('AdvancedPerformEvent', 'advanced')]:
            if suffix in ('/' + name, '/{key}/' + name):
                return action
    return {('GET', ''): 'list', ('GET', '/{key}'): 'get', ('GET', '/$count'): 'count',
            ('POST', '/RequestSelectionValues'): 'selection_values', ('POST', ''): 'create',
            ('PUT', '/{key}'): 'native_update' if native else 'update',
            ('PATCH', ''): 'revise', ('DELETE', '/{key}'): 'delete'}.get((method, suffix), 'other')


CATALOG = dict(list='list_catalog_items', get='get_catalog_item', count='count_catalog_items',
               selection_values='request_catalog_selection_values', create='create_catalog_item',
               update='update_catalog_item', delete='delete_catalog_item', revise='revise_catalog_item')
FACTORY = dict(list='list_factory_modeling_objects', get='get_factory_modeling_object',
               count='count_factory_modeling_objects', selection_values='request_factory_modeling_selection_values',
               create='create_factory_modeling_object', update='update_factory_modeling_object',
               delete='delete_factory_modeling_object')


def choices(schema):
    values = set(schema.get('enum', []))
    if 'const' in schema:
        values.add(schema['const'])
    for child in schema.get('anyOf', []):
        values.update(choices(child))
    return values


def load_rows(filename):
    with (DOCS / filename).open(encoding='utf-8-sig', newline='') as f:
        return list(csv.DictReader(f))


class Mapper:
    def __init__(self, tools):
        from tools import catalog_modeling as catalog
        from tools.production_basics import REASONS
        from tools.quality import REFERENCES
        self.catalog = catalog
        self.reasons = {v: k for k, v in REASONS.items()}
        self.quality = {v[0]: k for k, v in REFERENCES.items()}
        self.services = {s: e for e, s in catalog.EntityService.items()}
        self.tools = {t['function']['name']: t['function']['parameters']['properties'] for t in tools}
        self.old = {(r['分组'], r['归一化操作']): r for r in load_rows('modeling-operations-review.csv')}
        self.groups = {r['Swagger分组']: r for r in load_rows('modeling-groups-review.csv')}

    def accepts(self, name, value, key='entity'):
        return value in choices(self.tools.get(name, {}).get(key, {}))

    def native(self, g, a):
        entity = self.catalog.events.ALL_SERVICES.get(g)
        if entity in self.catalog.extra.ROUTES and a == 'native_update':
            if entity in self.catalog.extra.PUT and self.accepts('update_catalog_maintenance', entity):
                detail = '绑定 special_profile，仅描述与备注' if entity in self.catalog.extra.PROFILE else '按 allowed_actions'
                return '原生入口', 'update_catalog_maintenance', f'entity={entity}，{detail}'
            return '仅契约', '', f'get_catalog_contract entity={entity}，仅开放维护事件'
        if a == 'native_update' and entity and self.accepts('update_catalog_maintenance', entity):
            return '原生入口', 'update_catalog_maintenance', f'entity={entity}，维护备注及受限字段或单包操作'
        if a in ('event', 'advanced') and entity and self.accepts('perform_catalog_maintenance_event', entity):
            return '原生入口', 'perform_catalog_maintenance_event', (
                f'entity={entity},advanced={str(a == "advanced").lower()}，集合 New，实例 Load')
        choices = self.catalog.maintenance_choices.FIELDS
        if a == 'selection_values' and g in choices and self.accepts('request_catalog_selection_values', g):
            return '原生入口', 'request_catalog_selection_values', f'entity={g},maintenance=true，空表单任选 {", ".join(choices[g])}'
        fields = self.catalog.context_choices.FIELDS
        if a == 'selection_values' and g in fields and self.accepts('request_catalog_selection_values', g):
            return '原生入口', 'request_catalog_selection_values', f'entity={g},maintenance=true,{fields[g]}'
        if g in scope.REVIEW_SERVICES:
            if (a == 'selection_values' and g in scope.SELECTION_TYPES
                    and self.accepts('request_catalog_selection_values', g)):
                return '原生入口', 'request_catalog_selection_values', f'entity={g},maintenance=true,ObjectToChange'
            if self.accepts('get_catalog_contract', g):
                note = scope.CONTRACT_ONLY.get(g, '') if a == 'selection_values' else ''
                return '仅契约', '', f'get_catalog_contract entity={g},maintenance=true' + ('，' + note if note else '')
        if g in self.catalog.READ_ONLY_NATIVE_CONTRACTS and self.accepts('get_catalog_contract', g):
            return '仅契约', '', 'get_catalog_contract entity=' + g
        if g in ('OperationMaint', 'SpecMaint'):
            noun = g[:-5].lower()
            tool = {'selection_values': f'request_{noun}_maintenance_selection_values',
                    'native_update': f'update_{noun}_maintenance', 'event': f'perform_{noun}_maintenance_event',
                    'advanced': f'perform_{noun}_maintenance_advanced_event'}.get(a)
            if tool:
                return '原生入口', tool, '专用维护服务'
        entity = self.services.get(g)
        if entity:
            tool = {'native_update': 'update_catalog_maintenance', 'event': 'perform_catalog_maintenance_event',
                    'advanced': 'perform_catalog_maintenance_event',
                    'selection_values': 'request_catalog_selection_values'}.get(a)
            if tool and self.accepts(tool, entity):
                if a == 'selection_values' and self.selection_blocked(entity, True):
                    return '受限', '', '维护选择值受限'
                flag = {'advanced': ',advanced=true', 'selection_values': ',maintenance=true'}.get(a, '')
                return '原生入口', tool, 'entity=' + entity + flag
            if self.accepts('get_catalog_contract', entity):
                return '仅契约', '', 'get_catalog_contract entity=' + entity
        return self.unresolved(g)

    def selection_blocked(self, entity, native=False):
        c = self.catalog
        if c.identity_selection(entity, native):
            return False
        return (entity in c.IDENTITY_ENTITIES or entity in c.READ_ONLY_NATIVE_CONTRACTS
                or entity in ('SPCControls', 'SPCConnections') or (native and entity == 'Sites'))

    def unresolved(self, g):
        hint = self.groups.get(g, {}).get('证据类型')
        if hint and hint != '未见直接映射':
            return '待核实', '', '分组线索仅供复核 ' + hint
        return '未见映射', '', '未匹配当前规则'

    def match(self, g, op, a):
        if a=='delete' and g in self.catalog.typed_delete.ROUTES:
            tool='delete_catalog_item'
            if (op==f'DELETE /api/{g}/{{key}}' and self.accepts(tool,g) and self.accepts('get_catalog_item',g)
                    and {'typed_base','concrete_entity'} <= self.tools[tool].keys()):
                prefix='typed_base=true，指定 concrete_entity。' if g in self.catalog.typed_delete.BASES else ''
                return '参数匹配',tool,prefix+self.catalog.typed_delete.NOTES[g]
            return self.unresolved(g)
        if self.catalog.typed.choices(g,a):
            name=a+'_catalog_item'
            expected=('PUT /api/'+g+'/{key}' if a=='update' else 'PATCH /api/'+g)
            if op==expected and self.accepts(name,g) and {'typed_base','concrete_entity'} <= self.tools[name].keys():
                return '参数匹配',name,'typed_base=true，按 concrete_entity 绑定实例，仅描述和备注。'+self.catalog.typed.P535.get((g,a),'')
            return self.unresolved(g)
        if a in ('event','advanced','native_update'):
            operation = {'event':'perform_event','advanced':'advanced_event','native_update':'update'}[a]
            selected = self.catalog.service_routes.mode(g,operation,'{key}' in op)
            if selected:
                tool = 'update_catalog_maintenance' if operation=='update' else 'perform_catalog_maintenance_event'
                if not self.accepts(tool,g) or not self.accepts(tool,selected,'native_scope'):
                    return self.unresolved(g)
                args = f'entity={g},native_scope={selected}'
                if selected=='package':
                    args += '，仅单包关联或移除'
                else:
                    args += f',advanced={a=="advanced"},event_name={"New" if selected=="draft" else "Load"}'
                if g in ('SubentityMaintenance','DataTransportMaint') and selected!='draft':
                    args += '，须 concrete_entity'
                return '原生入口', tool, args
        if a=='delete' and g in self.catalog.catalog_deletion.guarded.ENTITIES:
            if (self.accepts('delete_catalog_item',g) and self.accepts('get_catalog_item',g)
                    and op==f'DELETE /api/{g}/{{key}}'):
                return '参数匹配','delete_catalog_item',f'entity={g}，须部署目标绑定及 deletion_impact'
            return self.unresolved(g)
        reads = self.catalog.restricted_reads
        if a == 'selection_values' and g in reads.GROUPS:
            tool = 'request_catalog_selection_values'
            if self.accepts(tool, g) and op == f'POST /api/{g}/RequestSelectionValues':
                native = g not in reads.ORDINARY
                return ('原生入口' if native else '参数匹配'), tool, f'entity={g},maintenance={native}，按 selection_scope'
            return self.unresolved(g)
        if g == reads.SPC and a in reads.SPC_TOOLS:
            tool = reads.SPC_TOOLS[a]
            if ('native_query' in self.tools.get(tool, {}) and
                    (self.accepts(tool, g) if a == 'count' else self.accepts(tool, 'spc_control', 'kind'))):
                return ('参数匹配' if a == 'count' else '业务入口'), tool, 'native_query=true，仅查询身份或计数'
            return self.unresolved(g)
        if a in ('service_create', 'service_download','upload'):
            tool = {'service_create':'create_document_with_file','service_download':'download_document_file',
                    'upload':'stage_modeling_file'}[a]
            props = self.tools.get(tool, {})
            if a == 'upload' and {'filename','content_base64'} <= props.keys():
                return '业务入口', tool, '独立暂存，默认关闭，HTTP 回执不证明归属和持久化'
            if a != 'upload' and 'service_name' in props:
                note = '仅部署指定 service_name'
                if a == 'service_download' and not op.endswith('/{revision}'):
                    if not {'expected_sha256','use_ror'} <= props.keys():
                        return self.unresolved(g)
                    note += '，use_ror=true 并核对预期摘要'
                return '业务入口', tool, note
            return self.unresolved(g)
        direct = self.catalog.base_definition
        if g == direct.ENTITY and a in direct.METHODS:
            tool = a + '_catalog_item'
            route = direct.METHODS[a] + ' ' + direct.PATH + ('/{key}' if a == 'update' else '')
            if (route == op and self.accepts(tool, g) and 'direct_definition' in self.tools[tool]):
                return '参数匹配', tool, 'direct_definition=true，仅独立 DataCollectionDef 基础字段'
            return self.unresolved(g)
        if g in self.catalog.extra.SECURITY and a in ('event', 'advanced'):
            operation = 'advanced_event' if a == 'advanced' else 'perform_event'
            allowed = self.catalog.security_events.allowed(g, operation, '{key}' in op)
            if allowed and self.accepts('perform_catalog_maintenance_event', g):
                return '原生入口', 'perform_catalog_maintenance_event', (
                    f'entity={g},advanced={str(a == "advanced").lower()}，仅 {", ".join(allowed)}')
        if (g in self.catalog.extra.BASE_DRAFT and a in ('event', 'advanced')
                and op == f"POST /api/{g}/{'AdvancedPerformEvent' if a == 'advanced' else 'PerformEvent'}"
                and self.accepts('perform_catalog_maintenance_event', g)):
            return '原生入口', 'perform_catalog_maintenance_event', f'entity={g},advanced={a=="advanced"}，仅基类空表单 New'
        if g in self.catalog.extra.BASES and '{key}' in op and a in ('event', 'advanced', 'native_update'):
            operation = {'event':'perform_event', 'advanced':'advanced_event', 'native_update':'update'}[a]
            tool = 'update_catalog_maintenance' if operation == 'update' else 'perform_catalog_maintenance_event'
            if (self.accepts(tool, g) and 'concrete_entity' in self.tools[tool]
                    and self.catalog.base_maint.candidates(g, operation)):
                mode = '仅单个变更包操作' if operation == 'update' else f'Load,advanced={str(a == "advanced").lower()}'
                return '原生入口', tool, f'entity={g}，显式 concrete_entity，{mode}'
        if g in self.catalog.extra.CONTEXT and a in ('event', 'advanced'):
            operation = 'advanced_event' if a == 'advanced' else 'perform_event'
            keyed = '{key}' in op
            if (self.catalog.context_events.supported(g, operation, keyed)
                    and self.accepts('perform_catalog_maintenance_event', g)):
                event = 'Load' if keyed else 'New'
                return '原生入口', 'perform_catalog_maintenance_event', (
                    f'entity={g},advanced={str(a == "advanced").lower()},event_name={event}，按 context_fields 绑定')
        old = self.old.get((g, op))
        if old:
            if old['主入口']:
                return '业务入口', old['主入口'], '原逐项评审'
            return '受限', '', old['评审']
        if g in scope.REVIEW_SERVICES or g.endswith('Maint') or a in ('event', 'advanced', 'native_update'):
            return self.native(g, a)
        if g == 'NumberingRules' and a in ('get', 'list', 'count'):
            return '业务入口', {'get': 'get_numbering_rule', 'list': 'list_numbering_rules',
                              'count': 'get_numbering_rules_count'}[a], '编号规则专用查询'
        if a == 'delete' and g in self.catalog.catalog_deletion.dependencies.ENTITIES:
            tool = 'delete_catalog_item'
            if (g in self.catalog.catalog_deletion.ENABLED and self.accepts(tool, g)
                    and self.catalog._route(g, a) == tuple(op.split(' ', 1))):
                return '参数匹配', tool, f'entity={g}，先核实 deletion_impact'
            return self.unresolved(g)
        if g in self.catalog.site_policy.DEFECT_CATALOG and a == 'revise':
            return '受限', '', '原因及组不开放升版'
        if g in ('SPCControls', 'ProcessObjectTemplates') and a in ('create', 'update', 'delete', 'revise'):
            return '受限', '', '目录契约标记 write_enabled=false'
        if (g, a) == ('CreateDocuments', 'create'):
            return '业务入口', 'create_document_with_file', '文档上传'
        if g in self.catalog.PROJECTED and a in ('create', 'update'):
            note = self.catalog.catalog_changes.reason(g, 'POST' if a == 'create' else 'PUT')
            if note:
                return '受限', '', note
        if g in self.catalog.PROJECTED and a in ('delete', 'revise'):
            deletion = self.catalog.catalog_deletion
            note = (deletion.LIMITS if a == 'delete' else deletion.REVISION_LIMITS).get(g)
            if note:
                return '受限', '', note
        if g in self.catalog.QUALITY_SELECTIONS and a == 'delete':
            return '受限', '', '抽检定义关联检验批和执行历史，专用变更流程未开放删除'
        if a == 'download_by_name' and 'use_ror' in self.tools.get('download_document_file', {}):
            return '业务入口', 'download_document_file', 'use_ror=true，解析为固定版本下载，不调用无版本路径'
        if a == 'download':
            return '业务入口', 'download_document_file', '文件下载'
        if a == 'list' and g in self.reasons and self.accepts('list_production_reasons', self.reasons[g], 'kind'):
            return '业务入口', 'list_production_reasons', 'kind=' + self.reasons[g]
        if g in self.quality:
            kind = self.quality[g]
            if a in ('list', 'get'):
                tool = 'list_quality_references' if a == 'list' else 'get_quality_reference_details'
                if self.accepts(tool, kind, 'kind'):
                    return '业务入口', tool, 'kind=' + kind
            if g in ('SampleTests', 'SampleDataPoints', 'SamplingPlans') and a in ('create', 'update', 'revise'):
                return '业务入口', 'prepare_inspection_definition execute_quality_transaction', 'definition_kind=' + kind
            if g in ('AQLLevels', 'InspectionLevels') and a in ('create', 'update'):
                return '业务入口', 'prepare_sampling_reference_definition execute_quality_transaction', 'reference_kind=' + kind
        for table in (FACTORY, CATALOG):
            name = table.get(a)
            if not name or not self.accepts(name, g):
                continue
            if table is CATALOG:
                c = self.catalog
                if a == 'selection_values' and self.selection_blocked(g):
                    return '受限', '', '目录选择值被显式拒绝'
                if a in ('create', 'update', 'delete') and g not in c.IDENTITY_ENTITIES | c.WRITABLE_CATALOG_ENTITIES:
                    return '受限', '', '目录未开放写入'
                try:
                    if c._route(g, a) != tuple(op.split(' ', 1)):
                        return self.unresolved(g)
                except (KeyError, ValueError):
                    return self.unresolved(g)
            return '参数匹配', name, 'entity=' + g
        return self.unresolved(g)  # no verified route


ENTRY = ('业务入口', '原生入口', '参数匹配')
OTHER = ('仅契约', '受限', '待核实', '未见映射')
COLUMNS = ['分组', '类别', 'HTTP', '原始路径', '归一化操作', '动作', '请求模型', '判定', '工具', '依据', '默认隐藏工具']


def evaluate(data, mapper, hidden):
    matrix, groups, todo = [], [], []
    statuses, raw, actions = Counter(), Counter(), Counter()
    for group, item in sorted(data['groups'].items()):
        native = any(p.endswith('/PerformEvent') for _, p, _ in item.get('operations', []))
        family = ('未知' if 'error' in item else '维护服务' if native else
                  '文件' if group in ('Download', 'Upload', 'CreateDocuments') else '实体')
        result = {}
        for method, path, model in item.get('operations', []):
            op = method + ' ' + path.replace('({key})', '/{key}')
            action = action_of(group, method, path, native)
            status, names, evidence = mapper.match(group, op, action)
            if names and not set(names.split()) <= mapper.tools.keys():
                status, names, evidence = '待核实', '', '注册缺失 ' + names
            private = ' '.join(n for n in names.split() if n in hidden)
            matrix.append([group, family, method, path, op, action, model, status, names, evidence, private])
            raw[status] += 1
            if op not in result:
                result[op] = status
                statuses[status] += 1
                actions[action] += 1
                if status in OTHER:
                    todo.append([group, family, op, action, status, evidence])
        counts = Counter(result.values())
        groups.append([group, family, item.get('error', '200'), len(item.get('operations', [])), len(result),
                       *(counts[k] for k in ENTRY + OTHER), item.get('sha256', '')])
    errors = {g: v['error'] for g, v in data['groups'].items() if 'error' in v}
    old = set(mapper.groups)
    live = set(data['groups'])
    summary = dict(checked_at=data['checked_at'], groups=len(groups), contracts=len(groups)-len(errors),
                   errors=errors, added=sorted(live-old), removed=sorted(old-live),
                   registered_all=len(mapper.tools), referenced_tools=len({n for r in matrix for n in r[8].split()}),
                   raw_operations=len(matrix), raw_status=dict(raw), normalized_operations=sum(statuses.values()),
                   normalized_status=dict(statuses), actions=dict(actions), review_rows=len(todo))
    summary['families'] = {}
    for family in sorted({row[1] for row in groups}):
        rows = [row for row in groups if row[1] == family]
        summary['families'][family] = dict(
            groups=len(rows), normalized=sum(r[4] for r in rows),
            status={key: sum(r[i] for r in rows) for i, key in enumerate(ENTRY + OTHER, 5)},
            unmapped_groups=[r[0] for r in rows if r[4] and r[4] == r[-2]])
    return summary, groups, matrix, todo


def write_csv(filename, header, data):
    with (DOCS / filename).open('w', encoding='utf-8-sig', newline='') as f:
        writer = csv.writer(f, lineterminator='\n')
        writer.writerow(header)
        writer.writerows(data)


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--cached', action='store_true', help='Reuse local endpoint inventory without network calls')
    args = parser.parse_args()
    data = json.loads(CACHE.read_text(encoding='utf-8')) if args.cached else await inventory()
    from agent.llm_client import register_tools
    from core.tool_catalog import TOOL_POLICIES
    mapper = Mapper(await register_tools())
    hidden = {n for n, policy in TOOL_POLICIES.items() if not policy.default_visible}
    summary, groups, matrix, todo = evaluate(data, mapper, hidden)
    write_csv('modeling-p3-groups.csv', ['分组', '类别', '契约状态', '原始操作', '归一操作',
                                       *ENTRY, *OTHER, 'SHA256'], groups)
    write_csv('modeling-p3-operations.csv', COLUMNS, matrix)
    write_csv('modeling-p3-review.csv', ['分组', '类别', '归一化操作', '动作', '判定', '依据'], todo)
    output = json.dumps(summary, ensure_ascii=False, indent=2)
    (DOCS / 'modeling-p3-summary.json').write_text(output + '\n', encoding='utf-8')
    print(output)
    return int(bool(summary['errors']))


if __name__ == '__main__':
    sys.exit(asyncio.run(main()))
