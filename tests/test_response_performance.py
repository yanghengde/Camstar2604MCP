"""Performance paths must preserve scope, evidence and mutation boundaries."""
import asyncio
import copy
import json
import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agent import capability_query as capabilities, context_budget, langgraph_runtime as runtime
from tools.tool_discovery import get_capabilities
from tools import order_progress as progress
from core.inference_metrics import InferenceMetrics

QUESTION = '你具备哪些能力？请根据实际能力目录简要介绍。'


def test_welcome_capabilities_button_shows_business_overview():
    workspace = Path(__file__).resolve().parents[1] / 'static/workspace.js'
    script = workspace.read_text(encoding='utf-8')
    question = re.search(r"closest\('\[data-capabilities\]'\)[^\n]+\n\s+send\('([^']+)'\)", script)[1]
    raw = asyncio.run(get_capabilities())
    reply = capabilities.render_capability_overview(question, raw)
    assert reply and reply.startswith('# 系统能力')
    assert '| 业务场景 | 可以做什么 |' in reply
    assert '查询工单进度' in reply and '查看可维护的配置' in reply and '维修工单建模' in reply
    acceptance = reply.split('<summary>查看已通过现场验收的范围</summary>', 1)[1].split('</details>', 1)[0]
    assert '| 能力 | 已验收范围 | 适用边界 |' in acceptance
    for title in ('吞吐量与整单报工', 'BOM 维护', '设备主数据与资源生产事务', '多成员抽样批报废',
                  '模式2首次完整投料', '父子层级与跟踪载具数量损失', '计数检验扣量与累计',
                  'MES 原始趋势与本地 I-MR'):
        assert f'| {title} |' in acceptance
    assert '两成员现场样本' in acceptance and '1–20 个符合条件的基础成员' in acceptance
    assert '资源 BOM、幻影 BOM、整份删除和替代料表写入已接入，待现场验收' in acceptance
    extended = reply.split('<summary>查看已接入能力及后续验证</summary>', 1)[1].split('</details>', 1)[0]
    assert '| 能力 | 当前可做 | 后续验证与边界 |' in extended
    assert [line.split('|')[1].strip() for line in extended.splitlines()[4:] if line.startswith('|')] == [
        title for _, title, _ in capabilities.EXTENDED_CAPABILITIES
    ]
    for text in ('全退后补投', '逐目标核对历史', '批量转派', 'SHA256', '16类直接引用'):
        assert text in extended
    assert '部分支持' not in reply
    assert 'MES 权限、现场配置和对象状态' in reply
    assert all(text not in reply for text in (
        '优先级', '尚缺范围', '当前进程注册', '最近复核', '2424886', '13369354', 'JobControls', 'P1', 'P2',
    ))


def test_daily_overview_groups_configuration_and_keeps_unverified_scope():
    raw = asyncio.run(get_capabilities())
    data = json.loads(raw)
    reply = capabilities.render_capability_overview('请简要介绍当前支持的系统能力，按日常业务场景说明。', raw)
    overview, modeling, accepted, pending = reply.split('<details>')
    for phrase in ('检查开工条件', '分次报工', '比较 BOM 版本', '录入容器采集数据', '生产事件批量标签首印'):
        assert phrase in overview
    assert max(len(row.split('|')[2]) for row in overview.splitlines() if row.startswith('|')) <= 65
    entries = data['capability_gaps']['modeling_overview']
    assert len({item['category'] for item in entries}) == 5
    for item in entries:
        assert modeling.count('**' + item['category'] + '**') == 1
        assert modeling.count('**' + item['title'] + '**') == 1
    assert '模式2首次完整投料' in accepted
    assert '模式2单来源首次完整投料已现场验收' not in pending
    assert '全退后补投' in pending
    for group in data['groups']:
        for tool in group['tools']:
            if tool['name'] in {'issue_components', 'prepare_production_event_labels'}:
                tool['status'] = 'disabled'
    filtered = capabilities.render_capability_overview(QUESTION, json.dumps(data))
    assert '生产事件批量标签首印' not in filtered
    assert '模式2首次完整投料' not in filtered
    assert '模式2单来源首次完整投料已现场验收' in filtered


