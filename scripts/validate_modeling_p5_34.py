"""Review 25 paths with GET Swagger and read-only dependency and metadata SELECTs."""
import asyncio
import csv
import json
import logging
from pathlib import Path
import sys
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from scripts import validate_modeling_p5_25 as prior
from tools import catalog_guarded_delete as guarded, catalog_typed_delete as typed

TARGETS=typed.DIRECT.union(*typed.BASES.values())


def reconcile(mapper):
    ledger = prior.audit.load_rows(prior.LEDGER)
    _, totals = prior.reconcile(mapper,{(r['分组'],r['归一化操作']):r['P5-24状态'] for r in ledger})
    rows=[]
    for item in prior.audit.load_rows('modeling-p5-31-delete.csv'):
        if item['工具']:
            continue
        g,path=item['实体'],item['归一化操作']
        status,tool,note=mapper.match(g,path,'delete')
        targets=typed.BASES.get(g,(g,))
        if g in typed.ROUTES:
            if (status,tool)!=('参数匹配','delete_catalog_item'):
                raise ValueError(g)
            note=typed.NOTES[g]
        elif tool or status in prior.audit.ENTRY:
            raise ValueError(g)
        checks={t:guarded.references(t) for t in targets} if tool else {}
        rows.append([g,path,status,tool,note,json.dumps(checks) if checks else ''])
    if len(rows)!=25 or {r[0] for r in rows if r[3]}!=typed.ROUTES:
        raise ValueError('DELETE 基线变化')
    report={k:totals[k] for k in ('total','covered','remaining','remaining_actions')}
    previous=json.loads((prior.audit.DOCS/'modeling-p5-33-review.json').read_text(encoding='utf8'))
    report.update(covered=previous['covered']+len(typed.ROUTES),remaining=previous['remaining']-len(typed.ROUTES),
                  remaining_actions=dict(previous['remaining_actions'],delete=totals['remaining_actions']['delete']))
    report.update(added=len(typed.ROUTES),delete_remaining=len(rows)-len(typed.ROUTES))
    if report['remaining_actions']['delete']!=report['delete_remaining']:
        raise ValueError('DELETE 总数不符')
    return rows,report


async def collect():
    docs={}
    try:
        for row in prior.audit.load_rows('modeling-p5-31-delete.csv'):
            if not row['工具']:
                g=row['实体']
                path='/api/'+g+'/{key}'
                docs[g,path]=await guarded.native.read_operation_contract(g,'DELETE',path)
        for g in sorted(TARGETS):
            if await guarded.query_rows(guarded.sql(g))!=[] or await guarded.query_rows(guarded.unknown_references(g))!=[]:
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
        count=0
        for g,path,_,tool,_,_ in rows:
            for child in (None,*typed.BASES.get(g,())):
                args=dict(entity=g,operation='delete',typed_base=g in typed.BASES)
                if child:
                    args.update(concrete_entity=child)
                info=json.loads(invoke('get_catalog_contract',args))
                count+=1
                enabled=bool(child or g in typed.DIRECT)
                if info.get('write_enabled') is not enabled or 'DELETE '+info.get('path','')!=path:
                    raise ValueError((g,child))
                if enabled and (not info['deletion_profile_required'] or not info['verified_tls_required']
                                or info['checked_references']!=list(guarded.references(child or g))):
                    raise ValueError((g,child))
        report.update(tools=len(schemas),swagger_paths=len(docs),contracts=count,sql_checks=len(TARGETS),metadata_checks=len(TARGETS),
                      submission_state='not_submitted')
    docs=prior.audit.DOCS
    with (docs/'modeling-p5-34-delete.csv').open('w',encoding='utf-8-sig',newline='') as f:
        writer=csv.writer(f,lineterminator='\n')
        writer.writerow(['实体','归一化操作','映射','工具','范围或限制','检查项'])
        writer.writerows(rows)
    (docs/'modeling-p5-34-review.json').write_text(json.dumps(report,indent=2)+'\n',encoding='utf8')
    print(report)


if __name__=='__main__':
    logging.disable(logging.INFO)
    run()
