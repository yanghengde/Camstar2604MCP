import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from agent.tool_routing import select_tools
from scripts import validate_modeling_p3_5 as check
from tools import modeling_usage as usage, process_context

ID = '00000000000000ab'
NAME = "Site'01"
ROW = {'InstanceID': ID, 'Name': NAME, 'Other': 'private'}


def call(g='Factories', **kwargs):
    fn, args = check.tool_for(g)
    return json.loads(asyncio.run(fn(**args, **kwargs, view='where_used')))


def evidence(g='Factories', **patch):
    fields = {f'N{i}': '0' for i, _ in enumerate(usage.SCOPE[g][2])}
    return [{'TargetId': ID, 'TargetName': NAME, 'ChangeCount': '1', **fields, **patch}]


@pytest.fixture
def io(monkeypatch):
    get = AsyncMock(return_value=json.dumps(ROW))
    sql = AsyncMock(return_value=evidence())
    monkeypatch.setattr(process_context, 'request', get)
    monkeypatch.setattr(usage, 'query_rows', sql)
    return get, sql


@pytest.mark.parametrize('g', sorted(usage.SCOPE))
def test_fixed_links_and_two_reads(g, io):
    get, sql = io
    sql.return_value = evidence(g, N0='2')
    result = call(g, instance_id=ID)
    assert result['complete'] and result['status'] == 'references_found'
    links = usage.SCOPE[g][2]
    assert result['references'][links[0]] == 2 and set(result['references']) == set(links)
    assert 'private' not in str(result)
    assert sql.await_count == get.await_count == 2
    for query in sql.await_args_list:
        text = query.args[0]
        assert text == usage.sql(g, ID) and NAME not in text and text.startswith('SELECT ')
        assert text.count('COUNT_BIG(*)') == len(links)
    for req in get.await_args_list:
        assert req.args == ('GET', f'/api/{g}/{ID}')
        assert req.kwargs['params'] == {'$select': 'InstanceID,Name'}


def test_name_resolution_and_zero_in_scope(io):
    get, sql = io
    get.side_effect = [json.dumps(x) for x in ({'value': [ROW]}, ROW, ROW)]
    result = call(name=NAME)
    assert result['status'] == 'no_findings_in_scope' and result['complete']
    assert get.await_args_list[0].kwargs['params']['$filter'] == "Name eq 'Site''01'"
    assert all(NAME not in req.args[0] for req in sql.await_args_list)


@pytest.mark.parametrize('second', [
    evidence(N0='-1'), evidence(N0=True), evidence(N0='0.5'), evidence(TargetId='1' * 16),
    evidence(TargetName='other'), [], [{}], evidence() * 2, evidence(ChangeCount=2),
    evidence(N0='1'), ValueError('private'),
])
def test_bad_or_unstable_counts_are_unknown(io, second):
    get, sql = io
    sql.side_effect = [evidence(), second]
    result = call(instance_id=ID)
    assert result['status'] == 'unknown' and not result['complete']
    assert result['failed_stage'] == 'stability' and 'references' not in result
    assert 'private' not in str(result)


@pytest.mark.parametrize('data', [{'value': [ROW, ROW]}, {'value': [ROW], '@odata.nextLink': 'private'},
                                  {'value': []}, {'value': [dict(ROW, Name='other')]}])
def test_ambiguous_identity_no_query(io, data):
    get, sql = io
    get.return_value = json.dumps(data)
    assert call(name=NAME)['status'] == 'unknown'
    sql.assert_not_awaited()


def test_invalid_view_arguments_no_io(io):
    get, sql = io
    for args in (dict(instance_id="123'"), dict(instance_id='0' * 16), dict(name=' '),
                 dict(name=NAME, shift_end='2026'), dict(g='DocumentViewers', name=NAME, include_details=True),
                 dict(g='ReworkReasons', name=NAME, use_ror=True)):
        assert 'error' in call(**args)
    get.assert_not_awaited()
    sql.assert_not_awaited()


def test_reports_and_routing():
    matrix = check.audit.load_rows('modeling-p3-5-services.csv')
    rows = check.audit.load_rows('modeling-p3-5-usage.csv')
    assert {r['维护服务'] for r in matrix} == {
        r['分组'] for r in check.audit.load_rows('modeling-p3-groups.csv') if r['类别'] == '维护服务'}
    assert len(rows) == 24
    assert {r['实体'] for r in rows} == usage.SCOPE.keys() - usage.PERSONNEL_AND_TRIAGE.keys()
    assert sum(int(r['字段数']) for r in rows) == 69
    for r in rows:
        g = r['实体']
        assert r['只读工具'] == check.tool_for(g)[0].__name__
        assert r['直接引用字段'].split() == list(usage.SCOPE[g][2])
    tools = [{'function': {'name': r['只读工具']}} for r in rows]
    for prompt, g in [('工厂引用反查', 'Factories'), ('资源组引用', 'ResourceGroups'),
                      ('返工原因组依赖', 'ReworkReasonGroups'), ('容器缺陷原因反查', 'ContainerDefectReasons')]:
        selected = select_tools(tools, [{'role': 'user', 'content': prompt}])
        assert check.tool_for(g)[0].__name__ in {t['function']['name'] for t in selected}
