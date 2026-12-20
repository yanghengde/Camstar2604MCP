"""LangGraph-based agent runtime.

The graph keeps the existing OpenAI-compatible model, FastMCP tools and SSE
wire format.  It adds durable checkpoints and a resumable approval gate around
mutating tool calls.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from typing import Any, AsyncIterator, TypedDict

from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.config import get_stream_writer
from langgraph.errors import GraphRecursionError
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from agent.memory import (
    get_user_messages,
    save_user_session,
    update_session_title,
    user_memories,
)
from agent.experience import (
    build_runtime_experience_context,
    record_tool_outcome,
)
from agent.learning import record_feedback
from agent.capability_query import read_capability_directory, capability_context, render_capability_overview
from agent.prompts import USER_FACING_LANGUAGE_RULE, QUERY_EFFICIENCY_RULE, APPROVAL_FLOW_RULE, BUSINESS_PRESENTATION_RULE, BUSINESS_RESPONSE_CHECK, OPERATION_CONFIRMATION_DISABLED_RULE, deduplicate_runtime_rules
from agent.safety import (
    MutationCounts,
    SafetyDecision,
    requests_execution_review,
    approval_prompt, plan_fingerprint, plan_preview,
    classify_tool,
    count_tool_calls,
    evaluate_mutations,
    infer_intended_mutations,
    is_explicit_confirmation,
    is_explicit_rejection,
)
from config import (
    ENABLE_OPERATION_CONFIRMATION,
    LANGGRAPH_CHECKPOINT_DB,
    LANGGRAPH_RECURSION_LIMIT,
    LLM_MODEL,
    MAX_TOOL_LOOPS,
    MAX_READ_FAILURES,
    READ_QUERY_CONCURRENCY,
)
from core.perf_logger import record_perf
from core.async_io import durable_io
from core.tool_catalog import TOOL_POLICIES
from core.user_errors import error_event, tool_diagnostic
from agent.read_efficiency import previous_failed_read, maybe_auto_readback, unverified_instance_id
from agent.context_budget import budget_history, ContextBudgetExceeded
from core.inference_metrics import InferenceMetrics, stream_options, llm_extra_options
from core.movement_policy import movement_targets, movement_failed, movement_call_blocked, MOVEMENT_RETRY_BLOCKED
from tools import get_tool_func
from agent.tool_routing import select_tools, selection_metrics, ROUTING_INSTRUCTION, routing_instructions, compact_openai_tools


class AgentState(TypedDict, total=False):
    messages: list[dict[str, Any]]
    username: str
    session_id: str
    request_message: str
    loop_count: int
    create_count: int
    update_count: int
    delete_count: int
    approved_plan: str
    approval_granted: bool
    operation_confirmation_enabled: bool
    pending_tool_calls: list[dict[str, Any]]
    final_reply: str
    stop_reason: str
    revising_approval: bool
    read_failures: int
    blocked_movement_targets: list[str]
    capability_directory: str


_client: Any = None
_openai_tools: list[dict[str, Any]] = []
_graph: Any = None
_checkpointer_cm: Any = None


def _sse(payload: dict[str, Any]) -> str:
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


def _actual_session_id(username: str, session_id: str | None) -> str:
    sessions = user_memories.get(username, {}).get("sessions", {})
    if session_id and session_id in sessions:
        return session_id
    return user_memories.get(username, {}).get("active_session", "unknown")


def _graph_config(username: str, session_id: str) -> dict[str, Any]:
    """Build one consistent config for state reads, runs, and resumptions."""
    return {
        "configurable": {"thread_id": f"{username}:{session_id}"},
        "recursion_limit": LANGGRAPH_RECURSION_LIMIT,
    }


def _completed_counts(state: AgentState) -> MutationCounts:
    return MutationCounts(
        creates=int(state.get("create_count", 0)),
        updates=int(state.get("update_count", 0)),
        deletes=int(state.get("delete_count", 0)),
    )


def _has_interrupt(snapshot: Any) -> bool:
    return any(task.interrupts for task in snapshot.tasks)


def _first_interrupt_value(snapshot: Any) -> dict[str, Any] | None:
    for task in snapshot.tasks:
        if task.interrupts:
            value = task.interrupts[0].value
            return value if isinstance(value, dict) else {"message": str(value)}
    return None


async def _agent_node(state: AgentState) -> dict[str, Any]:
    writer = get_stream_writer()
    loops = int(state.get("loop_count", 0)) + 1
    if loops > MAX_TOOL_LOOPS:
        reply = (
            f"⚠️ 连续操作已达到上限（{MAX_TOOL_LOOPS} 次），任务已安全停止。"
            "请缩小范围后继续。"
        )
        return {
            "loop_count": loops,
            "pending_tool_calls": [],
            "final_reply": reply,
            "stop_reason": "loop_limit",
            "messages": state.get("messages", [])
            + [{"role": "assistant", "content": reply}],
        }

    started = time.time()
    preparation_started = time.perf_counter()
    try:
        messages = state.get('messages', [])
        from agent.spc_chat import render
        direct=await render(messages,state.get('username'),state.get('session_id'))
        if direct:
            events,extra,answer=direct
            for event in events:writer(event)
            writer({'type':'stream_start'})
            writer({'type':'stream_chunk','content':answer})
            writer({'type':'stream_end','audience':'answer'})
            return dict(messages=messages+extra+[dict(role='assistant',content=answer)],
                        loop_count=loops,pending_tool_calls=[],approved_plan='',final_reply=answer,stop_reason='complete')
        from agent.detail_reads import next_detail_call
        planned = next_detail_call(messages, _openai_tools)
        if planned:
            return {"messages": messages + [{"role": "assistant", "tool_calls": [planned]}],
                    "loop_count": loops, "pending_tool_calls": [planned], "approved_plan": "",
                    "final_reply": "", "stop_reason": ""}
        selected_tools = select_tools(_openai_tools, messages)
        directory = state.get('capability_directory', '')
        if not directory and int(state.get('read_failures', 0)) < MAX_READ_FAILURES:
            directory_started = time.time()
            directory = await read_capability_directory(messages, selected_tools, get_tool_func)
            if directory:
                writer({'type': 'step', 'func': 'get_capabilities', 'args': '{}'})
                await durable_io(record_perf, 'Tool_Execute', time.time() - directory_started,
                    state.get('username', 'unknown'), state.get('session_id', 'unknown'),
                    {'tool': 'get_capabilities', 'source': 'local_prefetch', 'engine': 'langgraph',
                     'prompt': state.get('request_message', '')})
        current_message = state.get('request_message') or next(
            (str(m.get('content', '')) for m in reversed(messages) if m.get('role') == 'user'), '')
        quick_reply = render_capability_overview(current_message, directory) if directory else None
        if quick_reply is not None:
            writer({'type': 'stream_start'})
            writer({'type': 'stream_chunk', 'content': quick_reply})
            writer({'type': 'stream_end', 'audience': 'answer'})
            await durable_io(record_perf, 'Capability_Overview', time.time() - started,
                state.get('username', 'unknown'), state.get('session_id', 'unknown'),
                {'source': 'live_registry_renderer', 'model_calls': 0, 'engine': 'langgraph',
                 'prompt': current_message})
            return {'messages': messages + [{'role': 'assistant', 'content': quick_reply}],
                'capability_directory': directory, 'loop_count': loops, 'pending_tool_calls': [],
                'approved_plan': '', 'final_reply': quick_reply, 'stop_reason': 'complete'}
        tool_names = {
            str(message.get("name"))
            for message in state.get("messages", [])[-8:]
            if message.get("role") == "tool" and message.get("name")
        }
        try:
            experience_context = await asyncio.to_thread(build_runtime_experience_context,
                state.get("request_message", ""), tool_names,
                state.get('username', ''), state.get('session_id', '')
            )
        except Exception as exc:
            print(f'[WARN] Learned context unavailable: {type(exc).__name__}')
            experience_context = ''
        model_messages, context_metrics = budget_history(state.get("messages", []))
        from agent.memory import session_auto_confirm, AUTO_CONFIRM_INSTRUCTION
        language_message = {
            "role": "system",
            "content": deduplicate_runtime_rules(model_messages,
                USER_FACING_LANGUAGE_RULE + "\n" + QUERY_EFFICIENCY_RULE + "\n" + routing_instructions(selected_tools, messages) + "\n" + APPROVAL_FLOW_RULE + "\n" + BUSINESS_PRESENTATION_RULE),
        }
        # Preserve prior-turn prefix invariance for provider KV cache: insert per-turn rules
        # right before the active user turn, and append mid-turn dynamic context at the tail.
        turn_start = max((i for i, m in enumerate(model_messages) if m.get("role") == "user"), default=len(model_messages))
        turn_rules = [language_message]
        if not state.get('operation_confirmation_enabled', True):
            turn_rules.append({'role': 'system', 'content': OPERATION_CONFIRMATION_DISABLED_RULE})
        elif session_auto_confirm(state.get('username', ''), state.get('session_id', '')):
            turn_rules.append({'role': 'system', 'content': AUTO_CONFIRM_INSTRUCTION})
        model_messages[turn_start:turn_start] = turn_rules
        if experience_context:
            model_messages.append({
                "role": "system",
                "content": experience_context,
            })
        if directory:
            model_messages.append({'role': 'system', 'content': capability_context(directory)})

        if state.get('revising_approval'):
            model_messages.append({'role': 'system', 'content':
                '本轮因用户的新指令撤销了旧待确认调用。旧计划不能执行。'
                '如用户仍要求原提交任务改参数后重新展示计划，应准备新计划并提出对应执行工具调用，'
                '由系统审批门暂停展示；提出调用不是实际提交，不要改成普通文本询问后再重复系统确认。'
                '若用户已取消任务、改为只查询或明确只预览不提交，则不得提出执行调用。'})

        exhausted = int(state.get("read_failures", 0)) >= MAX_READ_FAILURES
        if exhausted:
            model_messages.append({"role": "system", "content":
                "本轮查询连续失败，停止调用工具。请立即用中文总结已取得的数据和失败原因，不得声称查询完整或成功。"})
        model_messages.append({'role': 'system', 'content': BUSINESS_RESPONSE_CHECK})
        llm_tools = compact_openai_tools(selected_tools)
        metrics = InferenceMetrics()
        model_started = time.perf_counter()
        extra_llm = llm_extra_options()
        response_stream = await _client.chat.completions.create(
            model=LLM_MODEL,
            messages=model_messages,
            tools=llm_tools,
            tool_choice="none" if exhausted else "auto",
            stream=True,
            **stream_options(),
            **extra_llm,
        )

        tool_calls: dict[int, dict[str, Any]] = {}
        full_content = ""
        reasoning_content = ""
        stream_started = False
        async for chunk in response_stream:
            metrics.observe(chunk)
            if not chunk.choices:
                continue
            delta = chunk.choices[0].delta
            reasoning_content += getattr(delta, "reasoning_content", None) or ""
            if delta.content:
                if not stream_started:
                    writer({"type": "stream_start"})
                    stream_started = True
                full_content += delta.content
                writer({"type": "stream_chunk", "content": delta.content})

            if delta.tool_calls:
                for call in delta.tool_calls:
                    item = tool_calls.setdefault(
                        call.index,
                        {
                            "id": call.id,
                            "type": "function",
                            "function": {"name": "", "arguments": ""},
                        },
                    )
                    if call.id:
                        item["id"] = call.id
                    if call.function.name:
                        item["function"]["name"] += call.function.name
                    if call.function.arguments:
                        item["function"]["arguments"] += call.function.arguments
    except ContextBudgetExceeded as exc:
        reply = str(exc)
        return {'loop_count': loops, 'pending_tool_calls': [], 'final_reply': reply,
                'stop_reason': 'context_budget',
                'messages': state.get('messages', []) + [{'role': 'assistant', 'content': reply}]}
    except asyncio.CancelledError:
        raise

    await durable_io(record_perf,
        "LLM_Inference",
        time.time() - started,
        state.get("username", "unknown"),
        state.get("session_id", "unknown"),
        {
            "model": LLM_MODEL,
            "prompt": state.get("request_message", ""),
            "streamed": True,
            **metrics.result(),
            **context_metrics,
            **selection_metrics(llm_tools, len(_openai_tools)),
            "engine": "langgraph",
            'thinking_mode': (extra_llm.get('extra_body', {}).get('thinking', {}).get('type') or 'default'),
            'preparation_seconds': model_started - preparation_started,
            'model_stream_seconds': time.perf_counter() - model_started,
            'model_message_chars': sum(len(str(m.get('content', ''))) for m in model_messages),
        },
    )

    ordered_calls = [] if exhausted else [tool_calls[index] for index in sorted(tool_calls)]
    assistant_message: dict[str, Any] = {"role": "assistant"}
    if full_content:
        assistant_message["content"] = full_content
    if ordered_calls:
        assistant_message["tool_calls"] = ordered_calls
        if reasoning_content:
            assistant_message["reasoning_content"] = reasoning_content

    update: dict[str, Any] = {
        'capability_directory': directory,
        "messages": state.get("messages", []) + [assistant_message],
        "loop_count": loops,
        "pending_tool_calls": ordered_calls,
        "approved_plan": "",
        "final_reply": full_content if not ordered_calls else "",
        "stop_reason": "complete" if not ordered_calls else "",
    }
    if stream_started:
        writer({"type": "stream_end", "audience": "activity" if ordered_calls else "answer"})
    return update


def _route_after_agent(state: AgentState) -> str:
    return "policy" if state.get("pending_tool_calls") else END


def _policy_node(state: AgentState) -> dict[str, Any]:
    from agent.memory import session_auto_confirm
    pending = state.get("pending_tool_calls", [])
    actionable = [call for call in pending
                  if not movement_call_blocked(call, state.get("blocked_movement_targets", []))]
    fingerprint = plan_fingerprint(pending)
    if state.get("approved_plan") == fingerprint:
        return {}
    intended = infer_intended_mutations(
        state.get("request_message", ""), actionable
    )
    # Older paused checkpoints must still replay their original interrupt.
    confirmation_enabled = state.get('operation_confirmation_enabled', True)
    decision = evaluate_mutations(
        _completed_counts(state), actionable, intended=intended,
        require_review=requests_execution_review(state.get('request_message', '')),
        auto_confirm=session_auto_confirm(state.get('username', ''), state.get('session_id', '')),
        confirmation_enabled=confirmation_enabled,
    )
    if confirmation_enabled and state.get('approved_plan') and state['approved_plan'] != fingerprint:
        decision = SafetyDecision(True, ('已确认计划发生变化',), decision.totals)
    if not decision.requires_approval:
        return {}

    from agent.approval_display import business_preview
    execution_details = plan_preview(pending)
    import_review = any((call.get("function") or {}).get("name") in
                        {"execute_excel_import_plan", "execute_workflow_import_plan"} for call in pending)
    approval = interrupt(
        {
            "type": "approval_required",
            "import_review": import_review,
            "message": business_preview(pending, execution_details) if import_review else
                       approval_prompt(decision) + "\n\n" + business_preview(pending, execution_details),
            "execution_details": execution_details,
            "plan_id": fingerprint,
            "counts": decision.totals.as_dict(),
            "categories": list(decision.categories),
        }
    )
    if isinstance(approval, dict) and approval.get("approved") is True:
        return {"approval_granted": True, "approved_plan": fingerprint,
                "operation_confirmation_enabled": ENABLE_OPERATION_CONFIRMATION}

    cancelled_messages = list(state.get("messages", []))
    for tool_call in pending:
        function = tool_call.get("function") or {}
        cancelled_messages.append(
            {
                "role": "tool",
                "tool_call_id": tool_call.get("id", "unknown"),
                "name": function.get("name", "unknown"),
                "content": "Action cancelled by the user before execution.",
            }
        )
    reply = "已取消本次待确认操作，未继续执行被拦截的工具。"
    cancelled_messages.append({"role": "assistant", "content": reply})
    return {
        "messages": cancelled_messages,
        "pending_tool_calls": [],
        "final_reply": reply,
        "stop_reason": "cancelled",
    }


def _route_after_policy(state: AgentState) -> str:
    return "execute_tool" if state.get("pending_tool_calls") else END


def _is_parallelizable_read(tool_call: dict[str, Any]) -> bool:
    name = str(((tool_call.get("function") or {}).get("name")) or "")
    policy = TOOL_POLICIES.get(name)
    return bool(
        policy
        and policy.effect == "read"
        and not name.startswith(("prepare_", "preview_"))
        and name != "load_tool_group"
    )


def _canonical_call_key(tool_call: dict[str, Any]) -> tuple[str, dict[str, Any], str] | None:
    function = tool_call.get("function") or {}
    func_name = str(function.get("name") or "")
    func_args_str = str(function.get("arguments") or "{}")
    try:
        func_args = json.loads(func_args_str)
        if not isinstance(func_args, dict):
            return None
    except (json.JSONDecodeError, ValueError):
        return None
    return func_name, func_args, json.dumps(func_args, sort_keys=True, ensure_ascii=False)


def _take_read_wave(pending: list[dict[str, Any]], read_failures: int) -> list[dict[str, Any]]:
    if (
        not pending
        or READ_QUERY_CONCURRENCY <= 1
        or read_failures >= MAX_READ_FAILURES
        or not _is_parallelizable_read(pending[0])
    ):
        return [pending[0]] if pending else []
    limit = min(READ_QUERY_CONCURRENCY, max(1, MAX_READ_FAILURES - read_failures))
    wave: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for tc in pending[:limit]:
        if not _is_parallelizable_read(tc):
            break
        parsed = _canonical_call_key(tc)
        if parsed is None:
            break
        key = (parsed[0], parsed[2])
        if key in seen:
            break
        seen.add(key)
        wave.append(tc)
    return wave or [pending[0]]


async def _run_single_tool_call(
    tool_call: dict[str, Any],
    *,
    messages_snapshot: list[dict[str, Any]],
    read_failures: int,
    blocked_targets: set[str],
    sem: asyncio.Semaphore | None = None,
) -> tuple[str, dict[str, Any], str, float | None, str | None, float, dict | None]:
    from core import chat_tables
    chat_tables.reset_staged()
    function = tool_call.get("function") or {}
    func_name = str(function.get("name") or "")
    func_args_str = str(function.get("arguments") or "{}")
    func_args: dict[str, Any] = {}
    try:
        func_args = json.loads(func_args_str)
        if not isinstance(func_args, dict):
            raise ValueError("tool arguments must be a JSON object")
    except (json.JSONDecodeError, ValueError) as exc:
        return func_name, func_args, f"Error: invalid arguments for {func_name}: {exc}", None, None, 0.0, None

    started = time.time()
    ran_tool = False
    rb_tool: str | None = None
    rb_dur = 0.0
    staged_table: dict | None = None
    try:
        tool_func = get_tool_func(func_name)
        previous_error = previous_failed_read(messages_snapshot, func_name, func_args)
        hallucinated_id = unverified_instance_id(messages_snapshot, func_name, func_args)
        if movement_targets(func_name, func_args) & blocked_targets:
            result = MOVEMENT_RETRY_BLOCKED
        elif tool_func is None:
            result = f"Error: tool '{func_name}' not found"
        elif previous_error:
            result = json.dumps({'error': '本轮相同参数的读取已失败，未重复请求；请使用已有结果说明限制。',
                                 'previous_error': previous_error}, ensure_ascii=False)
        elif hallucinated_id:
            result = json.dumps({'error': hallucinated_id}, ensure_ascii=False)
        elif (func_name.startswith(("get_", "list_"))
              and read_failures >= MAX_READ_FAILURES):
            result = "Error: query failure limit reached; return the available results."
        else:
            ran_tool = True
            if sem is not None:
                async with sem:
                    result = await tool_func(**func_args)
            else:
                result = await tool_func(**func_args)
            staged_table = chat_tables.pop_staged()
            result, rb_tool, rb_dur = await maybe_auto_readback(func_name, func_args, result, get_tool_func)
    except asyncio.CancelledError:
        chat_tables.reset_staged()
        raise
    except Exception as exc:  # Tool errors are returned to the model for recovery.
        chat_tables.reset_staged()
        result = f"Error executing {func_name}: {exc}"
    elapsed = (time.time() - started) if ran_tool or rb_tool is not None else 0.0
    # Always preserve perf telemetry for actual tool runs (including errors/timeouts after entering try).
    return func_name, func_args, str(result), (time.time() - started), rb_tool, rb_dur, staged_table


async def _execute_tool_node(state: AgentState) -> dict[str, Any]:
    writer = get_stream_writer()
    pending = list(state.get("pending_tool_calls", []))
    if not pending:
        return {}

    messages = list(state.get("messages", []))
    creates = int(state.get("create_count", 0))
    updates = int(state.get("update_count", 0))
    deletes = int(state.get("delete_count", 0))
    read_failures = int(state.get("read_failures", 0))
    blocked_targets = set(state.get("blocked_movement_targets", []))
    username = state.get("username", "unknown")
    session_id = state.get("session_id", "unknown")
    request_message = state.get("request_message", "")

    async def _finalize_call(
        tool_call: dict[str, Any],
        func_name: str,
        func_args: dict[str, Any],
        result: str,
        tool_duration: float | None,
        rb_tool: str | None,
        rb_dur: float,
        staged_table: dict | None = None,
    ) -> None:
        nonlocal creates, updates, deletes, read_failures
        if tool_duration is not None:
            await durable_io(
                record_perf,
                "Tool_Execute",
                tool_duration,
                username,
                session_id,
                {"tool": func_name, "prompt": request_message, "engine": "langgraph"},
            )
        if rb_tool is not None:
            await durable_io(
                record_perf,
                "Tool_Execute",
                rb_dur,
                username,
                session_id,
                {"tool": rb_tool, "source": "auto_readback", "prompt": request_message, "engine": "langgraph"},
            )

        try:
            candidate_id = await durable_io(
                record_tool_outcome,
                session_id=session_id,
                tool_name=func_name,
                arguments=func_args,
                result=result,
            )
            if candidate_id is not None:
                writer({"type": "experience_candidate", "candidate_id": candidate_id, "tool": func_name})
        except Exception as exc:
            # Learning telemetry must never change the business transaction result.
            print(f"[WARN] Failed to record experience candidate: {exc}")

        call_count = count_tool_calls([tool_call])
        creates += call_count.creates
        updates += call_count.updates
        deletes += call_count.deletes

        diagnostic = tool_diagnostic(result)
        if diagnostic:
            writer({"type": "tool_diagnostic", "func": func_name, "details": diagnostic})

        if func_name == "execute_camstar_read_plan":
            try:
                from core.ref_resolver import attach_resolved_refs_to_read_plan_json
                result = await attach_resolved_refs_to_read_plan_json(result)
            except Exception:
                pass

        tool_message = {
            "role": "tool",
            "tool_call_id": tool_call.get("id", "unknown"),
            "name": func_name,
            "content": result,
        }
        from core.chat_charts import publish_async as publish_chart
        chart = await publish_chart(
            username, session_id, tool_message["tool_call_id"], request_message, func_name, result
        )
        if chart:
            writer({"type": "chart", "chart": chart})
        from core.chat_tables import publish_async as publish_table
        from agent.list_tables import list_snapshot, table_notice
        snapshot = None
        if staged_table is None:
            snapshot = await list_snapshot(func_name, func_args, result, request_message, get_tool_func)
            staged_table = snapshot
        table = await publish_table(
            username, session_id, tool_message["tool_call_id"], func_name, result, staged_table
        )
        if table:
            if staged_table is not None:
                tool_message["content"] = table_notice(result, table)
            writer({"type": "table", "table": table})
        if movement_failed(result):
            blocked_targets.update(movement_targets(func_name, func_args))
        if func_name.startswith(("get_", "list_")):
            failed = result.startswith(("❌", "Error"))
            if not failed:
                try:
                    parsed_result = json.loads(result)
                    failed = isinstance(parsed_result, dict) and bool(parsed_result.get("error"))
                except (TypeError, ValueError):
                    pass
            read_failures = read_failures + 1 if failed else 0
        messages.append(tool_message)

    first_wave = _take_read_wave(pending, read_failures)
    if len(first_wave) == 1:
        tool_call = pending.pop(0)
        function = tool_call.get("function") or {}
        writer({"type": "step", "func": str(function.get("name") or ""), "args": str(function.get("arguments") or "{}")})
        func_name, func_args, result, tool_duration, rb_tool, rb_dur, staged_table = await _run_single_tool_call(
            tool_call,
            messages_snapshot=messages,
            read_failures=read_failures,
            blocked_targets=blocked_targets,
        )
        await _finalize_call(tool_call, func_name, func_args, result, tool_duration, rb_tool, rb_dur, staged_table)
    else:
        sem = asyncio.Semaphore(READ_QUERY_CONCURRENCY)
        executed_keys: set[tuple[str, str]] = set()
        while pending:
            wave = _take_read_wave(pending, read_failures)
            if not wave:
                break
            if len(wave) == 1:
                if not _is_parallelizable_read(wave[0]) or read_failures >= MAX_READ_FAILURES:
                    break
                parsed = _canonical_call_key(wave[0])
                if parsed is None or (parsed[0], parsed[2]) in executed_keys:
                    break
            del pending[:len(wave)]
            for tc in wave:
                parsed = _canonical_call_key(tc)
                if parsed is not None:
                    executed_keys.add((parsed[0], parsed[2]))
                fn = tc.get("function") or {}
                writer({"type": "step", "func": str(fn.get("name") or ""), "args": str(fn.get("arguments") or "{}")})
            snapshot = list(messages)
            outcomes = await asyncio.gather(*(
                _run_single_tool_call(
                    tc,
                    messages_snapshot=snapshot,
                    read_failures=read_failures,
                    blocked_targets=blocked_targets,
                    sem=sem,
                )
                for tc in wave
            ))
            for tc, (func_name, func_args, result, tool_duration, rb_tool, rb_dur, staged_table) in zip(wave, outcomes):
                await _finalize_call(tc, func_name, func_args, result, tool_duration, rb_tool, rb_dur, staged_table)

    return {
        "messages": messages,
        "pending_tool_calls": pending,
        "create_count": creates,
        "update_count": updates,
        "delete_count": deletes,
        "read_failures": read_failures,
        "blocked_movement_targets": sorted(blocked_targets),
    }


def _route_after_tool(state: AgentState) -> str:
    return "execute_tool" if state.get("pending_tool_calls") else "agent"


def _build_graph(checkpointer: AsyncSqliteSaver):
    builder = StateGraph(AgentState)
    builder.add_node("agent", _agent_node)
    builder.add_node("policy", _policy_node)
    builder.add_node("execute_tool", _execute_tool_node)
    builder.add_edge(START, "agent")
    builder.add_conditional_edges("agent", _route_after_agent)
    builder.add_conditional_edges("policy", _route_after_policy)
    builder.add_conditional_edges("execute_tool", _route_after_tool)
    return builder.compile(checkpointer=checkpointer)


async def init_langgraph_runtime(client: Any, openai_tools: list[dict[str, Any]]) -> None:
    global _client, _openai_tools, _graph, _checkpointer_cm
    if _graph is not None:
        return

    db_path = os.path.abspath(LANGGRAPH_CHECKPOINT_DB)
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    _checkpointer_cm = AsyncSqliteSaver.from_conn_string(db_path)
    checkpointer = await _checkpointer_cm.__aenter__()
    _client = client
    _openai_tools = openai_tools
    _graph = _build_graph(checkpointer)
    print(f"[OK] LangGraph 执行引擎已启用，检查点：{db_path}")


async def close_langgraph_runtime() -> None:
    global _client, _openai_tools, _graph, _checkpointer_cm
    if _checkpointer_cm is not None:
        await _checkpointer_cm.__aexit__(None, None, None)
    _client = None
    _openai_tools = []
    _graph = None
    _checkpointer_cm = None


async def get_workflow_status(username: str, session_id: str) -> dict[str, Any]:
    """Expose only UI-safe checkpoint metadata, never prompts or tool arguments."""
    result: dict[str, Any] = {"engine": "langgraph", "status": "idle"}
    if session_id not in user_memories.get(username, {}).get("sessions", {}):
        return result
    if _graph is None:
        return {**result, "status": "unavailable"}
    snapshot = await _graph.aget_state(_graph_config(username, session_id))
    approval = _first_interrupt_value(snapshot)
    if approval is not None:
        # Reformat existing pending approvals for display without changing the
        # stored interrupt, its arguments, or the plan fingerprint.
        message = approval.get('message', '')
        if not ENABLE_OPERATION_CONFIRMATION and '点击“确认执行”，或' in message:
            message = message.replace('点击“确认执行”，或', '')
            approval = {**approval, 'message': message}
        if '待执行工具与参数：' in message and not approval.get('execution_details'):
            from agent.approval_display import business_preview
            details = '待执行工具与参数：' + message.split('待执行工具与参数：', 1)[1]
            approval = {**approval,
                        'message': '请核对以下操作，确认后提交；如需调整，请取消后说明修改内容。\n\n'
                                   + business_preview(snapshot.values.get('pending_tool_calls', []), details),
                        'execution_details': details}
        return {**result, "status": "approval_required", "approval": approval}
    if snapshot.values:
        reason = snapshot.values.get("stop_reason", "")
        # A checkpoint with pending nodes does not prove a live worker exists.
        result["status"] = "incomplete" if snapshot.next else {
            "complete": "complete", "cancelled": "cancelled",
            "loop_limit": "limited",
            "context_budget": "context_limited",
        }.get(reason, "idle")
    return result


async def _stream_graph(
    graph_input: AgentState | Command,
    graph_config: dict[str, Any],
) -> AsyncIterator[str]:
    async for mode, payload in _graph.astream(
        graph_input,
        graph_config,
        stream_mode=["custom", "updates"],
    ):
        if mode == "custom" and isinstance(payload, dict):
            yield _sse(payload)


async def _sync_legacy_messages(
    username: str,
    session_id: str,
    graph_config: dict[str, Any],
) -> AgentState:
    snapshot = await _graph.aget_state(graph_config)
    state: AgentState = snapshot.values
    if not _has_interrupt(snapshot) and state.get("messages"):
        legacy_messages = await asyncio.to_thread(get_user_messages, username, session_id)
        legacy_messages[:] = state["messages"]
        await durable_io(save_user_session, username, session_id)
    return state


async def langgraph_chat_stream(
    username: str,
    message: str,
    session_id: str | None = None,
) -> AsyncIterator[str]:
    if _graph is None:
        raise RuntimeError("LangGraph runtime has not been initialized")

    chat_messages = await asyncio.to_thread(get_user_messages, username, session_id)
    actual_session_id = _actual_session_id(username, session_id)
    try:
        await asyncio.to_thread(record_feedback, username, actual_session_id, message, chat_messages)
    except Exception as exc:
        # Learning telemetry must not prevent an answer or approval resumption.
        print(f'[WARN] Failed to capture answer feedback: {type(exc).__name__}')
    is_first_message = len(chat_messages) == 1
    graph_config = _graph_config(username, actual_session_id)

    snapshot = await _graph.aget_state(graph_config)
    start_new_request = not _has_interrupt(snapshot)
    revising_approval = False
    if _has_interrupt(snapshot):
        if is_explicit_confirmation(message):
            try:
                async for event in _stream_graph(
                    Command(resume={"approved": True, "response": message}),
                    graph_config,
                ):
                    yield event
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                yield _sse(error_event("暂时无法继续此任务，请查看技术详情；已提交的操作请先核实。", exc))
                return
        elif is_explicit_rejection(message):
            try:
                async for event in _stream_graph(
                    Command(resume={"approved": False, "response": message}),
                    graph_config,
                ):
                    yield event
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                yield _sse(error_event("暂时无法取消此任务，请查看技术详情并核实当前状态。", exc))
                return
        else:
            # A correction or topic change must invalidate the old approval.
            # Repeating its prompt used to discard the user's new instruction;
            # a later generic confirmation could then execute stale arguments.
            try:
                async for event in _stream_graph(
                    Command(resume={"approved": False, "response": message}), graph_config,
                ):
                    yield event
                await _sync_legacy_messages(username, actual_session_id, graph_config)
                chat_messages = await asyncio.to_thread(get_user_messages, username, actual_session_id)
                start_new_request = True
                revising_approval = True
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                yield _sse(error_event("原审批未能撤销，新指令尚未处理，请先核实审批状态。", exc))
                return
    if start_new_request:
        chat_messages.append({"role": "user", "content": message})
        await durable_io(save_user_session, username, actual_session_id)

        if is_first_message and actual_session_id != "unknown":
            # Imported lazily to avoid a module cycle with llm_client.
            from agent.llm_client import generate_title

            title = await generate_title(message)
            await durable_io(update_session_title, username, actual_session_id, title)
            yield _sse(
                {
                    "type": "title_update",
                    "title": title,
                    "session_id": actual_session_id,
                }
            )

        initial_state: AgentState = {
            "messages": list(chat_messages),
            "username": username,
            "session_id": actual_session_id,
            "request_message": message,
            "loop_count": 0,
            "create_count": 0,
            "update_count": 0,
            "delete_count": 0,
            "approval_granted": False,
            "operation_confirmation_enabled": ENABLE_OPERATION_CONFIRMATION,
            "pending_tool_calls": [],
            "final_reply": "",
            "stop_reason": "",
            "revising_approval": revising_approval,
            "read_failures": 0,
            "blocked_movement_targets": [],
            "capability_directory": "",
        }
        try:
            async for event in _stream_graph(initial_state, graph_config):
                yield event
        except asyncio.CancelledError:
            raise
        except GraphRecursionError:
            yield _sse(
                {
                    "type": "error",
                    "message": (
                        "任务连续推理次数超过安全上限，已停止执行。"
                        "请缩小查询范围后重试。"
                    ),
                }
            )
            return
        except Exception as exc:
            yield _sse(error_event("本次任务未能完成，请查看技术详情；已提交的操作请先核实。", exc))
            return

    final_snapshot = await _graph.aget_state(graph_config)
    if _has_interrupt(final_snapshot):
        interrupt_value = _first_interrupt_value(final_snapshot) or {}
        yield _sse(
            {
                "type": "done",
                "reply": interrupt_value.get(
                    "message", "操作已暂停，请明确确认或取消。"
                ),
            }
        )
        return

    final_state = await _sync_legacy_messages(
        username, actual_session_id, graph_config
    )
    reply = final_state.get("final_reply", "")
    if reply and final_state.get("stop_reason") in {"loop_limit", "cancelled", "context_budget"}:
        yield _sse({"type": "done", "reply": reply})
    elif not reply:
        yield _sse({"type": "done", "reply": "任务已完成。"})
