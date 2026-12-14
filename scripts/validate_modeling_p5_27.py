"""Replay the 63-operation DELETE gap inventory. Only Swagger, GETs and SELECTs."""
import asyncio
from collections import Counter
import csv
import json
import logging
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import validate_modeling_p5_25 as prior
from tools import catalog_deletion as deletion, catalog_delete_dependencies as deps, catalog_reads
from core.http_client import close_client

TOOL = 'delete_catalog_item'


def reconcile(mapper):
    ledger = prior.audit.load_rows(prior.LEDGER)
    baseline = {(r['分组'], r['归一化操作']): r['P5-24状态'] for r in ledger}
    current, summary = prior.reconcile(mapper, baseline)
    routes = {}
    for row, old in zip(current, ledger, strict=True):
        g, path, action, _, status, tool, _, _, note = row
        if action != 'delete' or old['当前映射'] in prior.audit.ENTRY:
            continue
        if g in routes or path != f'DELETE /api/{g}/{{key}}':
            raise ValueError(path)
        if g in deps.ENTITIES:
            if (status, tool) != ('参数匹配', TOOL):
                raise ValueError(g)
        elif g in deletion.guarded.ENTITIES | deletion.guarded.typed.ROUTES and (status,tool)==('参数匹配',TOOL):
            status,tool,note=old['当前映射'],'',old['下一步']
        elif status != old['当前映射'] or tool:
            raise ValueError(g)
        routes[g] = [path, status, tool, note]
    if len(routes) != 63 or not deps.ENTITIES <= routes.keys():
        raise ValueError('DELETE 基线不一致')
    # Use the P5-26 snapshot for historical totals. Subsequent non-delete routes are independent.
    previous = json.loads((prior.audit.DOCS / 'modeling-p5-26-review.json').read_text('utf8'))
    return routes, dict(total=summary['total'], covered=previous['covered']+len(deps.ENTITIES),
                        remaining=previous['remaining']-len(deps.ENTITIES),
                        added=len(deps.ENTITIES), delete_remaining=len(routes)-len(deps.ENTITIES))


async def samples():
    result = {}
    try:
        for g in sorted(deps.ENTITIES):
            if await deletion.query_rows(deletion.sql(g)) != []:
                raise ValueError(g)
            page = await catalog_reads.page(deletion.ReadContext(1), g, {}, 0, 1)
            if not page['rows'] and not page['complete']:
                raise ValueError(g)
            result[g] = next(iter(page['rows']), None)
        return result
    finally:
        await close_client()


def inspect(invoke, g, row, route):
    contract = json.loads(invoke('get_catalog_contract', dict(entity=g, operation='delete')))
    if (not contract.get('write_enabled') or contract['method']+' '+contract['path'] != route
            or contract['empty_group_required'] != (g in deps.GROUPS)
            or contract['checked_references'] != list(deletion.COMMON + deletion.LINKS[g])):
        raise ValueError('删除契约不匹配 ' + g)
    result = dict(references=len(contract['checked_references']), sample='no_sample')
    if row:
        info = json.loads(invoke('get_catalog_item', dict(entity=g, instance_id=row['InstanceID'],
                                                          name=row['Name'], view='deletion_impact')))
        if (g in deps.GENERIC_GROUPS and info.get('decision') == 'unknown'
                and info.get('unknown') == 'type_and_references'):
            result.update(sample='type_or_references_unverified')
            return result
        if not info.get('complete') or info['decision'] not in ('blocked', 'no_findings_in_scope'):
            raise ValueError((g, info.get('unknown')))
        result.update(sample=info['decision'], blockers=len(info['blockers']))
    return result


def run():
    sample = asyncio.run(samples())
    with prior.prev.session() as (schemas, invoke):
        from agent.llm_client import openai_tools
        routes, report = reconcile(prior.audit.Mapper(openai_tools))
        policy = prior.prev.TOOL_POLICIES[TOOL]
        if not (policy.effect == 'delete' and policy.always_confirm and policy.default_visible):
            raise ValueError(TOOL)
        for name in (TOOL, 'get_catalog_item', 'get_catalog_contract'):
            if not prior.prev.get_tool_func(name) or not deps.ENTITIES <= prior.audit.choices(schemas[name]['entity']):
                raise ValueError(name)
        checks = {g: inspect(invoke, g, row, routes[g][0]) for g, row in sample.items()}
        for g in sorted(routes.keys() - checks.keys() - deletion.guarded.ENTITIES - deletion.guarded.typed.ROUTES):
            info = json.loads(invoke('get_catalog_contract', dict(entity=g, operation='delete')))
            if (info.get('write_enabled') is not False or info.get('method') != 'DELETE'
                    or 'DELETE ' + info['path'] != routes[g][0] or not info.get('support_note')
                    or g in prior.audit.choices(schemas[TOOL]['entity'])):
                raise ValueError('受限删除契约不匹配 ' + g)
            routes[g][-1] = info['support_note']
        report.update(tools=len(schemas), contracts=len(routes), submission_state='not_submitted', checks=checks,
                      samples=Counter(r['sample'] for r in checks.values()))
    with (prior.audit.DOCS / 'modeling-p5-27-delete.csv').open('w', encoding='utf-8-sig', newline='') as f:
        writer = csv.writer(f, lineterminator='\n')
        writer.writerow(['实体','归一化操作','当前映射','工具','范围或限制','样本预查','检查项'])
        for g, row in routes.items():
            writer.writerow([g, *row, checks.get(g, {}).get('sample', ''),
                             ' | '.join(deletion.COMMON + deletion.LINKS[g]) if g in checks else ''])
    (prior.audit.DOCS / 'modeling-p5-27-review.json').write_text(
        json.dumps(report, ensure_ascii=False, indent=2)+'\n', encoding='utf8')
    print(report['covered'], report['remaining'], report['samples'])


if __name__ == '__main__':
    logging.disable(logging.INFO)
    run()
