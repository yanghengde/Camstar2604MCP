"""Release-readiness tests: MCP_READ_ONLY, headless mode, /health, TLS verify, audit log, tool index."""

from __future__ import annotations

import json
from pathlib import Path
import ssl

from fastapi.testclient import TestClient
import pytest

import core.http_client as http_client
import core.mcp_audit as mcp_audit
from core.tool_catalog import TOOL_POLICIES
from scripts import export_mcp_tool_index
from scripts import verify_deployment
import web.app as app_module


def _headers(token: str | None = None) -> dict[str, str]:
    headers = {
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def test_mcp_read_only_hides_and_blocks_writes_and_logs_audit(monkeypatch, tmp_path):
    audit_file = tmp_path / "mcp_audit.jsonl"

    async def no_register() -> None:
        return None

    monkeypatch.setattr(app_module, "ENABLE_MCP_HTTP", True)
    monkeypatch.setattr(app_module, "ENABLE_WEB_UI", False)
    monkeypatch.setattr(app_module, "MCP_READ_ONLY", True)
    monkeypatch.setattr(app_module, "MCP_API_KEY", "readonly-secret-token-123456")
    monkeypatch.setattr(app_module, "MCP_ALLOWED_HOSTS", ["testserver:*"])
    monkeypatch.setattr(app_module, "MCP_ALLOWED_ORIGINS", [])
    monkeypatch.setattr(app_module, "register_tools", no_register)
    monkeypatch.setattr(mcp_audit, "ENABLE_MCP_AUDIT_LOG", True)
    monkeypatch.setattr(mcp_audit, "MCP_AUDIT_LOG_PATH", str(audit_file))

    app = app_module.create_app()
    with TestClient(app) as client:
        # /health always works in headless mode
        health = client.get("/health")
        assert health.status_code == 200
        body = health.json()
        assert body["status"] == "ok"
        assert body["web_ui_enabled"] is False
        assert body["mcp_http_enabled"] is True
        assert body["mcp_read_only"] is True
        assert body["registered_tool_count"] == len(TOOL_POLICIES)

        # Web UI / logs / records routes are NOT mounted in headless mode
        assert client.get("/").status_code == 404
        assert client.get("/logs").status_code == 404
        assert client.get("/records").status_code == 404

        # Unauthenticated /mcp rejected
        assert client.post("/mcp/", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, headers=_headers()).status_code == 401

        # tools/list exposes ONLY read tools
        listed = client.post(
            "/mcp/",
            json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            headers=_headers("readonly-secret-token-123456"),
        )
        assert listed.status_code == 200
        names = {tool["name"] for tool in listed.json()["result"]["tools"]}
        assert "get_mcp_server_status" in names
        assert "prepare_bulk_container_start" in names
        assert "container_start" not in names
        assert "delete_spec" not in names
        assert "execute_bulk_container_start" not in names
        assert "execute_bulk_modeling_create" not in names
        assert "execute_excel_import_plan" not in names
        for name in names:
            assert TOOL_POLICIES[name].effect == "read", f"Non-read tool leaked: {name}"

        # Read tool call succeeds and reports read_only=True
        ok_resp = client.post(
            "/mcp/",
            json={
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "get_mcp_server_status", "arguments": {}},
            },
            headers=_headers("readonly-secret-token-123456"),
        )
        assert ok_resp.status_code == 200
        ok_result = ok_resp.json()["result"]
        assert not ok_result["isError"]
        assert ok_result["structuredContent"]["read_only"] is True

        # Direct write calls are hard-blocked BEFORE tool execution / elicitation
        for call_id, write_tool, write_args in (
            (4, "container_start", {"container_name": "C1", "password": "secret-value"}),
            (5, "execute_bulk_container_start", {"plan_id": "p1", "plan_digest": "d1", "api_key": "k-secret"}),
            (6, "execute_excel_import_plan", {"plan_id": "p2", "plan_digest": "d2"}),
            (7, "delete_spec", {"key": "fake-id"}),
        ):
            blocked = client.post(
                "/mcp/",
                json={
                    "jsonrpc": "2.0",
                    "id": call_id,
                    "method": "tools/call",
                    "params": {"name": write_tool, "arguments": write_args},
                },
                headers=_headers("readonly-secret-token-123456"),
            )
            assert blocked.status_code == 200
            res = blocked.json()["result"]
            assert res["isError"] is True
            assert res["structuredContent"]["mcp"]["error"]["code"] == "READ_ONLY_MODE"

    # Verify JSONL audit records exist and redact sensitive fields
    lines = [json.loads(line) for line in audit_file.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(lines) == 5
    assert lines[0]["tool"] == "get_mcp_server_status"
    assert lines[0]["status"] == "ok"
    assert lines[0]["read_only"] is True
    assert lines[1]["tool"] == "container_start"
    assert lines[1]["status"] == "blocked_read_only"
    assert lines[1]["args"]["password"] == "<redacted>"
    assert "secret-value" not in audit_file.read_text(encoding="utf-8")
    assert lines[2]["args"]["api_key"] == "<redacted>"
    assert "k-secret" not in audit_file.read_text(encoding="utf-8")


def test_cannot_disable_both_web_ui_and_mcp_http(monkeypatch):
    monkeypatch.setattr(app_module, "ENABLE_WEB_UI", False)
    monkeypatch.setattr(app_module, "ENABLE_MCP_HTTP", False)
    with pytest.raises(RuntimeError, match="ENABLE_WEB_UI"):
        app_module.create_app()


def test_http_client_ssl_verify_modes(monkeypatch):
    monkeypatch.setattr(http_client, "CAMSTAR_CONNECTION_CA_FILE", "")
    monkeypatch.setattr(http_client, "CAMSTAR_VERIFY_SSL", False)
    assert http_client._ssl_verify() is False

    monkeypatch.setattr(http_client, "CAMSTAR_VERIFY_SSL", True)
    assert http_client._ssl_verify() is True

    # Missing CA file raises cleanly rather than silently downgrading TLS
    monkeypatch.setattr(http_client, "CAMSTAR_CONNECTION_CA_FILE", "Z:/definitely/missing/ca.pem")
    with pytest.raises((OSError, ssl.SSLError)):
        http_client._ssl_verify()


def test_mcp_tool_index_is_up_to_date():
    expected = export_mcp_tool_index.render()
    actual = export_mcp_tool_index.OUTPUT_PATH.read_text(encoding="utf-8")
    assert actual == expected, "docs/mcp-tool-index.md is stale; run `python -m scripts.export_mcp_tool_index`"


def test_verify_deployment_config_only_checks():
    results = verify_deployment._check_config()
    names = {item.name for item in results}
    assert {"config.camstar_urls", "config.camstar_credentials", "config.tls", "registry.tools"} <= names
    reg = next(item for item in results if item.name == "registry.tools")
    assert reg.status == "PASS"
    assert str(len(TOOL_POLICIES)) in reg.detail


def test_version_formatting_and_fallback(monkeypatch, tmp_path):
    import re
    import core.version as ver_mod

    # 2026-12-24 10:11:46 +08:00 -> 10*3600 + 11*60 + 46 = 36706
    assert ver_mod.format_timestamp_version(1798078306) == "26.1224.36706"

    # Live git resolution matches YY.MMDD.SSSSS
    info = ver_mod.get_version_info(refresh=True)
    assert re.fullmatch(r"\d{2}\.\d{4}\.\d{5}", info["version"])
    assert info["source"] in {"git", "version_file"}

    # Fallback to VERSION file when git is unavailable (offline customer zip)
    fake_ver_file = tmp_path / "VERSION"
    fake_ver_file.write_text("26.1224.36706 abc1234 2026-12-24 10:11:46 +08:00\n", encoding="utf-8")
    monkeypatch.delenv("APP_VERSION", raising=False)
    monkeypatch.setattr(ver_mod, "_read_git_version", lambda *a, **kw: None)
    monkeypatch.setattr(ver_mod, "VERSION_FILE", fake_ver_file)
    fallback = ver_mod.get_version_info(refresh=True)
    assert fallback["version"] == "26.1224.36706"
    assert fallback["commit"] == "abc1234"
    assert fallback["source"] == "version_file"

    # Explicit APP_VERSION env override takes highest priority
    monkeypatch.setenv("APP_VERSION", "26.1224.40000")
    override = ver_mod.get_version_info(refresh=True)
    assert override["version"] == "26.1224.40000"
    assert override["source"] == "env"

    # Restore live cache
    monkeypatch.delenv("APP_VERSION", raising=False)
    monkeypatch.undo()
    ver_mod.get_version_info(refresh=True)


def test_config_and_health_expose_version(monkeypatch):
    import re

    async def no_register() -> None:
        return None

    monkeypatch.setattr(app_module, "ENABLE_WEB_UI", True)
    monkeypatch.setattr(app_module, "ENABLE_MCP_HTTP", False)
    monkeypatch.setattr(app_module, "AGENT_ENGINE", "legacy")
    monkeypatch.setattr(app_module, "register_tools", no_register)
    monkeypatch.setattr(app_module, "init_memory", lambda: None)

    app = app_module.create_app()
    with TestClient(app) as client:
        health = client.get("/health").json()
        cfg = client.get("/config").json()
        assert re.fullmatch(r"\d{2}\.\d{4}\.\d{5}", health["version"])
        assert cfg["app_version"] == health["version"]
        assert "appVersion" in client.get("/").text
        assert "appVersion" in client.get("/logs").text
        assert "appVersion" in client.get("/modeling").text

