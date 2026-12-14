"""Only Swagger/EDM GETs. Build all typed requests locally and check MCP registration."""
import asyncio
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import sys
from xml.etree import ElementTree

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import validate_modeling_p5_20 as prior
from tools import catalog_base_maintenance as base, catalog_maintenance_scope as scope
from tools import catalog_events as events, catalog_maintenance_put as put, modeling_maintenance as native
from core.http_client import get_client, build_url, get_headers, close_client

EVENT = 'perform_catalog_maintenance_event'
UPDATE = 'update_catalog_maintenance'


def verify(group, doc, edm):
    schemas = doc['components']['schemas']
    checks = 0
    paths = set()
    for operation in (*native.EVENT_OPERATIONS, 'update'):
        for child in base.candidates(group, operation):
            svc = base.resolve(group, operation, child)
            typename, fields = edm[child]
            expected = {'Name', 'InstanceID'}
            if svc.revisioned:
                expected.add('Revision')
            if operation == 'update':
                expected.update(['IsFrozen','InstanceLocked'])
                if svc.revisioned:
                    expected.add('IsRevOfRcd')
            if expected - fields or typename != base.cdo(child)+'Entity':
                raise ValueError((group, child, typename, expected-fields))
            args = dict(instance_id='1'*16, expected_name='P523_SAMPLE')
            if svc.revisioned:
                args.update(expected_revision='A')
            for fmt in ('path','odata'):
                method, path = native._route(svc, operation, args['instance_id'], fmt)
                paths.add(path.replace('({key})','/{key}'))
                op = doc['paths'][path][method.lower()]
                root = native.request_body_schema(op, schemas, method, path)
                if method == 'POST':
                    op['declared_context_events'] = native.context_events(doc)
                    event = events.check(svc, operation, True, op, root, schemas)
                    target = events.identity(svc, True, dict(args, event_name=event))
                    wire = events.payload(svc, operation, target, root, schemas)
                    ctx = wire['data' if operation=='perform_event' else 'beforeEventData']
                    if event != 'Load' or base.echo(json.dumps(ctx), svc, target) != 'matched':
                        raise ValueError((group, child, operation))
                    checks += 1
                else:
                    if put.check(svc, op, root, schemas):
                        raise ValueError(path)
                    package = dict(instanceId='2'*16, name='P523_PACKAGE')
                    for action, value in [(put.ASSIGN,package),(put.REMOVE,[package])]:
                        fields_in = {'comments':'P523', action:value}
                        target, _, _, wire = put.payload(svc, dict(args,fields=fields_in), [], root, schemas)
                        if set(wire) != set(fields_in)|{'objectToChange'} or base.echo(json.dumps(wire),svc,target)!='matched':
                            raise ValueError(path)
                        checks += 1
    return dict(service=group, load_children=base.candidates(group, 'perform_event'),
                package_children=base.candidates(group, 'update'), normalized_paths=sorted(paths), wire_checks=checks)


async def collect():
    try:
        res = await get_client().get(build_url('/api/$metadata'), headers={**get_headers(),'Accept':'application/xml'})
        res.raise_for_status()
        root = ElementTree.fromstring(res.content)
        types = {t.get('Name'):{p.get('Name') for p in t.findall('{*}Property')}
                 for t in root.findall('.//{*}EntityType')}
        edm = {}
        for item in root.findall('.//{*}EntitySet'):
            typ = item.get('EntityType').split('.')[-1]
            edm[item.get('Name')] = typ, types.get(typ, set())
        rows = []
        for group in scope.BASES:
            res = await get_client().get(build_url('/swagger/'+group+'/swagger.json'), headers=get_headers())
            res.raise_for_status()
            rows.append(verify(group,res.json(),edm))
        return rows
    finally:
        await close_client()


def register(rows):
    with prior.prev.session() as (schemas, invoke):
        from agent.llm_client import openai_tools
        mapper = prior.audit.Mapper(openai_tools)
        for tool in (EVENT, UPDATE):
            policy = prior.prev.TOOL_POLICIES[tool]
            if not (prior.prev.get_tool_func(tool) and policy.always_confirm and policy.default_visible
                    and 'concrete_entity' in schemas[tool]):
                raise ValueError(tool)
        for row in rows:
            g = row['service']
            for tool, field in ((EVENT,'load_children'), (UPDATE,'package_children')):
                if (g in prior.audit.choices(schemas[tool]['entity'])) != bool(row[field]):
                    raise ValueError((g,tool))
            for path in row['normalized_paths']:
                method = 'POST' if path.endswith('PerformEvent') else 'PUT'
                action = prior.audit.action_of(g, method, path, native=True)
                if mapper.match(g, method+' '+path, action)[:2] != ('原生入口',EVENT if method=='POST' else UPDATE):
                    raise ValueError(path)
        for g, child, op in [('BillMaint','BOMs','perform_event'), ('Maintenance','Customers','advanced_event'),
                             ('MaintenanceReqMaint','DateReqs','update')]:
            info = json.loads(invoke('get_catalog_contract', dict(entity=g, operation=op, maintenance=True,
                                                                  concrete_entity=child)))
            if info.get('cdo_type_name') != base.cdo(child) or not info.get('write_enabled'):
                raise ValueError((g,child))
    report = dict(checked_at=datetime.now(timezone.utc).isoformat(timespec='seconds'), tools=len(schemas),
                  services=len(rows), normalized_paths=sum(len(r['normalized_paths']) for r in rows),
                  load_bindings=sum(len(r['load_children']) for r in rows),
                  package_bindings=sum(len(r['package_children']) for r in rows),
                  wire_checks=sum(r['wire_checks'] for r in rows),
                  submission_state='not_submitted', write_permission='unverified')
    print(report)
    (prior.audit.DOCS/'modeling-p5-23-review.json').write_text(json.dumps(dict(report, rows=rows),indent=2)+'\n',
                                                               encoding='utf8')


if __name__ == '__main__':
    logging.disable(logging.INFO)
    register(asyncio.run(collect()))
