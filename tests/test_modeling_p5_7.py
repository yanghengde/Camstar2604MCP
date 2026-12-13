import asyncio
from collections import Counter
import json
from unittest.mock import AsyncMock

import pytest

from scripts import validate_modeling_p5_7 as review
from tools import catalog_reads, mfgorders, operations, products, specs, workflows

ID = '00000000000000ab'
CHOICES = [
    (specs, 'request_selection_values', 'Specs'),
    (workflows, 'request_workflow_selection_values', 'Workflows'),
    (operations, 'request_operation_selection_values', 'Operations'),
    (products, 'request_product_selection_values', 'Products'),
    (mfgorders, 'request_mfgorder_selection_values', 'MfgOrders'),
]


def test_report_covers_every_business_read_once():
    rows = review.audit.load_rows('modeling-p5-7-review.csv')
    issues = review.audit.load_rows('modeling-p5-7-issues.csv')
    summary = json.loads((review.audit.DOCS / 'modeling-p5-7-summary.json').read_text(encoding='utf8'))
    keys = ('分组', '归一化操作', '工具')
    assert [tuple(r[k] for k in keys) for r in rows] == [tuple(r[k] for k in keys) for r in review.inventory()]
    assert Counter(r['范围'] for r in rows) == {'质量参考': 50, '生产原因': 17, '其他业务': 67}
    assert Counter(r['结果'] for r in rows) == summary['results']
    assert sum(r['已调用'] == 'True' for r in rows) == summary['invoked']
    assert all(r['动作'] == 'get' for r in rows if r['已调用'] == 'False')
    assert issues == [r for r in rows if r['结果'] not in review.PASS]
    assert sum(summary['combined_levels'].values()) == summary['combined_mapped_reads'] == 1385
    assert not any(ID in str(r) for r in rows)


@pytest.mark.parametrize('module,name,entity', CHOICES)
def test_candidate_projection_and_next_page(monkeypatch, module, name, entity):
    monkeypatch.setattr(catalog_reads, 'MAX_RESPONSE_LENGTH', 380)
    records = [dict(Name=f'Row-{i}', InstanceId=f'{i:016x}', Revision='B', Description='private' * 20)
               for i in range(1, 10)]
    data = {'ObjectToChange': {'SelectionValuesEx': records, 'RecordCount': 9, 'RowCount': 9}}

    async def request(method, path, *, body, params, response_formatter):
        assert (method, path) == ('POST', f'/api/{entity}/RequestSelectionValues')
        assert params == {'selectionValuesExpression': 'ObjectToChange'} and body == {}
        return response_formatter(data)

    monkeypatch.setattr(module, 'request', request)
    offset, seen = 0, []
    while offset is not None:
        raw = asyncio.run(getattr(module, name)('ObjectToChange', '{}', choice_offset=offset))
        assert 'private' not in raw and len(raw) <= 380
        page = json.loads(raw)
        assert page['offset'] == offset and page['complete'] is False
        cell = page['ObjectToChange']
        assert cell['RecordCount'] == 9 and cell['RowCount'] == len(cell['SelectionValuesEx']) > 0
        seen.extend(cell['SelectionValuesEx'])
        offset = page['next_offset']
        assert offset is None or offset == len(seen)
    assert seen == [{k: r[k] for k in ('Name', 'InstanceId', 'Revision')} for r in records]


def test_small_response_and_unrelated_expression_preserve_behavior(monkeypatch):
    data = {'ObjectToChange': {'SelectionValuesEx': [{'Name': 'A', 'Description': 'kept'}]}}
    monkeypatch.setattr(catalog_reads, 'MAX_RESPONSE_LENGTH', 2000)
    assert json.loads(catalog_reads.choice_page(data)) == data
    request = AsyncMock(return_value='unchanged')
    monkeypatch.setattr(specs, 'request', request)
    assert asyncio.run(specs.request_selection_values('Factory')) == 'unchanged'
    request.assert_awaited_once_with('POST', '/api/Specs/RequestSelectionValues', body=None,
                                     params={'selectionValuesExpression': 'Factory'})


@pytest.mark.parametrize('expression,offset', [('Factory', 1), ('ObjectToChange', -1), (None, 1)])
def test_invalid_page_does_not_call_mes(monkeypatch, expression, offset):
    request = AsyncMock()
    monkeypatch.setattr(products, 'request', request)
    assert 'error' in json.loads(asyncio.run(products.request_product_selection_values(expression, choice_offset=offset)))
    request.assert_not_awaited()


def test_only_same_group_identity_may_be_used():
    rows = [r for r in review.inventory() if r['分组'] in ('HoldReasons', 'ReleaseReasons')]
    schemas = {r['工具']: dict.fromkeys(['kind', 'top', 'instance_id']) for r in rows}
    record = dict(Name='private', InstanceID=ID)

    def invoke(tool, args):
        if tool == 'list_production_reasons':
            return json.dumps({'value': [record] if args['kind'] == 'hold' else []})
        assert args == {'kind': 'hold_reason', 'instance_id': ID}
        return json.dumps({'data': record, 'complete': True})

    output = review.review(rows, schemas, invoke)
    assert [r[-2] for r in output] == ['有样本', '空列表', '身份一致', '无样本']
    assert output[-1][6] is False and 'private' not in str(output) and ID not in str(output)


@pytest.mark.parametrize('body,expected', [
    ({'data': {'InstanceID': ID, 'Name': 'A', 'Revision': 'B'}}, '身份不一致'),
    ({'definition': {'InstanceID': ID, 'Name': 'A', 'Revision': 'A'}, 'complete': False}, '身份一致但详情不完整'),
    ({'data': {'InstanceID': ID, 'Name': 'A', 'Revision': 'A'}, 'complete': True}, '身份一致'),
])
def test_detail_verification(body, expected):
    row = {'分组': 'Products', '动作': 'get'}
    sample = {'Products': dict(Name='A', InstanceID=ID, Revision='A')}
    assert review.check(row, json.dumps(body), sample) == expected


@pytest.mark.parametrize('raw', ['true', '-1', 'null', '{"error":"private"}'])
def test_invalid_count(raw):
    assert review.check({'分组': 'Specs', '动作': 'count'}, raw, {}) not in review.PASS


def test_incomplete_selection_not_passed():
    data = {'ObjectToChange': {'SelectionValuesEx': [], 'RecordCount': 1}, 'complete': False}
    row = {'分组': 'Specs', '动作': 'selection_values'}
    assert review.check(row, json.dumps(data), {}) == '候选分页'
    assert review.check(row, '⚠️ response truncated', {}) == '响应裁剪'
