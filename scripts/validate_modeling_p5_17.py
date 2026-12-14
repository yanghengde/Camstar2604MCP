"""GET-only contract inventory. Do not count child paths as base submissions."""
import asyncio
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.http_client import build_url, close_client, get_client, get_headers
from scripts import audit_modeling_p3 as audit, validate_modeling_p5_1 as hierarchy, validate_modeling_p5_7 as prev
from tools import catalog_modeling as catalog, catalog_dispatch as dispatch


def routes():
    return {base: {op: dispatch.choices(base, op, catalog._write_entities(op)) for op in ('create', 'update')}
            for base in sorted(dispatch.BASES)}


async def verify(matrix):
    limit = asyncio.Semaphore(3)
    client = get_client()
    async def check(child):
        async with limit:
            r = await client.get(build_url('/swagger/' + child + '/swagger.json'), headers=get_headers())
            r.raise_for_status()
            doc = r.json()
            for action in ('create', 'update'):
                if not any(child in operations[action] for operations in matrix.values()):
                    continue
                method, suffix = catalog.ROUTES[action]
                path = '/api/' + child + suffix
                op = doc['paths'][path][method.lower()]
                schemas = doc.get('components', {}).get('schemas', {})
                schema = catalog.native.request_body_schema(op, schemas, method, path)
                if child in catalog.PROJECTED:
                    if not catalog.catalog_changes.scope(child, method, schema, schemas)['write_enabled']:
                        raise ValueError(child + ' ' + action + ' schema restricted')
                if child not in dispatch.PLANS and catalog._route(child, action) != (method, path):
                    raise ValueError(path)
    try:
        res = await client.get(build_url('/api/$metadata'), headers={**get_headers(), 'Accept':'application/xml'})
        res.raise_for_status()
        mapping = {base: set(ops['create']) | set(ops['update']) for base, ops in matrix.items()}
        hierarchy.verify_metadata(res.content, mapping)
        children = sorted(set().union(*mapping.values()))
        await asyncio.gather(*(check(child) for child in children))
        return len(children)
    finally:
        await close_client()


def run():
    matrix = routes()
    count = asyncio.run(verify(matrix))
    with prev.session() as (schemas, invoke):
        for tool, effect in [('create_catalog_item','create'), ('update_catalog_item','update'),
                             ('get_catalog_contract','read')]:
            policy = prev.TOOL_POLICIES[tool]
            if not (prev.get_tool_func(tool) and policy.default_visible and policy.effect == effect
                    and 'concrete_entity' in schemas[tool] and dispatch.BASES <= audit.choices(schemas[tool]['entity'])):
                raise ValueError(tool)
        for base, operations in matrix.items():
            for op, children in operations.items():
                result = json.loads(invoke('get_catalog_contract', dict(entity=base, operation=op)))
                if not children or result.get('concrete_entities') != children or result.get('write_enabled') is not False:
                    raise ValueError(base + ' ' + op)
                allowed = audit.choices(schemas[op + '_catalog_item']['entity'])
                if set(children) - dispatch.PLANS - allowed:
                    raise ValueError('未注册的子类 ' + base)
                for child in set(children) & dispatch.PLANS:
                    plan = json.loads(invoke('get_catalog_contract', dict(entity=base, operation=op, concrete_entity=child)))
                    if (not plan['confirmation_required'] or plan['prepare_tool'] not in schemas
                            or plan['execute_tool'] not in schemas):
                        raise ValueError(child)
    summary = dict(checked_at=datetime.now(timezone.utc).isoformat(timespec='seconds'), tools=len(schemas),
                   base_count=len(matrix), unique_children=count, plan_entities=sorted(dispatch.PLANS),
                   submission_state='not_submitted', write_permission='unverified',
                   distinct_paths={op:len(set().union(*(m[op] for m in matrix.values()))) for op in ('create','update')},
                   routes=matrix)
    print({k:v for k,v in summary.items() if k!='routes'})
    (audit.DOCS / 'modeling-p5-17-review.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2)+'\n',
                                                          encoding='utf8')


if __name__ == '__main__':
    logging.disable(logging.INFO)
    run()
