"""Regression and verification coverage for the 10 end-to-end performance optimizations."""
import asyncio
import json
import sqlite3
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agent import context_budget, langgraph_runtime as runtime, llm_client, read_efficiency
from agent.tool_routing import routing_instructions, select_tools
from core import capability_freshness as freshness, read_catalog, read_plan, retention
from core.inference_metrics import llm_extra_options
from core.response import smart_response
from core.tool_catalog import TOOL_POLICIES
from tools import mcp, read_orchestration, tool_discovery
from web.chat_runs import ChatRuns


def test_llm_extra_options_respects_thinking_mode(monkeypatch):
    monkeypatch.delenv("LLM_THINKING_MODE", raising=False)
    assert llm_extra_options() == {}
    monkeypatch.setenv("LLM_THINKING_MODE", "disabled")
    assert llm_extra_options() == {"extra_body": {"thinking": {"type": "disabled"}}}
    monkeypatch.setenv("LLM_THINKING_MODE", "enabled")
    assert llm_extra_options() == {"extra_body": {"thinking": {"type": "enabled"}}}
    monkeypatch.setenv("LLM_THINKING_MODE", "unknown")
    assert llm_extra_options() == {}


def test_runtime_auto_readback_after_modeling_update(monkeypatch):
    put_ok = AsyncMock(return_value='{"value": "Mfg Order \\"MO-00001\\" updated"}')
    get_ok = AsyncMock(return_value='{"source":"MfgOrders/001:summary","complete":true,"data":{"Qty":44}}')
    lookup = lambda name: {"update_mfgorder": put_ok, "get_mfgorder_details": get_ok}.get(name)

    combined, rb_tool, rb_dur = asyncio.run(
        read_efficiency.maybe_auto_readback("update_mfgorder", {"key": "001", "qty": 44}, put_ok.return_value, lookup)
    )
    assert rb_tool == "get_mfgorder_details" and rb_dur >= 0
    assert "[自动回读核验结果 (get_mfgorder_details, key=001)]" in combined
    assert '"Qty":44' in combined
    get_ok.assert_awaited_once_with(key="001")

    # Failed PUT or missing/colliding readback must not trigger readback
    failed_text, failed_rb, _ = asyncio.run(
        read_efficiency.maybe_auto_readback("update_mfgorder", {"key": "001"}, "❌ Request timed out", lookup)
    )
    assert failed_rb is None and failed_text == "❌ Request timed out"

    same_fn = AsyncMock(return_value="ok")
    _, same_rb, _ = asyncio.run(
        read_efficiency.maybe_auto_readback("update_mfgorder", {"key": "001"}, "ok", lambda _: same_fn)
    )
    assert same_rb is None


def test_read_plan_clear_output_ref_error_and_new_datasets(monkeypatch):
    monkeypatch.setattr(read_catalog, "dataset_metadata", AsyncMock(return_value={
        "content": {"table": "Product", "schema": "dbo", "key": "ProductId", "columns": {"ProductId": {"DATA_TYPE": "varchar"}}},
        "cached": True, "schema_digest": "h",
    }))
    monkeypatch.setattr(read_catalog, "sql_rows", AsyncMock(return_value=[]))

    bad_output_plan = {
        "version": 1,
        "steps": [{"id": "orders", "op": "dataset", "dataset": "orders", "fields": ["MfgOrderName"]}],
        "output": {"orders": "orders#/data"},
    }
    answer = json.loads(asyncio.run(read_orchestration.execute_camstar_read_plan(bad_output_plan)))
    assert answer["complete"] is False and answer["stage"] == "plan_validation"
    assert "$ref" in answer["error"]

    for ds, field in (("products", "WorkflowId"), ("product_bases", "ProductName"),
                      ("workflows", "WorkflowRevision"), ("workflow_bases", "WorkflowName")):
        parsed, _ = read_plan.validate(
            {"version": 1, "steps": [{"id": "s1", "op": "dataset", "dataset": ds, "fields": [field]}], "output": {"$ref": "s1#/data"}},
            {},
        )
        assert parsed.steps[0].dataset == ds


def test_smart_response_adds_returned_count_only_to_odata_lists():
    single = {"InstanceID": "001", "Name": "WF-A"}
    assert json.loads(smart_response(single)) == single

    small_list = {"value": [{"Name": "A"}, {"Name": "B"}]}
    parsed_small = json.loads(smart_response(small_list))
    assert parsed_small["returned_count"] == 2 and len(parsed_small["value"]) == 2

    large_list = {"value": [{"InstanceID": f"{i:016x}", "Name": f"WF-{i}", "Extra": "x" * 200} for i in range(40)]}
    rendered = smart_response(large_list)
    assert '"returned_count": 40' in rendered


