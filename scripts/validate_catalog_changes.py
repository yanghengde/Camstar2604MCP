"""Audit both write contracts via Swagger GETs only. No business submission."""
import asyncio
from collections import Counter
import csv
import json
import logging
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core.catalog_reads import READ_ENTITIES
from tools.catalog_changes import CREATABLE, UPDATABLE, writable
from tools.catalog_modeling import get_catalog_contract


async def audit():
    limit = asyncio.Semaphore(3)

    async def check(entity, operation, method, enabled):
        async with limit:
            data = json.loads(await get_catalog_contract(entity, operation))
        if data.get('method') != method or data['write_enabled'] != (entity in enabled):
            raise ValueError(f'{entity} {operation} 契约未核实或范围变化。')
        schema = data['schema']
        if set(data['writable_fields']) != writable(entity, method):
            raise ValueError(f'{entity} {operation} 可写字段已变化。')
        return [entity, method, data['path'], '字段受控' if data['write_enabled'] else '受限',
                ' '.join(data['writable_fields']), ' '.join(schema.get('required', [])), data['support_note']]

    return await asyncio.gather(*(check(g, op, method, enabled) for g in sorted(READ_ENTITIES)
                                  for op, method, enabled in [('create', 'POST', CREATABLE),
                                                               ('update', 'PUT', UPDATABLE)]))


if __name__ == '__main__':
    logging.disable(logging.INFO)
    results = asyncio.run(audit())
    path = ROOT / 'docs/modeling-p3-1-3-contracts.csv'
    with path.open('w', encoding='utf-8-sig', newline='') as f:
        writer = csv.writer(f, lineterminator='\n')
        writer.writerow(['实体', '方法', '路径', '状态', 'MCP 可写字段', 'Swagger 模型 required', '说明'])
        writer.writerows(results)
    print(Counter((r[1], r[3]) for r in results))
