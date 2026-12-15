"""P5-7: call dedicated read tools through authenticated in-process MCP. Persist no business data."""
from collections import Counter
from contextlib import contextmanager
import json
import logging
from pathlib import Path
import secrets
import sys
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fastapi.testclient import TestClient
from scripts import audit_modeling_p3 as audit, validate_modeling_p3_3 as prior
from core.tool_catalog import TOOL_POLICIES
from tools import get_tool_func, catalog_reads, production_basics, quality

KINDS = {'DataCollectionDefs': 'base', 'UserDataCollectionDefs': 'user', 'DataPointCollectionDefs': 'point'}
VERSIONED = set(KINDS) | {'Products', 'Specs', 'Workflows', 'BOMs', 'MfgOrderTaskLists'}
QUALITY = {'list_quality_references', 'get_quality_reference_details'}
PASS = {'有样本', '空列表', '身份一致', '非负整数', '有候选', '空候选'}
HEADER = ['分组', '归一化操作', '动作', '工具', '范围', '参数类型', '已调用', '结果', '验收分层']


def inventory():
    rows = [r for r in audit.load_rows('modeling-p5-6-coverage.csv') if r['跟进类别'] == '业务查询待验']
    keys = {(r['分组'], r['动作']) for r in rows}
    if (len(keys) != len(rows) or len(rows) != 134 or
            any(r['动作'] not in prior.READS or r['映射'] != '业务入口' for r in rows)):
        raise ValueError('P5-6 专用查询范围变化，请核实清单。')
    return sorted(rows, key=lambda r: (prior.READS.index(r['动作']), r['分组']))


def arguments(row, props, sample):
    entity, action, name = (row[k] for k in ('分组', '动作', '工具'))
    args = {}
    if 'entity' in props:
        args['entity'] = entity
    if name in QUALITY or name == 'list_production_reasons':
        kind = row['映射依据'].removeprefix('kind=')
        actual = quality.REFERENCES[kind][0] if name in QUALITY else production_basics.REASONS[kind]
        if actual != entity:
            raise ValueError('kind 与实体不符')
        args['kind'] = kind
    elif 'kind' in props:
        args['kind'] = KINDS[entity]
    if action == 'list':
        args['limit' if 'limit' in props else 'top'] = 1
        if 'select' in props:
            args['select'] = 'InstanceID,Name' + (',Revision' if entity in VERSIONED else '')
    elif action == 'get':
        args['instance_id' if 'instance_id' in props else 'key'] = sample['InstanceID']
    elif action == 'selection_values':
        args['selection_values_expression'] = 'ObjectToChange'
        if 'body_json' in props:
            args['body_json'] = '{}'
        if 'fields' in props:
            args['fields'] = {}
    if not args.keys() <= props.keys():
        raise ValueError(f'{name} 参数不匹配')
    return args


def check(row, raw, samples):
    group, action = row['分组'], row['动作']
    if raw.startswith('⚠'):
        return '响应裁剪'
    try:
        data = json.loads(raw)
    except ValueError:
        return prior.failure(raw)
    if isinstance(data, dict) and any(data.get(k) for k in ('error', 'ErrorCode', 'errorCode')):
        return prior.failure(data)
    if action == 'count':
        return '非负整数' if type(data) is int and data >= 0 else '计数格式异常'
    if not isinstance(data, dict):
        return '返回结构异常'
    if action == 'selection_values':
        try:
            projected = catalog_reads.selection_result(data, 'ObjectToChange')
        except (ValueError, KeyError, TypeError):
            return '候选结构异常'
        if data.get('complete') is False or data.get('next_offset') is not None or data.get('@odata.nextLink'):
            return '候选分页'
        return prior.selection(projected)
    if action == 'list':
        rows = data.get('rows', data.get('resources', data.get('value')))
        if data.get('warnings') or not isinstance(rows, list) or len(rows) > 1:
            return '列表异常'
        if not rows:
            if data.get('has_more') or data.get('@odata.nextLink') or data.get('complete') is False:
                return '空分页'
            return '空列表'
        item = rows[0]
        fields = ['InstanceID', 'Name']
        if group in VERSIONED or (row['工具'] in QUALITY and quality.REFERENCES[row['映射依据'].removeprefix('kind=')][1]):
            fields.append('Revision')
        try:
            samples[group] = catalog_reads.project(item, fields, {})
        except (ValueError, TypeError):
            return '样本身份不完整'
        return '有样本'
    obj = data.get('data', data.get('definition', data))
    if not isinstance(obj, dict) or any(obj.get(k) != v for k, v in samples[group].items()):
        return '身份不一致'
    if data.get('complete') is False or data.get('@odata.nextLink'):
        return '身份一致但详情不完整'
    return '身份一致'


