import asyncio
import json
from unittest.mock import AsyncMock
import pandas as pd
import pytest
from tools import import_plans as p, order_progress as progress


def setup_plan(monkeypatch, tmp_path):
    monkeypatch.setattr(p, 'PLAN_DB', tmp_path / 'plans.db')
    monkeypatch.setattr(p.pd, 'read_excel', lambda *a, **k: pd.DataFrame([{'W':'WF','R':'A','S':'S1','P':'SPEC'}]))
    monkeypatch.setattr(p, '_existing', AsyncMock(return_value=(None, None)))
    monkeypatch.setattr(p.ReadContext, 'resolve', AsyncMock(return_value={'Name':'SPEC','Revision':'A','InstanceID':'spec-id'}))
    return json.dumps({'sheet_name':'Sheet1','fields':{'workflow_name':'W','workflow_revision':'R','step_name':'S','spec_name':'P'}})


def test_preview_freezes_rows_and_has_no_writes(monkeypatch,tmp_path):
    mapping=setup_plan(monkeypatch,tmp_path)
    write=AsyncMock();monkeypatch.setattr(p,'request',write)
    result=json.loads(asyncio.run(p.preview_workflow_import('file',mapping)))
    assert result['executable']
    row=result['plan']['workflows'][0]['after_rows'][0]
    assert row['excel_row']==2 and row['spec_revision']=='A'
    write.assert_not_called()


def test_missing_rows_block_whole_plan(monkeypatch,tmp_path):
    mapping=setup_plan(monkeypatch,tmp_path)
    monkeypatch.setattr(p.pd,'read_excel',lambda *a,**k:pd.DataFrame([{'W':'WF','R':'A','S':'','P':'SPEC'}]))
    result=json.loads(asyncio.run(p.preview_workflow_import('file',mapping)))
    assert not result['executable'] and result['errors'][0]['row']==2


def test_changed_target_blocks_before_write_and_consumes_plan(monkeypatch,tmp_path):
    mapping=setup_plan(monkeypatch,tmp_path)
    plan=json.loads(asyncio.run(p.preview_workflow_import('file',mapping)))
    monkeypatch.setattr(p,'_existing',AsyncMock(return_value=('new-id',{})))
    write=AsyncMock();monkeypatch.setattr(p,'request',write)
    first=json.loads(asyncio.run(p.execute_workflow_import_plan(plan['plan_id'],plan['plan_digest'])))
    second=json.loads(asyncio.run(p.execute_workflow_import_plan(plan['plan_id'],plan['plan_digest'])))
    assert first['status']=='stopped' and second['error']
    write.assert_not_called()


def test_write_error_stops(monkeypatch):
    monkeypatch.setattr(p,'request',AsyncMock(return_value='Error: unavailable'))
    outcomes=[]
    with pytest.raises(ValueError):asyncio.run(p._write('PUT','/api/Workflows/id',{},outcomes))
    assert outcomes[0]['success'] is False


def test_progress_never_infers_completion(monkeypatch):
    identifier='0006548000000002'
    async def resolve(entity, *args, **kwargs):
        if entity == 'MfgOrders':
            return {'Name':'MO','InstanceID':identifier,'Qty':100}
        raise ValueError('No workflow reference in this production-count fixture.')
    monkeypatch.setattr(progress.ReadContext,'resolve',AsyncMock(side_effect=resolve))
    mock=AsyncMock(return_value=json.dumps([{'ContainerId':'cid','ContainerName':'BOX'}]))
    monkeypatch.setattr(progress,'request',mock)
    monkeypatch.setattr(progress,'get_container_details',AsyncMock(return_value=json.dumps({'data':{'ContainerStatusDetails':{'MfgOrder':{'InstanceId':identifier},'StatusName':'Closed','Qty':1}}})))
    result=json.loads(asyncio.run(progress.get_mfgorder_progress('MO',include_history=False)))
    assert result['returned_container_count']==1
    assert result['production_completed_qty'] is None
    assert result['completion_percentage'] is None
    assert result['containers'][0]['current']['OnHold'] is None
    assert identifier in mock.call_args.kwargs['body']['queryText']


def test_progress_reassignment_and_query_failure(monkeypatch):
    monkeypatch.setattr(progress.ReadContext,'resolve',AsyncMock(return_value={'Name':'MO','InstanceID':'0006548000000002'}))
    monkeypatch.setattr(progress,'request',AsyncMock(return_value='Error: unavailable'))
    result=json.loads(asyncio.run(progress.get_mfgorder_progress('MO')))
    assert result['error'] and not result['complete']


