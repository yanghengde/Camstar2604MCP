"""MCP-06 replay plus real authenticated discovery. No external model or MES."""
import json
from unittest.mock import AsyncMock

import pytest
from jsonschema import Draft202012Validator

from core.mcp_directory import STANDARD_EXCLUSIONS, directory_profile, http_profile
from core.mcp_discovery import BOOTSTRAP, GROUPS, discovery_options, rank
from core.tool_catalog import TOOL_POLICIES
from core.tool_descriptions import TITLES
from scripts.evaluate_mcp_discovery import REPORT, evaluate, render, size
from tests.test_mcp_directory import call, rpc, server
from tests.test_mcp_results import invoke
from tools import operations


STANDARD_COUNT = len(TOOL_POLICIES.keys() - STANDARD_EXCLUSIONS)


def listed(client):
    return {t["name"]: t for t in rpc(client, "tools/list")["tools"]}


def discover(client, **args):
    return json.loads(call(client, "get_capabilities", **args))


def test_compact_uses_full_registry_without_executing(server, monkeypatch):
    send = AsyncMock(return_value='{"Name":"op"}')
    monkeypatch.setattr(operations, "request", send)
    with server("standard") as client:
        standard = listed(client)
    with server("compact") as client:
        initial = listed(client)
        assert initial.keys() == BOOTSTRAP
        assert size(list(initial.values())) < size(list(standard.values())) / 50
        overview = discover(client)
        assert overview["registered_tool_count"] == STANDARD_COUNT
        assert sum(g["read"] + g["write"] for g in overview["groups"]) == STANDARD_COUNT
        assert {g["group"] for g in overview["groups"]} == GROUPS.keys()
        assert size(overview) < 4000
        args = {"query": "修改工序原生维护字段", "include_writes": True, "limit": 3}
        Draft202012Validator(initial["get_capabilities"]["inputSchema"]).validate(args)
        response = invoke(client, "get_capabilities", **args)
        m = response["structuredContent"]["mcp"]
        assert m["pages"]["default"]["next"] == {"offset": 3}
        assert m["data"]["tools"][0]["name"] == "update_operation_maintenance"
        assert all("input_schema" not in row for row in m["data"]["tools"])
        assert size(m["data"]) < 5000
        name = "get_operation"
        exact = discover(client, tool_name=name)["tool"]
        assert exact["input_schema"] == standard[name]["inputSchema"]
        assert exact["output_schema"] == standard[name]["outputSchema"]
        assert "兼容明细" in discover(client, tool_name="get_operation_details")["tool"]["description"]
        send.assert_not_awaited()
        result = invoke(client, name, instance_id="00071c8000000053")
        assert result["structuredContent"]["mcp"]["data"] == {"Name": "op"}
        send.assert_awaited_once_with("GET", "/api/Operations/00071c8000000053")
        old = invoke(client, "get_operation_by_odata_key", key="ID")
        assert old["structuredContent"] == {"result": send.return_value}
        assert listed(client) == initial
    assert http_profile.get() is None and discovery_options.get() is None


def test_scoped_catalog_and_discovery_paging(server):
    assert directory_profile(" Compact:Product, workflow,product ") == "compact:product,workflow"
    for invalid in ("compact:", "compact:fake", "compact:product,", "compactx"):
        with pytest.raises(ValueError):
            directory_profile(invalid)
    with server("compact:product,workflow") as client:
        scope = listed(client)
        assert scope.keys() == BOOTSTRAP | {n for n in TITLES if TOOL_POLICIES[n].group in ("product", "workflow")}
        assert not scope.keys() & STANDARD_EXCLUSIONS
        assert discover(client, query="设备运行状态")["tools"][0]["name"] == "get_resource_operational_state"
        assert json.loads(call(client, "search_camstar_read_tools", query="设备运行状态"))["tools"][0]["name"] == "get_resource_operational_state"
        assert "groups" in discover(client, group="product", brief=False)
    with server("standard") as client:
        assert "groups" in discover(client, group="product")
        assert discover(client, brief=True)["groups"][0]["read"] > 0
        ids = []
        for offset in range(0, STANDARD_COUNT, 10):
            page = discover(client, group="resource", include_writes=True, offset=offset, limit=10)
            ids.extend(t["name"] for t in page["tools"])
            if not page["has_more"]:
                break
            assert page["next_offset"] == offset + 10
        assert ids == sorted(n for n in TITLES if TOOL_POLICIES[n].group == "resource")
        assert discover(client, query="no_such_xyz987654")["tools"] == []
        for args in ({"query": " "}, {"query": "x" * 201}, {"group": "bad", "brief": True},
                     {"query": "设备", "tool_name": "get_spec"}, {"include_writes": 1},
                     {"offset": -1}, {"limit": 11}, {"query": "工单", "brief": False}):
            result = invoke(client, "get_capabilities", **args)
            assert result["isError"] and result["structuredContent"]["mcp"]["error"]["code"] == "INVALID_ARGUMENT"
        assert len(listed(client)) == STANDARD_COUNT


