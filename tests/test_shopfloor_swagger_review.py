import asyncio
import csv
from collections import Counter

import pytest

from scripts import audit_shopfloor_swagger as audit


def load(name):
    with (audit.DOCS / name).open(encoding='utf-8-sig', newline='') as f:
        return list(csv.DictReader(f))


def test_shopfloor_inventory():
    from agent.llm_client import register_tools
    from tools import repair_jobs, container_auxiliary

    rows = load('shopfloor-operations-review.csv')
    gaps = load('shopfloor-primary-gaps.csv')
    assert len(rows) == len({r['归一化操作'] for r in rows}) == 1495
    assert sum(len(r['原始路径'].split()) for r in rows) == 1993
    assert len(gaps) == len({r['分组'] for r in gaps}) == 52
    assert {r['分组'] for r in gaps} == {r['分组'] for r in rows if r['类别']=='主事务' and not r['代表入口及执行链']}
    assert audit.JOBS == {v:k for k,v in repair_jobs.SERVICES.items()}
    assert audit.AUX == {v:k for k,v in container_auxiliary.SERVICES.items()}
    registry = {t['function']['name']:t['function']['parameters'] for t in asyncio.run(register_tools())}
    data = {}
    for row in rows:
        g = row['分组']
        rec = data.setdefault(g, dict(sha256=row['Swagger SHA256'], operations=[]))
        for path in row['原始路径'].split():
            rec['operations'].append((row['归一化操作'].split()[0],path,row['请求模型']))
    assert len(data) == 249
    result = audit.report(data, registry)
    assert [r[:5] for r in result] == [list(r.values())[:5] for r in rows]
    assert Counter(r[1] for r in result if r[4]) == {'主事务':197, '普通事件':48, '带键高级事件':1, '候选值':13}


def test_key_variants_must_agree():
    record = dict(sha256='', operations=[('PUT','/api/Start({key})','Start'),
                                         ('PUT','/api/Start/{key}','Other')])
    with pytest.raises(ValueError):
        list(audit.rows_for('Start',record))


def test_missing_swagger_is_not_an_unwrapped_service():
    with pytest.raises(ValueError):
        audit.report({'Start': {'error':'404'}}, {})
