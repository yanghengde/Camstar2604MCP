import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from scripts import validate_modeling_p3_3 as v


def test_scope_and_published_evidence():
    from agent.llm_client import register_tools

    groups = v.inventory()
    assert v.verify_scope(v.audit.Mapper(asyncio.run(register_tools())), groups) == 179
    rows = v.audit.load_rows('modeling-p3-3-review.csv')
    expected = {(g, a, r['归一化操作'], r['工具']) for g, group in groups.items() for a, r in group.items()}
    assert len(rows) == len(expected) == 1673
    assert {(r['分组'], r['动作'], r['归一化操作'], r['工具']) for r in rows} == expected
    assert all('关联查询风险' in r for r in rows)
    for row in rows:
        assert row['核对结果']
        assert bool(row['回读逻辑']) == (row['动作'] in v.WRITES)


@pytest.mark.parametrize('identity,status', [('b', '身份不一致'), ('a', '身份一致')])
def test_read_probes_check_identity_and_omit_data(identity, status, monkeypatch):
    row = {'InstanceID': 'a', 'Name': 'sensitive'}
    outputs = {
        'list': {'rows': [row]}, 'get': {'complete': True, 'data': dict(row, InstanceID=identity)},
        'count': True, 'selection_values': {'ObjectToChange': {'SelectionValuesEx': [row], 'RecordCount': 2}},
    }
    for key, value in outputs.items():
        monkeypatch.setattr(v.catalog, v.audit.CATALOG[key], AsyncMock(return_value=json.dumps(value)))
    result = asyncio.run(v.reads('CommentTypes', v.inventory()['CommentTypes']))
    assert result == {'list': '有样本', 'get': status, 'count': '计数格式异常', 'selection_values': '候选分页'}


def test_probe_never_submits(monkeypatch):
    mock = AsyncMock(side_effect=AssertionError('unexpected submission'))
    monkeypatch.setattr(v.catalog, 'request', mock)
    monkeypatch.setattr(v.catalog, '_submit', mock)
    op = {'parameters': [{'name': 'key', 'in': 'path', 'required': True, 'schema': {'type': 'string'}}],
          'responses': {'200': {}}}
    contract = AsyncMock(return_value=('DELETE', '/api/CommentTypes/{key}', op, {}))
    monkeypatch.setattr(v.catalog, '_contract', contract)
    group = v.inventory()['CommentTypes']
    result = asyncio.run(v.contracts('CommentTypes', {'delete': group['delete']}))
    assert result['delete'][0] == '单实例契约通过'
    mock.assert_not_awaited()


def test_no_raw_errors_or_rows_in_evidence():
    for raw, expected in [('❌ HTTP 403 secret', '权限不足'), ('secret 2424886', '非持久化字段'),
                          ('secret', '未核实')]:
        assert asyncio.run(v.invoke(AsyncMock(return_value=raw), 'CommentTypes')) == (None, expected)


@pytest.mark.parametrize('op,expected', [({'requestBody': {}}, {}), ({}, None)])
def test_selection_default_respects_contract(monkeypatch, op, expected):
    op['parameters'] = [{'in': 'query', 'name': 'selectionValuesExpression'}]
    path = '/api/Actions/RequestSelectionValues'
    monkeypatch.setattr(v.catalog, '_contract', AsyncMock(return_value=('POST', path, op, {})))
    request = AsyncMock(return_value='{}')
    monkeypatch.setattr(v.catalog, 'request', request)
    asyncio.run(v.catalog.request_catalog_selection_values('Actions', 'ObjectToChange'))
    assert request.await_count == 1
    assert request.await_args.args == ('POST', path)
    assert request.await_args.kwargs['body'] == expected


def test_generic_catalog_requires_readback_on_mismatch_and_timeout(monkeypatch):
    request = AsyncMock(side_effect=['{}', '❌ timeout', '{}', '❌ HTTP 403 Error'])
    monkeypatch.setattr(v.catalog, 'request', request)
    read = AsyncMock(return_value={'InstanceID': '1', 'Description': 'old'})
    monkeypatch.setattr(v.catalog, '_read_update_record', read)

    def submit(method):
        body = {'description': 'new'} if method == 'PUT' else None
        return json.loads(asyncio.run(v.catalog._submit('BillTypes', method, '/api/BillTypes/1',
                                                       body, instance_id='1')))

    mismatch = submit('PUT')
    assert mismatch['field_checks'] == {'Description': False} and mismatch['readback_required']
    timeout = submit('PUT')
    assert timeout['submission_state'] == 'unknown' and timeout['readback_required']
    assert read.await_count == 1
    deleted = submit('DELETE')
    assert not deleted['original_instance_missing'] and deleted['readback_required']
    assert [call.args[0] for call in request.await_args_list] == ['PUT', 'PUT', 'DELETE', 'GET']
