"""Check concrete write contracts and identity lookups using only GET requests."""
import asyncio
from collections import Counter
import json
import logging
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import audit_modeling_p3 as audit
from tools import catalog_modeling as catalog, catalog_write_checks as checks


async def review():
    rows = []
    for base, children in checks.WRITE_TYPES.items():
        for operation in checks.PREFLIGHT[base]:
            parent = json.loads(await catalog.get_catalog_contract(base, operation))
            if tuple(parent['concrete_entities']) != children:
                raise ValueError(f'{base} write types changed')
            for child in children:
                options = {}
                if operation == 'create':
                    options['name'] = 'P53_READ_ONLY_PROBE'
                    if child in catalog.REVISIONED:
                        options['revision'] = 'A'
                contract = json.loads(await catalog.get_catalog_contract(child, operation, preflight=options))
                result = contract['preflight']
                if (contract['method'] != parent['method'] or contract['path'] != parent['path'].replace(base, child)
                        or contract['base_entity'] != base or result['checked_entity'] != child
                        or result['submission_state'] != 'not_submitted' or result['write_permission'] != 'unverified'):
                    raise ValueError(f'{child} {operation} unexpected route or preflight')
                rows.append([base, operation, child, contract['method'] + ' ' + contract['path'],
                             result['scope'], result.get('duplicate_check', ''), result['status'],
                             result.get('error_code', ''), result['write_permission'], result['submission_state']])
    return rows


if __name__ == '__main__':
    logging.disable(logging.INFO)
    results = asyncio.run(review())
    audit.write_csv('modeling-p5-3-review.csv',
                    ['基类', '操作', '具体类型', '目标路径', '预查范围', '查重', '状态', '错误分类', '写权限', '提交状态'], results)
    print(len(results), Counter(row[7] or row[6] for row in results))