def test_openai_schema_compaction_does_not_alter_mcp_inventory(monkeypatch):
    asyncio.run(llm_client.register_tools())
    mcp_tools = {t.name: t for t in asyncio.run(mcp.list_tools())}
    oai_map = {t["function"]["name"]: t for t in llm_client.openai_tools}

    # Both MCP inventory and registered openai_tools preserve full enum choices for audit/discovery
    assert "anyOf" in mcp_tools["update_catalog_item"].parameters["properties"]["entity"]
    assert "anyOf" in oai_map["update_catalog_item"]["function"]["parameters"]["properties"]["entity"]

    # Inference-time compaction collapses >16-option enum/anyOf and strips Pydantic titles without mutating source
    compacted_list = llm_client.compact_openai_tools(llm_client.openai_tools)
    compacted_map = {t["function"]["name"]: t for t in compacted_list}
    oai_entity_props = compacted_map["update_catalog_item"]["function"]["parameters"]["properties"]["entity"]
    assert oai_entity_props["type"] == "string"
    assert "anyOf" not in oai_entity_props and "title" not in oai_entity_props
    assert "支持" in oai_entity_props["description"]
    assert "anyOf" in oai_map["update_catalog_item"]["function"]["parameters"]["properties"]["entity"]

    total_oai_chars = sum(len(json.dumps(t["function"], ensure_ascii=False)) for t in llm_client.openai_tools)
    total_compacted_chars = sum(len(json.dumps(t["function"], ensure_ascii=False, separators=(",", ":"))) for t in compacted_list)
    assert total_compacted_chars < total_oai_chars * 0.75

    # Verify _agent_node sends compacted tools to the LLM client
    captured = []

    async def create(**kwargs):
        captured.append(kwargs["tools"])
        async def chunks():
            yield SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="ok", tool_calls=None))])
        return chunks()

    monkeypatch.setattr(runtime, "_client", SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create))))
    monkeypatch.setattr(runtime, "_openai_tools", llm_client.openai_tools)
    monkeypatch.setattr(runtime, "get_stream_writer", lambda: lambda _: None)
    monkeypatch.setattr(runtime, "record_perf", lambda *a, **k: None)
    monkeypatch.setattr(runtime, "build_runtime_experience_context", lambda *a: "")
    asyncio.run(runtime._agent_node({"messages": [{"role": "user", "content": "修改职业 Occupations"}]}))
    sent_update = next(t for t in captured[0] if t["function"]["name"] == "update_catalog_item")
    assert sent_update["function"]["parameters"]["properties"]["entity"]["type"] == "string"


def test_routing_precision_and_subtopic_narrowing():
    tools = [{"function": {"name": n}} for n in TOOL_POLICIES]
    wf_tools = select_tools(tools, [{"role": "user", "content": "查询所有工艺路线"}])
    wf_groups = {TOOL_POLICIES[t["function"]["name"]].group for t in wf_tools}
    assert "workflow" in wf_groups and "spec" not in wf_groups

    mo_tools = select_tools(tools, [
        {"role": "user", "content": "查询WF-WM-900A这个工艺路线对应的工单"},
        {"role": "assistant", "content": "MO-00001"},
        {"role": "user", "content": "MO-00001的数量改为45"},
    ])
    mo_groups = {TOOL_POLICIES[t["function"]["name"]].group for t in mo_tools}
    assert "mfgorder" in mo_groups and "workflow" not in mo_groups and "spec" not in mo_groups

    cross = select_tools(tools, [{"role": "user", "content": "查询WF-WM-900A这个工艺路线对应的工单"}])
    assert "execute_camstar_read_plan" in {t["function"]["name"] for t in cross}

    spc_msgs = [{"role": "user", "content": "查看参数趋势和I-MR控制图"}]
    spc_tools = select_tools(tools, spc_msgs)
    narrowed = routing_instructions(spc_tools, spc_msgs)
    broad = routing_instructions(spc_tools)
    assert "analyze_spc_history" in narrowed
    assert "prepare_quality_approval_delegation" not in narrowed
    assert len(narrowed) < len(broad) * 0.5


