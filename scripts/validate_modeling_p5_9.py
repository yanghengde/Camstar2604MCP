"""Verify P5-6 read gaps via authenticated MCP. Never persist candidate rows or error payloads."""
from collections import Counter
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import audit_modeling_p3 as audit, validate_modeling_p5_7 as prev
from scripts.validate_modeling_p5_1 import EXAMPLES
from tools import catalog_modeling as catalog

TOOL = 'request_catalog_selection_values'
HEADER = ['分组', '归一化操作', '原映射', '当前映射', 'entity', 'maintenance', '引用类型', '表单必填字段',
          '原操作结果', '具体类型示例', '独立候选结果']


def review(schemas, invoke):
    from agent.llm_client import openai_tools
    mapper = audit.Mapper(openai_tools)
    for name in (TOOL, 'get_catalog_contract'):
        policy = prev.TOOL_POLICIES[name]
        if name not in schemas or not prev.get_tool_func(name) or policy.effect != 'read' or not policy.default_visible:
            raise ValueError(name)
    results = []
    for row in audit.load_rows('modeling-p5-6-gaps.csv'):
        g, op, action = row['分组'], row['归一化操作'], row['动作']
        if action not in prev.prior.READS:
            continue
        native = row['类别'] == '维护服务'
        entity = mapper.services.get(g, g)
        status, tool, _ = mapper.match(g, op, action)
        args = dict(entity=entity, maintenance=native)
        contract = json.loads(invoke('get_catalog_contract', dict(**args, operation=action)))
        if contract.get('method', '') + ' ' + contract.get('path', '') != op:
            raise ValueError('契约不匹配 ' + op)
        schema = contract.get('schema', {})
        ref = schema.get('properties', {}).get('objectToChange', {}).get('$ref', '').split('/')[-1]
        required = ','.join(schema.get('required', []))
        example = outcome = ''
        enabled = contract.get('selection_enabled' if action == 'selection_values' else 'read_enabled')
        # Reproduce P5-9 scope. Field-specific service support is verified separately in P5-10.
        if g in catalog.context_choices.FIELDS or g in catalog.maintenance_choices.FIELDS or g in catalog.restricted_reads.GROUPS:
            status, enabled = row['映射'], False
        if enabled is not (status in audit.ENTRY):
            raise ValueError('契约与映射不一致 ' + op)
        if enabled:
            if tool != TOOL or not catalog.identity_selection(entity, native):
                raise ValueError(op)
            raw = invoke(TOOL, dict(**args, selection_values_expression='ObjectToChange'))
            result = prev.check(row, raw, {})
            if result in ('有候选', '空候选'):
                values = json.loads(raw)['ObjectToChange']['SelectionValuesEx']
                if any(set(item) != {'Name', 'InstanceId'} for item in values):
                    raise ValueError('候选超出字段范围 ' + g)
        elif g in catalog.SELECTION_BASES:
            result = '非持久化基类'
            base = catalog.SELECTION_BASES[g]
            example = EXAMPLES[base]
            alt = contract['alternative']
            if alt['entity'] != base or example not in alt['concrete_entities']:
                raise ValueError(g)
            raw = invoke(TOOL, dict(entity=base, concrete_entity=example, selection_values_expression='ObjectToChange'))
            outcome = prev.check(row, raw, {})
        elif entity == 'RolePermissionses':
            result = '权限映射待核实'
        elif entity == 'SPCControls':
            result = 'SPC 基类受限'
        else:
            result = '上下文待核实'
        results.append([g, op, row['映射'], status, entity, native, ref, required, result, example, outcome])
    return results


def save(rows):
    if len({r[1] for r in rows}) != len(rows) or len(rows) != 50:
        raise ValueError('P5-6 缺口基线发生变化')
    summary = dict(checked_at=datetime.now(timezone.utc).isoformat(timespec='seconds'), operations=len(rows),
                   mapping=Counter(r[3] for r in rows), results=Counter(r[8] for r in rows),
                   alternatives=Counter(r[-1] for r in rows if r[-1]))
    audit.write_csv('modeling-p5-9-review.csv', HEADER, rows)
    (audit.DOCS / 'modeling-p5-9-summary.json').write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + '\n', encoding='utf8')
    print(summary)


if __name__ == '__main__':
    logging.disable(logging.INFO)
    with prev.session() as (schemas, invoke):
        rows = review(schemas, invoke)
    save(rows)
