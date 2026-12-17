"""MCP-03 checks use the authenticated wire definitions, without Agent prompts."""
import asyncio
import csv
import json
import re
from pathlib import Path

from core.mcp_directory import COMPATIBILITY_TARGETS, STANDARD_EXCLUSIONS
from core.tool_catalog import DISABLED_MODELING_PATCH_TOOLS, TOOL_POLICIES
from core.tool_descriptions import CHOICE_HINTS, PLAN_EXECUTORS, TITLES
from scripts.export_mcp_descriptions import INPUT_SNAPSHOT, SNAPSHOT, render, render_inputs
from tests.test_mcp_directory import call, rpc, server
from tools import mcp


def directory(client):
    response = rpc(client, "tools/list")
    assert not response.get("nextCursor")
    return {t["name"]: t for t in response["tools"]}


def test_all_ambiguities_are_covered():
    path = Path(__file__).resolve().parents[1] / "docs/mcp-optimization/03-ambiguity-analysis.csv"
    with path.open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 279 and sum(r["priority"] == "高" for r in rows) == 53
    assert {r["tool"] for r in rows} <= CHOICE_HINTS.keys() | PLAN_EXECUTORS.keys() | STANDARD_EXCLUSIONS
    assert TITLES.keys() == TOOL_POLICIES.keys() - STANDARD_EXCLUSIONS
    assert CHOICE_HINTS.keys() <= TITLES.keys()
    assert PLAN_EXECUTORS.keys() == {n for n in TITLES if n.startswith("prepare_")}
    assert set(PLAN_EXECUTORS.values()) <= TITLES.keys()
    # Exclude schema fields and a revise_catalog_item action, both present in schemas.
    for hint in CHOICE_HINTS.values():
        links = re.findall(r"\b(?:get|prepare|execute|preview|request|list|update|count|inspect|verify|check|revise|hold|release|create|record|reconcile)_[a-z_]+\b", hint)
        assert set(links) - {"record_id", "create_revision", "check_existing"} <= TITLES.keys(), hint


def test_http_definitions_are_isolated_and_consistent(server):
    registry = {t.name: t for t in asyncio.run(mcp.list_tools())}
    originals = {n: (t.title, t.description) for n, t in registry.items()}
    for profile in ("standard", "legacy", "full"):
        with server(profile) as client:
            tools = directory(client)
            assert tools.keys() == (TITLES.keys() if profile == "standard" else registry.keys())
            assert len({t["title"] for t in tools.values()}) == len(tools)
            for n, t in tools.items():
                assert re.search(r"[一-龥]", t["title"]), n
                assert t["description"].startswith(t["title"] + "。"), n
                assert t["description"].endswith(originals[n][1]), n
                assert "Only key is required" not in t["description"]
                if profile != "standard":
                    assert t["inputSchema"] == registry[n].parameters
            for name, executor in PLAN_EXECUTORS.items():
                desc = tools[name]["description"]
                assert "仅准备，不提交该事务" in desc.splitlines()[0]
                assert executor in desc, name
                required = tools[executor]["inputSchema"]["required"]
                assert all(k in tools[executor]["description"] for k in required)
            for name, primary in COMPATIBILITY_TARGETS.items():
                if name in tools:
                    assert primary in tools[name]["description"].splitlines()[0]
            for name in DISABLED_MODELING_PATCH_TOOLS:
                if name in tools:
                    assert tools[name]["title"].startswith("已禁用")
            if profile == "full":
                assert SNAPSHOT.read_text(encoding="utf-8-sig") == render(tools)
            if profile == "standard":
                assert INPUT_SNAPSHOT.read_text(encoding="utf-8-sig") == render_inputs(tools)
                for n in ("request_selection_values", "prepare_sampling_lot_completion", "get_operation_details"):
                    exact = json.loads(call(client, "get_capabilities", tool_name=n))["tool"]
                    if n in tools:
                        assert exact["description"] == tools[n]["description"]
                    else:
                        assert "兼容明细" in exact["description"]
                        meta = json.loads(call(client, "get_camstar_read_metadata", kind="tool", name=n))
                        assert meta["metadata"]["description"] == exact["description"]
                group = json.loads(call(client, "get_capabilities", group="operation"))
                assert "tools/list" in group["next"]
                for entry in group["groups"][0]["tools"]:
                    assert entry["description"] == tools[entry["name"]]["description"]
    assert originals == {t.name: (t.title, t.description) for t in asyncio.run(mcp.list_tools())}


# Contrast cases for tools with similar names. These are contract checks, not
# an accuracy benchmark for any particular model.
CASES = [
    ("get_mfgorder_progress", "工序分布", "当前页", "get_mfgorder_production_summary"),
    ("get_mfgorder_production_summary", "全工单", "mfgorder_name", "get_production_reports"),
    ("get_mfgorder_execution", "前后置过程", "不能据此推算产量", "get_mfgorder_tasks"),
    ("get_mfgorder_tasks", "阻塞条件", "执行次数", "get_mfgorder_task_history"),
    ("record_mfgorder_completion", "本应用", "不关闭 MES 工单", "不修改原生状态"),
    ("record_production_labor", "本应用", "本地工时", "prepare_production_labor_submission"),
    ("get_resource_details", "主数据", "instance_id", "get_resource_operational_state"),
    ("get_resource_operational_state", "运行状态", "resource_name", "get_resource_history"),
    ("request_selection_values", "工艺规范", "Spec", "request_spec_maintenance_selection_values"),
    ("update_operation", "工序", "至少给一个变更字段", "同名异值拒绝"),
    ("update_operation_maintenance", "原生维护", "变更包", "update_operation"),
    ("rebuild_workflow_route", "清空", "全量替换", "prepare_workflow_route_change"),
    ("get_container_trace", "单跳", "拆合批", "get_container_genealogy"),
    ("hold_container", "单个容器", "prepare_object_hold", "prepare_container_batch"),
    ("prepare_sampling_lot_completion", "整批处置", "OK 计划", "prepare_sampling_lot_scrap"),
    ("prepare_sampling_lot_scrap", "报废", "loss_reason_name", "prepare_sampling_lot_rework"),
    ("prepare_sampling_lot_rework", "返工", "rework_reason_name", "prepare_sampling_lot_scrap"),
    ("prepare_component_issue", "投料", "模式 2", "prepare_bulk_component_issue"),
    ("preview_component_issue", "预览", "不生成提交计划", "prepare_component_issue"),
    ("prepare_quality_event_creation", "创建", "已有草稿", "prepare_quality_event_submission"),
    ("get_catalog_contract", "契约", "entity", "operation"),
    ("load_tool_group", "分组", "tools/list", "不授予写权限"),
]


def test_selection_boundaries_appear_before_long_protocol_notes(server):
    with server("standard") as client:
        tools = directory(client)
    for name, label, condition, distinction in CASES:
        assert label in tools[name]["title"], name
        lead = tools[name]["description"].splitlines()[0]
        assert condition in lead and distinction in lead, name

