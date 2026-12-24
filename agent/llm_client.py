"""
LLM 客户端 & 工具编排
========================
负责 LLM 初始化、MCP Tool 注册到 OpenAI schema、以及流式聊天处理。
"""

import json
import re
import asyncio
import logging
import time
from typing import Any
from openai import AsyncOpenAI

from config import (
    LLM_API_KEY, LLM_BASE_URL, LLM_MODEL, MAX_TOOL_LOOPS,
    AGENT_ENGINE, ENABLE_OPERATION_CONFIRMATION, LLM_TIMEOUT,
)
from agent.memory import get_user_messages, save_user_session, update_session_title, user_memories
from tools import mcp, get_tool_func
from core.tool_catalog import TOOL_POLICIES
from agent.tool_routing import (
    select_tools, selection_metrics, ROUTING_INSTRUCTION, routing_instructions,
    compact_tool_description, compact_openai_schema, compact_openai_tool, compact_openai_tools,
    clear_compact_tool_cache,
)
from agent.prompts import deduplicate_runtime_rules, BUSINESS_PRESENTATION_RULE, BUSINESS_RESPONSE_CHECK, OPERATION_CONFIRMATION_DISABLED_RULE
from agent.experience import build_runtime_experience_context, record_tool_outcome
from agent.learning import record_feedback
from agent.capability_query import read_capability_directory, capability_context, render_capability_overview
from agent.safety import MutationCounts, classify_tool, count_tool_calls, evaluate_mutations, approval_prompt
from agent.safety import requests_execution_review
from core.perf_logger import record_perf
from core.async_io import durable_io
from core.user_errors import error_event, tool_diagnostic
from agent.read_efficiency import previous_failed_read, maybe_auto_readback, unverified_instance_id
from agent.context_budget import budget_history
from core.inference_metrics import InferenceMetrics, stream_options, llm_extra_options
from core.movement_policy import movement_targets, movement_failed, movement_call_blocked, MOVEMENT_RETRY_BLOCKED

logger = logging.getLogger(__name__)

oai_client = AsyncOpenAI(
    api_key=LLM_API_KEY or "unconfigured", base_url=LLM_BASE_URL,
    timeout=LLM_TIMEOUT, max_retries=0,
)

# 存储已注册的 OpenAI 格式工具列表
openai_tools: list[dict] = []


async def register_tools():
    """
    从 MCP Server 读取所有已注册的工具，转换为 OpenAI function calling 格式。
    应在 FastAPI lifespan 启动时调用。
    """
    global openai_tools
    openai_tools.clear()
    clear_compact_tool_cache()

    mcp_tools = await mcp.list_tools()
    for t in mcp_tools:
        if t.name not in TOOL_POLICIES or not callable(get_tool_func(t.name)):
            raise RuntimeError(f"Tool lacks explicit policy or callable: {t.name}")
        openai_tools.append({
            "type": "function",
            "function": {
                "name": t.name,
                "description": t.description,
                "parameters": t.parameters
            }
        })
    print(f"[OK] 成功加载了 {len(openai_tools)} 个 Camstar MCP Tools。")
    return openai_tools

async def generate_title(message: str) -> str:
    # Titles must never delay the business request with a separate LLM call.
    return " ".join(message.split())[:30] or "新对话"


