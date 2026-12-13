"""Recheck P4-8 write risks via the read-only contract tool. Never dispatch writes."""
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
    pending = [r for r in audit.load_rows('modeling-p4-8-issues.csv') if r['验收分层'] == '写入前置风险']
    scope = {(g, a) for g, actions in checks.PREFLIGHT.items() for a in actions}
    if len(pending) != len(scope) or {(r['分组'], r['动作']) for r in pending} != scope:
        raise ValueError('预查清单与历史风险不一致。')
    rows = []
    for row in pending:
        entity, operation = row['分组'], row['动作']
        options = {}
        if operation == 'create':
            options['name'] = 'P52_READ_ONLY_PROBE'
            if entity == 'ProductionProcesses':
                options['revision'] = 'A'
        response = json.loads(await catalog.get_catalog_contract(entity, operation, preflight=options))
        if f"{response['method']} {response['path']}" != row['归一化操作']:
            raise ValueError('现场路径变化。')
        result = response['preflight']
        if result['submission_state'] != 'not_submitted' or result['write_permission'] != 'unverified':
            raise ValueError('预查结果不符合只读约定。')
        rows.append([entity, operation, row['归一化操作'], result['scope'], result.get('duplicate_check', ''),
                     result['status'], result.get('error_code', ''), result['write_permission'],
                     result['submission_state']])
    return rows


if __name__ == '__main__':
    logging.disable(logging.INFO)
    results = asyncio.run(review())
    audit.write_csv('modeling-p5-2-review.csv',
                    ['实体', '操作', '目标路径', '预查范围', '查重', '状态', '错误分类', '写权限', '提交状态'], results)
    print(len(results), Counter(r[6] or r[5] for r in results))
