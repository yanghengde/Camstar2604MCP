"""Review 40 paths with GET Swagger and zero-row dependency SELECTs only."""
import asyncio
import csv
import json
import logging
from pathlib import Path
import sys
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from scripts import validate_modeling_p5_25 as prior
from tools import catalog_guarded_delete as guarded


def reconcile(mapper):
    ledger = prior.audit.load_rows(prior.LEDGER)
    _, totals = prior.reconcile(mapper,{(r['分组'],r['归一化操作']):r['P5-24状态'] for r in ledger})
    rows=[]
    for item in prior.audit.load_rows('modeling-p5-27-delete.csv'):
        if item['工具']:
            continue
        g,path=item['实体'],item['归一化操作']
        status,tool,note=mapper.match(g,path,'delete')
        if g in guarded.ENTITIES:
            if (status,tool)!=('参数匹配','delete_catalog_item'):
                raise ValueError(g)
            note=guarded.contract(g)['support_note']
        elif g in guarded.typed.ROUTES and tool=='delete_catalog_item':
            status,tool,note=item['当前映射'],'',item['范围或限制']
        elif tool or status in prior.audit.ENTRY:
            raise ValueError(g)
        rows.append([g,path,status,tool,note,' | '.join(guarded.references(g)) if tool else ''])
    if len(rows)!=40 or {r[0] for r in rows if r[3]}!=guarded.ENTITIES:
        raise ValueError('DELETE 基线变化')
    report={k:totals[k] for k in ('total','covered','remaining','remaining_actions')}
    previous=json.loads((prior.audit.DOCS/'modeling-p5-30-review.json').read_text(encoding='utf8'))
    report.update(covered=previous['covered']+len(guarded.ENTITIES),remaining=previous['remaining']-len(guarded.ENTITIES),
                  remaining_actions=dict(previous['remaining_actions'],delete=len(rows)-len(guarded.ENTITIES)))
    report.update(added=len(guarded.ENTITIES),delete_remaining=len(rows)-len(guarded.ENTITIES))
    return rows,report


async def collect():
    docs={}
    try:
        for row in prior.audit.load_rows('modeling-p5-27-delete.csv'):
            if not row['工具']:
                g=row['实体']
                path='/api/'+g+'/{key}'
                docs[g,path]=await guarded.native.read_operation_contract(g,'DELETE',path)
                if g in guarded.ENTITIES and await guarded.query_rows(guarded.sql(g))!=[]:
                    raise ValueError(g)
    finally:
        await guarded.http_client.close_client()
    return docs


def run():
    docs=asyncio.run(collect())
    async def read(g,method,path):
        if method!='DELETE':
            raise ValueError(method)
        return docs[g,path]
    with prior.prev.session() as (schemas,invoke),patch.object(guarded.native,'read_operation_contract',read):
        from agent.llm_client import openai_tools
        rows,report=reconcile(prior.audit.Mapper(openai_tools))
        policy=prior.prev.TOOL_POLICIES['delete_catalog_item']
        if not policy.always_confirm or policy.effect!='delete':
            raise ValueError('delete policy')
        for g,path,_,tool,_,_ in rows:
            info=json.loads(invoke('get_catalog_contract',dict(entity=g,operation='delete')))
            if info.get('write_enabled') is not bool(tool or g in guarded.typed.DIRECT) or 'DELETE '+info.get('path','')!=path:
                raise ValueError(g)
            if tool and (not info['deletion_profile_required'] or info['checked_references']!=list(guarded.references(g))):
                raise ValueError(g)
        report.update(tools=len(schemas),contracts=len(rows),sql_checks=len(guarded.ENTITIES),submission_state='not_submitted')
    docs=prior.audit.DOCS
    with (docs/'modeling-p5-31-delete.csv').open('w',encoding='utf-8-sig',newline='') as f:
        writer=csv.writer(f,lineterminator='\n')
        writer.writerow(['实体','归一化操作','映射','工具','范围或限制','检查项'])
        writer.writerows(rows)
    (docs/'modeling-p5-31-review.json').write_text(json.dumps(report,indent=2)+'\n',encoding='utf8')
    print(report)


if __name__=='__main__':
    logging.disable(logging.INFO)
    run()
