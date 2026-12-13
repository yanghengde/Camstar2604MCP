"""P3-2 inventory and read-only sampling. No file transfer, write or business rows in report."""
import asyncio
from collections import Counter
import csv
import json
import logging
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core.catalog_reads import REFERENCE_READS, REASON_MAINTENANCE, QUALITY_SELECTIONS
from scripts.audit_modeling_p3 import load_rows
from scripts.validate_catalog_reads import sample, outcome
from scripts.validate_catalog_forms import selection
from tools import catalog_deletion
from tools.catalog_modeling import count_catalog_items, get_catalog_contract


def included(g, a):
    if g in REFERENCE_READS:
        return True
    if g in REASON_MAINTENANCE:
        return a in ('count', 'selection_values', 'create', 'update', 'delete')
    if g in QUALITY_SELECTIONS:
        return a in ('count', 'selection_values', 'delete')
    if g in ('SPCControls', 'DelegationReasonCodes'):
        return a == 'count'
    return g in ('CreateDocuments', 'Download') and a in ('download_by_name', 'service_download', 'service_create')


async def verify(g, rows):
    result = {}
    if g in REFERENCE_READS:
        read = await sample(g)
        result.update(list=read['list'], get=read['by_id'] + '/' + read['by_name'])
    for row in rows:
        a = row['动作']
        if a in result:
            continue
        if row['判定'] == '受限':
            result[a] = '受限'
        elif a == 'count':
            n = json.loads(await count_catalog_items(g))
            result[a] = ('positive' if n else 'zero') if type(n) is int else outcome(n)
        elif a == 'selection_values':
            result[a] = await selection(g, 'ObjectToChange')
        elif a == 'download_by_name':
            result[a] = '离线验证固定版本下载'
        elif a in ('create', 'update', 'delete'):
            data = json.loads(await get_catalog_contract(g, a))
            if not data.get('write_enabled'):
                raise ValueError(f'{g} {a} 写入范围与矩阵不符')
            if a == 'delete' and await catalog_deletion.query_rows(catalog_deletion.sql(g)):
                raise ValueError('空集验证异常')
            result[a] = '仅核实契约'
            if data['writable_fields']:
                row['依据'] += ' ' + ' '.join(data['writable_fields'])
        else:
            raise ValueError(f'{g} {a} 未知操作')
    return [[r[k] for k in ('分组', '归一化操作', '动作', '判定', '工具', '依据')] + [result[r['动作']]] for r in rows]


async def audit():
    groups, seen = {}, set()
    for row in load_rows('modeling-p3-operations.csv'):
        g = row['分组']
        key = g, row['归一化操作']
        if included(g, row['动作']) and key not in seen:
            groups.setdefault(g, []).append(row)
            seen.add(key)
    if len(seen) != 158:
        raise ValueError('P3-2 操作数量发生变化，请复核矩阵。')
    limit = asyncio.Semaphore(3)

    async def check(g, rows):
        async with limit:
            return await verify(g, rows)
    batches = await asyncio.gather(*(check(g, rows) for g, rows in groups.items()))
    return [row for batch in batches for row in batch]


if __name__ == '__main__':
    logging.disable(logging.INFO)
    results = asyncio.run(audit())
    with (ROOT / 'docs/modeling-p3-2-review.csv').open('w', encoding='utf-8-sig', newline='') as f:
        writer = csv.writer(f, lineterminator='\n')
        writer.writerow(['分组', '归一化操作', '动作', '判定', '工具', '依据或允许字段', '抽查结果'])
        writer.writerows(results)
    print(Counter(r[3] for r in results))
    print(Counter((r[2], r[-1]) for r in results))
    sys.exit(int(any('unverified' in r[-1] or 'partial' in r[-1] for r in results)))
