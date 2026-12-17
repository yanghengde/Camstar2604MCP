"""P2 dual-dimension regression harness: HTTP/SQL fan-out budgets, Web vs MCP isolation,
product_wip_progress template, and prompt/skill budget guards."""
import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from agent import experience, skills
from agent.list_tables import list_snapshot, table_notice
from agent.tool_routing import routing_instructions, select_tools
from core import chat_tables, read_catalog as catalog
from core.mcp_directory import http_profile
from core.tool_catalog import TOOL_POLICIES
from tools import order_progress as progress, read_orchestration as orch, read_templates as templates


def _order_row(i: int, order_id: str, total: int) -> dict:
    return {
        "ContainerId": f"{i:016x}",
        "ContainerName": f"BOX-{i:04d}",
        "MfgOrderId": order_id,
        "Status": "1",
        "Qty": "1",
        "CurrentHoldCount": "1" if i == 1 else "0",
        "ProductId": "0001000000000001",
        "ProductName": "WM-900A",
        "ProductRevision": "A",
        "UOMId": "0002000000000001",
        "UOMName": "PCS",
        "WorkflowStepId": "0003000000000001",
        "WorkflowStepName": "SP-PACKING-001" if i == 1 else "SP-STAMPING-001",
        "WorkflowId": "0004000000000001",
        "WorkflowName": "WF-WM-900A",
        "WorkflowRevision": "A",
        "SpecId": "0005000000000001",
        "SpecName": "SP-PACKING-001" if i == 1 else "SP-STAMPING-001",
        "SpecRevision": "A",
        "OperationId": "0006000000000001",
        "OperationName": "OP-1",
        "InProcess": "true",
        "InRework": "false",
        "LastMoveDateGMT": "2026-09-24T04:36:26",
        "TotalCount": str(total),
    }


def test_order_progress_o1_fanout_budget(monkeypatch):
    """80-container and 200-container queries must stay strictly O(1) HTTP calls (no N+1)."""
    order_id = "0006548000000002"
    monkeypatch.setattr(progress.ReadContext, "resolve", AsyncMock(return_value={"Name": "MO-80", "InstanceID": order_id}))
    monkeypatch.setattr(progress, "_sort_distribution", AsyncMock())
    monkeypatch.setattr(progress, "get_container_details", AsyncMock(side_effect=AssertionError("N+1 ViewContainerStatus regression")))
    monkeypatch.setattr(progress, "get_container_history", AsyncMock(side_effect=AssertionError("N+1 History regression")))

    rows_80 = [_order_row(i, order_id, 80) for i in range(1, 81)]
    sql_80 = AsyncMock(return_value=json.dumps(rows_80))
    monkeypatch.setattr(progress, "request", sql_80)
    res80 = json.loads(asyncio.run(progress.get_mfgorder_progress("MO-80", limit=200)))
    assert sql_80.await_count == 1
    assert res80["returned_container_count"] == 80
    assert res80["page"]["total_count"] == 80
    assert res80["container_list_complete"] is True

    rows_200 = [_order_row(i, order_id, 200) for i in range(1, 201)]
    sql_calls = []

    async def batch_sql(method, path, **kwargs):
        sql = kwargs["body"]["queryText"]
        sql_calls.append(sql)
        if "FROM HistoryMainline" in sql:
            return json.dumps([
                {"HistoryMainlineId": "h1", "ContainerId": f"{1:016x}", "TxnDate": "2026-09-24", "TxnTypeName": "MoveStd"}
            ])
        return json.dumps(rows_200)

    monkeypatch.setattr(progress, "request", batch_sql)
    res200 = json.loads(asyncio.run(progress.get_mfgorder_progress("MO-80", limit=200, include_history=True)))
    assert len(sql_calls) == 2
    assert res200["returned_container_count"] == 200
    assert res200["page"]["total_count"] == 200


