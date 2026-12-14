"""GET Swagger/EDM for remaining Maintenance services. Build payloads locally, never submit."""
import asyncio
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import sys
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import validate_modeling_p5_20 as prior
from tools import catalog_maintenance_scope as scope, catalog_special as special
from tools import catalog_events as events, catalog_maintenance_put as put, modeling_maintenance as native
from core.http_client import get_client, build_url, get_headers, close_client

SERVICES = sorted(scope.BY_SERVICE.keys() | scope.BLOCKED.keys() | scope.CONTEXT | scope.BASES.keys() | scope.SECURITY)
EVENT = 'perform_catalog_maintenance_event'
UPDATE = 'update_catalog_maintenance'


def verify(name, doc, edm):
    entity = scope.BY_SERVICE.get(name)
    schemas = doc['components']['schemas']
    result = dict(service=name, entity=entity, events=[], put_actions=[], wire_checks=0,
                  blocker=('security_context' if name in scope.SECURITY else 'base_or_abstract' if name in scope.BASES else scope.BLOCKED.get(name,
                      'parent_or_business_context' if name in scope.CONTEXT else None)))
    svc = events.service(entity) if entity else native.MaintenanceService(name, '', 'item')
    key = '1'*16
    target = dict(Name='P521_SAMPLE', InstanceID=key)
    if svc.revisioned:
        target['Revision'] = 'A'
    if entity and target.keys() - set(edm[entity]):
        raise ValueError(entity)
    for operation in (*native.EVENT_OPERATIONS, 'update'):
        formats = [(True, 'path'), (True, 'odata')]
        if operation != 'update':
            formats.append((False, 'path'))
        for keyed, fmt in formats:
            method, path = native._route(svc, operation, key if keyed else None, fmt)
            op = doc['paths'][path][method.lower()]
            root = native.request_body_schema(op, schemas, method, path)
            if not entity:
                continue
            if method == 'POST':
                op['declared_context_events'] = native.context_events(doc)
                event = events.check(svc, operation, keyed, op, root, schemas)
                body = events.payload(svc, operation, target if keyed else None, root, schemas)
                slot = 'firstEvent' if operation == 'advanced_event' else 'event'
                ctx = 'beforeEventData' if operation == 'advanced_event' else 'data'
                if body[slot] != {'eventName':event} or set(body) != ({slot, ctx} if keyed else {slot}):
                    raise ValueError(path)
                if keyed and native.event_target_echo(json.dumps(body[ctx]), target, svc.revisioned) != 'matched':
                    raise ValueError(path)
                result['events'] = ['New', 'Load']
                result['wire_checks'] += 1
            elif entity in scope.PUT:
                fields = put.check(svc, op, root, schemas)
                required = {'IsFrozen', 'InstanceLocked'} | {k.title() for k in fields}
                if svc.revisioned:
                    required.add('IsRevOfRcd')
                package = dict(name='P521_PACKAGE', instanceId='2'*16)
                actions = {}
                if entity in scope.PACKAGE:
                    actions.update({put.ASSIGN:package, put.REMOVE:[package]})
                if fields:
                    actions[put.EDIT] = {k:'P521' for k in fields}
                args = dict(instance_id=key, expected_name=target['Name'])
                if svc.revisioned:
                    args.update(expected_revision='A')
                if entity in scope.PROFILE:
                    args.update(special_profile='P521_OFFLINE')
                    required.update(special.column(k) for k in special.OUTPUT[entity])
                    required.update(special.SNAPSHOT.get(entity, set()))
                if required - set(edm[entity]) or not actions:
                    raise ValueError(path)
                binding = dict(entity=entity, name=target['Name'], instance_id=key)
                # Bind only the synthetic profile in this standalone validator.
                with patch.dict('os.environ', {special.PREFIX+'P521_OFFLINE':json.dumps(binding)}):
                    for action, value in actions.items():
                        args['fields'] = {'comments':'P521', action:value}
                        _, actual, _, wire = put.payload(svc, args, fields, root, schemas)
                        if actual != action or set(wire) != {'comments', 'objectToChange', action}:
                            raise ValueError(path)
                        result['wire_checks'] += 1
                result.update(put_actions=list(actions), special_profile_required=entity in scope.PROFILE)
            else:
                result['blocker'] = 'event_only'
    return result


async def collect():
    edm = await prior.metadata.metadata(scope.NAMES)
    limit = asyncio.Semaphore(3)
    async def get(name):
        async with limit:
            res = await get_client().get(build_url('/swagger/'+name+'/swagger.json'), headers=get_headers())
            res.raise_for_status()
            return name, res.json()
    try:
        docs = await asyncio.gather(*(get(n) for n in SERVICES))
        return [verify(n, doc, edm) for n, doc in docs]
    finally:
        await close_client()


def register(rows):
    with prior.prev.session() as (schemas, invoke):
        from agent.llm_client import openai_tools
        mapper = prior.audit.Mapper(openai_tools)
        for tool in (UPDATE, EVENT):
            policy = prior.prev.TOOL_POLICIES[tool]
            if not (prior.prev.get_tool_func(tool) and policy.default_visible and policy.always_confirm):
                raise ValueError(tool)
        for row in rows:
            name, entity = row['service'], row['entity']
            if name not in prior.audit.choices(schemas['get_catalog_contract']['entity']):
                raise ValueError(name)
            for action, tool, enabled in [('native_update', UPDATE, row['put_actions']),
                                          ('event', EVENT, row['events']), ('advanced', EVENT, row['events'])]:
                mapped = mapper.native(name, action)[:2]
                if enabled:
                    if entity not in prior.audit.choices(schemas[tool]['entity']) or mapped != ('原生入口', tool):
                        raise ValueError((name, action))
                elif mapped[0] == '原生入口':
                    raise ValueError((name, action))
        for entity in ('Factories', 'OperatorLogs', 'FTPTransports'):
            for op in ('update', 'advanced_event'):
                info = json.loads(invoke('get_catalog_contract', dict(entity=scope.NAMES[entity],
                                                                      operation=op, maintenance=True)))
                expected = op != 'update' or entity in scope.PUT
                if info.get('write_enabled') is not expected:
                    raise ValueError((entity, op))
    report = dict(checked_at=datetime.now(timezone.utc).isoformat(timespec='seconds'), tools=len(schemas),
                  services=len(rows), event_services=sum(bool(r['events']) for r in rows),
                  put_services=sum(bool(r['put_actions']) for r in rows),
                  wire_checks=sum(r['wire_checks'] for r in rows),
                  submission_state='not_submitted', write_permission='unverified')
    print(report)
    (prior.audit.DOCS/'modeling-p5-21-review.json').write_text(json.dumps(dict(report, rows=rows), indent=2)+'\n',
                                                              encoding='utf8')


if __name__ == '__main__':
    logging.disable(logging.INFO)
    register(asyncio.run(collect()))
