"""Only GET Swagger from MES. Inspect contracts via the registered local MCP tools."""
import asyncio
from collections import Counter
import csv
import json
import logging
from pathlib import Path
import sys
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import validate_modeling_p5_25 as prior
from tools import catalog_service_routes as routes, modeling_maintenance as native
from core.http_client import close_client, get_client, build_url, get_headers

OPS = {'event':'perform_event','advanced':'advanced_event','native_update':'update'}
EVENT = 'perform_catalog_maintenance_event'
UPDATE = 'update_catalog_maintenance'


def baseline():
    rows = [r for r in prior.audit.load_rows('modeling-p5-26-routes.csv') if not r['工具']]
    if len(rows)!=85:
        raise ValueError('P5-26 基线变化')
    return rows


def reconcile(mapper):
    ledger = prior.audit.load_rows(prior.LEDGER)
    _, counts = prior.reconcile(mapper,{(r['分组'],r['归一化操作']):r['P5-24状态'] for r in ledger})
    rows = []
    for row in baseline():
        group,path,action = row['分组'],row['归一化操作'],row['动作']
        state,tool,note = mapper.match(group,path,action)
        mode = routes.mode(group,OPS[action],'{key}' in path)
        if mode=='bound_load':
            state,tool,mode=row['当前映射'],'',None
        if mode:
            if state!='原生入口' or tool!=(UPDATE if action=='native_update' else EVENT):
                raise ValueError((path,state,tool))
        else:
            if state in prior.audit.ENTRY or tool:
                raise ValueError(path)
            note = routes.blocker(group,OPS[action],'{key}' in path)
        rows.append([group,path,action,state,tool,mode,note])
    added = Counter(r[5] for r in rows if r[5])
    report = {k:counts[k] for k in ('total','covered','remaining','remaining_actions')}
    previous=json.loads((prior.audit.DOCS/'modeling-p5-29-review.json').read_text(encoding='utf8'))
    report['remaining_actions']['delete']=previous['remaining_actions']['delete']
    report.update(covered=previous['covered']+sum(added.values()), remaining=previous['remaining']-sum(added.values()))
    report.update(modes=added,added=sum(added.values()),native_remaining=len(rows)-sum(added.values()))
    return rows,report


async def download():
    docs = {}
    try:
        for group in sorted({r['分组'] for r in baseline()}):
            response = await get_client().get(build_url('/swagger/'+group+'/swagger.json'),headers=get_headers())
            response.raise_for_status()
            docs[group] = response.json()
        return docs
    finally:
        await close_client()


def inspect(docs):
    async def read(group,method,path):
        doc = docs[group]
        op = doc['paths'][path][method.lower()]
        return dict(op,declared_context_events=native.context_events(doc)),doc['components']['schemas']

    with prior.prev.session() as (schemas,invoke),patch.object(native,'read_operation_contract',read):
        from agent.llm_client import openai_tools
        rows,report = reconcile(prior.audit.Mapper(openai_tools))
        for name in (EVENT,UPDATE):
            if not prior.prev.get_tool_func(name) or not prior.prev.TOOL_POLICIES[name].always_confirm:
                raise ValueError(name)
        checks = 0
        for row in rows:
            g,path,action,state,tool,mode,note = row
            keyed = '{key}' in path
            args = dict(entity=g,operation=OPS[action],keyed=keyed,maintenance=True,native_scope=mode or 'review')
            info = json.loads(invoke('get_catalog_contract',args))
            children = info.get('concrete_entities',[])
            if info.get('concrete_entity_required') and not children:
                raise ValueError(path)
            for child in children or [None]:
                item = json.loads(invoke('get_catalog_contract',dict(args,concrete_entity=child))) if child else info
                if (item.get('method','')+' '+item.get('path','')!=path or item.get('write_enabled') is not bool(mode)
                        or item.get('submission_state')!='not_submitted'):
                    raise ValueError((path,child,list(item)))
                checks += 1
            row.append(' | '.join(children))
        report.update(tools=len(schemas),services=len(docs),contract_checks=checks,submission_state='not_submitted')
    return rows,report


def run():
    rows,report = inspect(asyncio.run(download()))
    docs = prior.audit.DOCS
    with (docs/'modeling-p5-30-routes.csv').open('w',encoding='utf-8-sig',newline='') as f:
        writer = csv.writer(f,lineterminator='\n')
        writer.writerow(['分组','归一化操作','动作','映射','工具','native_scope','范围或阻塞原因','可选子类'])
        writer.writerows(rows)
    (docs/'modeling-p5-30-review.json').write_text(json.dumps(report,indent=2)+'\n',encoding='utf8')
    print(report)


if __name__=='__main__':
    logging.disable(logging.INFO)
    run()
