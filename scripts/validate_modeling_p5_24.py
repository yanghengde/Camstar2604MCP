"""GET contracts and EDM, construct security events locally. No MES event submission."""
import asyncio
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import validate_modeling_p5_20 as prior
from tools import catalog_security_events as security, modeling_maintenance as native
from core.http_client import get_client, build_url, get_headers, close_client

TOOL = 'perform_catalog_maintenance_event'


def sample(group, keyed, subject=None):
    args = dict(event_name='Load' if keyed else 'New')
    if keyed:
        args.update(instance_id='1'*16, expected_name='P524_SAMPLE')
    if group == security.PERMISSIONS:
        args.update(context=dict(permission_type=1))
    if group in security.V4:
        args.update(event_name='Load',context=dict(subject_entity=subject,subject_id='1'*16,
                                                   subject_name='P524_SAMPLE'))
        if group == security.SERVICE:
            args['context']['service_name']='EmployeeMaint'
            args['event_name']=security.SUBJECTS[subject][2]
    return args


def verify(group, doc):
    svc = native.MaintenanceService(group,'','item')
    schemas = doc['components']['schemas']
    paths = {}
    checks = 0
    for operation in native.EVENT_OPERATIONS:
        for keyed, fmt in [(True,'path'),(True,'odata'),(False,'path')]:
            allowed = security.allowed(group,operation,keyed)
            if not allowed:
                continue
            method, path = native._route(svc,operation,'1'*16 if keyed else None,fmt)
            op = doc['paths'][path][method.lower()]
            op['declared_context_events'] = native.context_events(doc,security=group==security.SERVICE)
            root = native.request_body_schema(op, schemas, method, path)
            slots = security.check(group, operation, keyed, op, root, schemas)
            for subject in (security.SUBJECTS if group in security.V4 else [None]):
                args = sample(group,keyed,subject)
                _, data = security.prepare(group, operation, keyed, args)
                body = security.payload(group,slots,args['event_name'],data,root,schemas)
                if set(body) != ({slots[0],slots[1]} if data else {slots[0]}) or body[slots[0]] != dict(eventName=args['event_name']):
                    raise ValueError(path)
                if subject and (data['maintenanceLevel'] not in (1,2)
                                or len(set(data) & {'userName','groupName'})!=1):
                    raise ValueError(group)
                checks += 1
            paths[path.replace('({key})','/{key}')] = allowed
    return dict(service=group, paths=paths, wire_checks=checks, permission_changes_enabled=False)


async def collect():
    entities = set(security.NAMED.values()) | security.SUBJECTS.keys()
    edm = await prior.metadata.metadata(entities)
    if any({'InstanceID','Name'} - edm[e] for e in entities):
        raise ValueError('identity fields')
    try:
        rows = []
        for group in sorted(security.scope.SECURITY):
            res = await get_client().get(build_url('/swagger/'+group+'/swagger.json'), headers=get_headers())
            res.raise_for_status()
            rows.append(verify(group,res.json()))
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
            if (group not in prior.audit.choices(schemas[TOOL]['entity'])
                    or group in prior.audit.choices(schemas['update_catalog_maintenance']['entity'])):
                raise ValueError(group)
            for endpoint in ('PerformEvent','AdvancedPerformEvent'):
                for suffix in ('/', '/{key}/'):
                    path = '/api/'+group+suffix+endpoint
                    action = prior.audit.action_of(group,'POST',path,native=True)
                    mapped = mapper.match(group,'POST '+path,action)
                    if (mapped[:2]==('原生入口', TOOL)) != (path in row['paths']):
                        raise ValueError(path)
            info = json.loads(invoke('get_catalog_contract',dict(entity=group, maintenance=True,
                                operation='advanced_event',keyed=group in security.NAMED)))
            if info.get('allowed_events') != security.allowed(group,'advanced_event',group in security.NAMED):
                raise ValueError(group)
    result = dict(checked_at=datetime.now(timezone.utc).isoformat(timespec='seconds'), tools=len(schemas),
                  services=len(rows), wire_checks=sum(r['wire_checks'] for r in rows),
                  normalized_paths=sum(len(r['paths']) for r in rows), submission_state='not_submitted',
                  permission_changes_enabled=False)
    print(result)
    (prior.audit.DOCS/'modeling-p5-24-review.json').write_text(json.dumps(dict(result,rows=rows),indent=2)+'\n',
                                                              encoding='utf8')


if __name__ == '__main__':
    logging.disable(logging.INFO)
    register(asyncio.run(collect()))