def test_progress_sql_batch_single_query_with_total_count_and_distribution(monkeypatch):
    identifier = '0006548000000002'
    monkeypatch.setattr(progress.ReadContext, 'resolve', AsyncMock(return_value={'Name': 'MO-80', 'InstanceID': identifier, 'Qty': 80}))
    monkeypatch.setattr(progress, '_sort_distribution', AsyncMock())
    details_mock = AsyncMock(side_effect=AssertionError('must not call ViewContainerStatus on SQL fast path'))
    monkeypatch.setattr(progress, 'get_container_details', details_mock)

    def make_row(i, step='SP-STAMPING-001', total=80):
        return {
            'ContainerId': f'{i:016x}', 'ContainerName': f'BOX-{i:04d}', 'MfgOrderId': identifier,
            'Status': '1', 'Qty': '1', 'CurrentHoldCount': '1' if i == 1 else '0',
            'ProductId': '0001000000000001', 'ProductName': 'WM-900A', 'ProductRevision': 'A',
            'UOMId': '0002000000000001', 'UOMName': 'PCS',
            'WorkflowStepId': '0003000000000001', 'WorkflowStepName': step,
            'WorkflowId': '0004000000000001', 'WorkflowName': 'WF-WM-900A', 'WorkflowRevision': 'A',
            'SpecId': '0005000000000001', 'SpecName': step, 'SpecRevision': 'A',
            'OperationId': '0006000000000001', 'OperationName': 'OP-1',
            'InProcess': 'true', 'InRework': 'false', 'LastMoveDateGMT': '2026-09-24T04:36:26',
            'TotalCount': str(total),
        }

    # 1) All 80 containers returned in a single call (limit=200)
    all_rows = [make_row(1, 'SP-PACKING-001')] + [make_row(i) for i in range(2, 81)]
    sql_mock = AsyncMock(return_value=json.dumps(all_rows))
    monkeypatch.setattr(progress, 'request', sql_mock)
    res_all = json.loads(asyncio.run(progress.get_mfgorder_progress('MO-80', limit=200)))
    assert sql_mock.await_count == 1
    assert res_all['returned_container_count'] == 80
    assert res_all['page']['total_count'] == 80
    assert res_all['page']['has_more'] is False
    assert res_all['container_list_complete'] is True
    assert res_all['containers'][0]['current']['OnHold'] is True
    assert res_all['containers'][1]['current']['OnHold'] is False
    assert res_all['containers'][0]['current']['StatusName'] == 'Active'
    assert res_all['containers'][0]['current']['LastMoveDate'] == '2026-09-24T12:36:26+08:00'
    assert sum(d['container_count'] for d in res_all['order_step_distribution']) == 80
    details_mock.assert_not_awaited()

    # 2) Partial page (limit=50 out of 80) still returns exact total_count and full order_step_distribution
    calls = []

    async def paged_sql(method, path, **kwargs):
        sql = kwargs['body']['queryText']
        calls.append(sql)
        if 'GROUP BY' in sql:
            return json.dumps([
                {'WorkflowName': 'WF-WM-900A', 'WorkflowRevision': 'A', 'WorkflowStepName': 'SP-PACKING-001', 'ContainerCount': '1'},
                {'WorkflowName': 'WF-WM-900A', 'WorkflowRevision': 'A', 'WorkflowStepName': 'SP-STAMPING-001', 'ContainerCount': '79'},
            ])
        return json.dumps(all_rows[:51])

    monkeypatch.setattr(progress, 'request', paged_sql)
    res_page = json.loads(asyncio.run(progress.get_mfgorder_progress('MO-80', limit=50)))
    assert res_page['returned_container_count'] == 50
    assert res_page['page']['total_count'] == 80
    assert res_page['page']['has_more'] is True
    assert res_page['page']['next_offset'] == 50
    assert sum(d['container_count'] for d in res_page['page_step_distribution']) == 50
    assert sum(d['container_count'] for d in res_page['order_step_distribution']) == 80
    assert res_page['distribution_scope'] == 'current_page_only'


