"""Read-only review of the 26 remaining native operations. No Load or PUT."""
import asyncio
import csv
import json
import logging
from pathlib import Path
import sys
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from scripts import validate_modeling_p5_30 as previous
from tools import catalog_bound_load as bound, catalog_service_routes as routes
from tools.production_reporting import sql_number

prior=previous.prior
native=previous.native


def baseline():
    rows=[r for r in prior.audit.load_rows('modeling-p5-30-routes.csv') if not r['工具']]
    if len(rows)!=26:
        raise ValueError('P5-30 基线变化')
    return rows


def reconcile(mapper):
    ledger=prior.audit.load_rows(prior.LEDGER)
    _,counts=prior.reconcile(mapper,{(r['分组'],r['归一化操作']):r['P5-24状态'] for r in ledger})
    rows=[]
    for item in baseline():
        g,path,a=item['分组'],item['归一化操作'],item['动作']
        status,tool,note=mapper.match(g,path,a)
        enabled=g in bound.GROUPS and a in ('event','advanced') and '{key}' in path
        if enabled:
            if (status,tool)!=('原生入口',previous.EVENT) or 'bound_load' not in note:
                raise ValueError(path)
            note=bound.describe(g)['support_note']
        elif status in prior.audit.ENTRY or tool:
            raise ValueError(path)
        else:
            note=routes.blocker(g,previous.OPS[a],'{key}' in path)
        rows.append([g,path,a,status,tool,'bound_load' if enabled else 'review',note])
    report={k:counts[k] for k in ('total','covered','remaining','remaining_actions')}
    added=sum(bool(r[4]) for r in rows)
    previous_totals=json.loads((prior.audit.DOCS/'modeling-p5-32-review.json').read_text(encoding='utf8'))
    for action in ('delete','update','revise'):
        report['remaining_actions'][action]=previous_totals['remaining_actions'][action]
    report.update(covered=previous_totals['covered']+added,remaining=previous_totals['remaining']-added,
                  added=added,native_remaining=len(rows)-added)
    return rows,report


async def collect():
    docs={}
    try:
        for g in sorted({r['分组'] for r in baseline()}):
            res=await previous.get_client().get(previous.build_url('/swagger/'+g+'/swagger.json'),
                                                headers=previous.get_headers())
            res.raise_for_status()
            docs[g]=res.json()
        totals={}
        for entity in bound.PARENTS:
            row,=await bound.query_rows(bound.sql(entity))
            totals[entity]=sql_number(row['N'],'count',integer=True)
        return docs,totals
    finally:
        await previous.close_client()


def run():
    docs,totals=asyncio.run(collect())
    async def read(g,method,path):
        d=docs[g]
        op=d['paths'][path][method.lower()]
        return dict(op,declared_context_events=native.context_events(d)),d['components']['schemas']
    with prior.prev.session() as (schemas,invoke),patch.object(native,'read_operation_contract',read):
        from agent.llm_client import openai_tools
        rows,report=reconcile(prior.audit.Mapper(openai_tools))
        if not prior.prev.TOOL_POLICIES[previous.EVENT].always_confirm:
            raise ValueError(previous.EVENT)
        checks=0
        for row in rows:
            g,path,a,status,tool,mode,note=row
            keyed='{key}' in path
            for fmt in (['path','odata'] if keyed else ['path']):
                args=dict(entity=g,operation=previous.OPS[a],maintenance=True,keyed=keyed,key_format=fmt,native_scope=mode)
                info=json.loads(invoke('get_catalog_contract',args))
                expected=path if fmt=='path' else path.replace('/{key}','({key})')
                if (info.get('method','')+' '+info.get('path','')!=expected or info.get('write_enabled') is not bool(tool)
                        or info.get('submission_state')!='not_submitted' or (tool and info.get('allowed_events')!=['Load'])
                        or (not tool and not info.get('missing_evidence'))):
                    raise ValueError((g,path,fmt,list(info)))
                checks+=1
            row.append(' | '.join(info.get('missing_evidence',[])))
        report.update(tools=len(schemas),contract_checks=checks,wip_parent_links=totals,submission_state='not_submitted')
    folder=prior.audit.DOCS
    with (folder/'modeling-p5-33-routes.csv').open('w',encoding='utf-8-sig',newline='') as f:
        writer=csv.writer(f,lineterminator='\n')
        writer.writerow(['分组','归一化操作','动作','映射','工具','native_scope','适用范围','缺失证据'])
        writer.writerows(rows)
    (folder/'modeling-p5-33-review.json').write_text(json.dumps(report,indent=2)+'\n',encoding='utf8')
    print(report)


if __name__=='__main__':
    logging.disable(logging.INFO)
    run()
