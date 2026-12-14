"""Reconcile 120 native gaps. Only GET Swagger and EDM from MES."""
import asyncio
from collections import Counter
import csv
import json
import logging
from pathlib import Path
import sys
from xml.etree import ElementTree

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import validate_modeling_p5_25 as prior, validate_modeling_p5_23 as bases, validate_modeling_p5_21 as extra
from tools import catalog_events as events, catalog_maintenance_scope as scope, modeling_maintenance as native
from core.http_client import get_client, build_url, get_headers, close_client

PUT = {'ShopFloorSettingsMaint', 'BillMaint', 'Maintenance'}
ACTIONS = ('event', 'advanced', 'native_update')


async def inspect():
    async def get(path, accept):
        response = await get_client().get(build_url(path), headers={**get_headers(), 'Accept': accept})
        response.raise_for_status()
        return response.content
    try:
        root = ElementTree.fromstring(await get('/api/$metadata', 'application/xml'))
        types = {t.get('Name'): {p.get('Name') for p in t.findall('{*}Property')}
                 for t in root.findall('.//{*}EntityType')}
        edm = {}
        for item in root.findall('.//{*}EntitySet'):
            typ = item.get('EntityType').split('.')[-1]
            edm[item.get('Name')] = typ, types.get(typ, set())
        bindings = {}
        for g in sorted(scope.BASE_DRAFT | PUT):
            doc = json.loads(await get('/swagger/' + g + '/swagger.json', 'application/json'))
            if g in scope.BASE_DRAFT:
                svc = native.MaintenanceService(g, '', 'item', g in bases.base.VERSIONED)
                schemas = doc['components']['schemas']
                for operation in native.EVENT_OPERATIONS:
                    method, path = native._route(svc, operation, None, 'path')
                    op = dict(doc['paths'][path]['post'], declared_context_events=native.context_events(doc))
                    schema = native.request_body_schema(op, schemas, method, path)
                    events.check(svc, operation, False, op, schema, schemas)
                    slot = 'event' if operation == 'perform_event' else 'firstEvent'
                    if events.payload(svc, operation, None, schema, schemas) != {slot: {'eventName': 'New'}}:
                        raise ValueError(path)
            if g in PUT:
                if g in scope.BASES:
                    bindings[g] = bases.verify(g, doc, edm)['package_children']
                else:
                    row = extra.verify(g, doc, {e: fields for e, (_, fields) in edm.items()})
                    if set(row['put_actions']) != {extra.put.ASSIGN, extra.put.REMOVE}:
                        raise ValueError(g)
                    bindings[g] = [row['entity']]
        return bindings
    finally:
        await close_client()


def reconcile(mapper):
    ledger = prior.audit.load_rows(prior.LEDGER)
    baseline = {(r['分组'], r['归一化操作']): r['P5-24状态'] for r in ledger}
    current, report = prior.reconcile(mapper, baseline)
    rows = []
    for row, old in zip(current, ledger, strict=True):
        g, path, action, _, status, tool, _, _, note = row
        if action not in ACTIONS:
            continue
        expected = (g in PUT if action == 'native_update' else g in scope.BASE_DRAFT and '{key}' not in path)
        if expected:
            if status != '原生入口' or tool != (bases.UPDATE if action == 'native_update' else bases.EVENT):
                raise ValueError(path)
        elif status != old['当前映射']:
            from tools.catalog_service_routes import mode
            operation = {'event':'perform_event','advanced':'advanced_event','native_update':'update'}[action]
            if not mode(g,operation,'{key}' in path) or status!='原生入口':
                raise ValueError(path)
            status, tool = old['当前映射'], ''
        rows.append([g, path, action, status, tool, note if expected else old['下一步']])
    if len(rows) != 120:
        raise ValueError('原生缺口基线变化')
    added = Counter(r[2] for r in rows if r[3] in prior.audit.ENTRY)
    # Keep this historical review scoped to native actions, independent of later DELETE work.
    remaining = sum(r['当前映射'] not in prior.audit.ENTRY for r in ledger) - sum(added.values())
    return rows, dict(total=report['total'], covered=report['total']-remaining, remaining=remaining,
                      added=added, native_remaining=len(rows)-sum(added.values()))


def run():
    bindings = asyncio.run(inspect())
    with prior.prev.session() as (schemas, invoke):
        from agent.llm_client import openai_tools
        rows, report = reconcile(prior.audit.Mapper(openai_tools))
        for name in (bases.EVENT, bases.UPDATE):
            policy = prior.prev.TOOL_POLICIES[name]
            if not (policy.always_confirm and policy.default_visible and prior.prev.get_tool_func(name)):
                raise ValueError(name)
        for g, _, action, _, tool, _ in rows:
            if not tool:
                continue
            entity = scope.BY_SERVICE.get(g, g)
            if entity not in prior.audit.choices(schemas[tool]['entity']):
                raise ValueError(g)
        report.update(tools=len(schemas), package_bindings=bindings, submission_state='not_submitted')
    with (prior.audit.DOCS / 'modeling-p5-26-routes.csv').open('w', encoding='utf-8-sig', newline='') as f:
        writer = csv.writer(f, lineterminator='\n')
        writer.writerow(['分组','归一化操作','动作','当前映射','工具','使用范围或待核实事项'])
        writer.writerows(rows)
    (prior.audit.DOCS / 'modeling-p5-26-review.json').write_text(
        json.dumps(report, ensure_ascii=False, indent=2)+'\n', encoding='utf8')
    print(report['covered'], report['remaining'], report['added'])


if __name__ == '__main__':
    logging.disable(logging.INFO)
    run()