def test_kv_prefix_cache_order_and_completed_read_projection(monkeypatch):
    requests = []

    async def create(**kwargs):
        requests.append(kwargs)
        async def chunks():
            yield SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="ok", tool_calls=None))])
        return chunks()

    monkeypatch.setattr(runtime, "_client", SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create))))
    monkeypatch.setattr(runtime, "_openai_tools", [{"type": "function", "function": {"name": "get_capabilities"}}])
    monkeypatch.setattr(runtime, "get_stream_writer", lambda: lambda _: None)
    monkeypatch.setattr(runtime, "record_perf", lambda *a, **k: None)
    monkeypatch.setattr(runtime, "build_runtime_experience_context", lambda *a: "LEARNED_RULE")

    history = [
        {"role": "system", "content": "BASE_SYSTEM"},
        {"role": "user", "content": "第一轮问题"},
        {"role": "assistant", "content": "第一轮回答"},
        {"role": "user", "content": "第二轮问题"},
    ]
    asyncio.run(runtime._agent_node({"messages": history}))
    sent = requests[0]["messages"]
    assert sent[0]["content"] == "BASE_SYSTEM"
    assert sent[1] == history[1] and sent[2] == history[2]
    # Per-turn rules sit immediately before the active user turn, not at index 1
    assert sent[3]["role"] == "system"
    assert sent[4] == history[3]
    # Dynamic experience context sits at the tail before BUSINESS_RESPONSE_CHECK
    assert sent[-2]["content"] == "LEARNED_RULE"

    meta_payload = json.dumps({"complete": True, "metadata": {"datasets": {"orders": {}}, "plan_schema": {"huge": "x" * 3000}}})
    proc_payload = json.dumps({"complete": True, "root_workflow_id": "1", "data": "y" * 7000})
    wf_payload = json.dumps({"value": [{"Name": "WF-A"}]})
    messages = [
        {"role": "user", "content": "第一轮"},
        {"role": "tool", "name": "get_camstar_read_metadata", "tool_call_id": "t1", "content": meta_payload},
        {"role": "tool", "name": "get_product_process", "tool_call_id": "t2", "content": proc_payload},
        {"role": "tool", "name": "list_workflows", "tool_call_id": "t3", "content": wf_payload},
        {"role": "user", "content": "第二轮"},
        {"role": "tool", "name": "get_product_process", "tool_call_id": "t4", "content": proc_payload},
    ]
    projected, _ = context_budget.budget_history(messages, budget=0)
    assert len(projected[1]["content"]) < len(meta_payload)
    assert json.loads(projected[2]["content"])["projected_completed_read"] is True
    assert projected[3]["content"] == wf_payload  # list_workflows preserved verbatim
    assert projected[5]["content"] == proc_payload  # current-turn result preserved verbatim


def test_langgraph_executes_distinct_reads_concurrently(monkeypatch):
    active = peak = 0
    entered = asyncio.Event()

    async def slow_read(key):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        if active == 3:
            entered.set()
        await asyncio.wait_for(entered.wait(), 1)
        await asyncio.sleep(0)
        active -= 1
        return json.dumps({"complete": True, "key": key})

    monkeypatch.setattr(runtime, "READ_QUERY_CONCURRENCY", 4)
    monkeypatch.setattr(runtime, "get_tool_func", lambda n: slow_read if n == "get_mfgorder_details" else None)
    monkeypatch.setattr(runtime, "get_stream_writer", lambda: lambda _: None)
    monkeypatch.setattr(runtime, "record_perf", lambda *a, **k: None)
    monkeypatch.setattr(runtime, "record_tool_outcome", lambda **k: None)

    calls = [
        {"id": f"c{i}", "function": {"name": "get_mfgorder_details", "arguments": json.dumps({"key": f"00{i}"})}}
        for i in range(5)
    ]
    result = asyncio.run(runtime._execute_tool_node({"messages": [], "pending_tool_calls": calls}))
    assert peak == 3
    assert result["pending_tool_calls"] == []
    assert [m["tool_call_id"] for m in result["messages"]] == [f"c{i}" for i in range(5)]


def test_capability_freshness_stat_cache_and_async_get_capabilities(tmp_path, monkeypatch):
    (tmp_path / "tools").mkdir()
    target = tmp_path / "tools" / "sample.py"
    target.write_text("v1", encoding="utf-8")
    old = time.time() - 10
    import os
    os.utime(target, (old, old))
    monkeypatch.setattr(freshness, "ROOT", tmp_path)
    monkeypatch.setattr(freshness, "_STAT_CACHE", {})

    s1 = freshness.source_snapshot()
    # Replace read_bytes to verify cache hit skips disk hashing for unmodified >2s files
    monkeypatch.setattr(type(target), "read_bytes", lambda self: (_ for _ in ()).throw(AssertionError("should use stat cache")))
    s2 = freshness.source_snapshot()
    assert s1 == s2
    assert asyncio.run(tool_discovery.get_capabilities())


