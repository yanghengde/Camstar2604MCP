"""Only Swagger and EDM GETs. Construct six wire requests per service without POST."""
import asyncio
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from scripts import audit_modeling_p3 as audit, validate_modeling_p5_7 as prev, validate_modeling_p5_16 as metadata
from tools import catalog_events as events, modeling_maintenance as native
from core.http_client import get_client, build_url, get_headers, close_client


async def check_all():
    edm = await metadata.metadata(events.ROUTES)
    limit = asyncio.Semaphore(3)
    client = get_client()
    async def one(entity):
        svc = events.service(entity)
        async with limit:
            res = await client.get(build_url('/swagger/'+svc.name+'/swagger.json'),headers=get_headers())
            res.raise_for_status()
            doc = res.json()
        schemas = doc['components']['schemas']
        target = dict(InstanceID='1'*16, Name='P519_SAMPLE')
        if svc.revisioned:
            target.update(Revision='A')
        if target.keys() - edm[entity]:
            raise ValueError(entity + ' identity')
        for operation in native.EVENT_OPERATIONS:
            for keyed, fmt in [(False,'path'),(True,'path'),(True,'odata')]:
                method, path = native._route(svc,operation,target['InstanceID'] if keyed else None,fmt)
                op = doc['paths'][path][method.lower()]
                op['declared_context_events'] = native.context_events(doc)
                root = native.request_body_schema(op,schemas,method,path)
                try:
                    event = events.check(svc,operation,keyed,op,root,schemas)
                    payload = events.payload(svc,operation,target if keyed else None,root,schemas)
                    slot,ctx = ('event','data') if operation=='perform_event' else ('firstEvent','beforeEventData')
                    expected = {slot:dict(eventName=event)}
                    if keyed:
                        ref = dict(instanceId=target['InstanceID'],name=target['Name'])
                        if svc.revisioned:
                            ref.update(revision='A',useROR=False)
                        expected[ctx]=dict(objectToChange=ref)
                    if payload != expected:
                        raise ValueError
                except (ValueError,TypeError,KeyError) as exc:
                    raise ValueError(path + ' ' + str(exc)) from exc
        return dict(entity=entity,service=svc.name,revisioned=svc.revisioned,wire_checks=6)
    try:
        rows = await asyncio.gather(*(one(g) for g in events.ROUTES),return_exceptions=True)
        errors = [str(e) for e in rows if isinstance(e,Exception)]
        if errors:
            raise ValueError(str((len(errors),errors[:10])))
        return rows
    finally:
        await close_client()


def verify_registration(rows):
    tool = 'perform_catalog_maintenance_event'
    with prev.session() as (schemas, invoke):
        from agent.llm_client import openai_tools
        mapper = audit.Mapper(openai_tools)
        policy = prev.TOOL_POLICIES[tool]
        if not (prev.get_tool_func(tool) and policy.default_visible and policy.always_confirm):
            raise ValueError(tool)
        for row in rows:
            for name in (tool,'get_catalog_contract'):
                if row['entity'] not in audit.choices(schemas[name]['entity']):
                    raise ValueError((row,name))
            for action in ('event','advanced'):
                if mapper.native(row['service'],action)[:2] != ('原生入口',tool):
                    raise ValueError(row)
        for entity in ['Customers','TaskLists','PriorityCodes']:
            for op in native.EVENT_OPERATIONS:
                for keyed in (False,True):
                    info = json.loads(invoke('get_catalog_contract',dict(entity=entity,operation=op,
                                                                         maintenance=True,keyed=keyed)))
                    if info.get('allowed_events') != (['Load'] if keyed else ['New']):
                        raise ValueError((entity,op,keyed))
    report = dict(checked_at=datetime.now(timezone.utc).isoformat(timespec='seconds'),tools=len(schemas),
                  services=len(rows),normalized_paths=4*len(rows),wire_checks=6*len(rows),
                  submission_state='not_submitted',write_permission='unverified')
    print(report)
    (audit.DOCS/'modeling-p5-19-review.json').write_text(json.dumps(dict(report,rows=rows),indent=2)+'\n',encoding='utf8')


if __name__=='__main__':
    logging.disable(logging.INFO)
    verify_registration(asyncio.run(check_all()))