def test_generic_capability_reply_uses_active_tools_and_keeps_gaps_available():
    raw = asyncio.run(get_capabilities())
    data = json.loads(raw)
    reply = capabilities.render_capability_overview(QUESTION, raw)
    assert reply and '<details>' in reply
    assert all(f'| {title} |' in reply for title, _ in capabilities.BUSINESS_CAPABILITIES)
    assert capabilities.render_capability_overview('请详细介绍质量能力和参数', raw) is None
    gap_question = '请列出能力清单中尚未完成的项目'
    assert capabilities.needs_capability_refresh([{'role': 'user', 'content': gap_question}])
    assert capabilities.render_capability_overview(gap_question, raw) is None
    acceptance_question = '请列出已通过现场验收的能力'
    assert capabilities.needs_capability_refresh([{'role': 'user', 'content': acceptance_question}])
    assert capabilities.render_capability_overview(acceptance_question, raw) is None
    assert '独立工单下发' in capabilities.capability_context(raw)
    assert '独立工单下发' not in reply
    for group in data['groups']:
        for tool in group['tools']:
            if tool['name'] in {'get_mfgorder_production_summary', 'execute_quality_transaction', 'verify_document_upload'}:
                tool['status'] = 'disabled'
    for item in data['capability_gaps']['items']:
        if item['id'] == 'G06':
            item['status'] = 'validation_pending'
    filtered = capabilities.render_capability_overview(QUESTION, json.dumps(data))
    assert '查询工单进度' not in filtered
    assert '| 多成员抽样批报废 |' not in filtered and '| BOM 维护 |' not in filtered
    assert '| 文档集与附件 |' not in filtered and '| 生产计时器 |' in filtered
    assert capabilities.render_capability_overview(QUESTION, '{"error":"unavailable"}') is None
    assert capabilities.render_capability_overview('你具备哪些能力？只列设备资源', raw) is None


def test_capability_summary_does_not_wait_for_model_and_keeps_raw_evidence(monkeypatch):
    raw = asyncio.run(get_capabilities())
    model = AsyncMock(side_effect=AssertionError('generic live inventory does not need inference'))
    directory = AsyncMock(return_value=raw)
    monkeypatch.setattr(runtime, '_client', SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=model))))
    monkeypatch.setattr(runtime, '_openai_tools', [{'function': {'name': 'get_capabilities'}}])
    monkeypatch.setattr(runtime, 'get_tool_func', lambda _: directory)
    events, metrics = [], []
    monkeypatch.setattr(runtime, 'get_stream_writer', lambda: events.append)
    monkeypatch.setattr(runtime, 'record_perf', lambda action, *a, **k: metrics.append(action))
    monkeypatch.setattr(runtime, 'build_runtime_experience_context', lambda *a: (_ for _ in ()).throw(AssertionError('not needed')))
    result = asyncio.run(runtime._agent_node({'messages': [{'role': 'user', 'content': QUESTION}]}))
    model.assert_not_awaited()
    directory.assert_awaited_once()
    assert result['stop_reason'] == 'complete' and result['capability_directory'] == raw
    assert result['messages'][-1]['content'] == result['final_reply']
    assert events[-1] == {'type': 'stream_end', 'audience': 'answer'}
    assert metrics == ['Tool_Execute', 'Capability_Overview']


def test_discovery_projection_does_not_require_history_truncation(monkeypatch):
    monkeypatch.setattr(context_budget, 'AGENT_PROJECT_DISCOVERY', True)
    raw = asyncio.run(get_capabilities())
    receipt = {'role': 'tool', 'name': 'execute_quality_transaction', 'tool_call_id': 'write',
               'content': '{"state":"unknown","plan_id":"keep-me","plan_digest":"keep-digest"}'}
    messages = [{'role': 'user', 'content': QUESTION},
        {'role': 'tool', 'name': 'get_capabilities', 'tool_call_id': 'catalog', 'content': raw},
        receipt, {'role': 'assistant', 'content': '计划尚待核实'},
        {'role': 'user', 'content': '继续核实之前的事务，不要重发'}]
    original = copy.deepcopy(messages)
    result, metrics = context_budget.budget_history(messages, budget=0)
    assert messages == original and receipt in result
    assert result[-1] == messages[-1] and metrics['history_removed_messages'] == 0
    assert metrics['history_estimated_tokens'] < metrics['history_original_estimated_tokens']
    projected = json.loads(result[1]['content'])
    assert len(projected['groups']) == len(json.loads(raw)['groups'])
    assert projected['limitations'] == json.loads(raw)['limitations']


def test_token_cache_invalidates_when_message_content_changes():
    context_budget._text_tokens.cache_clear()
    message = {'role': 'user', 'content': '工单A'}
    context_budget.estimate_tokens(message)
    context_budget.estimate_tokens(message)
    assert context_budget._text_tokens.cache_info().hits == 1
    message['content'] = '工单B变更后的全部参数' * 20
    assert context_budget.estimate_tokens(message) > 10
    assert context_budget._text_tokens.cache_info().misses == 2