def review(rows, schemas, invoke):
    results, samples, lists = [], {}, {}
    for row in rows:
        g, action, tool = (row[k] for k in ('分组', '动作', '工具'))
        if tool not in schemas or TOOL_POLICIES[tool].effect != 'read' or not get_tool_func(tool):
            raise ValueError(f'{tool} 非已注册只读入口')
        scope = '质量参考' if tool in QUALITY else '生产原因' if tool == 'list_production_reasons' else '其他业务'
        called = action != 'get' or g in samples
        binding = '未取到同组样本'
        if called:
            args = arguments(row, schemas[tool], samples.get(g))
            binding = ', '.join(f'{k}={v}' if k in ('entity', 'kind', 'selection_values_expression') else k
                                for k, v in args.items()) or '无参数'
            raw = invoke(tool, args)
            outcome = check(row, raw, samples)
            if action == 'list':
                lists[g] = outcome
        else:
            outcome = '无样本' if lists.get(g) == '空列表' else '取样失败'
        level = ('空响应通过' if outcome in ('空列表', '空候选') else '查询通过' if outcome in PASS
                 else '缺少样本' if outcome == '无样本' else '待复核')
        results.append([g, row['归一化操作'], action, tool, scope, binding, called, outcome, level])
    return results


@contextmanager
def session():
    import web.app as app
    token = secrets.token_urlsafe()
    with patch.multiple(app, ENABLE_MCP_HTTP=True, MCP_API_KEY=token, MCP_ALLOWED_HOSTS=['testserver:*'],
                        MCP_ALLOWED_ORIGINS=[], AGENT_ENGINE='legacy', init_memory=lambda: None), TestClient(app.create_app()) as client:
        def call(method, params):
            response = client.post('/mcp/', headers={'Accept': 'application/json, text/event-stream',
                                   'Authorization': 'Bearer ' + token},
                                   json=dict(jsonrpc='2.0', id=1, method=method, params=params))
            response.raise_for_status()
            return response.json()['result']

        call('initialize', dict(protocolVersion='2025-11-25', capabilities={}, clientInfo=dict(name='P57', version='1')))
        tools = call('tools/list', {})['tools']
        schemas = {t['name']: t['inputSchema']['properties'] for t in tools}
        from agent.llm_client import openai_tools
        from core.mcp_directory import directory_profile, listed_in_profile
        profile = directory_profile(app.MCP_TOOL_PROFILE)
        expected = {t['function']['name'] for t in openai_tools
                    if listed_in_profile(t['function']['name'], profile)}
        if len(schemas) != len(tools) or set(schemas) != expected:
            raise ValueError(f'MCP 目录与 Agent 注册表按 {profile} 筛选后的结果不一致')

        def invoke(tool, args):
            result = call('tools/call', dict(name=tool, arguments=args))
            if result.get('isError'):
                return 'MCP tool error'
            return result['content'][0]['text']
        yield schemas, invoke


def save(results):
    base = audit.load_rows('modeling-p5-6-coverage.csv')
    mapped = [r for r in base if r['动作'] in prior.READS and r['映射'] in audit.ENTRY]
    previous = [r for r in mapped if r['跟进类别'] != '业务查询待验']
    if (len(previous) + len(results) != len(mapped) or
            {(r[0], r[1]) for r in results} != {(r['分组'], r['归一化操作']) for r in inventory()}):
        raise ValueError('与 P5-6 查询清单无法逐项对齐。')
    counts = Counter(r['验收分层'] for r in previous)
    counts.update(r[-1] for r in results)
    summary = dict(groups=len({r[0] for r in results}), tools=len({r[3] for r in results}),
                   operations=len(results), invoked=sum(r[6] for r in results),
                   results=Counter(r[-2] for r in results), levels=Counter(r[-1] for r in results),
                   combined_mapped_reads=len(mapped), combined_levels=counts,
                   combined_passed=counts['查询通过'] + counts['空响应通过'])
    audit.write_csv('modeling-p5-7-review.csv', HEADER, results)
    audit.write_csv('modeling-p5-7-issues.csv', HEADER, [r for r in results if r[-2] not in PASS])
    (audit.DOCS / 'modeling-p5-7-summary.json').write_text(
        json.dumps(summary, indent=2, ensure_ascii=False) + '\n', encoding='utf8')


if __name__ == '__main__':
    logging.disable(logging.INFO)
    with session() as (schemas, invoke):
        results = review(inventory(), schemas, invoke)
    save(results)
    print(Counter(row[-2] for row in results))