async def legacy_chat_stream(username: str, message: str, session_id: str = None):
    """
    SSE 流式聊天生成器。
    每执行一步工具调用都会向前端推送进度事件。
    """
    chat_messages = await asyncio.to_thread(get_user_messages, username, session_id)
    
    # 尝试恢复 session_id，保证日志准确性和更新标题
    actual_session_id = session_id
    if not actual_session_id:
        actual_session_id = user_memories.get(username, {}).get("active_session", "unknown")
        
    is_first_message = (len(chat_messages) == 1) # 只有 system prompt
    try:
        await asyncio.to_thread(record_feedback, username, actual_session_id, message, chat_messages)
    except Exception as exc:
        logger.warning('Failed to capture answer feedback: %s', type(exc).__name__)
        
    chat_messages.append({"role": "user", "content": message})
    await durable_io(save_user_session, username, actual_session_id)

    if is_first_message and actual_session_id != "unknown":
        new_title = await generate_title(message)
        await durable_io(update_session_title, username, actual_session_id, new_title)
        yield f"data: {json.dumps({'type': 'title_update', 'title': new_title, 'session_id': actual_session_id}, ensure_ascii=False)}\n\n"


    from agent.spc_chat import render
    direct=await render(chat_messages,username,actual_session_id)
    if direct:
        events,extra,answer=direct
        chat_messages.extend(extra+[dict(role='assistant',content=answer)])
        await durable_io(save_user_session,username,actual_session_id)
        for event in events+[dict(type='stream_start'),dict(type='stream_chunk',content=answer),
                             dict(type='stream_end',audience='answer')]:
            yield f"data: {json.dumps(event,ensure_ascii=False)}\n\n"
        return

    loops = 0
    turn_create_count = 0
    turn_update_count = 0
    turn_delete_count = 0
    blocked_movement_targets = set()
    directory = ''

    while True:
        loops += 1
        if loops > MAX_TOOL_LOOPS:
            reply = f"⚠️ 遇到过多连续的操作，达到预设循环上限 ({MAX_TOOL_LOOPS} 次)，自动中断了当前任务。如需调整，请在 .env 文件中修改 MAX_TOOL_LOOPS 的值。"
            chat_messages.append({"role": "assistant", "content": reply})
            await durable_io(save_user_session, username, actual_session_id)
            yield f"data: {json.dumps({'type': 'done', 'reply': reply}, ensure_ascii=False)}\n\n"
            break

        try:
            from agent.detail_reads import next_detail_call
            planned = next_detail_call(chat_messages, openai_tools)
            if planned:
                tool_calls_dict = {0: planned}
                full_content = reasoning_content = ""
                has_started_stream = False
            else:
                llm_start_time = time.time()
                preparation_started = time.perf_counter()
                selected_tools = select_tools(openai_tools, chat_messages)
                if not directory:
                    directory_started = time.time()
                    directory = await read_capability_directory(chat_messages, selected_tools, get_tool_func)
                    if directory:
                        yield f"data: {json.dumps({'type': 'step', 'func': 'get_capabilities', 'args': '{}'}, ensure_ascii=False)}\n\n"
                        await durable_io(record_perf, 'Tool_Execute', time.time() - directory_started,
                            username, actual_session_id, {'tool': 'get_capabilities', 'source': 'local_prefetch', 'prompt': message})
                quick_reply = render_capability_overview(message, directory) if directory else None
                if quick_reply is not None:
                    chat_messages.append({'role': 'assistant', 'content': quick_reply})
                    await durable_io(save_user_session, username, actual_session_id)
                    await durable_io(record_perf, 'Capability_Overview', time.time() - llm_start_time,
                        username, actual_session_id, {'source': 'live_registry_renderer', 'model_calls': 0, 'prompt': message})
                    yield f"data: {json.dumps({'type': 'done', 'reply': quick_reply}, ensure_ascii=False)}\n\n"
                    break
                model_messages, context_metrics = budget_history(chat_messages)
                tool_names = {m.get('name') for m in chat_messages[-8:] if m.get('role') == 'tool'}
                try:
                    learned = await asyncio.to_thread(build_runtime_experience_context, message,
                        tool_names, username, actual_session_id)
                except Exception as exc:
                    logger.warning('Learned context unavailable: %s', type(exc).__name__)
                    learned = ''
                # Keep prior-turn prefix invariant for provider KV cache; place per-turn rules
                # immediately before the active user turn and mid-turn context at the tail.
                turn_start = max((i for i, m in enumerate(model_messages) if m.get('role') == 'user'), default=len(model_messages))
                turn_rules = [
                    {"role": "system", "content": deduplicate_runtime_rules(
                        model_messages, routing_instructions(selected_tools, chat_messages) + "\n" + BUSINESS_PRESENTATION_RULE)},
                ]
                from agent.memory import session_auto_confirm, AUTO_CONFIRM_INSTRUCTION
                if not ENABLE_OPERATION_CONFIRMATION:
                    turn_rules.append({'role': 'system', 'content': OPERATION_CONFIRMATION_DISABLED_RULE})
                elif session_auto_confirm(username, actual_session_id):
                    turn_rules.append({'role': 'system', 'content': AUTO_CONFIRM_INSTRUCTION})
                model_messages[turn_start:turn_start] = turn_rules
                if learned:
                    model_messages.append({'role': 'system', 'content': learned})
                if directory:
                    model_messages.append({'role': 'system', 'content': capability_context(directory)})
                model_messages.append({'role': 'system', 'content': BUSINESS_RESPONSE_CHECK})
                llm_tools = compact_openai_tools(selected_tools)
                metrics = InferenceMetrics()
                model_started = time.perf_counter()
                extra_llm = llm_extra_options()
                response_stream = await oai_client.chat.completions.create(
                    model=LLM_MODEL,
                    messages=model_messages,
                    tools=llm_tools,
                    tool_choice="auto",
                    stream=True,
                    **stream_options(),
                    **extra_llm,
                )
            
                tool_calls_dict = {}
                full_content = ""
                reasoning_content = ""
                has_started_stream = False
            
                async for chunk in response_stream:
                    metrics.observe(chunk)
                    if len(chunk.choices) == 0:
                        continue
                    delta = chunk.choices[0].delta
                    reasoning_content += getattr(delta, "reasoning_content", None) or ""
                
                    # 推送流式文本
                    if delta.content:
                        if not has_started_stream:
                            yield f"data: {json.dumps({'type': 'stream_start'}, ensure_ascii=False)}\n\n"
                            has_started_stream = True
                        full_content += delta.content
                        # Streaming per chunk
                        yield f"data: {json.dumps({'type': 'stream_chunk', 'content': delta.content}, ensure_ascii=False)}\n\n"
                
                    # 拼接工具调用
                    if delta.tool_calls:
                        for tc in delta.tool_calls:
                            idx = tc.index
                            if idx not in tool_calls_dict:
                                tool_calls_dict[idx] = {
                                    "id": tc.id,
                                    "type": "function",
                                    "function": {
                                        "name": tc.function.name or "",
                                        "arguments": tc.function.arguments or ""
                                    }
                                }
                            else:
                                if tc.function.name:
                                    tool_calls_dict[idx]["function"]["name"] += tc.function.name
                                if tc.function.arguments:
                                    tool_calls_dict[idx]["function"]["arguments"] += tc.function.arguments

                llm_duration = time.time() - llm_start_time
                await durable_io(record_perf,"LLM_Inference", llm_duration, username, actual_session_id, {"model": LLM_MODEL, "prompt": message, "streamed": True, **metrics.result(), **context_metrics, **selection_metrics(llm_tools, len(openai_tools)),
                    'thinking_mode': (extra_llm.get('extra_body', {}).get('thinking', {}).get('type') or 'default'),
                    'preparation_seconds': model_started - preparation_started,
                    'model_stream_seconds': time.perf_counter() - model_started,
                    'model_message_chars': sum(len(str(m.get('content', ''))) for m in model_messages)})
        except asyncio.CancelledError:
            print(f"[WARN] [中止] 用户取消了请求 [@{username}]")
            raise
        except Exception as e:
            payload = error_event("暂时无法生成回复，请查看技术详情；已提交的操作请先核实。", e)
            yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
            break

        # 整理出 response 结构
        response_tool_calls = [tool_calls_dict[k] for k in sorted(tool_calls_dict.keys())]

        # 序列化模型回复以存入记忆
        msg_dict = {"role": "assistant"}
        if full_content:
            msg_dict["content"] = full_content
        if response_tool_calls:
            msg_dict["tool_calls"] = response_tool_calls
            if reasoning_content:
                msg_dict["reasoning_content"] = reasoning_content
            
        chat_messages.append(msg_dict)
        await durable_io(save_user_session, username, actual_session_id)

        if has_started_stream and response_tool_calls:
            yield f"data: {json.dumps({'type': 'stream_end', 'audience': 'activity'}, ensure_ascii=False)}\n\n"

        # 无工具调用 → 返回最终回答
        if not response_tool_calls:
            if has_started_stream:
                # 已经推过流，则用 stream_end
                yield f"data: {json.dumps({'type': 'stream_end'}, ensure_ascii=False)}\n\n"
            else:
                # 从没推过流，用原来的 done 兜底
                yield f"data: {json.dumps({'type': 'done', 'reply': full_content}, ensure_ascii=False)}\n\n"
            break

        from agent.memory import session_auto_confirm
        decision = evaluate_mutations(
            MutationCounts(turn_create_count, turn_update_count, turn_delete_count),
            [call for call in response_tool_calls if not movement_call_blocked(call, blocked_movement_targets)],
            require_review=requests_execution_review(message),
            auto_confirm=session_auto_confirm(username, actual_session_id),
            confirmation_enabled=ENABLE_OPERATION_CONFIRMATION,
        )
        for tool_call in response_tool_calls:
            func_name = tool_call["function"]["name"]
            func_args_str = tool_call["function"]["arguments"]
            if movement_call_blocked(tool_call, blocked_movement_targets):
                chat_messages.append({"role": "tool", "tool_call_id": tool_call["id"],
                                      "name": func_name, "content": MOVEMENT_RETRY_BLOCKED})
                continue
            if decision.requires_approval and (
                classify_tool(func_name) is not None
                or TOOL_POLICIES.get(func_name) and TOOL_POLICIES[func_name].always_confirm
            ):
                chat_messages.append({"role": "tool", "tool_call_id": tool_call["id"],
                                      "name": func_name, "content": approval_prompt(decision) + "\n请使用 LangGraph 模式完成绑定执行计划的确认；legacy 模式不执行此操作。"})
                continue
            amount = count_tool_calls([tool_call])
            turn_create_count += amount.creates
            turn_update_count += amount.updates
            turn_delete_count += amount.deletes

            print(f"[RUN] 执行: {func_name}({func_args_str}) [@{username}]")
            # 向前端推送当前正在调用的工具名
            yield f"data: {json.dumps({'type': 'step', 'func': func_name, 'args': func_args_str}, ensure_ascii=False)}\n\n"

            try:
                func_args = json.loads(func_args_str)
            except json.JSONDecodeError:
                func_args = {}

            tool_start_time = time.time()
            from core import chat_tables
            chat_tables.reset_staged()
            staged_table = None
            try:
                tool_func = get_tool_func(func_name)
                previous_error = previous_failed_read(chat_messages, func_name, func_args)
                hallucinated_id = unverified_instance_id(chat_messages, func_name, func_args)
                if movement_targets(func_name, func_args) & blocked_movement_targets:
                    result = MOVEMENT_RETRY_BLOCKED
                elif tool_func is None:
                    result = f"Error: tool '{func_name}' not found"
                elif previous_error:
                    result = json.dumps({'error': '本轮相同参数的读取已失败，未重复请求；请使用已有结果说明限制。',
                                         'previous_error': previous_error}, ensure_ascii=False)
                elif hallucinated_id:
                    result = json.dumps({'error': hallucinated_id}, ensure_ascii=False)
                else:
                    result = await tool_func(**func_args)
                    staged_table = chat_tables.pop_staged()
                    result, rb_tool, rb_dur = await maybe_auto_readback(func_name, func_args, result, get_tool_func)
                    if rb_tool is not None:
                        await durable_io(record_perf, "Tool_Execute", rb_dur, username, actual_session_id,
                            {"tool": rb_tool, "source": "auto_readback", "prompt": message})
            except asyncio.CancelledError:
                print(f"[WARN] [中止] 用户在执行工具 {func_name} 时取消了请求")
                chat_messages.append({
                    "role": "tool",
                    "tool_call_id": tool_call["id"],
                    "name": func_name,
                    "content": "Action aborted by user/system."
                })
                await durable_io(save_user_session, username, actual_session_id)
                raise
            except Exception as e:
                result = f"Error executing {func_name}: {e}"
            
            tool_duration = time.time() - tool_start_time
            try:
                await asyncio.to_thread(record_tool_outcome, session_id=actual_session_id,
                    tool_name=func_name, arguments=func_args, result=result)
            except Exception as exc:
                logger.warning('Failed to record learning event: %s', type(exc).__name__)
            if movement_failed(result):
                blocked_movement_targets.update(movement_targets(func_name, func_args))
            await durable_io(record_perf,f"Tool_Execute", tool_duration, username, actual_session_id, {"tool": func_name, "prompt": message})

            if func_name == "execute_camstar_read_plan":
                try:
                    from core.ref_resolver import attach_resolved_refs_to_read_plan_json
                    result = await attach_resolved_refs_to_read_plan_json(str(result))
                except Exception:
                    pass

            from core.chat_charts import publish_async as publish_chart
            chart = await publish_chart(username, actual_session_id, tool_call['id'], message, func_name, str(result))
            if chart:
                yield f"data: {json.dumps({'type': 'chart', 'chart': chart}, ensure_ascii=False)}\n\n"
            from agent.list_tables import list_snapshot, table_notice
            snapshot = None
            if staged_table is None:
                snapshot = await list_snapshot(func_name, func_args, result, message, get_tool_func)
                staged_table = snapshot
            table = await chat_tables.publish_async(username, actual_session_id, tool_call['id'], func_name, str(result), staged_table)
            if table:
                if staged_table is not None:
                    result = table_notice(result, table)
                yield f"data: {json.dumps({'type': 'table', 'table': table}, ensure_ascii=False)}\n\n"
            diagnostic = tool_diagnostic(result)
            if diagnostic:
                yield f"data: {json.dumps({'type': 'tool_diagnostic', 'func': func_name, 'details': diagnostic}, ensure_ascii=False)}\n\n"

            chat_messages.append({
                "role": "tool",
                "tool_call_id": tool_call["id"],
                "name": func_name,
                "content": str(result)
            })
            await durable_io(save_user_session, username, actual_session_id)


async def chat_stream(username: str, message: str, session_id: str = None):
    """Dispatch chat requests to the configured execution engine."""
    try:
        if AGENT_ENGINE == "langgraph":
            from agent.langgraph_runtime import langgraph_chat_stream

            async for event in langgraph_chat_stream(username, message, session_id):
                yield event
            return

        async for event in legacy_chat_stream(username, message, session_id):
            yield event
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.exception("Chat stream failed for user %s", username)
        payload = error_event("本次任务未能完成，请查看技术详情；已提交的操作请先核实。", exc)
        yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
