import asyncio
from collections import Counter
import json
from unittest.mock import AsyncMock

import pytest

from scripts import validate_modeling_p5_8 as review, validate_modeling_p5_8_details as details
from tools import process_context, resources

ID = '00000000000000ab'
ROW = dict(InstanceID=ID, Name='private', Revision='A')


def report(name):
    return review.audit.load_rows(f'modeling-p5-8-{name}.csv')


def test_reconciliation():
    _, pending = review.inventory()
    rows = report('review')
    summary = json.loads((review.audit.DOCS / 'modeling-p5-8-summary.json').read_text(encoding='utf8'))
    assert len(rows) == summary['operations'] == len(pending)
    assert {(r['分组'], r['动作']): r['原分层'] for r in rows} == pending
    assert Counter(r['本轮结果'] for r in rows) == summary['results']
    assert Counter(r['跟进类别'] for r in rows) == summary['tasks']
    assert sum(r['原操作已调用'] == 'True' for r in rows) == summary['invoked']
    assert all(r['动作'] == 'get' for r in rows if r['原操作已调用'] == 'False')
    assert {r['实体'] for r in report('samples')} == {
        r['分组'] for r in rows if r['跟进类别'] == '当前身份无可见样本'}
    assert all(r['列表'] == '空列表' and r['计数'] == '零' for r in report('samples'))
    assert len(report('scoped')) == 79
    assert all(r['提交状态'] == 'not_submitted' and r['写权限'] == 'unverified' for r in report('roles'))


@pytest.mark.parametrize('sample,count,task', [
    ('空列表', '零', '当前身份无可见样本'), ('空列表', '正数', '取样与计数待复核'),
    ('有样本', '零', '取样与计数待复核'), ('空列表', '权限不足', '取样与计数待复核'),
    ('有样本', '正数', '原操作通过'),
])
def test_count_crosscheck(sample, count, task):
    status = '无样本' if sample == '空列表' else '身份一致'
    assert review.classify('缺少样本', status, sample, count)[0] == task


def test_null_absent_and_empty_collection(monkeypatch):
    data = dict(ROW, Availability=None, ParentResource={}, ChildResources=[])
    monkeypatch.setattr(process_context, 'request', AsyncMock(return_value=json.dumps(data)))
    result = json.loads(asyncio.run(resources.get_resource_details(instance_id=ID)))
    assert result['field_states'] == {'Availability': 'null', 'ParentResource': 'present',
                                      'ChildResources': 'present', 'CurrentSetup': 'absent'}
    assert not result['complete'] and result['unknown_fields'] == ['Availability', 'CurrentSetup']


@pytest.mark.parametrize('case,expected', [('both', 'unresolved'), ('wrong', 'unresolved'),
    ('mismatch', 'identity_mismatch'), ('partial', 'identity_only'), ('good', 'user_verified')])
def test_concrete_match(case, expected):
    requests = []

    def invoke(name, args):
        if name == 'list_data_collections':
            row = dict(ROW, Revision='B') if args['kind'] == 'user' and case == 'wrong' else ROW
            found = args['kind'] != 'point' or case == 'both'
            return json.dumps(dict(rows=[row] if found else [], has_more=False))
        assert name == 'get_data_collection_details' and args['kind'] == 'user'
        requests.append(args)
        row = dict(ROW, Name='different') if case == 'mismatch' else ROW
        return json.dumps(dict(complete=case != 'partial', definition=row))

    result = details.collections(invoke)
    assert result['outcomes'] == {expected: 1}
    assert len(requests) == (0 if expected == 'unresolved' else 1)
    assert ID not in str(result) and 'private' not in str(result)


def test_permissions_contract_only():
    calls = []

    def invoke(name, args):
        assert name == 'get_catalog_contract' and args['entity'] == 'RolePermissionses'
        calls.append(args['operation'])
        return json.dumps(dict(preflight=dict(status='blocked', error_code='permission_denied',
                                              submission_state='not_submitted', write_permission='unverified')))
    assert len(review.permissions(invoke)) == 3
    assert calls == ['create', 'update', 'delete']


def test_empty_list_never_dispatches_detail(monkeypatch):
    idx, _ = review.inventory()
    key = ('DocumentSets', 'get')
    monkeypatch.setattr(review, 'inventory', lambda: (idx, {key: '缺少样本'}))
    schemas = {'list_catalog_items': {'entity': {}, 'limit': {}}, 'count_catalog_items': {'entity': {}}}
    calls = []

    def invoke(name, args):
        calls.append(name)
        return '{"rows":[],"complete":true}' if name == 'list_catalog_items' else '0'

    row, = review.review(schemas, invoke)
    assert calls == ['list_catalog_items', 'count_catalog_items']
    assert row[7] is False and row[9] == '当前身份无可见样本'
