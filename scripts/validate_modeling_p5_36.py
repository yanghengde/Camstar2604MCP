"""Read-only Swagger and MCP registry check for the 50 P5-35 carryovers."""
import asyncio
import csv
import logging
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from scripts import validate_modeling_p5_25 as prior
from tools import catalog_approved as approved
from core import http_client


def reconcile(mapper):
    rows=[r for r in prior.audit.load_rows('modeling-p5-backlog.csv') if r['P5-35状态']=='待补证']
    seen=set()
    for r in rows:
        g,a,path=r['分组'],r['动作'],r['归一化操作']
        key=g,a,'{key}' in path
        tool=approved.TOOLS[a]
        if key in seen or ' '.join(approved.ROUTES[key])!=path:
            raise ValueError(path)
        seen.add(key)
        for name in (tool,'get_catalog_contract'):
            if not mapper.accepts(name,g) or 'approved_request' not in mapper.tools[name]:
                raise ValueError((name,g))
        if not prior.prev.TOOL_POLICIES[tool].always_confirm:
            raise ValueError(tool)
    if seen!=approved.ROUTES.keys() or len(rows)!=50:
        raise ValueError('P5-35 baseline')
    return rows


async def collect(rows):
    limit=asyncio.Semaphore(4)
    async def inspect(g):
        async with limit:
            response=await http_client.get_client().get(http_client.build_url('/swagger/'+g+'/swagger.json'),
                                                       headers=http_client.get_headers())
            response.raise_for_status()
            doc=response.json()
            for r in rows:
                if r['分组']!=g:
                    continue
                method,path=r['归一化操作'].split()
                op=doc['paths'][path][method.lower()]
                approved.validate_path(op,r['动作'],'{key}' in path)
                if '200' not in op['responses']:
                    raise ValueError(path)
                schema={} if method=='DELETE' else approved.native.request_body_schema(
                    op,doc['components']['schemas'],method,path)
                action=r['动作']
                if action in ('event','advanced','delete'):
                    slot='event' if action=='event' else 'firstEvent'
                    payload=None if action=='delete' else {slot:{'eventName':'Load'}}
                    approved.validate_body(g,action,dict(body=payload),op,doc['components']['schemas'],path)
                if g=='SetSessionFilterTags' and action in ('create','update'):
                    approved.validate_body(g,action,dict(body={'filterTagsSession':'fixture'},name=approved.CAMSTAR_USERNAME,
                                           observer=g,revision=None,projection=['FilterTagsSession']),
                                           op,doc['components']['schemas'],path)
                required=schema.get('required',[])
                conflicts=[k for k in required if schema['properties'][k].get('readOnly')]
                r.update(入口=approved.TOOLS[r['动作']],必填=' | '.join(required),
                         必填只读冲突=' | '.join(conflicts),现场提交='未提交')
    try:
        await asyncio.gather(*(inspect(g) for g in sorted({r['分组'] for r in rows})))
    finally:
        await http_client.close_client()


if __name__=='__main__':
    logging.disable(logging.INFO)
    from agent.llm_client import register_tools
    rows=reconcile(prior.audit.Mapper(asyncio.run(register_tools())))
    asyncio.run(collect(rows))
    with (prior.audit.DOCS/'modeling-p5-36-routes.csv').open('w',encoding='utf-8-sig',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=['分组','动作','归一化操作','入口','必填','必填只读冲突','现场提交','P5-35入口或限制'],
                              extrasaction='ignore',lineterminator='\n')
        writer.writeheader()
        writer.writerows(rows)
    print(len(rows),'routes checked, no submissions')
