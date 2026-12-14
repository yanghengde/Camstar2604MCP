import pytest

from tests.test_modeling_p5_32 import io, run, ID, NAME, NEW, FIELDS, c, t
from scripts import validate_modeling_p5_35 as review


@pytest.mark.parametrize('case', ['tasks', 'mode', 'stale', 'changed', 'ok'])
def test_empty_tasks(io, case):
    send = io('TaskLists')
    read = t.net.read.side_effect
    calls = 0

    async def detail(*args):
        nonlocal calls
        calls += 1
        row = await read(*args)
        if case == 'tasks' or (case == 'stale' and calls == 2) or (case == 'changed' and send.await_count):
            row['Tasks'] = [{}]
        if case == 'mode':
            row['ExecutionMode'] = 2
        return row

    t.net.read.side_effect = detail
    result = run(c.update_catalog_item('ProcessLists', ID, NAME, fields=FIELDS, expected_revision='A',
                                       typed_base=True, concrete_entity='TaskLists'))
    if case in ('changed','ok'):
        send.assert_awaited_once()
        body = send.await_args.kwargs['body']
        assert body['executionMode'] == 1 and body['tasks'] == body['tasks-Expanded'] == []
        assert result['submission_state'] == ('unknown' if case == 'changed' else 'acknowledged')
    else:
        send.assert_not_awaited()
        assert result['submission_state'] == 'not_submitted'


@pytest.mark.parametrize('field', [*t.DATE_FIELDS, 'ReasonId', 'Status'])
def test_date_inheritance(io, field):
    send = io('DateReqs', True)
    query = t.query_rows.side_effect

    async def changed(sql):
        assert all(table in sql for table in t.DATE_DEPENDENCIES)
        rows = await query(sql)
        if NEW in sql:
            rows[0][field] = 'changed'
        return rows

    t.query_rows.side_effect = changed
    result = run(c.revise_catalog_item('MaintenanceReqs','create_revision',NAME,'B',ID,'A',FIELDS,
                                       concrete_entity='DateReqs',typed_base=True))
    assert result['submission_state'] == 'unknown' and result['readback_required']
    send.assert_awaited_once()


def test_remaining():
    from agent.llm_client import register_tools
    import asyncio
    rows, report = review.reconcile(review.prior.audit.Mapper(asyncio.run(register_tools())))
    assert len(rows) == 20 and report['added'] == 3 and report['write_remaining'] == 17
    assert all(not r[4] for r in rows if r[2] == 'create')
