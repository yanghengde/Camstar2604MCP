"""P5-16 read-only Swagger, registration and EDM check. Never resolve real profiles."""
import asyncio
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import sys
from xml.etree import ElementTree

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import audit_modeling_p3 as audit, validate_modeling_p5_7 as prev
from tools import catalog_connections as conn
from core.http_client import build_url, close_client, get_client, get_headers


async def metadata(entities=conn.ENTITIES):
    try:
        res = await get_client().get(build_url('/api/$metadata'), headers={**get_headers(), 'Accept': 'application/xml'})
        res.raise_for_status()
        root = ElementTree.fromstring(res.content)
        types = {t.get('Name'): t for t in root.findall('.//{*}EntityType')}
        sets = {}
        for e in root.findall('.//{*}EntitySet'):
            g = e.get('Name')
            if g not in entities:
                continue
            t = e.get('EntityType').split('.')[-1]
            names = set()
            while t in types:
                names.update(p.get('Name') for p in types[t].findall('{*}Property'))
                t = types[t].get('BaseType', '').split('.')[-1]
            sets[g] = names
        return sets
    finally:
        await close_client()


def run():
    edm = asyncio.run(metadata())
    results = []
    with prev.session() as (schemas, invoke):
        from agent.llm_client import openai_tools
        mapper = audit.Mapper(openai_tools)
        for tool, effect in [('create_catalog_item', 'create'), ('update_catalog_item', 'update'),
                             ('get_catalog_contract', 'read')]:
            policy = prev.TOOL_POLICIES[tool]
            if not (tool in schemas and prev.get_tool_func(tool) and policy.default_visible and policy.effect == effect):
                raise ValueError(tool)
        for g in sorted(conn.ENTITIES):
            for action in ('create', 'update'):
                tool = action + '_catalog_item'
                route = f'POST /api/{g}' if action == 'create' else f'PUT /api/{g}/{{key}}'
                if (mapper.match(g, route, action)[:2] != ('参数匹配', tool)
                        or g not in audit.choices(schemas[tool]['entity']) or 'connection_profile' not in schemas[tool]):
                    raise ValueError(route)
                info = json.loads(invoke('get_catalog_contract', dict(entity=g, operation=action)))
                if (not info.get('write_enabled') or not info.get('preflight_supported')
                        or info['method'] + ' ' + info['path'] != route):
                    raise ValueError('契约不匹配 ' + route)
                required = {'InstanceID', 'Name', 'IsFrozen', 'InstanceLocked', 'Description', 'Notes'}
                required.update(conn.column(k) for k in info['profile_fields'])
                if not required <= edm[g]:
                    raise ValueError(route + ' 回读字段缺失')
                results.append(dict(route=route, tool=tool, fields=info['writable_fields'],
                                    profile_fields=info['profile_fields'], edm_verified=True,
                                    submission_state='not_submitted', write_permission='unverified'))
    report = dict(checked_at=datetime.now(timezone.utc).isoformat(timespec='seconds'), tools=len(schemas), results=results)
    (audit.DOCS / 'modeling-p5-16-review.json').write_text(json.dumps(report, ensure_ascii=False, indent=2)+'\n',
                                                          encoding='utf8')
    print(len(results), 'contracts and readback projections verified')


if __name__ == '__main__':
    logging.disable(logging.INFO)
    run()