def test_product_wip_progress_o1_fanout_and_host_isolation(monkeypatch):
    """product_wip_progress must stay O(1) SQL calls and isolate Web table staging from external MCP."""
    sql_calls = []

    async def fake_sql(sql):
        sql_calls.append(sql)
        if "FROM Product p" in sql:
            return [{"ProductId": "0001000000000001", "ProductName": "WM-900A", "ProductRevision": "A"}]
        if "COUNT(DISTINCT c.MfgOrderId)" in sql:
            return [{"total_containers": "120", "active_containers": "120", "held_containers": "3", "distinct_orders": "3"}]
        if "GROUP BY mo.MfgOrderName" in sql:
            return [
                {"MfgOrderName": "MO-1", "WorkflowName": "WF-WM-900A", "WorkflowRevision": "A", "WorkflowStepName": "SP-STAMPING-001", "container_count": "80", "held_count": "1"},
                {"MfgOrderName": "MO-2", "WorkflowName": "WF-WM-900A", "WorkflowRevision": "A", "WorkflowStepName": "SP-PACKING-001", "container_count": "40", "held_count": "2"},
            ]
        if "FROM Container c" in sql:
            return [
                {
                    "ContainerId": f"{i:016x}", "ContainerName": f"BOX-{i:04d}",
                    "MfgOrderName": f"MO-{(i % 3) + 1}", "ProductName": "WM-900A", "ProductRevision": "A",
                    "Status": "1", "Qty": "1", "UOMName": "PCS", "CurrentHoldCount": "1" if i <= 3 else "0",
                    "WorkflowStepName": "SP-STAMPING-001", "WorkflowName": "WF-WM-900A", "WorkflowRevision": "A",
                    "InProcess": "true", "InRework": "false", "LastMoveDateGMT": "2026-09-24T04:36:26",
                }
                for i in range(1, 121)
            ]
        raise AssertionError(f"Unexpected SQL: {sql}")

    monkeypatch.setattr(catalog, "sql_rows", fake_sql)
    monkeypatch.setattr(chat_tables, "ENABLE_CHAT_TABLES", True)

    async def run_web():
        chat_tables.reset_staged()
        out = await templates.product_wip_progress({"product_name": "WM-900A", "product_revision": "A", "preview_limit": 10})
        return out, chat_tables.pop_staged()

    web_out, web_staged = asyncio.run(run_web())
    assert len(sql_calls) == 4
    assert web_out["complete"] is True and web_out["found"] is True
    assert web_out["summary"]["total_containers"] == 120
    assert web_out["summary"]["held_containers"] == 3
    assert web_out["summary"]["distinct_orders"] == 3
    assert web_out["preview_count"] == 10 and len(web_out["preview_rows"]) == 10
    assert web_out["detail_table_attached"] is True
    assert web_out["detail_table_stored_rows"] == 120
    assert web_staged is not None and len(web_staged["rows"]) == 120
    assert all("页面交互表格" not in w for w in web_out["warnings"])

    # External MCP HTTP profile must not stage Web tables
    async def run_mcp():
        token = http_profile.set("standard")
        try:
            chat_tables.reset_staged()
            raw = await orch.run_camstar_read_template(
                "product_wip_progress",
                orch.ProductWipParameters(product_name="WM-900A", product_revision="A", preview_limit=5),
            )
            return json.loads(raw), chat_tables.pop_staged()
        finally:
            http_profile.reset(token)

    mcp_out, mcp_staged = asyncio.run(run_mcp())
    assert mcp_out["complete"] is True and mcp_out["summary"]["total_containers"] == 120
    assert mcp_out["detail_table_attached"] is False
    assert mcp_out["detail_table_stored_rows"] == 0
    assert mcp_staged is None


def test_product_wip_template_schema_and_routing():
    from jsonschema import Draft202012Validator, ValidationError
    from tools import mcp

    schema = next(t.parameters for t in asyncio.run(mcp.list_tools()) if t.name == "run_camstar_read_template")
    validator = Draft202012Validator(schema)
    validator.validate({"template": "product_wip_progress", "parameters": {"product_name": "WM-900A"}})
    with pytest.raises(ValidationError):
        validator.validate({"template": "product_wip_progress", "parameters": {}})

    tools = [{"function": {"name": n}} for n in TOOL_POLICIES]
    msgs = [{"role": "user", "content": "查一下产品 WM-900A 当前有哪些在制容器，分别在哪个工单和工步"}]
    selected = select_tools(tools, msgs)
    names = {t["function"]["name"] for t in selected}
    assert "run_camstar_read_template" in names
    assert "product_wip_progress" in routing_instructions(selected, msgs)


