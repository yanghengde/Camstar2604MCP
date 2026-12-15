"""MCP-05 output contracts through authenticated ASGI, without MES."""
import json
from unittest.mock import AsyncMock

import pytest
from fastmcp.tools.base import ToolResult
from jsonschema import Draft202012Validator

from core.mcp_results import project
from core.tool_catalog import TOOL_POLICIES
from tests.test_mcp_directory import rpc, server
from tools import operations


def invoke(client, name, **args):
    response = client.post("/mcp/", headers={
        "Authorization": "Bearer test-only", "Accept": "application/json, text/event-stream",
    }, json={"jsonrpc": "2.0", "id": 3, "method": "tools/call",
             "params": {"name": name, "arguments": args}})
    assert response.status_code == 200
    return response.json()["result"]


def test_wire_contract_and_native_payload(server, monkeypatch):
    text = '{"value":[{"Name":"A"}],"@odata.count":8}'
    send = AsyncMock(return_value=text)
    monkeypatch.setattr(operations, "request", send)
    with server("standard") as client:
        schemas = {t["name"]: t["outputSchema"] for t in rpc(client, "tools/list")["tools"]}
        assert len(schemas) == 421
        assert schemas.keys() <= TOOL_POLICIES.keys()
        assert all("mcp" in schema["required"] for schema in schemas.values())
        for name, args in [("get_mcp_server_status", {}), ("list_operations", dict(offset=2, limit=1))]:
            Draft202012Validator.check_schema(schemas[name])
            result = invoke(client, name, **args)
            assert not result["isError"]
            original = result["structuredContent"]
            Draft202012Validator(schemas[name]).validate(original)
            m = original["mcp"]
            assert m["error"] is None and not m["retryable"]
            if not args:
                assert m["status"] == "ok"
                assert original["server"] == m["data"]["server"]
            else:
                assert original["result"] == text == result["content"][0]["text"]
                assert m["data"] == json.loads(text)
                assert m["status"] == "partial" and m["complete"] is False
                assert m["pages"]["default"] == dict(offset=2, limit=1, total=8, returned=1,
                                                      has_more=True, next={"offset": 3})
        assert "mcp" not in invoke(client, "get_operation_by_odata_key", key="ID")["structuredContent"]
    for profile in ("legacy", "full"):
        with server(profile) as client:
            tools = rpc(client, "tools/list")["tools"]
            assert len(tools) == 453
            assert all("mcp" not in t["outputSchema"].get("properties", {}) for t in tools)
            result = invoke(client, "list_operations")
            assert result["structuredContent"] == {"result": text}
            assert not result["isError"]


def test_failure_actions_no_replay(server, monkeypatch):
    send = AsyncMock()
    monkeypatch.setattr(operations, "request", send)
    with server("standard") as client:
        for name, args in [("list_operations", {"offset": -1}), ("get_operation", {}),
                           ("create_operation", {}), ("update_operation", {"key": "ID",
                             "description": "secret-A", "body_json": {"Description": "secret-B"}})]:
            result = invoke(client, name, **args)
            m = result["structuredContent"]["mcp"]
            assert result["isError"] and m["error"]["code"] == "INVALID_ARGUMENT", m
            assert m["next_action"] and not m["retryable"] and "secret-" not in str(m)
        send.assert_not_awaited()
        for text, code, retryable in [
            ("❌ HTTP 403 Error\nURL: http://private", "ACCESS_DENIED", False),
            ("❌ HTTP 404 Error", "NOT_FOUND", False),
            ("❌ HTTP 409 Error", "CONFLICT", False),
            ("❌ HTTP 503 Error", "TRANSIENT_READ", True),
            ("❌ Request timed out after 2s: GET /api", "TRANSIENT_READ", True),
            ("Error: missing field", "BUSINESS_ERROR", False),
            ('{"error":"timeout in description"}', "BUSINESS_ERROR", False),
        ]:
            send.return_value = text
            result = invoke(client, "list_operations")
            m = result["structuredContent"]["mcp"]
            assert result["isError"] and m["error"]["code"] == code
            assert m["retryable"] is retryable and m["next_action"]
            assert "private" not in m["error"]["message"]
            assert result["content"][0]["text"] == text
        assert send.await_count == 7
        for value in ("❌ Request timed out", "❌ HTTP 503 Error", '{"submission_state":"unknown"}',
                      '{"state":"in_flight","plan_id":"x"}', '{"submitted":true,"transaction_verified":false}'):
            send.reset_mock()
            send.return_value = value
            result = invoke(client, "update_operation", key="ID", description="A")
            m = result["structuredContent"]["mcp"]
            assert result["isError"] and m["status"] == "unknown"
            assert m["error"]["code"] == "OUTCOME_UNKNOWN" and not m["retryable"]
            assert "禁止重发" in m["next_action"]
            send.assert_awaited_once()
        send.side_effect = RuntimeError("private-failure")
        result = invoke(client, "update_operation", key="ID", description="A")
        assert result["structuredContent"]["mcp"]["status"] == "unknown"
        assert "private-failure" not in str(result)