def test_order_enrichment_is_bounded_ordered_and_checks_identity_before_history(monkeypatch):
    order_id = '0006548000000002'
    rows = [{'ContainerId': f'{i:016x}', 'ContainerName': f'C{i}'} for i in range(6)]
    monkeypatch.setattr(progress, 'READ_QUERY_CONCURRENCY', 3)
    monkeypatch.setattr(progress.ReadContext, 'resolve', AsyncMock(return_value={'Name': 'MO', 'InstanceID': order_id}))
    monkeypatch.setattr(progress, 'request', AsyncMock(return_value=json.dumps(rows)))
    monkeypatch.setattr(progress, '_sort_distribution', AsyncMock())
    active = peak = 0
    status_done, histories = set(), []
    entered = asyncio.Event()
    async def details(name, cid):
        nonlocal active, peak
        active += 1; peak = max(peak, active)
        if active == 3:
            entered.set()
        await asyncio.wait_for(entered.wait(), 1)
        await asyncio.sleep(0)
        active -= 1
        status_done.add(name)
        return json.dumps({'data': {'ContainerStatusDetails': {
            'MfgOrder': {'InstanceId': 'wrong' if name == 'C2' else order_id},
            'StatusName': 'Closed' if name == 'C0' else 'Active', 'Qty': 0 if name == 'C0' else 1}}})
    async def history(name, cid, **kwargs):
        assert name in status_done
        histories.append(name)
        return '{"complete":false,"data":{"Histories":[]}}'
    monkeypatch.setattr(progress, 'get_container_details', details)
    monkeypatch.setattr(progress, 'get_container_history', history)
    result = json.loads(asyncio.run(progress.get_mfgorder_progress('MO', limit=6)))
    assert peak == 3
    assert [r['name'] for r in result['containers']] == [r['ContainerName'] for r in rows]
    assert result['containers'][0]['current']['StatusName'] == 'Closed'
    assert result['containers'][0]['current']['Qty'] == 0
    assert result['containers'][2]['error'] and 'C2' not in histories
    assert result['production_completed_qty'] is None and result['completion_percentage'] is None


def test_inference_metrics_distinguish_thinking_from_visible_response():
    metrics = InferenceMetrics()
    metrics.observe(SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(reasoning_content='internal', content='', tool_calls=None))]))
    assert metrics.result()['first_event_seconds'] is not None
    assert metrics.result()['first_delta_seconds'] is None
    metrics.observe(SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content='答复', tool_calls=None))]))
    assert metrics.result()['first_delta_seconds'] is not None
    assert metrics.result()['reasoning_chars'] == 8 and metrics.result()['output_chars'] == 2


def test_local_session_replace_retries_only_temporary_windows_locks(tmp_path, monkeypatch):
    from agent import memory
    if memory.os.name != 'nt':
        pytest.skip('Windows file-sharing semantics')
    destination = tmp_path / 'session.json'
    destination.write_text('{"old":"preserved"}', encoding='utf-8')
    replace = memory.os.replace
    calls, waits = [], []
    def locked_once(src, target):
        calls.append(str(target))
        if len(calls) == 1:
            error = PermissionError('destination temporarily held by reader')
            error.winerror = 5
            raise error
        return replace(src, target)
    monkeypatch.setattr(memory.os, 'replace', locked_once)
    monkeypatch.setattr(memory.time, 'sleep', waits.append)
    memory._atomic_json(destination, {'new': 'complete'})
    assert json.loads(destination.read_text()) == {'new': 'complete'}
    assert len(calls) == 2 and waits == [.01]


def test_permanent_local_replace_failure_keeps_original_file(tmp_path, monkeypatch):
    from agent import memory
    destination = tmp_path / 'session.json'
    destination.write_text('{"old":"preserved"}', encoding='utf-8')
    attempts = []
    def denied(*args):
        attempts.append(args)
        error = PermissionError('permanent denial')
        error.winerror = 5
        raise error
    monkeypatch.setattr(memory.os, 'replace', denied)
    monkeypatch.setattr(memory.time, 'sleep', lambda _: None)
    with pytest.raises(PermissionError):
        memory._atomic_json(destination, {'new': 'not committed'})
    assert json.loads(destination.read_text()) == {'old': 'preserved'}
    assert len(attempts) == (4 if memory.os.name == 'nt' else 1)
