"""Reconcile the 14 P5-29 routes. Only Swagger and SPC GETs reach MES."""
import asyncio
import csv
import json
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import validate_modeling_p5_25 as prior
from tools import catalog_restricted_reads as reads, document_files as files
from core.http_client import close_client


async def file_contracts():
    try:
        items = [await files._file_contract('CreateDocuments','Documents',service=True),
                 await files._file_contract('Upload','files'),
                 await files.service_download_contract(True),
                 await files.service_download_contract(False)]
        return {item['method']+' '+item['path'] for item in items}
    finally:
        await close_client()


def reconcile(mapper):
    ledger = prior.audit.load_rows(prior.LEDGER)
    baseline = {(r['分组'], r['归一化操作']): r['P5-24状态'] for r in ledger}
    current, counts = prior.reconcile(mapper, baseline)
    rows = []
    for row, old in zip(current, ledger, strict=True):
        g, path, action, _, status, tool, _, _, note = row
        if old['当前映射'] in prior.audit.ENTRY or action not in (
                'upload','service_create','service_download','selection_values','list','get','count'):
            continue
        if status not in prior.audit.ENTRY or not tool:
            raise ValueError(path)
        rows.append([g, path, action, status, tool, note])
    if len(rows) != 14:
        raise ValueError('P5-29 清单变化')
    # Preserve the scope of this historical report after native route expansion.
    previous = json.loads((prior.audit.DOCS/'modeling-p5-28-review.json').read_text(encoding='utf8'))
    from collections import Counter
    actions = Counter(r[2] for r in current if r[4] not in prior.audit.ENTRY and r[2] in ('delete','create','update','revise'))
    actions['delete']=sum(not row['工具'] for row in prior.audit.load_rows('modeling-p5-27-delete.csv'))
    actions.update(r['动作'] for r in prior.audit.load_rows('modeling-p5-26-routes.csv') if not r['工具'])
    return rows, dict(total=counts['total'], covered=previous['covered']+len(rows),
                      remaining=previous['remaining']-len(rows), remaining_actions=actions)


def run():
    paths = asyncio.run(file_contracts())
    with prior.prev.session() as (schemas, invoke):
        from agent.llm_client import openai_tools
        rows, report = reconcile(prior.audit.Mapper(openai_tools))
        report.update(tools=len(schemas), added=len(rows), submission_state='not_submitted')
        for row in rows:
            g, path, action, _, tool, _ = row
            if tool not in schemas or not prior.prev.get_tool_func(tool):
                raise ValueError(tool)
            if path in paths:
                paths.remove(path)
                if action != 'service_download' and not prior.prev.TOOL_POLICIES[tool].always_confirm:
                    raise ValueError(tool)
                row.append('仅核对 Swagger，未传输文件')
                continue
            args = dict(entity=g, operation=action, maintenance=g not in reads.ORDINARY)
            info = json.loads(invoke('get_catalog_contract', args))
            if info.get('method','')+' '+info.get('path','') != path:
                raise ValueError((path, list(info)))
            if action == 'selection_values':
                if not info.get('selection_enabled'):
                    raise ValueError(path)
                row.append('仅核对契约，未提交候选查询。字段 ' + ', '.join(info['allowed_expressions']))
            elif not info.get('read_enabled') or info.get('read_tool') != tool:
                raise ValueError(path)
            elif action == 'get':
                row.append('无可信实例 ID，未实测详情')
            else:
                params = dict(entity=g) if action=='count' else dict(kind='spc_control',limit=1)
                result = json.loads(invoke(tool, dict(params, native_query=True)))
                if result.get('supported') is True:
                    row.append('GET 已取得响应')
                elif result.get('mes_error_code') == '2424886':
                    row.append('GET 受限，MES 2424886')
                else:
                    raise ValueError((path, list(result)))
    if paths:
        raise ValueError(paths)
    docs = prior.audit.DOCS
    with (docs/'modeling-p5-29-routes.csv').open('w',encoding='utf-8-sig',newline='') as f:
        writer = csv.writer(f,lineterminator='\n')
        writer.writerow(['实体','归一化操作','动作','映射','MCP 工具','范围','现场证据'])
        writer.writerows(rows)
    (docs/'modeling-p5-29-review.json').write_text(json.dumps(report,indent=2)+'\n',encoding='utf8')
    print(report)


if __name__ == '__main__':
    logging.disable(logging.INFO)
    run()
