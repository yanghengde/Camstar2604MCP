"""MCP-02 authenticated discovery and historical calls, with offline MES stubs."""
import asyncio
import csv
import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

import web.app as app
from core.mcp_directory import COMPATIBILITY_TARGETS, STANDARD_EXCLUSIONS, http_profile
from core.tool_catalog import DISABLED_MODELING_PATCH_TOOLS, TOOL_POLICIES
from tools import (mcp, get_tool_func, import_plans, specs, operations, products,
                   workflows, mfgorders, mfglines, producttypes)


@pytest.fixture
def server(monkeypatch):
    for key, value in dict(ENABLE_MCP_HTTP=True, MCP_HTTP_PATH="/mcp",
                           MCP_ALLOWED_HOSTS=["testserver:*"], MCP_ALLOWED_ORIGINS=[],
                           MCP_API_KEY="test-only", AGENT_ENGINE="legacy",
                           register_tools=AsyncMock(), init_memory=lambda: None).items():
        monkeypatch.setattr(app, key, value)

    def build(profile):
        monkeypatch.setattr(app, "MCP_TOOL_PROFILE", profile)
        return TestClient(app.create_app())
    return build


def rpc(client, method, **params):
    response = client.post("/mcp/", headers={
        "Authorization": "Bearer test-only", "Accept": "application/json, text/event-stream",
    }, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
    assert response.status_code == 200
    result = response.json()["result"]
    assert not result.get("isError"), result
    return result


def call(client, tool_name_to_call, **arguments):
    return rpc(client, "tools/call", name=tool_name_to_call, arguments=arguments)["content"][0]["text"]


def test_migration_scope():
    path = Path(__file__).resolve().parents[1] / "docs/mcp-optimization/04-tool-migration.csv"
    with path.open(encoding="utf-8-sig", newline="") as f:
        rows = [r for r in csv.DictReader(f) if r["batch"].startswith(("01 ", "02 ", "03 "))]
    assert len(rows) == len(STANDARD_EXCLUSIONS) == 32
    assert {r["tool"] for r in rows} == STANDARD_EXCLUSIONS
    assert {r["tool"]: r["primary_after_migration"] for r in rows
            if r["classes"] != "D7"} == COMPATIBILITY_TARGETS
    assert set(COMPATIBILITY_TARGETS.values()) <= TOOL_POLICIES.keys() - STANDARD_EXCLUSIONS


@pytest.mark.parametrize("profile", ["standard", "legacy", "full"])
def test_directory_profiles(server, profile):
    original = {t.name: t.parameters for t in asyncio.run(mcp.list_tools())}
    assert original.keys() == TOOL_POLICIES.keys()
    assert all(callable(get_tool_func(n)) for n in original)
    with server(profile) as client:
        assert client.post("/mcp/", json={}).status_code == 401
        result = rpc(client, "tools/list")
        assert not result.get("nextCursor")
        listed = {t["name"]: t["inputSchema"] for t in result["tools"]}
        assert len(listed) == len(result["tools"])
        excluded = STANDARD_EXCLUSIONS if profile == "standard" else set()
        assert listed.keys() == original.keys() - excluded
        for name, schema in listed.items():
            before = original[name]
            if profile == "standard":
                assert before["properties"].keys() <= schema["properties"].keys()
                removed = set(before.get("required", [])) - set(schema.get("required", []))
                assert removed == ({"key"} if "key" in before.get("required", []) else set())
                if removed:
                    assert {"required": ["key"]} in schema["anyOf"]
            else:
                assert schema == before
        assert {"stage_modeling_file", "create_document_with_file", "get_operation"} <= listed.keys()
        group = json.loads(call(client, "load_tool_group", group="excel", include_writes=True))
        assert ("import_workflows_from_excel" in group["tools"]) == (profile != "standard")
        caps = json.loads(call(client, "get_capabilities", group="excel"))
        assert caps["registered_tool_count"] == len(listed)
        names = {t["name"] for g in caps["groups"] for t in g["tools"]}
        assert "preview_workflow_import" in names
        assert ("import_workflows_from_excel" in names) == (profile != "standard")
        old_name = "get_operation_by_odata_key"
        search = json.loads(call(client, "search_camstar_read_tools", query=old_name))
        assert (old_name in {t["name"] for t in search["tools"]}) == (profile != "standard")
    assert http_profile.get() is None
    assert {t.name for t in asyncio.run(mcp.list_tools())} == original.keys()


def test_bad_profile_rejected(server):
    with pytest.raises(ValueError, match="MCP_TOOL_PROFILE"):
        server("standrad")


def test_standard_preserves_all_legacy_calls(server, monkeypatch):
    cases = [(specs, "spec", "Specs"), (operations, "operation", "Operations"),
             (products, "product", "Products"), (workflows, "workflow", "Workflows"),
             (mfgorders, "mfgorder", "MfgOrders"), (mfglines, "mfgline", "MfgLines"),
             (producttypes, "producttype", "ProductTypes")]
    request = AsyncMock(return_value="mocked")
    for module, _, _ in cases:
        monkeypatch.setattr(module, "request", request)
    preview = AsyncMock(return_value="preview-only")
    monkeypatch.setattr(import_plans, "preview_workflow_import", preview)
    key = "00071c8000000053"
    with server("standard") as client:
        assert not STANDARD_EXCLUSIONS.intersection(t["name"] for t in rpc(client, "tools/list")["tools"])
        for name, message in DISABLED_MODELING_PATCH_TOOLS.items():
            assert call(client, name, body_json="{}") == message
        request.assert_not_awaited()
        assert call(client, "import_workflows_from_excel", file_path="old.xlsx",
                    mapping_json="{}") == "preview-only"
        preview.assert_awaited_once_with("old.xlsx", "{}")
        for _, obj, entity in cases:
            for action, method in (("get", "GET"), ("update", "PUT"), ("delete", "DELETE")):
                request.reset_mock()
                args = {"key": key}
                if method == "PUT":
                    args["body_json"] = '{"Description":"new"}'
                assert call(client, f"{action}_{obj}_by_odata_key", **args) == "mocked"
                request.assert_awaited_once_with(method, f"/api/{entity}({key})",
                    **({"body": {"description": "new"}} if method == "PUT" else {}))
        old = json.loads(call(client, "get_capabilities", tool_name="patch_spec"))
        assert old["tool"]["status"] == "disabled"
        meta = json.loads(call(client, "get_camstar_read_metadata", kind="tool",
                               name="get_spec_by_odata_key"))
        assert meta["metadata"]["name"] == "get_spec_by_odata_key"


# Independent expected navigation names guard both the primary and compatibility paths.
DETAIL_CASES = [
    (specs, "spec", "Specs", {
        "transactions": "TxnMap", "labels": "LabelTxnMap",
        "signatures": "ESigTxnMap", "timers": "StartTimerTxnMap,EndTimerTxnMap",
        "scheduling": "SchedulingDetail",
        "overrides": "BillOfProcessAssignments",
        "rules": "BPSpecBizRuleTxnMap,ContainerAutoHoldReqTxnMap,AssociateActionTxnMap",
        "wip_messages": "WIPMsgDefMgr",
        "documents": "AttachDocumentDetails,Params,TDATxnMap,TDAList",
        "full": "SchedulingDetail,BillOfProcessAssignments,TxnMap,WIPMsgDefMgr,ChangeHistory",
    }),
    (operations, "operation", "Operations", {
        "disallowed_transactions": "DisallowedTxns",
        "scheduling": "SchedulingDetail",
        "wip_messages": "WIPMsgDefMgr",
        "documents": "AttachDocumentDetails,ChangeHistory",
        "full": "SchedulingDetail,DisallowedTxns,WIPMsgDefMgr,AttachDocumentDetails,ChangeHistory,TDAList",
    }),
    (products, "product", "Products", {"attributes": "Attributes", "full": "Attributes"}),
    (mfgorders, "mfgorder", "MfgOrders", {"full": "MaterialList,Attributes,MfgOrderExecutedTask,MfgOrderExecutedTaskList", "materials": "MaterialList", "attributes": "Attributes",
        "executed_tasks": "MfgOrderExecutedTask,MfgOrderExecutedTaskList"}),
]


def test_standard_detail_views_and_legacy_names(server, monkeypatch):
    from tools import modeling_details

    read = AsyncMock()
    monkeypatch.setattr(modeling_details, "request", read)
    with server("standard") as client:
        listed = {t["name"]: t for t in rpc(client, "tools/list")["tools"]}
        metadata = json.loads(call(client, "get_camstar_read_metadata"))["metadata"]
        for module, obj, entity, expansions in DETAIL_CASES:
            primary, old = f"get_{obj}", f"get_{obj}_details"
            assert old not in listed and old not in listed[primary]["description"]
            assert primary in metadata["orchestration_tools"] and old not in metadata["orchestration_tools"]
            group = json.loads(call(client, "load_tool_group", group=obj))
            assert primary in group["tools"] and old not in group["tools"]
            caps = json.loads(call(client, "get_capabilities", group=obj))
            names = {t["name"] for g in caps["groups"] for t in g["tools"]}
            assert primary in names and old not in names
            schema = listed[primary]["inputSchema"]
            assert {"required": ["key"]} in schema["anyOf"]
            assert {"required": ["instance_id"]} in schema["anyOf"]
            view = schema["properties"]["view"]
            assert view["default"] == "raw"
            assert set(view["enum"]) == {"raw", "summary", "related", "deep", *expansions}
            old_meta = json.loads(call(client, "get_capabilities", tool_name=old))["tool"]
            assert old_meta["input_schema"]["properties"]["view"]["default"] == "summary"
            assert set(old_meta["input_schema"]["properties"]["view"]["enum"]) == {"summary", "related", "deep", *expansions}
            raw = AsyncMock(return_value='{"Name":"old","nullable":null}')
            monkeypatch.setattr(module, "request", raw)
            for kwargs in ({}, {"view": "raw"}):
                raw.reset_mock()
                assert call(client, primary, key="ID", **kwargs) == raw.return_value
                raw.assert_awaited_once_with("GET", f"/api/{entity}/ID")
            for selected, expand in {"summary": "", **expansions}.items():
                fields = expand.split(",") if expand else []
                expected = [expand]
                if selected == "full":
                    expected.insert(0, "")
                    if entity == "Specs":
                        extra = ",".join(expansions[k] for k in ("rules", "documents", "labels", "signatures", "timers"))
                        expected.append(extra)
                        fields.extend(extra.split(","))
                read.return_value = json.dumps({"Name": "test", "nullable": None, "flag": False,
                                                **{f: [1, 2, 3] for f in fields}})
                args = {"key": "A/B #?", "view": selected}
                if fields:
                    args.update(offset=1, limit=1)
                read.reset_mock()
                result = call(client, primary, **args)
                from unittest.mock import call as mock_call
                assert read.await_args_list == [mock_call("GET", f"/api/{entity}/A%2FB%20%23%3F",
                    params={"$expand": e} if e else None, response_formatter=modeling_details.raw_json) for e in expected]
                if not fields:
                    del args["view"]
                assert result == call(client, old, **args)
                data = json.loads(result)
                assert data["complete"] == (not fields)
                assert data["data"] == {"Name": "test", "flag": False, **{f: [2] for f in fields}}
                for f in fields:
                    assert data["pages"][f]["next_offset"] == 2
                    assert data["pages"][f]["available_count"] == 3


@pytest.mark.parametrize("module,obj,entity,expansions", DETAIL_CASES)
def test_view_validation_and_incomplete_results(monkeypatch, module, obj, entity, expansions):
    from tools import modeling_details

    read = AsyncMock()
    monkeypatch.setattr(modeling_details, "request", read)
    monkeypatch.setattr(module, "request", read)
    get = getattr(module, "get_" + obj)
    selected, field = next((k, v) for k, v in expansions.items() if k != "full")
    for args in [("id", "bad", 0, 50), (" ", selected, 0, 1), ("id", selected, -1, 1),
                 ("id", selected, 0, 0), ("id", selected, 0, 201), ("id", "raw", 1, 50)]:
        assert asyncio.run(get(*args)).startswith("Error")
    read.assert_not_awaited()

    def fetch(payload, offset=0):
        read.return_value = json.dumps(payload)
        return json.loads(asyncio.run(get("id", selected, offset, 200)))

    for payload in ({}, {field: None}):
        missing = fetch(payload)
        assert missing["missing_fields"] == [field] and not missing["complete"]
    assert fetch({field: []})["complete"]
    assert not fetch({field: [], "@odata.nextLink": "more"})["complete"]
    over = fetch({field: [1]}, offset=3)
    assert not over["complete"] and over["warnings"] and over["data"][field] == []
    oversized = fetch({field: ["x" * 80001]})
    assert not oversized["complete"] and "error" in oversized and "data" not in oversized


def test_standard_read_plans_preserve_saved_detail_calls(server, monkeypatch):
    from tools import modeling_details

    read = AsyncMock(return_value='{"Name":"ok"}')
    monkeypatch.setattr(modeling_details, "request", read)
    with server("standard") as client:
        def run(name, **args):
            plan = {"version": 1, "steps": [{"id": "one", "op": "call", "tool": name,
                    "arguments": {"key": "ID", **args}}], "output": {"$ref": "one#/data"}}
            return json.loads(call(client, "execute_camstar_read_plan", plan=plan))

        for module, obj, _, _ in DETAIL_CASES:
            raw = AsyncMock(return_value="unexpected")
            monkeypatch.setattr(module, "request", raw)
            primary = "get_" + obj
            old = run(primary + "_details")
            new = run(primary, view="summary")
            assert old["complete"] and new["complete"]
            assert old["output"] == new["output"]
            assert new["output"]["data"] == {"Name": "ok"}
            for args in ({}, {"view": "raw"}, {"view": "unknown"}):
                assert run(primary, **args)["stage"] == "plan_validation"
            raw.assert_not_awaited()
        assert read.await_count == 8


def test_incomplete_view_stays_incomplete_in_read_plan(server, monkeypatch):
    from tools import modeling_details

    read = AsyncMock(return_value='{"MaterialList":[1,2]}')
    monkeypatch.setattr(modeling_details, "request", read)
    with server("standard") as client:
        for name in ("get_mfgorder", "get_mfgorder_details"):
            plan = {"version": 1, "steps": [{"id": "order", "op": "call", "tool": name,
                    "arguments": {"key": "ID", "view": "materials", "limit": 1}}],
                    "output": {"$ref": "order#/data"}}
            result = json.loads(call(client, "execute_camstar_read_plan", plan=plan))
            assert not result["complete"] and not result["output"]["complete"]
            assert result["output"]["pages"]["MaterialList"]["next_offset"] == 1