def test_active_order_progress_host_isolation(monkeypatch):
    from tools import production_reporting

    rows = [{
        "MfgOrderId": "0006548000000002", "MfgOrderName": "MO-1", "Qty": "10", "QtyStarted": "5",
        "ProductionCompleteDateGMT": None, "WorkflowStepId": "0003000000000001",
        "WorkflowStepName": "SP-1", "Containers": "5", "GroupCount": "1",
    }]
    monkeypatch.setattr(production_reporting, "query_rows", AsyncMock(return_value=rows))
    monkeypatch.setattr(chat_tables, "ENABLE_CHAT_TABLES", True)

    async def invoke(profile):
        token = http_profile.set(profile)
        try:
            chat_tables.reset_staged()
            out = await templates.active_order_progress({"scope": "wip"})
            return out, chat_tables.pop_staged()
        finally:
            http_profile.reset(token)

    web_out, web_staged = asyncio.run(invoke(None))
    assert web_out["complete"] is True and web_staged is not None
    mcp_out, mcp_staged = asyncio.run(invoke("standard"))
    assert mcp_out["complete"] is True and mcp_staged is None


def test_web_oneshot_table_completion_and_prompt_skill_budgets(tmp_path, monkeypatch):
    """Guard both Web 1-shot table fetch budget and prompt/skill isolation budgets."""
    monkeypatch.setattr(chat_tables, "ENABLE_CHAT_TABLES", True)
    monkeypatch.setattr(experience, "EXPERIENCE_DB", str(tmp_path / "exp.sqlite"))

    # 1) 80 containers with default limit=50 completes full Web table in 2 total calls (1 initial + 1 follow-up)
    pages_fetched = []

    async def fake_progress(mfgorder_name, offset=0, limit=50, include_history=False):
        pages_fetched.append((offset, limit, include_history))
        end = min(80, offset + limit)
        has_more = end < 80
        return json.dumps({
            "order": {"Name": mfgorder_name},
            "containers": [
                {"name": f"BOX-{i:04d}", "instance_id": f"{i:016x}", "current": {"StatusName": "Active", "Qty": 1}}
                for i in range(offset + 1, end + 1)
            ],
            "page": {"offset": offset, "limit": limit, "has_more": has_more, "next_offset": end if has_more else None, "total_count": 80},
        })

    raw = asyncio.run(fake_progress("MO-80", offset=0, limit=50))
    snap = asyncio.run(list_snapshot("get_mfgorder_progress", {"mfgorder_name": "MO-80"}, raw, "帮我全部列出来", lambda _: fake_progress))
    assert len(pages_fetched) == 2 and pages_fetched[1] == (50, 200, False)
    assert snap["complete"] is True and len(snap["rows"]) == 80
    meta = chat_tables.TableStore(tmp_path / "t.sqlite3").save("u", "s", "c1", snap)
    notice = json.loads(table_notice(raw, meta))["web_table"]
    assert "80 条" in notice and "条件筛选或调用下游工具追查" in notice

    # 2) Prompt narrowing & Skill isolation budgets across core scenarios
    tools = [{"function": {"name": n}} for n in TOOL_POLICIES]
    scenarios = [
        ("查工单 MO-100076435 下的所有序列号和进度", 0.65, False),
        ("查一下设备 EQ-01 的保养要求和维修状态", 0.55, True),
        ("查询产品 WM-900A 的 BOM 物料清单", 0.55, False),
        ("查看参数趋势和I-MR控制图", 0.50, False),
    ]
    for prompt, max_ratio, expects_maint_skill in scenarios:
        msgs = [{"role": "user", "content": prompt}]
        selected = select_tools(tools, msgs)
        narrowed = routing_instructions(selected, msgs)
        broad = routing_instructions(selected)
        assert len(narrowed) < len(broad) * max_ratio, f"{prompt}: {len(narrowed)} / {len(broad)}"
        ctx = experience.build_runtime_experience_context(prompt)
        assert "camstar-mcp-deduplication" not in ctx
        assert "Camstar Start Contract" not in ctx
        assert ("camstar-equipment-maintenance" in ctx) is expects_maint_skill
    assert all(s.scope == "runtime" for s in skills.discover_skills(scope="runtime"))