def contract(data, **fields):
    text = json.dumps(data)
    raw = ToolResult(content=text, structured_content={"result": text})
    return project("list_operations", raw, {}, fields).structured_content["mcp"]


@pytest.mark.parametrize("data,fields,more,nxt", [
    ({"rows": [1], "next_offset": 2, "offset": 1}, {"offset": {}}, True, {"offset": 2}),
    ({"rows": [], "has_more": False}, {"offset": {}}, False, None),
    ({"value": [1]}, {"offset": {}}, None, None),
    ({"value": [1], "@odata.nextLink": "opaque"}, {"skip": {}}, True, None),
    ({"page": {"offset": 3, "has_more": True}, "rows": [1, 2]}, {"offset": {}}, True, {"offset": 5}),
    ({"next_before_header_id": "ABC"}, {"before_header_id": {}}, True, {"before_header_id": "ABC"}),
    ({"next_after_delegation_id": "DEF"}, {"after_delegation_id": {}}, True, {"after_delegation_id": "DEF"}),
])
def test_page_evidence(data, fields, more, nxt):
    page = contract(data, **fields)["pages"]["default"]
    assert page["has_more"] is more and page["next"] == nxt


def test_independent_pages_and_uncertain_history():
    m = contract({"complete": False, "pages": {
        "Histories": {"start_row": 11, "requested_limit": 5, "next_start_row_to_try": 16},
        "Other": {"server_total_known": True, "available_count": 4, "returned_count": 4},
    }}, start_row={})
    history = m["pages"]["Histories"]
    assert history["offset"] == 10 and history["next"] == {"offset": 15}
    assert history["has_more"] is None and history["total"] is None
    assert m["pages"]["Other"]["has_more"] is False
    assert m["status"] == "partial" and not m["retryable"]


def test_multi_collection_and_source_bound_pages():
    lot = contract({"containers": {"rows": [1], "next_offset": 1, "has_more": True},
                    "samples": {"rows": [2], "next_offset": 5, "has_more": True}},
                   container_offset={}, sample_offset={})
    assert lot["pages"]["containers"]["next"] == {"container_offset": 1}
    assert lot["pages"]["samples"]["next"] == {"sample_offset": 5}
    trace = contract({"sections": {"splits": {"rows": [1], "has_more": True, "next_offset": 1}}},
                     section={}, offset={})
    assert trace["pages"]["splits"]["next"] == {"section": "splits", "offset": 1}
    candidates = contract({"selection": {"candidates": ["A"], "next_offset": 1}}, candidate_offset={})
    assert candidates["pages"]["selection"]["next"] == {"candidate_offset": 1}
    for scope, source in (("direct_container_only", "mainline"), (None, "inquiry")):
        history = contract({"history_scope": scope, "pages": {"Histories": {
            "start_row": 1, "next_start_row_to_try": 11}}}, history_source={}, start_row={})
        assert history["pages"]["Histories"]["next"] == {"history_source": source, "offset": 10}


def test_partial_and_explicit_no_retry_take_precedence():
    assert contract({"ErrorCode": "0", "rows": []})["status"] == "ok"
    assert contract({"error": "❌ HTTP 503 Error", "retry_allowed": False})["retryable"] is False
    assert contract({"status": "unknown", "complete": False})["status"] == "partial"
    assert contract({"rows": [{"error": "HTTP 503"}]})["status"] == "ok"
    raw = ToolResult(content='⚠️ Response trimmed\n\n{"value":[1]}')
    result = project("list_operations", raw, {}, {})
    assert result.structured_content["mcp"]["status"] == "partial"
    assert result.structured_content["mcp"]["data"] == {"value": [1]}


def test_read_plan_validation_keeps_native_report(server):
    with server("standard") as client:
        malformed = invoke(client, "execute_camstar_read_plan", plan={"version": 1, "steps": []})
        assert malformed["isError"]
        assert malformed["structuredContent"]["mcp"]["error"]["code"] == "INVALID_ARGUMENT"
        plan = {"version": 1, "steps": [{"id": "one", "op": "call", "tool": "get_spec",
                "arguments": {"key": "ID", "view": "raw"}}], "output": {"$ref": "one#/data"}}
        result = invoke(client, "execute_camstar_read_plan", plan=plan)
        assert not result["isError"]
        m = result["structuredContent"]["mcp"]
        assert m["status"] == "error" and m["error"]["code"] == "INVALID_ARGUMENT"
        assert m["data"]["stage"] == "plan_validation"
        assert not m["retryable"]