def test_progress_sql_batch_history_avoids_n_plus_1(monkeypatch):
    identifier = '0006548000000002'
    monkeypatch.setattr(progress.ReadContext, 'resolve', AsyncMock(return_value={'Name': 'MO-2', 'InstanceID': identifier}))
    monkeypatch.setattr(progress, '_sort_distribution', AsyncMock())
    monkeypatch.setattr(progress, 'get_container_details', AsyncMock(side_effect=AssertionError('unexpected')))
    monkeypatch.setattr(progress, 'get_container_history', AsyncMock(side_effect=AssertionError('unexpected')))

    sql_calls = []

    async def batch_sql(method, path, **kwargs):
        sql = kwargs['body']['queryText']
        sql_calls.append(sql)
        if 'FROM HistoryMainline' in sql:
            return json.dumps([
                {'HistoryMainlineId': 'h1', 'ContainerId': '0000000000000001', 'TxnDate': '2026-09-24', 'TxnTypeName': 'MoveStd'},
            ])
        return json.dumps([
            {'ContainerId': '0000000000000001', 'ContainerName': 'BOX-1', 'MfgOrderId': identifier,
             'Status': '1', 'Qty': '1', 'CurrentHoldCount': '0', 'TotalCount': '2'},
            {'ContainerId': '0000000000000002', 'ContainerName': 'BOX-2', 'MfgOrderId': identifier,
             'Status': '1', 'Qty': '1', 'CurrentHoldCount': '0', 'TotalCount': '2'},
        ])

    monkeypatch.setattr(progress, 'request', batch_sql)
    res = json.loads(asyncio.run(progress.get_mfgorder_progress('MO-2', limit=50, include_history=True)))
    assert len(sql_calls) == 2
    assert len(res['containers'][0]['recent_history']['data']['Histories']) == 1
    assert res['containers'][1]['recent_history']['data']['Histories'] == []

def test_execution_uses_stored_plan_and_is_single_use(monkeypatch,tmp_path):
    from tools import workflow_steps
    mapping=setup_plan(monkeypatch,tmp_path)
    plan=json.loads(asyncio.run(p.preview_workflow_import('file',mapping)))
    monkeypatch.setattr(p.pd,'read_excel',lambda *a,**k: (_ for _ in ()).throw(AssertionError('must not reread file')))
    monkeypatch.setattr(p.ReadContext,'get',AsyncMock(return_value={'value':[{'InstanceID':'new-workflow'}]}))
    write=AsyncMock(return_value='{"ok":true}')
    monkeypatch.setattr(p,'request',write)
    monkeypatch.setattr(workflow_steps,'_read_steps',AsyncMock(return_value={'standard_route_complete':True,'standard_route':['S1'],'steps':[{'name':'S1','spec':{'Name':'SPEC','Revision':'A'}}]}))
    result=json.loads(asyncio.run(p.execute_workflow_import_plan(plan['plan_id'],plan['plan_digest'])))
    assert result['status']=='verified' and write.await_count==2
    again=json.loads(asyncio.run(p.execute_workflow_import_plan(plan['plan_id'],plan['plan_digest'])))
    assert again['error'] and write.await_count==2
    stored=json.loads(asyncio.run(p.get_workflow_import_plan(plan['plan_id'])))
    assert stored['status']=='verified' and len(stored['outcome']['actions'])==2


def test_duplicate_steps_and_wrong_digest_block(monkeypatch,tmp_path):
    mapping=setup_plan(monkeypatch,tmp_path)
    plan=json.loads(asyncio.run(p.preview_workflow_import('file',mapping)))
    write=AsyncMock();monkeypatch.setattr(p,'request',write)
    assert json.loads(asyncio.run(p.execute_workflow_import_plan(plan['plan_id'],'wrong')))['error']
    write.assert_not_called()
    monkeypatch.setattr(p.pd,'read_excel',lambda *a,**k:pd.DataFrame([{'W':'WF','R':'A','S':'S1','P':'SPEC'}]*2))
    assert not json.loads(asyncio.run(p.preview_workflow_import('file',mapping)))['executable']

def test_confirmation_includes_saved_rows(monkeypatch,tmp_path):
    from agent.safety import plan_preview
    mapping=setup_plan(monkeypatch,tmp_path)
    plan=json.loads(asyncio.run(p.preview_workflow_import('file',mapping)))
    text=plan_preview([{'function':{'name':'execute_workflow_import_plan','arguments':json.dumps({'plan_id':plan['plan_id'],'plan_digest':plan['plan_digest']})}}])
    assert 'S1' in text and 'SPEC/A' in text and 'WF/A' in text


def test_cancelled_request_remains_uncertain_in_journal(monkeypatch,tmp_path):
    mapping=setup_plan(monkeypatch,tmp_path)
    plan=json.loads(asyncio.run(p.preview_workflow_import('file',mapping)))
    monkeypatch.setattr(p,'request',AsyncMock(side_effect=asyncio.CancelledError()))
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(p._write('PUT','/api/Workflows/id',{},[],plan['plan_id']))
    stored=json.loads(asyncio.run(p.get_workflow_import_plan(plan['plan_id'])))
    assert stored['outcome']['actions'][0]['success'] is None
