"""P5-11 live review. Only Swagger and GET-backed preflight tools, never a write or download."""
import asyncio
from collections import Counter
import json
import logging
from pathlib import Path
import sys

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import audit_modeling_p3 as audit, validate_modeling_p5_7 as prev
from tools import catalog_changes as changes, catalog_write_checks as checks

KINDS = {'DataPointCollectionDefs': ('kind', 'point'), 'UserDataCollectionDefs': ('kind', 'user'),
         'AQLLevels': ('reference_kind', 'aql_level'), 'InspectionLevels': ('reference_kind', 'inspection_level'),
         'SampleDataPoints': ('definition_kind', 'sample_data_point'), 'SampleTests': ('definition_kind', 'sample_test'),
         'SamplingPlans': ('definition_kind', 'sampling_plan')}
NAME = 'P511_MCP_READ_ONLY'


def inventory():
    rows = [r for r in audit.load_rows('modeling-p5-6-coverage.csv')
            if r['跟进类别'] in ('业务写入或下载待验', '具体类型写入待验') or r['类别'] == '文件'
            or (r['分组'] in changes.NEW_CREATE and r['动作'] == 'create')]
    if len({r['归一化操作'] for r in rows}) != len(rows) or len(rows) != 78 + len(changes.NEW_CREATE):
        raise ValueError('P5-6 基线变化')
    return rows


async def contracts(rows):
    groups = {r['分组'] for r in rows} | checks.WRITE_BASE.keys()
    old = {r['分组']: r['SHA256'] for r in audit.load_rows('modeling-p3-groups.csv')}
    limit = asyncio.Semaphore(4)
    async with httpx.AsyncClient(base_url=audit.CAMSTAR_BASE_URL.rstrip('/') + '/', headers=audit.get_headers(),
                                 timeout=25, trust_env=audit.CAMSTAR_TRUST_ENV, verify=False) as client:
        async def fetch(g):
            async with limit:
                res = await client.get(f'swagger/{g}/swagger.json')
            res.raise_for_status()
            data = audit.parse(g, res.content)
            if data['sha256'] != old[g]:
                raise ValueError('契约有变化 ' + g)
            return {m + ' ' + path.replace('({key})', '/{key}') for m, path, _ in data['operations']}
        return set.union(*await asyncio.gather(*(fetch(g) for g in sorted(groups))))


def binding(mapper, schemas, row):
    g, op, action = row['分组'], row['归一化操作'], row['动作']
    status, names, _ = mapper.match(g, op, action)
    new = g in changes.NEW_CREATE and action == 'create'
    expected = ('参数匹配', 'create_catalog_item') if new else (row['映射'], row['工具'])
    if (status, names) != expected:
        raise ValueError(op)
    tools = names.split()
    for i, name in enumerate(tools):
        policy = prev.TOOL_POLICIES[name]
        if name not in schemas or not prev.get_tool_func(name) or (not policy.default_visible and g != 'CreateDocuments'):
            raise ValueError(name)
        read = name.startswith('prepare_') or name == 'download_document_file'
        expected_effect = 'read' if read else ('update' if i or action == 'revise' else action)
        if policy.effect != expected_effect:
            raise ValueError('策略不匹配 ' + name)
        props = schemas[name]
        if i and not {'plan_id', 'plan_digest'} <= props.keys():
            raise ValueError(name)
        if 'entity' in props and not mapper.accepts(name, g):
            raise ValueError(op)
        if 'action' in props:
            value = {'prepare_spec_revision': 'create', 'revise_catalog_item': 'create_revision'}.get(name, action)
            if value not in audit.choices(props['action']):
                raise ValueError(op)
        if not i and g in KINDS:
            key, value = KINDS[g]
            if value not in audit.choices(props[key]):
                raise ValueError(op)
    if new:
        result = '新增创建'
    elif row['跟进类别'] == '具体类型写入待验':
        result = '须指定具体类型'
    elif row['类别'] == '文件':
        result = {'download': '固定版本下载，仅核契约', 'download_by_name': '显式 ROR 后固定版本下载',
                  'create': '历史提交未核实，不重传'}.get(action, '受限，不调用')
    elif len(tools) == 2:
        result = '准备与执行分离'
    elif action == 'delete' and set(schemas[names]) == {'key'}:
        result = '仅键删除，须补目标与回读保护'
    else:
        result = '直接写入入口'
    return [g, op, row['跟进类别'], row['映射'], status, names, result, '未提交']


def run():
    rows = inventory()
    live = asyncio.run(contracts(rows))
    details = []
    with prev.session() as (schemas, invoke):
        from agent.llm_client import openai_tools
        mapper = audit.Mapper(openai_tools)
        review = [binding(mapper, schemas, row) for row in rows]
        if any(r[1] not in live for r in review):
            raise ValueError('现场路径缺失')
        for name in ('get_catalog_contract', 'verify_document_upload'):
            if not prev.get_tool_func(name) or name not in schemas or prev.TOOL_POLICIES[name].effect != 'read':
                raise ValueError(name)
        for g, op, task, *_ in review:
            new = g in changes.NEW_CREATE
            if not new and task != '具体类型写入待验':
                continue
            action = {'POST': 'create', 'PUT': 'update', 'PATCH': 'revise', 'DELETE': 'delete'}[op.split()[0]]
            for child in ([g] if new else checks.WRITE_TYPES[g]):
                fields = {'name': NAME} if action == 'create' else {}
                if action == 'create' and g == 'ProductionProcesses':
                    fields['revision'] = 'A'
                if child == 'EMailMessages':
                    fields.update(sender='test@example.invalid', subject='P511', message='Preflight')
                d = json.loads(invoke('get_catalog_contract', dict(entity=child, operation=action, preflight=fields)))
                path = op.replace('/api/' + g, '/api/' + child)
                if path not in live or d.get('method', '') + ' ' + d.get('path', '') != path:
                    raise ValueError(path)
                p = d['preflight']
                if (p['submission_state'] != 'not_submitted' or p['write_permission'] != 'unverified'
                        or (new and p.get('validated_fields') != sorted(fields))
                        or (not new and (d['base_entity'] != g or p['checked_entity'] != child))):
                    raise ValueError(path)
                details.append([g, child, path, p['status'], p.get('error_code', ''), p['write_permission'], p['submission_state']])
        original = json.loads((audit.DOCS / 'modeling-p4-upload.json').read_text('utf8'))
        file = json.loads(invoke('verify_document_upload', dict(filename=original['filename'], view='preflight')))
        if not file['complete'] or file['submission_state'] != 'not_submitted':
            raise ValueError('文件预查未完成')
    summary = dict(groups=len({r[0] for r in review} | checks.WRITE_BASE.keys()), operations=len(review),
                   tools=len(schemas), categories=Counter(r[6] for r in review),
                   new_create=Counter(r[4] or r[3] for r in details if r[0] == r[1]),
                   children=Counter(r[4] or r[3] for r in details if r[0] != r[1]),
                   upload={k: file[k] for k in ('prior_submission', 'name_exists', 'state', 'submission_state')})
    audit.write_csv('modeling-p5-11-review.csv', ['分组','操作','来源','原映射','当前映射','工具','复核','本轮提交'], review)
    audit.write_csv('modeling-p5-11-preflight.csv', ['基类或目录','实际类型','路径','状态','错误分类','写权限','提交状态'], details)
    (audit.DOCS / 'modeling-p5-11-summary.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2)+'\n', encoding='utf8')
    print(summary)


if __name__ == '__main__':
    logging.disable(logging.INFO)
    run()
