import asyncio
import json
from collections import Counter
from unittest.mock import AsyncMock

import pytest

from scripts import validate_modeling_p4_8 as review


def rows(name):
    return review.audit.load_rows(f'modeling-p4-8-{name}.csv')


def identity(row):
    return row['分组'], row['归一化操作']


def test_release_reconciles_with_matrix():
    summary = json.loads((review.audit.DOCS / 'modeling-p4-8-summary.json').read_text(encoding='utf8'))
    matrix = rows('coverage')
    assert len(matrix) == len(set(map(identity, matrix))) == summary['normalized_operations']
    assert set(map(identity, matrix)) == set(map(identity, review.audit.load_rows('modeling-p3-operations.csv')))
    assert summary['contracts'] == summary['groups'] == 586 and not summary['changed_contracts']
    assert summary['normalized_status'] == Counter(r['映射'] for r in matrix)
    assert summary['evidence'] == Counter(r['验收分层'] for r in matrix)
    assert summary['mapped'] + summary['gaps'] == len(matrix)
    assert summary['mapped'] == sum(r['映射'] in review.audit.ENTRY for r in matrix)
    assert summary['visible_mapped'] == sum(r['映射'] in review.audit.ENTRY and not r['Agent默认隐藏'] for r in matrix)
    assert summary['referenced_tools'] == len({n for r in matrix for n in r['工具'].split()})
    assert rows('gaps') == [r for r in matrix if r['映射'] not in review.audit.ENTRY]
    assert summary['priority'] == Counter(r['优先级'] for r in rows('issues'))
    assert {identity(r): r['优先级'] for r in rows('issues')} == {
        identity(r): review.PRIORITY[r['验收分层']] for r in matrix if r['验收分层'] in review.PRIORITY}


def test_samples_and_failed_writes_are_not_interchangeable():
    matrix = rows('coverage')
    assert {(r['分组'], r['动作']) for r in matrix if r['验收分层'] == '现场写入样例'} == {
        ('ProcessTimers', a) for a in ('create', 'revise', 'update')}
    assert {r['分组'] for r in rows('issues') if r['优先级'] == 'P0'} == {'ProcessTimerMaint', 'CreateDocuments'}
    assert [r['分组'] for r in matrix if r['Agent默认隐藏']] == ['CreateDocuments']
    assert len(review.evidence()) == 59
    reads = [r for r in matrix if r['验收分层'] in ('查询通过', '空响应通过', '缺少样本', '查询待修复')]
    assert Counter(r['映射'] for r in reads) == {'参数匹配': 988, '原生入口': 263}
    assert all(r['核对结果'] in ('空列表', '空候选') for r in reads if r['验收分层'] == '空响应通过')


def test_normalization_rejects_disagreeing_routes():
    row = ['X', '实体', 'GET', '/api/X/{key}', 'GET /api/X/{key}', 'get', '', '参数匹配', 'tool', '', '']
    variant = row.copy()
    variant[3] = '/api/X({key})'
    assert len(review.normalize([row, variant])) == 1
    variant[8] = 'second_tool'
    with pytest.raises(ValueError):
        review.normalize([row, variant])


def test_native_probe_never_dispatches_event(monkeypatch):
    probe = AsyncMock(return_value='{"ObjectToChange":{"SelectionValuesEx":[]}}')
    monkeypatch.setattr(review.catalog, 'request_catalog_selection_values', probe)
    assert asyncio.run(review.native_probe('ProcessTimerMaint', None)) == '空候选'
    probe.assert_awaited_once_with('ProcessTimers', 'ObjectToChange', fields={}, maintenance=True)
    probe.return_value = '❌ 2424886'
    assert asyncio.run(review.native_probe('ProcessTimerMaint', None)) == '非持久化字段'
