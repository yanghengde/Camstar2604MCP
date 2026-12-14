"""Read Swagger and build synthetic requests. No service events or writes."""
import asyncio
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import validate_modeling_p5_20 as prior
from tools import catalog_context_events as ctx, modeling_maintenance as native
from core.http_client import get_client, build_url, get_headers, close_client

TOOL = 'perform_catalog_maintenance_event'


def sample(group, keyed):
    data = {}
    for i, (k, entities) in enumerate(ctx.shape(group).items()):
        data[k] = dict(entity=entities[0], instance_id=str(i+1)*16, name='P522_'+k)
        if k == 'related' and group in ctx.DRAFTS:
            data[k]['revision'] = 'A'
    if group == ctx.PAGE:
        data['workspace_id'] = 1
    if group == ctx.CALENDAR:
        data.update(shift_start='2026-12-01T00:00:00+08:00', shift_end='2026-12-02T00:00:00+08:00')
    args = dict(context=data, event_name='Load' if keyed else 'New')
    if keyed:
        args['instance_id'] = '1'*16 if group == ctx.CALENDAR else '3'*16
    return args


def verify(group, doc):
    svc = native.MaintenanceService(group, '', 'item')
    schemas = doc['components']['schemas']
    paths = []
    for op in native.EVENT_OPERATIONS:
        for keyed, fmt in [(True, 'path'), (True, 'odata'), (False, 'path')]:
            if not ctx.supported(group, op, keyed):
                continue
            args = sample(group, keyed)
            method, path = native._route(svc, op, args.get('instance_id'), fmt)
            operation = doc['paths'][path][method.lower()]
            operation['declared_context_events'] = native.context_events(doc)
            root = native.request_body_schema(operation, schemas, method, path)
            slots = ctx.check(group, op, keyed, operation, root, schemas)
            data = ctx.prepare(group, keyed, args)
            body = ctx.payload(group, args, slots, data, root, schemas)
            if set(body) != set(slots) or body[slots[0]] != {'eventName':args['event_name']}:
                raise ValueError(path)
            if keyed and body[slots[1]]['objectToChange']['instanceId'] != args['instance_id']:
                raise ValueError(path)
            paths.append(path)
    return dict(service=group, paths=paths, context_fields=ctx.describe(group, True)['context_fields'])


async def collect():
    try:
        rows = []
        for name in sorted(ctx.scope.CONTEXT):
            res = await get_client().get(build_url('/swagger/'+name+'/swagger.json'), headers=get_headers())
            res.raise_for_status()
            rows.append(verify(name, res.json()))
        return rows
    finally:
        await close_client()


def register(rows):
    with prior.prev.session() as (schemas, invoke):
        from agent.llm_client import openai_tools
        mapper = prior.audit.Mapper(openai_tools)
        policy = prior.prev.TOOL_POLICIES[TOOL]
        if not (prior.prev.get_tool_func(TOOL) and policy.always_confirm and policy.default_visible
                and 'context' in schemas[TOOL]):
            raise ValueError(TOOL)
        for row in rows:
            group = row['service']
            if group not in prior.audit.choices(schemas[TOOL]['entity']):
                raise ValueError(group)
            for op in ('PerformEvent','AdvancedPerformEvent'):
                for suffix in ('/', '/{key}/'):
                    path = '/api/'+group+suffix+op
                    action = prior.audit.action_of(group, 'POST', path)
                    mapped = mapper.match(group, 'POST '+path, action)
                    if (mapped[:2] == ('原生入口', TOOL)) != (path in row['paths']):
                        raise ValueError(path)
            info = json.loads(invoke('get_catalog_contract', dict(entity=group, maintenance=True,
                                                                  operation='perform_event', keyed=True)))
            if info.get('context_fields') != row['context_fields']:
                raise ValueError(group)
    result = dict(checked_at=datetime.now(timezone.utc).isoformat(timespec='seconds'), tools=len(schemas),
                  services=len(rows), wire_checks=sum(len(r['paths']) for r in rows),
                  normalized_paths=sum(len({p.replace('({key})','/{key}') for p in r['paths']}) for r in rows),
                  submission_state='not_submitted', write_permission='unverified')
    print(result)
    (prior.audit.DOCS/'modeling-p5-22-review.json').write_text(json.dumps(dict(result, rows=rows),
                                                          ensure_ascii=False, indent=2)+'\n', encoding='utf8')


if __name__ == '__main__':
    logging.disable(logging.INFO)
    register(asyncio.run(collect()))
