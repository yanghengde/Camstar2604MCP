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
        rows = [r for r in csv.DictReader(f) if r["batch"].startswith(("01 ", "02 "))]
    assert len(rows) == len(STANDARD_EXCLUSIONS) == 28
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
        assert listed == {n: schema for n, schema in original.items() if n not in excluded}
        assert {"stage_modeling_file", "create_document_with_file", "get_operation_details"} <= listed.keys()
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

