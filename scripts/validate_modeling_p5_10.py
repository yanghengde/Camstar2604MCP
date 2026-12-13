"""P5-10 authenticated field selection checks. No identifiers or response bodies persisted."""
from collections import Counter
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import audit_modeling_p3 as audit, validate_modeling_p5_7 as prev
from tools import catalog_context_choices as choices

TOOL = 'request_catalog_selection_values'
HEADER = ['分组', '归一化操作', '映射', '候选字段', '空表单', '父对象类型', '带父对象', '限制']


def check(raw, expression):
    try:
        data = json.loads(raw)
        if data.get('error'):
            return '读取失败'
        projected = choices.project(data, expression)
        if data.get('complete') is False or projected.get('complete') is False:
            return '候选分页'
        if projected != data:
            return '字段异常'
        for key in expression.split('.'):
            data = data[key]
        return prev.prior.selection({'ObjectToChange': data})
    except (ValueError, TypeError, KeyError, AttributeError):
        return '结构异常'


def sample(entity, invoke):
    if entity == 'Resources':
        rows = json.loads(invoke('list_resources', {'limit': 1}))['resources']
    else:
        rows = json.loads(invoke('list_catalog_items', {'entity': entity, 'limit': 1}))['rows']
    return choices.catalog_reads.instance(rows[0]['InstanceID']) if rows else None


def run():
    rows = []
    with prev.session() as (schemas, invoke):
        from agent.llm_client import openai_tools
        mapper = audit.Mapper(openai_tools)
        for tool in ('get_catalog_contract', TOOL, 'list_catalog_items', 'list_resources'):
            policy = prev.TOOL_POLICIES[tool]
            if not (tool in schemas and prev.get_tool_func(tool) and policy.default_visible and policy.effect == 'read'):
                raise ValueError(tool)
        for r in audit.load_rows('modeling-p5-9-review.csv'):
            if r['原操作结果'] != '上下文待核实':
                continue
            g, op = r['分组'], r['归一化操作']
            args = dict(entity=g, maintenance=True)
            contract = json.loads(invoke('get_catalog_contract', dict(**args, operation='selection_values')))
            status, tool, _ = mapper.match(g, op, 'selection_values')
            expr = choices.FIELDS.get(g, '')
            if (contract.get('method', '') + ' ' + contract.get('path', '') != op
                    or contract.get('selection_enabled') is not bool(expr)
                    or contract.get('write_enabled') is not False):
                raise ValueError(g)
            result, scoped = '未执行', ''
            parent = choices.PARENTS.get(g, '')
            reason = '无目标引用' if g.startswith('V4_') else '缺少明确目标或父对象'
            if expr:
                if (status != '原生入口' or tool != TOOL or contract['selection_scope'] != choices.scope(g)['selection_scope']):
                    raise ValueError(g)
                args.update(selection_values_expression=expr)
                result = check(invoke(TOOL, args), expr)
                reason = '仅指定字段'
                if parent:
                    key = sample(parent, invoke)
                    scoped = check(invoke(TOOL, dict(**args, fields={'parentDataObject': {'instanceId': key}})),
                                   expr) if key else '无样本'
                    reason = '未证实父对象过滤'
            elif status != '仅契约':
                raise ValueError(g)
            rows.append([g, op, status, expr, result, parent, scoped, reason])
    if len(rows) != 15 or set(choices.FIELDS) != {r[0] for r in rows if r[3]}:
        raise ValueError('P5-9 基线变化')
    summary = dict(checked_at=datetime.now(timezone.utc).isoformat(timespec='seconds'),
                   mapping=Counter(r[2] for r in rows), results=Counter(r[4] for r in rows),
                   with_parent=Counter(r[6] for r in rows if r[6]))
    print(summary)
    if any(x not in ('有候选', '空候选') for r in rows if r[3] for x in ([r[4], r[6]] if r[5] else [r[4]])):
        raise ValueError([r[0:1]+[r[4], r[6]] for r in rows if r[3]])
    audit.write_csv('modeling-p5-10-review.csv', HEADER, rows)
    (audit.DOCS / 'modeling-p5-10-summary.json').write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + '\n', encoding='utf8')


if __name__ == '__main__':
    logging.disable(logging.INFO)
    run()