def test_scenario_replay_against_wire_and_migration(server):
    with server("standard") as client:
        standard = listed(client)
        results = evaluate(standard)
        assert render(results) == REPORT.read_text(encoding="utf-8-sig")
        assert len(results) >= 90
        assert len([r for r in results if r["domain"] == "留出"]) >= 15
        read = [r for r in results if r["include_writes"] == "0"]
        assert sum(r["current"] == 1 for r in read) > sum(r["standard_old"] == 1 for r in read)
        assert sum(r["current"] == 1 for r in results) >= 0.90 * len(results)
        assert sum(1 <= r["current"] <= 3 for r in results) >= 0.95 * len(results)
        for r in results:
            args = dict(query=r["query"], limit=3, include_writes=r["include_writes"] == "1")
            rows = discover(client, **args)["tools"]
            assert [t["name"] for t in rows] == r["top3"].split(" | ")
            if not args["include_writes"]:
                assert all(t["effect"] == "read" for t in rows)
            assert all(t["name"] in standard for t in rows)
        for name in standard:
            assert rank(standard, name, include_writes=True)[0] == name
        for group in GROUPS:
            assert set(rank(standard, "", group, True)) == {
                n for n in standard if TOOL_POLICIES[n].group == group}
        assert discover(client, query="删除产品", group="product")["tools"]
        assert all(t["effect"] == "read" for t in discover(client, query="删除产品", group="product")["tools"])



def test_selection_through_input_and_result_contracts(server, monkeypatch):
    """Replay the full discovery → definition → call path against a transport stub."""
    send = AsyncMock()
    monkeypatch.setattr(operations, "request", send)
    with server("compact") as client:
        def run(query, expected, args, raw, writes=False):
            candidate = discover(client, query=query, include_writes=writes)["tools"][0]
            assert candidate["name"] == expected
            tool = discover(client, tool_name=candidate["name"])["tool"]
            Draft202012Validator(tool["input_schema"]).validate(args)
            send.reset_mock()
            send.return_value = raw
            response = invoke(client, tool["name"], **args)
            send.assert_awaited_once()
            payload = response["structuredContent"]
            Draft202012Validator(tool["output_schema"]).validate(payload)
            return payload["mcp"]

        key = "00071c8000000053"
        result = run("查询单个工序", "get_operation", {"instance_id": key}, '{"Name":"OP10"}')
        assert result["data"] == {"Name": "OP10"}
        send.assert_awaited_once_with("GET", "/api/Operations/" + key)
        result = run("列出工序", "list_operations", {"offset": 2, "limit": 1},
                     '{"value":[{"Name":"OP20"}],"@odata.count":4}')
        assert result["pages"]["default"]["next"] == {"offset": 3}
        assert send.await_args.kwargs["params"] == {"$top": 1, "$skip": 2}
        result = run("修改工序普通字段", "update_operation",
                     {"instance_id": key, "body_json": {"Description": "new"}},
                     "❌ Request timed out", writes=True)
        assert result["status"] == "unknown" and not result["retryable"]
        assert send.await_args.kwargs["body"] == {"description": "new"}
        result = run("列出工序", "list_operations", {}, "❌ HTTP 503 Error")
        assert result["retryable"] and result["error"]["code"] == "TRANSIENT_READ"


def test_plan_phase_and_mode_are_distinct():
    cases = {"准备投料计划": "prepare_component_issue", "预览投料计划": "preview_component_issue",
             "查询投料计划": "get_component_issue_plan", "准备模式2单来源投料": "prepare_bulk_component_issue",
             "执行容器开工": "container_start", "查询工单任务执行记录": "get_mfgorder_task_history"}
    for query, expected in cases.items():
        assert rank(TITLES, query, include_writes=True)[0] == expected


def test_workflow_step_vs_structure(server):
    with server("compact") as client:
        step = discover(client, query="展开工作流中某个步骤的定义")["tools"][0]
        assert step["name"] == "get_workflow_step"
        assert set(step["required"]) == {"workflow_id", "step_name"}
        graph = discover(client, query="展开工作流路径和子流程")["tools"][0]
        assert graph["name"] == "get_workflow_structure"
        assert graph["required"] == ["workflow_id"]


def test_negated_writes_and_quality_evidence(server):
    with server("compact") as client:
        rows = discover(client, query="只暂存建模文件，不要创建正式文档", include_writes=True)["tools"]
        assert rows[0]["name"] == "stage_modeling_file"
        assert all(t["name"] != "create_document_with_file" for t in rows)
        for query in ("不要删除产品", "只预览容器合批，不提交", "查看工序，请勿修改"):
            rows = discover(client, query=query, include_writes=True)["tools"]
            assert rows and all(t["effect"] == "read" for t in rows)
        rows = discover(client, query="想核对质量事务计划的提交情况")["tools"]
        hints = {r["name"]: r["guidance"] for r in rows}
        assert "候选事务" in hints["reconcile_quality_execution"]
        assert "现场记录" in hints["inspect_quality_transaction"]
        assert "本地快照" in hints["get_quality_transaction_plan"]

