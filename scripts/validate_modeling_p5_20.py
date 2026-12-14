"""Verify Maintenance PUT schemas with read-only GETs and offline payload construction."""
import asyncio
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import audit_modeling_p3 as audit, validate_modeling_p5_7 as prev, validate_modeling_p5_16 as metadata
from tools import catalog_events as events, modeling_maintenance as native, catalog_maintenance_put as put
from core.http_client import get_client, build_url, get_headers, close_client


def verify(entity, doc, columns):
    svc = events.service(entity)
    schemas = doc['components']['schemas']
    args = dict(instance_id='1'*16, expected_name='P520_SAMPLE')
    required = {'Name', 'InstanceID', 'IsFrozen', 'InstanceLocked'}
    if svc.revisioned:
        args.update(expected_revision='A')
        required.update(('Revision', 'IsRevOfRcd'))
    package = dict(instanceId='2'*16, name='P520_PACKAGE')
    checks = 0
    allowed = None
    for fmt in ('path', 'odata'):
        method, path = native._route(svc, 'update', args['instance_id'], fmt)
        op = doc['paths'][path]['put']
        root = native.request_body_schema(op, schemas, method, path)
        fields = put.check(svc, op, root, schemas)
        if allowed is not None and allowed != fields:
            raise ValueError(path)
        allowed = fields
        required.update(k.title() for k in fields)
        if required - set(columns):
            raise ValueError(path)
        actions = {put.ASSIGN:package, put.REMOVE:[package]}
        if fields:
            actions[put.EDIT] = {k:'test' for k in fields}
        for action, value in actions.items():
            args['fields'] = {'comments':'P520', 'dataVersion':0, action:value}
            target, actual, _, wire = put.payload(svc, args, fields, root, schemas)
            ref = dict(name=target['Name'], instanceId=target['InstanceID'])
            if svc.revisioned:
                ref.update(revision='A', useROR=False)
            if actual != action or wire['objectToChange'] != ref:
                raise ValueError(path)
            checks += 1
    return dict(entity=entity, service=svc.name, revisioned=svc.revisioned, metadata_fields=allowed,
                wire_checks=checks)


async def check_all():
    try:
        edm = await metadata.metadata(events.ROUTES)
        limit = asyncio.Semaphore(3)
        client = get_client()
        async def one(entity):
            svc = events.service(entity)
            async with limit:
                res = await client.get(build_url('/swagger/'+svc.name+'/swagger.json'), headers=get_headers())
                res.raise_for_status()
                return verify(entity, res.json(), edm[entity])
        return await asyncio.gather(*(one(g) for g in events.ROUTES))
    finally:
        await close_client()


def verify_registration(rows):
    tool = 'update_catalog_maintenance'
    with prev.session() as (schemas, invoke):
        from agent.llm_client import openai_tools
        mapper = audit.Mapper(openai_tools)
        policy = prev.TOOL_POLICIES[tool]
        if not (prev.get_tool_func(tool) and policy.default_visible and policy.always_confirm):
            raise ValueError(tool)
        for row in rows:
            for name in (tool, 'get_catalog_contract'):
                if row['entity'] not in audit.choices(schemas[name]['entity']):
                    raise ValueError((row, name))
            if mapper.native(row['service'], 'native_update')[:2] != ('原生入口', tool):
                raise ValueError(row)
            if row['entity'] in ('Customers', 'TaskLists', 'DateReqs'):
                info = json.loads(invoke('get_catalog_contract', dict(entity=row['entity'], operation='update',
                                                                      maintenance=True)))
                if info.get('metadata_fields') != row['metadata_fields']:
                    raise ValueError(row)
    report = dict(checked_at=datetime.now(timezone.utc).isoformat(timespec='seconds'), tools=len(schemas),
                  services=len(rows), normalized_paths=len(rows), wire_checks=sum(r['wire_checks'] for r in rows),
                  metadata_services=sum(bool(r['metadata_fields']) for r in rows),
                  submission_state='not_submitted', write_permission='unverified')
    print(report)
    (audit.DOCS/'modeling-p5-20-review.json').write_text(json.dumps(dict(report, rows=rows), indent=2)+'\n', encoding='utf8')


if __name__ == '__main__':
    logging.disable(logging.INFO)
    verify_registration(asyncio.run(check_all()))
