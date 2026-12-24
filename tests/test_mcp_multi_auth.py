"""Comprehensive tests for multi-mode MCP authentication, pool isolation, and Swagger metadata fallback."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace

from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
import httpx
import jwt
import pytest

from core.auth import generate_camstar_auth_token
import core.http_client as http_client
from core.mcp_auth import (
    MCPAuthError,
    MCPAuthenticator,
    RequestIdentity,
    current_identity,
    parse_camstar_base64_token,
)
import core.mcp_audit as mcp_audit
import web.app as app_module


def _rpc_headers(token: str | None = None, extra: dict[str, str] | None = None) -> dict[str, str]:
    headers = {
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
    }
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    if extra:
        headers.update(extra)
    return headers


def _call_tool(client: TestClient, name: str, arguments: dict, headers: dict[str, str]):
    return client.post(
        "/mcp/",
        headers=headers,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        },
    )


def _list_tools(client: TestClient, headers: dict[str, str]):
    return client.post(
        "/mcp/",
        headers=headers,
        json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
    )


def test_parse_camstar_base64_token():
    tok = generate_camstar_auth_token("Alice", "P@ssw0rd!")
    parsed = parse_camstar_base64_token(tok)
    assert parsed == ("Alice", tok)
    assert parse_camstar_base64_token(f"Bearer {tok}") == ("Alice", tok)
    assert parse_camstar_base64_token("not-a-camstar-token") is None
    assert parse_camstar_base64_token("eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiIxIn0.sig") is None


def test_multi_client_registry_profiles_readonly_and_camstar_binding(monkeypatch, tmp_path):
    clients_file = tmp_path / "clients.json"
    audit_file = tmp_path / "audit.jsonl"
    clients_file.write_text(
        json.dumps(
            {
                "clients": [
                    {
                        "id": "qa-reader",
                        "api_key": "qa-secret-key-0001",
                        "profile": "role:quality",
                        "read_only": True,
                        "camstar_username": "QA_User",
                        "camstar_password": "QA_Password_123",
                    },
                    {
                        "id": "shopfloor-op",
                        "api_key": "sf-secret-key-0002",
                        "profile": "shopfloor",
                        "read_only": False,
                        "camstar_username": "OP_User",
                        "camstar_password": "OP_Password_456",
                    },
                ]
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(app_module, "ENABLE_MCP_HTTP", True)
    monkeypatch.setattr(app_module, "ENABLE_WEB_UI", False)
    monkeypatch.setattr(app_module, "MCP_API_KEY", "primary-admin-key-9999")
    monkeypatch.setattr(app_module, "MCP_CLIENTS_FILE", str(clients_file))
    monkeypatch.setattr(app_module, "MCP_READ_ONLY", False)
    monkeypatch.setattr(app_module, "MCP_ALLOWED_HOSTS", ["testserver:*"])
    monkeypatch.setattr(app_module, "MCP_ALLOWED_ORIGINS", [])
    monkeypatch.setattr(mcp_audit, "ENABLE_MCP_AUDIT_LOG", True)
    monkeypatch.setattr(mcp_audit, "MCP_AUDIT_LOG_PATH", str(audit_file))

    app = app_module.create_app()
    with TestClient(app) as client:
        # 1. qa-reader sees quality read-only tools & blocks writes
        qa_headers = _rpc_headers("qa-secret-key-0001")
        qa_status = _call_tool(client, "get_mcp_server_status", {}, qa_headers).json()["result"]
        assert not qa_status["isError"]
        sc = qa_status["structuredContent"]
        assert sc["auth_mode"] == "client_registry"
        assert sc["client_id"] == "qa-reader"
        assert sc["camstar_user"] == "QA_User"
        assert sc["read_only"] is True

        blocked = _call_tool(client, "container_start", {"container_name": "C1"}, qa_headers).json()["result"]
        assert blocked["isError"] is True
        assert blocked["structuredContent"]["mcp"]["error"]["code"] == "READ_ONLY_MODE"

        # 2. shopfloor-op gets shopfloor profile (21 tools) and read_only=False
        sf_headers = _rpc_headers("sf-secret-key-0002")
        sf_tools = {t["name"] for t in _list_tools(client, sf_headers).json()["result"]["tools"]}
        assert "execute_container_split" in sf_tools
        assert len(sf_tools) <= 25
        sf_status = _call_tool(client, "get_mcp_server_status", {}, sf_headers).json()["result"]["structuredContent"]
        assert sf_status["client_id"] == "shopfloor-op"
        assert sf_status["camstar_user"] == "OP_User"
        assert sf_status["read_only"] is False

    # Verify audit records contain identity attribution and ZERO passwords/keys
    raw_audit = audit_file.read_text(encoding="utf-8")
    assert "QA_Password_123" not in raw_audit
    assert "OP_Password_456" not in raw_audit
    assert "qa-secret-key-0001" not in raw_audit
    records = [json.loads(line) for line in raw_audit.splitlines() if line.strip()]
    assert records[0]["auth_mode"] == "client_registry"
    assert records[0]["client_id"] == "qa-reader"
    assert records[0]["camstar_user"] == "QA_User"


def test_manufacturing_agents_user_credential_mode_and_dual_header(monkeypatch):
    monkeypatch.setattr(app_module, "ENABLE_MCP_HTTP", True)
    monkeypatch.setattr(app_module, "ENABLE_WEB_UI", False)
    monkeypatch.setattr(app_module, "MCP_API_KEY", "platform-key-12345678")
    monkeypatch.setattr(app_module, "MCP_CLIENTS_FILE", "")
    monkeypatch.setattr(app_module, "MCP_ALLOW_USER_CREDENTIAL_AUTH", True)
    monkeypatch.setattr(app_module, "MCP_ALLOW_CAMSTAR_HEADER_OVERRIDE", True)
    monkeypatch.setattr(app_module, "MCP_READ_ONLY", False)
    monkeypatch.setattr(app_module, "MCP_ALLOWED_HOSTS", ["testserver:*"])
    monkeypatch.setattr(app_module, "MCP_ALLOWED_ORIGINS", [])

    app = app_module.create_app()
    with TestClient(app) as client:
        # 1. ManufacturingAgents user_credential: X-Acting-User + Camstar password in Bearer
        resp = _call_tool(
            client,
            "get_mcp_server_status",
            {},
            _rpc_headers("UserSecretPass!", {"X-Acting-User": "zhangsan"}),
        )
        assert resp.status_code == 200
        sc = resp.json()["result"]["structuredContent"]
        assert sc["auth_mode"] == "user_credential"
        assert sc["client_id"] == "user:zhangsan"
        assert sc["camstar_user"] == "zhangsan"

        # 2. ManufacturingAgents user_credential: X-Acting-User + Camstar Base64 Token
        b64_tok = generate_camstar_auth_token("lisi", "LiSiPass!")
        resp2 = _call_tool(
            client,
            "get_mcp_server_status",
            {},
            _rpc_headers(b64_tok, {"X-Acting-User": "lisi"}),
        )
        assert resp2.status_code == 200
        assert resp2.json()["result"]["structuredContent"]["camstar_user"] == "lisi"

        # 3. Spoofed X-Acting-User mismatch with Base64 Token -> 401
        spoof = _call_tool(
            client,
            "get_mcp_server_status",
            {},
            _rpc_headers(b64_tok, {"X-Acting-User": "wangwu"}),
        )
        assert spoof.status_code == 401

        # 4. Dual-header mode: primary MCP_API_KEY + X-Camstar-Auth
        dual = _call_tool(
            client,
            "get_mcp_server_status",
            {},
            _rpc_headers("platform-key-12345678", {"X-Camstar-Auth": b64_tok}),
        )
        assert dual.status_code == 200
        sc_dual = dual.json()["result"]["structuredContent"]
        assert sc_dual["auth_mode"] == "dual_header"
        assert sc_dual["camstar_user"] == "lisi"

        # 5. Random bearer without X-Acting-User -> 401
        unauth = _call_tool(client, "get_mcp_server_status", {}, _rpc_headers("random-wrong-token"))
        assert unauth.status_code == 401


def test_oidc_sso_passthrough_and_mapped_modes(monkeypatch, tmp_path):
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public_key = private_key.public_key()
    now = datetime.now(timezone.utc)
    valid_jwt = jwt.encode(
        {
            "sub": "u-1001",
            "preferred_username": "chen_eng",
            "iss": "https://sso.example.local",
            "aud": "camstar-mcp",
            "exp": now + timedelta(minutes=10),
        },
        private_key,
        algorithm="RS256",
    )
    expired_jwt = jwt.encode(
        {
            "sub": "u-1001",
            "preferred_username": "chen_eng",
            "iss": "https://sso.example.local",
            "aud": "camstar-mcp",
            "exp": now - timedelta(minutes=5),
        },
        private_key,
        algorithm="RS256",
    )

    fake_jwk_client = SimpleNamespace(
        get_signing_key_from_jwt=lambda _tok: SimpleNamespace(key=public_key)
    )

    # Passthrough mode
    auth_pass = MCPAuthenticator(
        oidc_jwks_url="https://sso.example.local/.well-known/jwks.json",
        oidc_issuer="https://sso.example.local",
        oidc_audience="camstar-mcp",
        oidc_camstar_mode="passthrough",
    )
    monkeypatch.setattr(auth_pass.oidc, "_get_jwk_client", lambda: fake_jwk_client)

    ident = auth_pass.authenticate({b"authorization": f"Bearer {valid_jwt}".encode("utf-8")})
    assert ident.auth_mode == "oidc_jwt"
    assert ident.camstar_user == "chen_eng"
    assert ident.camstar_token == valid_jwt
    assert ident.allow_default_camstar_fallback is False

    with pytest.raises(MCPAuthError) as exc_exp:
        auth_pass.authenticate({b"authorization": f"Bearer {expired_jwt}".encode("utf-8")})
    assert exc_exp.value.status_code == 401

    # Mapped mode
    clients_file = tmp_path / "oidc_users.json"
    clients_file.write_text(
        json.dumps(
            {
                "users": {
                    "chen_eng": {
                        "profile": "role:engineering",
                        "read_only": True,
                        "camstar_username": "CAM_CHEN",
                        "camstar_password": "CamPassword!",
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    auth_map = MCPAuthenticator(
        clients_file=str(clients_file),
        oidc_jwks_url="https://sso.example.local/.well-known/jwks.json",
        oidc_issuer="https://sso.example.local",
        oidc_audience="camstar-mcp",
        oidc_camstar_mode="mapped",
    )
    monkeypatch.setattr(auth_map.oidc, "_get_jwk_client", lambda: fake_jwk_client)

    ident_map = auth_map.authenticate({b"authorization": f"Bearer {valid_jwt}".encode("utf-8")})
    assert ident_map.camstar_user == "CAM_CHEN"
    assert ident_map.profile == "role:engineering"
    assert ident_map.read_only is True
    assert ident_map.camstar_token == generate_camstar_auth_token("CAM_CHEN", "CamPassword!")

    # Unmapped SSO user rejected with 403
    unmapped_jwt = jwt.encode(
        {
            "sub": "u-9999",
            "preferred_username": "stranger",
            "iss": "https://sso.example.local",
            "aud": "camstar-mcp",
            "exp": now + timedelta(minutes=10),
        },
        private_key,
        algorithm="RS256",
    )
    with pytest.raises(MCPAuthError) as exc_403:
        auth_map.authenticate({b"authorization": f"Bearer {unmapped_jwt}".encode("utf-8")})
    assert exc_403.value.status_code == 403


def test_http_client_per_request_isolation_null_cookie_jar_and_swagger_fallback(monkeypatch):
    # 1. Fail-closed when per-user identity has no Camstar token and fallback disabled
    tok_ctx = current_identity.set(
        RequestIdentity(
            auth_mode="user_credential",
            client_id="user:nobody",
            profile="standard",
            read_only=True,
            camstar_user="nobody",
            camstar_token="",
            allow_default_camstar_fallback=False,
        )
    )
    try:
        with pytest.raises(http_client.CamstarAuthMissingError):
            http_client.get_headers()
    finally:
        current_identity.reset(tok_ctx)

    # 2. _NullCookieJar discards cookies so pooled client never leaks sessions across users
    jar = http_client._NullCookieJar()
    jar.set_cookie(None)
    assert len(jar) == 0

    # 3. Swagger read-only metadata fallback applies ONLY to /swagger/... and NEVER to /api/...
    seen_calls: list[tuple[str, str]] = []
    user_token = generate_camstar_auth_token("NormalUser", "UserPwd")
    meta_token = generate_camstar_auth_token("MetaReader", "MetaPwd")

    def handler(req: httpx.Request) -> httpx.Response:
        seen_calls.append((req.url.path, req.headers.get("Authorization", "")))
        if req.headers.get("Authorization") == f"Bearer {user_token}":
            return httpx.Response(403, text="Forbidden")
        if req.headers.get("Authorization") == f"Bearer {meta_token}":
            return httpx.Response(200, json={"openapi": "3.0.1", "paths": {}})
        return httpx.Response(401, text="Unauthorized")

    mock_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(http_client, "CAMSTAR_SWAGGER_METADATA_FALLBACK", True)
    monkeypatch.setattr(http_client, "CAMSTAR_METADATA_USERNAME", "MetaReader")
    monkeypatch.setattr(http_client, "CAMSTAR_METADATA_PASSWORD", "MetaPwd")
    monkeypatch.setattr(http_client, "_cached_metadata_token", None)
    monkeypatch.setattr(http_client, "get_client", lambda: mock_client)

    ident = RequestIdentity(
        auth_mode="user_credential",
        client_id="user:NormalUser",
        profile="standard",
        read_only=False,
        camstar_user="NormalUser",
        camstar_token=user_token,
        allow_default_camstar_fallback=False,
    )

    async def _run():
        t = current_identity.set(ident)
        try:
            # Swagger metadata GET -> retries once with metadata token and succeeds!
            swagger_res = await http_client.request("GET", "/swagger/UpdateEvent/swagger.json")
            assert "openapi" in swagger_res

            # Business /api/* GET -> NEVER falls back to metadata/admin token!
            api_res = await http_client.request("GET", "/api/Specs")
            assert "HTTP 403" in api_res
        finally:
            current_identity.reset(t)
            await mock_client.aclose()

    asyncio.run(_run())
    # Verify exact sequence: Swagger user(403) -> Swagger meta(200) -> API user(403, NO fallback)
    assert seen_calls == [
        ("/Modeling/swagger/UpdateEvent/swagger.json", f"Bearer {user_token}"),
        ("/Modeling/swagger/UpdateEvent/swagger.json", f"Bearer {meta_token}"),
        ("/Modeling/api/Specs", f"Bearer {user_token}"),
    ]
