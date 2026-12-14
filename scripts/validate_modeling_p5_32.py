"""GET Swagger and inspect registered MCP contracts. Never submit a Modeling write."""
import asyncio
import csv
import json
import logging
from pathlib import Path
import sys
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from scripts import validate_modeling_p5_25 as prior
from tools import catalog_typed_base as typed


def reconcile(mapper):
    ledger=prior.audit.load_rows(prior.LEDGER)
    _,counts=prior.reconcile(mapper,{(r['分组'],r['归一化操作']):r['P5-24状态'] for r in ledger})
    rows=[]
    for row in prior.audit.load_rows('modeling-p5-28-writes.csv'):
        if row['直接入口']:
            continue
        g,path,a=row['实体'],row['归一化操作'],row['动作']
        status,tool,note=mapper.match(g,path,a)
        options=typed.choices(g,a)
        if (g,a) in typed.P535:
            status,tool,options=row['直接映射'],'',()
        if options:
            if (status,tool)!=('参数匹配',a+'_catalog_item') or not set(options)<=set(row['可选子类'].split(' | ')):
                raise ValueError(path)
        elif tool or status in prior.audit.ENTRY:
            raise ValueError(path)
        rows.append([g,path,a,status,tool,' | '.join(options),note if options else typed.reason(g,a),row['可选子类']])
    if len(rows)!=32:
        raise ValueError('P5-28 基线变化')
    report={k:counts[k] for k in ('total','covered','remaining','remaining_actions')}
    added=sum(bool(r[4]) for r in rows)
    previous=json.loads((prior.audit.DOCS/'modeling-p5-31-review.json').read_text(encoding='utf8'))
    for key in ('event','advanced','native_update','revise','update'):
        report['remaining_actions'][key]=previous['remaining_actions'][key]
    for r in rows:
        if r[4]:
            report['remaining_actions'][r[2]]-=1
    report.update(covered=previous['covered']+added,remaining=previous['remaining']-added,
                  added=added,write_remaining=len(rows)-added)
    return rows,report


async def collect():
    docs={}
    try:
        for r in prior.audit.load_rows('modeling-p5-28-writes.csv'):
            g=r['实体']
            if not r['直接入口'] and g not in docs:
                res=await typed.http_client.get_client().get(typed.http_client.build_url('/swagger/'+g+'/swagger.json'),
                                                            headers=typed.http_client.get_headers())
                res.raise_for_status()
                docs[g]=res.json()
        for child in sorted(set(sum(typed.CHILDREN.values(),()))):
            if await typed.query_rows(typed.sql(child,'1'*16)+' AND 1=0')!=[]:
                raise ValueError(child)
        return docs
    finally:
        await typed.http_client.close_client()


def run():
    docs=asyncio.run(collect())
    async def read(group,method,path):
        doc=docs[group]
        return doc['paths'][path][method.lower()],doc['components']['schemas']
    with prior.prev.session() as (schemas,invoke),patch.object(typed.native,'read_operation_contract',read):
        from agent.llm_client import openai_tools
        rows,report=reconcile(prior.audit.Mapper(openai_tools))
        checks=0
        for g,path,a,_,tool,_,_,_ in rows:
            if tool and (not prior.prev.TOOL_POLICIES[tool].always_confirm or not prior.prev.get_tool_func(tool)):
                raise ValueError(tool)
            for child in (None,*typed.choices(g,a)):
                args=dict(entity=g,operation=a,typed_base=True,concrete_entity=child)
                info=json.loads(invoke('get_catalog_contract',args))
                if (info.get('method','')+' '+info.get('path','')!=path or info.get('write_enabled') is not bool(child)
                        or info.get('submission_state')!='not_submitted'):
                    raise ValueError((g,path,child,list(info)))
                checks+=1
        report.update(tools=len(schemas),contract_checks=checks,submission_state='not_submitted')
    folder=prior.audit.DOCS
    with (folder/'modeling-p5-32-writes.csv').open('w',encoding='utf-8-sig',newline='') as f:
        writer=csv.writer(f,lineterminator='\n')
        writer.writerow(['实体','归一化操作','动作','映射','直接工具','直连子类','范围或限制','既有子类分派'])
        writer.writerows(rows)
    (folder/'modeling-p5-32-review.json').write_text(json.dumps(report,indent=2)+'\n',encoding='utf8')
    print(report)


if __name__=='__main__':
    logging.disable(logging.INFO)
    run()
