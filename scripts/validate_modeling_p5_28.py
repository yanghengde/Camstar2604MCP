"""Inspect 35 write gaps with GETs and SELECTs. Never invoke a write or create a plan."""
import json
import asyncio
import re
import logging
import csv
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import validate_modeling_p5_25 as prior
from tools import catalog_modeling as c, catalog_base_definition as direct, catalog_dispatch as dispatch


def reconcile(mapper):
    ledger = prior.audit.load_rows(prior.LEDGER)
    baseline = {(r['分组'], r['归一化操作']): r['P5-24状态'] for r in ledger}
    current, counts = prior.reconcile(mapper, baseline)
    rows = []
    for row, old in zip(current, ledger, strict=True):
        g, path, action, _, status, tool, _, _, note = row
        if action not in direct.METHODS:
            continue
        if g == direct.ENTITY:
            if (status, tool) != ('参数匹配', action+'_catalog_item'):
                raise ValueError(path)
        elif c.typed.choices(g,action) and tool==action+'_catalog_item':
            status,tool,note=old['当前映射'],'',old['下一步']
        elif status != old['当前映射'] or tool:
            raise ValueError(path)
        children = []
        if g in dispatch.BASES:
            children = (dispatch.revision_children(g, c.REVISIONED) if action == 'revise'
                        else dispatch.choices(g, action, c._write_entities(action)))
        rows.append([g, path, action, status, tool, note, len(children), ' | '.join(children)])
    if len(rows) != 35:
        raise ValueError('基线变化')
    # Report this phase against the frozen P5-27 baseline, excluding later query additions.
    previous = json.loads((prior.audit.DOCS/'modeling-p5-27-review.json').read_text(encoding='utf8'))
    added = sum(row[3] in prior.audit.ENTRY for row in rows)
    return rows, dict(total=counts['total'], covered=previous['covered']+added, remaining=previous['remaining']-added)


async def metadata(rows):
    from core.http_client import close_client
    evidence = {}
    try:
        for g, path, action, *_ in rows:
            if action != 'create':
                continue
            op, schemas = await direct.native.read_operation_contract(g, 'POST', path.split(' ', 1)[1])
            root = direct.native.request_body_schema(op, schemas, 'POST', path)
            name = root['properties']['name']
            code = re.match(r'CdoId: ([0-9]+);', name['description'])
            if not code:
                raise ValueError(g)
            model = op['requestBody']['content']['application/json']['schema']['$ref'].split('/')[-1]
            evidence[g] = dict(change_id=int(code[1]), model=model.removesuffix('Entity'), required_readonly=bool(
                name.get('readOnly') and 'name' in root.get('required', [])))
        ids = ','.join(str(v['change_id']) for v in evidence.values())
        if not all(re.fullmatch('[A-Za-z0-9_]+', v['model']) for v in evidence.values()):
            raise ValueError('实体名称格式变化')
        names = ','.join("'" + v['model'] + "'" for v in evidence.values())
        result = await direct.query_rows(
            'SELECT CDODefID AS TypeId,CDOName AS TypeName,IsAbstract FROM CDODefinition '
            f'WHERE CDODefID IN ({ids}) OR CDOName IN ({names})')
        for g, info in evidence.items():
            change, = [r for r in result if int(r['TypeId']) == info['change_id']]
            info.update(change_type=change['TypeName'], change_abstract=direct.sql_boolean(change['IsAbstract'], '变更类型'))
            matches = [r for r in result if r['TypeName'] == info['model']]
            if not matches and info['required_readonly']:
                info.update(type_name='unconfirmed', abstract=None)
                continue
            row, = matches
            info.update(type_name=row['TypeName'], cdo_id=int(row['TypeId']), abstract=direct.sql_boolean(row['IsAbstract'], '抽象类型'))
            if g == direct.ENTITY and (info['abstract'] or info['type_name'] != 'DataCollectionDef'):
                raise ValueError(g)
        return evidence
    finally:
        await close_client()


def run():
    with prior.prev.session() as (schemas, invoke):
        from agent.llm_client import openai_tools
        rows, report = reconcile(prior.audit.Mapper(openai_tools))
        contract = 'get_catalog_contract'
        for action in direct.METHODS:
            name = action + '_catalog_item'
            policy = prior.prev.TOOL_POLICIES[name]
            if (not policy.always_confirm or not policy.default_visible or not prior.prev.get_tool_func(name)
                    or 'direct_definition' not in schemas[name] or 'concrete_entity' not in schemas[name]):
                raise ValueError(name)
        for g, path, action, _, _, _, count, choices in rows:
            args = dict(entity=g, operation=action)
            if g == direct.ENTITY:
                info = json.loads(invoke(contract, dict(args, direct_definition=True)))
                if not info.get('write_enabled') or info['method']+' '+info['path'] != path:
                    raise ValueError(path)
            summary = json.loads(invoke(contract, args))
            if summary.get('write_enabled') is not False or (count and summary['concrete_entities'] != choices.split(' | ')):
                raise ValueError((g, action, 'scope'))
            if action == 'revise':
                for child in summary['concrete_entities']:
                    detail = json.loads(invoke(contract, dict(args, concrete_entity=child)))
                    if child in dispatch.PLANS:
                        if detail.get('mode') != 'prepare_only' or detail['execute_tool'] not in schemas:
                            raise ValueError(child)
                    elif detail.get('method') != 'PATCH' or detail.get('path') != '/api/'+child:
                        raise ValueError((g, child, 'revise'))
        info = json.loads(invoke(contract, dict(entity=direct.ENTITY, operation='create', direct_definition=True,
            preflight=dict(fields=dict(name='P528-READONLY-UNUSED', revision='A', description='P528')))))
        report.update(tools=len(schemas), added=3, write_gaps=32, submission_state='not_submitted',
                      create_preflight=info.get('preflight', {}).get('status'),
                      revision_bindings=sum(r[6] for r in rows if r[2]=='revise'))
    report['types'] = asyncio.run(metadata(rows))
    with (prior.audit.DOCS/'modeling-p5-28-writes.csv').open('w', encoding='utf-8-sig', newline='') as f:
        writer = csv.writer(f, lineterminator='\n')
        writer.writerow(['实体','归一化操作','动作','直接映射','直接入口','范围或限制','子类数','可选子类','持久对象类型','是否抽象','变更类型','名称必填且只读'])
        for row in rows:
            info = report['types'][row[0]]
            writer.writerow([*row, info['type_name'], info['abstract'], info['change_type'], info['required_readonly']])
    (prior.audit.DOCS/'modeling-p5-28-review.json').write_text(
        json.dumps(report, ensure_ascii=False, indent=2)+'\n', encoding='utf8')
    print({k:v for k,v in report.items() if k != 'types'})


if __name__ == '__main__':
    logging.disable(logging.INFO)
    run()
