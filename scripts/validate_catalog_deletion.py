"""No mutations. Read Swagger, sample lists and validate fixed SELECT shapes without target IDs."""
import asyncio
from collections import Counter
import csv
import json
import logging
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core.catalog_reads import READ_ENTITIES, VERSIONED
from tools import catalog_deletion as deletion
from tools.catalog_modeling import get_catalog_contract, list_catalog_items


async def audit():
    limit = asyncio.Semaphore(3)

    async def check(g, action):
        async with limit:
            data = json.loads(await get_catalog_contract(g, action))
            method = 'DELETE' if action == 'delete' else 'PATCH'
            enabled = action == 'delete' and g in deletion.ENABLED
            if data.get('method') != method or data['write_enabled'] != enabled:
                raise ValueError(f'{g} {method} 契约或范围变化。')
            sample = '未抽查'
            if enabled:
                if await deletion.query_rows(deletion.sql(g)):
                    raise ValueError('空集验证异常。')
                page = json.loads(await list_catalog_items(g, limit=1))
                if 'rows' not in page:
                    raise ValueError(f'{g} 未能确认可见样本。')
                sample = '有记录' if page['rows'] else '空列表'
            return [g, method, data['path'], '受控单实例删除' if enabled else '受限',
                    ' '.join(data.get('schema', {}).get('required', [])), sample,
                    ' '.join(data.get('checked_references', [])), data['support_note']]

    return await asyncio.gather(*(check(g, 'delete') for g in sorted(READ_ENTITIES)),
                                *(check(g, 'revise') for g in sorted(VERSIONED & READ_ENTITIES)))


if __name__ == '__main__':
    logging.disable(logging.INFO)
    results = asyncio.run(audit())
    with (ROOT / 'docs/modeling-p3-1-4-contracts.csv').open('w', encoding='utf-8-sig', newline='') as f:
        writer = csv.writer(f, lineterminator='\n')
        writer.writerow(['实体', '方法', '路径', '状态', '请求模型必填', '可见样本', '引用检查范围', '说明'])
        writer.writerows(results)
    print(Counter((r[1], r[3], r[5]) for r in results))