def test_prune_langgraph_checkpoints_keeps_latest_and_protected(tmp_path):
    runs_manager = ChatRuns(tmp_path / "runs.sqlite")
    runs_manager.initialize()
    with runs_manager.db() as rdb:
        rdb.execute("INSERT INTO runs VALUES('r1','u','done_s','q1','hi',0,'completed',1,2)")
        rdb.execute("INSERT INTO runs VALUES('r2','u','active_s','q2','hi',0,'running',1,NULL)")

    cp_db = tmp_path / "checkpoints.sqlite"
    con = sqlite3.connect(cp_db)
    con.executescript("""
        CREATE TABLE checkpoints (
            thread_id TEXT NOT NULL, checkpoint_ns TEXT NOT NULL DEFAULT '', checkpoint_id TEXT NOT NULL,
            parent_checkpoint_id TEXT, type TEXT, checkpoint BLOB, metadata BLOB,
            PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id)
        );
        CREATE TABLE writes (
            thread_id TEXT NOT NULL, checkpoint_ns TEXT NOT NULL DEFAULT '', checkpoint_id TEXT NOT NULL,
            task_id TEXT NOT NULL, idx INTEGER NOT NULL, channel TEXT NOT NULL, type TEXT, value BLOB,
            PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id, task_id, idx)
        );
    """)
    for cid in ("01", "02", "03"):
        con.execute("INSERT INTO checkpoints(thread_id,checkpoint_ns,checkpoint_id) VALUES('u:done_s','',?)", (cid,))
        con.execute("INSERT INTO writes(thread_id,checkpoint_ns,checkpoint_id,task_id,idx,channel) VALUES('u:done_s','',?,'t',0,'messages')", (cid,))
        con.execute("INSERT INTO checkpoints(thread_id,checkpoint_ns,checkpoint_id) VALUES('u:active_s','',?)", (cid,))
        con.execute("INSERT INTO checkpoints(thread_id,checkpoint_ns,checkpoint_id) VALUES('u:paused_s','',?)", (cid,))
    con.execute("INSERT INTO writes(thread_id,checkpoint_ns,checkpoint_id,task_id,idx,channel) VALUES('u:paused_s','','03','t',0,'__interrupt__')")
    con.commit()
    con.close()

    deleted = retention.prune_langgraph_checkpoints(runs_manager, db_path=cp_db, days=7)
    assert deleted == 2

    con = sqlite3.connect(cp_db)
    assert [r[0] for r in con.execute("SELECT checkpoint_id FROM checkpoints WHERE thread_id='u:done_s'")] == ["03"]
    assert [r[0] for r in con.execute("SELECT checkpoint_id FROM writes WHERE thread_id='u:done_s'")] == ["03"]
    assert con.execute("SELECT COUNT(*) FROM checkpoints WHERE thread_id='u:active_s'").fetchone()[0] == 3
    assert con.execute("SELECT COUNT(*) FROM checkpoints WHERE thread_id='u:paused_s'").fetchone()[0] == 3
    con.close()


def test_chat_runs_batch_seq_and_immediate_first_chunk_flush(tmp_path):
    async def run():
        manager = ChatRuns(tmp_path / "runs.sqlite")
        gate = asyncio.Event()

        async def stream(*_):
            yield 'data: {"type":"stream_start"}\n\n'
            yield 'data: {"type":"stream_chunk","content":"首字"}\n\n'
            await gate.wait()
            yield 'data: {"type":"done","reply":"首字"}\n\n'

        item = manager.start("u", "s", "q", "req-1", 0, stream, lambda *_: asyncio.sleep(0, result={"status": "idle"}))
        async def wait_first_chunk():
            while True:
                with manager.db() as db:
                    rows = [json.loads(r[0]) for r in db.execute("SELECT payload FROM events WHERE run_id=? ORDER BY seq", (item["id"],))]
                if any(r.get("type") == "stream_chunk" for r in rows):
                    return rows
                await asyncio.sleep(0.005)
        rows = await asyncio.wait_for(wait_first_chunk(), 2)
        assert any(r.get("content") == "首字" for r in rows)
        gate.set()
        await manager.tasks[item["id"]]

    asyncio.run(run())
