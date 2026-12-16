import asyncio
import json
from unittest.mock import AsyncMock, Mock

from agent.tool_routing import routing_instructions, select_tools
from core import chat_tables
from core.tool_catalog import TOOL_POLICIES
from tools import production_reporting
from tools.read_orchestration import run_camstar_read_template
from web.chat_runs import public_step


def query(params=None):
    chat_tables.reset_staged()
    return json.loads(asyncio.run(run_camstar_read_template(
        'active_order_progress', {'scope':'wip'} if params is None else params)))


def test_order_scope_and_table(monkeypatch):
    def group(key, count, step='Inspection', closed=None):
        return dict(MfgOrderId=key, MfgOrderName='same', ProductionCompleteDateGMT=closed,
                    Qty='50', QtyStarted='0', Containers=str(count), GroupCount='5',
                    WorkflowStepId=step, WorkflowStepName=step)
    fetch = AsyncMock(return_value=[group('a',3),group('a',5,'Packing'),group('b',1,None),
                                    group(None,7),group('c',4,closed='2026-12-01')])
    monkeypatch.setattr(production_reporting,'query_rows',fetch)
    stage = Mock()
    monkeypatch.setattr(chat_tables,'stage',stage)
    data = query()
    assert data['complete'] and not data['mes_write_performed']
    assert data['active_orders']==2 and data['linked_containers']==9
    assert data['unmatched_containers']==7 and data['completed_order_containers']==4
    assert [order['containers'] for order in data['orders']]==[8,1]
    assert data['orders'][1]['steps'][0]['step']=='未匹配工步'
    staged = chat_tables.validate_payload(stage.call_args.args[0])
    assert staged['total_rows']==3 and len(staged['rows'])==3
    sql = fetch.await_args.args[0]
    assert 'c.Status=1' in sql and 'c.ProductionComplete=0' in sql
    assert 'QtyStarted>' not in sql


def test_incomplete_or_invalid_is_never_empty_success(monkeypatch):
    fetch = AsyncMock(return_value=[{'GroupCount':2}])
    monkeypatch.setattr(production_reporting,'query_rows',fetch)
    assert not query({'sql':'unexpected'})['complete']
    fetch.assert_not_awaited()
    assert not query()['complete'] and not chat_tables.pop_staged()
    fetch.return_value = []
    assert query()['active_orders']==0
    fetch.side_effect = ValueError('read failed')
    data = query()
    assert not data['complete'] and 'active_orders' not in data


def test_active_order_routing_and_public_label():
    messages = [{'role':'user','content':'查询当前活动工单的生产进度与容器分布'}]
    selection = select_tools([{'function':{'name':n}} for n in TOOL_POLICIES],messages)
    assert 'run_camstar_read_template' in {t['function']['name'] for t in selection}
    assert 'active_order_progress' in routing_instructions(selection,messages)
    payload = dict(func='run_camstar_read_template',label='secret',
                   args='{"template":"active_order_progress","parameters":{"key":"secret"}}')
    event = public_step(payload)
    assert '活动工单' in event['label'] and 'secret' not in str(event)
    assert public_step(dict(func='missing',args='{'))['label']==''
