import asyncio
from collections import Counter

import pytest

from agent.llm_client import register_tools
from agent.tool_routing import select_tools
from scripts import audit_modeling_p3 as audit
from tools import catalog_modeling, get_tool_func, modeling_usage as usage


def test_p5_snapshot():
    rows = audit.load_rows('modeling-p5-backlog.csv')
    assert len(rows) == len({(r['分组'], r['归一化操作']) for r in rows}) == 53
    assert Counter(r['动作'] for r in rows if r['任务'] == 'P5-35') == dict(create=14, update=4, revise=2)
    assert Counter(r['动作'] for r in rows if r['任务'] == 'P5') == dict(
        delete=11, event=9, advanced=5, native_update=8)


def test_agent_lookup_and_routing():
    tools = asyncio.run(register_tools())
    assert get_tool_func('get_catalog_item') is catalog_modeling.get_catalog_item
    for prompt in ('员工引用反查', '角色依赖', '分流规范引用'):
        selected = select_tools(tools, [{'role': 'user', 'content': prompt}])
        assert [t['function']['name'] for t in selected].count('get_catalog_item') == 1


@pytest.mark.parametrize('entity,table,key,links', [
    ('Employees', 'Employee', 'EmployeeId', 'EmployeeRole.EmployeeId TriageSpecDetail.OwnerId Event.OwnerId'),
    ('Roles', 'RoleDef', 'RoleId', 'EmployeeRole.RoleId TriageSpecDetail.RoleId Event.RoleId'),
    ('TriageSpecs', 'TriageSpec', 'TriageSpecId', 'CategoryMap.TriageSpecId TriageSpecDetail.TriageSpecId'),
])
def test_reference_counts(monkeypatch, entity, table, key, links):
    target = {'Name': 'Example', 'InstanceID': '00000000000000ab'}
    fields = links.split()
    row = dict(TargetId=target['InstanceID'], TargetName=target['Name'], ChangeCount=1,
               **{f'N{i}': i for i in range(len(fields))})
    replies = iter([row, row, row, dict(row, N1=2)])

    async def read(ctx, group, params, instance_id):
        assert group == entity and instance_id == target['InstanceID']
        return target

    async def query(sql):
        assert f'FROM [{table}] t' in sql
        for index, link in enumerate(fields):
            source, column = link.split('.')
            assert f'FROM [{source}] r WHERE r.[{column}]=t.[{key}]) AS N{index}' in sql
        return [next(replies)]

    monkeypatch.setattr(usage.catalog_reads, 'read', read)
    monkeypatch.setattr(usage, 'query_rows', query)
    stable = asyncio.run(usage.inspect(entity, '', target['InstanceID']))
    assert stable['references'] == dict(zip(fields, range(len(fields))))
    changed = asyncio.run(usage.inspect(entity, '', target['InstanceID']))
    assert changed['status'] == 'unknown' and 'references' not in changed
