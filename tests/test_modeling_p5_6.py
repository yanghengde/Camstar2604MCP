from collections import Counter
import json

import pytest

from scripts import validate_modeling_p5_6 as review


def load(name):
    return review.audit.load_rows('modeling-p5-6-' + name + '.csv')


def key(row):
    return row['分组'], row['归一化操作']


def summary():
    return json.loads((review.audit.DOCS / 'modeling-p5-6-summary.json').read_text(encoding='utf8'))


def test_coverage_reconciles():
    data = summary()
    rows = load('coverage')
    baseline = {key(r): r for r in review.audit.load_rows('modeling-p4-8-coverage.csv')}
    assert len(rows) == len(baseline) == data['normalized_operations']
    assert {key(r) for r in rows} == baseline.keys()
    assert data['contracts'] == data['groups'] and not data['changed_contracts']
    assert all(r['P4-8验收分层'] == baseline[key(r)]['验收分层'] for r in rows)
    assert data['normalized_status'] == Counter(r['映射'] for r in rows)
    assert data['evidence'] == Counter(r['验收分层'] for r in rows)
    assert data['workstreams'] == Counter(r['跟进类别'] for r in rows)
    assert data['level_changes'] == sum(r['验收分层'] != r['P4-8验收分层'] for r in rows)
    assert data['mapped'] == sum(r['映射'] in review.audit.ENTRY for r in rows)
    assert data['direct_checks'] == sum(r['验收分层'] in review.READ_LEVELS for r in rows)
    assert data['direct_passed'] == sum(r['验收分层'] in review.PASSED for r in rows)


def test_plan_is_exhaustive_and_not_double_counted():
    data = summary()
    rows, issues, gaps, plan = map(load, ('coverage', 'issues', 'gaps', 'plan'))
    assert gaps == [r for r in rows if r['映射'] not in review.audit.ENTRY]
    assert len(gaps) == data['gaps']
    assert set(map(key, issues)) == {key(r) for r in rows if r['验收分层'] in review.release.PRIORITY}
    assert data['priority'] == Counter(r['优先级'] for r in issues)
    assert data['follow_up'] == Counter(r['跟进类别'] for r in issues)
    assert len(set(map(key, gaps)) & set(map(key, issues))) == data['priority_gap_overlap']
    assert sum(int(r['操作数']) for r in plan) == len(rows)
    assert sum(int(r['已映射数']) for r in plan) == data['mapped']
    assert all(r['动作'] in review.release.p33.READS for r in plan if r['跟进类别'] == 'SPC 基类查询受限')
    writes = [r for r in gaps if r['类别'] == '实体' and r['动作'] in ('create', 'update', 'revise', 'delete')]
    assert all(r['跟进类别'] in ('受限基类写入', '其他受限实体写入') for r in writes)
    assert {r['分组'] for r in issues if r['优先级'] == 'P0'} == {'ProcessTimerMaint', 'CreateDocuments'}


def test_child_evidence_never_upgrades_a_base_or_a_write():
    rows = load('coverage')
    alternatives = [r for r in rows if r['跟进类别'] == '具体类型可查']
    assert all(r['验收分层'] == '查询待修复' and r['P5补充证据'] for r in alternatives)
    assert {r['分组'] for r in alternatives if r['P5补充证据'].startswith('P5-5')} == {
        'DataTransports', 'MaintenanceReqs'}
    assert not any(r['分组'] == 'RolePermissionses' for r in alternatives)
    checks = [r for r in rows if r['验收分层'] == '写入前置风险']
    assert len(checks) == 10 and all(r['P5补充证据'].startswith('P5-2') for r in checks)
    assert sum('P5-3' in r['P5补充证据'] for r in checks) == 7
    assert all(r['证据阶段'] == 'P5-6' for r in rows if r['验收分层'] in review.READ_LEVELS)


def test_drift_or_duplicate_operations_rejected():
    rows = [list(r.values()) for r in review.audit.load_rows('modeling-p4-8-coverage.csv')]
    rows[-1] = rows[0]
    with pytest.raises(ValueError, match='操作集合'):
        review.reconcile({}, rows)
