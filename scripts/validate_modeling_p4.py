"""Recheck P3 exceptions. Only reads, Swagger GETs and local payload validation."""
import asyncio
from collections import Counter, defaultdict
import json
import logging
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import audit_modeling_p3 as audit, validate_modeling_p3_3 as prior
from core.http_client import request
from tools.modeling_details import raw_json

PASSED = {'有样本', '空列表', '身份一致', '非负整数', '有候选', '空候选'}


def pending():
    groups = prior.inventory()
    reads, writes = defaultdict(dict), defaultdict(dict)
    for r in audit.load_rows('modeling-p3-3-review.csv'):
        g, a = r['分组'], r['动作']
        if a in prior.READS and r['核对结果'] not in PASSED:
            reads[g][a] = groups[g][a]
            if a == 'get' and 'list' in groups[g]:
                reads[g]['list'] = groups[g]['list']
        elif r['核对结果'] == '需专用参数复核':
            writes[g][a] = groups[g][a]
    return reads, writes


async def restriction(g, rows):
    raw = await request('GET', f'/swagger/{g}/swagger.json', response_formatter=raw_json)
    paths = json.loads(raw)['paths']
    ops = {m.upper() + ' ' + path.replace('({key})', '/{key}')
           for path, methods in paths.items() for m in methods}
    return {r['归一化操作']: '路径存在，保留限制' if r['归一化操作'] in ops else '路径变化待复核' for r in rows}


async def recheck():
    from agent.llm_client import register_tools
    mapper = audit.Mapper(await register_tools())
    prior.verify_scope(mapper, prior.inventory())
    restricted = defaultdict(list)
    for r in audit.load_rows('modeling-p3-review.csv'):
        if r['判定'] == '受限':
            restricted[r['分组']].append(r)
    reads, writes = pending()
    q = await prior.batch(reads, prior.reads)
    w = await prior.batch(writes, prior.contracts)
    limits = await prior.batch(restricted, restriction)
    rows = []
    for r in audit.load_rows('modeling-p3-3-review.csv'):
        g, a, old = r['分组'], r['动作'], r['核对结果']
        if a in prior.READS and old not in PASSED:
            rows.append(['查询', g, r['归一化操作'], old, q[g][a], r['工具']])
        elif old == '需专用参数复核':
            outcome, _, required, _, _ = w[g][a]
            rows.append(['写入契约', g, r['归一化操作'], old, outcome, required])
    for g, records in restricted.items():
        for r in records:
            key = r['归一化操作']
            rows.append(['限制', g, key, '受限', limits[g][key], r['依据']])
    return rows


async def identity_probe(g, _):
    from scripts.validate_modeling_p3_3 import failure
    results = []
    for columns in ('InstanceID', 'InstanceID,Name'):
        raw = await request('GET', f'/api/{g}', params={'$top': 1, '$select': columns}, response_formatter=raw_json)
        try:
            data = json.loads(raw)
            rows = data.get('value') if isinstance(data, dict) else None
            if rows == [] and not any('nextlink' in k.lower() for k in data):
                outcome = '空列表'
            elif isinstance(rows, list) and len(rows) == 1 and all(rows[0].get(k) for k in columns.split(',')):
                outcome = '有样本'
            else:
                outcome = '未核实'
        except (ValueError, TypeError, AttributeError):
            outcome = failure(raw)
        results.append(outcome)
    return results


def probe_rows(results):
    return [[g, *values] for g, values in sorted(results.items())]


if __name__ == '__main__':
    logging.disable(logging.INFO)
    async def main():
        rows = await recheck()
        failed = {r[1]: None for r in rows if r[4] == '取样失败'}
        return rows, await prior.batch(failed, identity_probe)

    rows, probes = asyncio.run(main())
    audit.write_csv('modeling-p4-identity.csv', ['实体', '仅InstanceID', 'InstanceID及Name'], probe_rows(probes))
    audit.write_csv('modeling-p4-recheck.csv', ['范围', '分组', '归一化操作', 'P3结果', '本次复查', '工具或依据'], rows)
    print(Counter((r[0], r[4]) for r in rows))
    sys.exit(int(any(r[4] in ('路径变化待复核', '契约待复核', '未核实') for r in rows)))
