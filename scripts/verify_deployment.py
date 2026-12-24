"""Read-only deployment smoke test for CamstarModelingMCP customer installations.

Usage:
    python -m scripts.verify_deployment
    python -m scripts.verify_deployment --config-only
    python -m scripts.verify_deployment --mcp-url http://127.0.0.1:8030
    python -m scripts.verify_deployment --mcp-url http://127.0.0.1:8030 --json

Never executes any mutating MES request.
"""

from __future__ import annotations

import argparse
import asyncio
from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
import ssl
import sys
import time
from urllib.parse import urlsplit

import httpx

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config
from core.auth import generate_camstar_auth_token
from core.http_client import _ssl_verify
from core.tool_catalog import TOOL_POLICIES


@dataclass
class CheckResult:
    name: str
    status: str  # PASS | WARN | FAIL
    detail: str
    duration_ms: int = 0


def _check_config() -> list[CheckResult]:
    results: list[CheckResult] = []

    # 1. Camstar URLs
    urls = {
        "CAMSTAR_BASE_URL": config.CAMSTAR_BASE_URL,
        "CAMSTAR_SHOPFLOOR_BASE_URL": config.CAMSTAR_SHOPFLOOR_BASE_URL,
        "CAMSTAR_QUERY_BASE_URL": config.CAMSTAR_QUERY_BASE_URL,
    }
    bad_urls = []
    placeholder_urls = []
    for key, val in urls.items():
        parts = urlsplit(val or "")
        if parts.scheme not in ("http", "https") or not parts.netloc:
            bad_urls.append(f"{key}={val!r}")
        elif "your-camstar-host" in parts.netloc.lower() or val == "http://localhost/Modeling":
            placeholder_urls.append(f"{key}={val}")
    if bad_urls:
        results.append(CheckResult("config.camstar_urls", "FAIL", "Invalid URL(s): " + ", ".join(bad_urls)))
    elif placeholder_urls:
        results.append(CheckResult("config.camstar_urls", "WARN", "Placeholder/default URL(s): " + ", ".join(placeholder_urls)))
    else:
        results.append(CheckResult("config.camstar_urls", "PASS", f"Modeling={config.CAMSTAR_BASE_URL}"))

    # 2. Credentials
    if not config.CAMSTAR_USERNAME or not config.CAMSTAR_PASSWORD:
        results.append(CheckResult("config.camstar_credentials", "FAIL", "CAMSTAR_USERNAME or CAMSTAR_PASSWORD is empty"))
    elif config.CAMSTAR_USERNAME == "your-username" or config.CAMSTAR_PASSWORD == "your-password":
        results.append(CheckResult("config.camstar_credentials", "FAIL", "Placeholder Camstar credentials still in use"))
    else:
        results.append(CheckResult("config.camstar_credentials", "PASS", f"User={config.CAMSTAR_USERNAME} (password redacted)"))

    # 3. TLS verification
    ca_file = config.CAMSTAR_CONNECTION_CA_FILE
    if ca_file:
        if not Path(ca_file).is_file():
            results.append(CheckResult("config.tls", "FAIL", f"CAMSTAR_CONNECTION_CA_FILE not found: {ca_file}"))
        else:
            try:
                ssl.create_default_context(cafile=ca_file)
                results.append(CheckResult("config.tls", "PASS", f"Strict TLS using CA bundle: {ca_file}"))
            except (OSError, ssl.SSLError) as exc:
                results.append(CheckResult("config.tls", "FAIL", f"Invalid CA bundle {ca_file}: {exc}"))
    elif config.CAMSTAR_VERIFY_SSL:
        results.append(CheckResult("config.tls", "PASS", "Strict TLS using system trust store (CAMSTAR_VERIFY_SSL=True)"))
    elif urlsplit(config.CAMSTAR_BASE_URL).scheme == "https":
        results.append(
            CheckResult(
                "config.tls",
                "WARN",
                "HTTPS with CAMSTAR_VERIFY_SSL=False (acceptable for self-signed dev; set CAMSTAR_VERIFY_SSL=True or CAMSTAR_CONNECTION_CA_FILE for production)",
            )
        )
    else:
        results.append(CheckResult("config.tls", "WARN", "Plain HTTP endpoint configured"))

    # 4. Deployment & External MCP security flags
    if not config.ENABLE_WEB_UI and not config.ENABLE_MCP_HTTP:
        results.append(CheckResult("config.interfaces", "FAIL", "Both ENABLE_WEB_UI and ENABLE_MCP_HTTP are False"))
    elif config.ENABLE_MCP_HTTP:
        key = config.MCP_API_KEY
        multi_modes = [
            name
            for name, enabled in (
                ("api_key", bool(key and key != "replace-with-a-long-random-secret" and len(key) >= 16)),
                ("clients_file", bool(config.MCP_CLIENTS_FILE)),
                ("user_credential", bool(config.MCP_ALLOW_USER_CREDENTIAL_AUTH)),
                ("oidc_jwt", bool(config.MCP_OIDC_JWKS_URL)),
            )
            if enabled
        ]
        if config.MCP_CLIENTS_FILE and not Path(config.MCP_CLIENTS_FILE).is_file():
            results.append(
                CheckResult(
                    "config.mcp_clients_file",
                    "FAIL",
                    f"MCP_CLIENTS_FILE not found: {config.MCP_CLIENTS_FILE}",
                )
            )
        if not multi_modes:
            results.append(
                CheckResult(
                    "config.mcp_security",
                    "FAIL",
                    "ENABLE_MCP_HTTP=True requires a strong MCP_API_KEY (>= 16 chars) or MCP_CLIENTS_FILE / MCP_OIDC_JWKS_URL / MCP_ALLOW_USER_CREDENTIAL_AUTH",
                )
            )
        else:
            results.append(
                CheckResult(
                    "config.mcp_security",
                    "PASS",
                    (
                        f"path={config.MCP_HTTP_PATH}, profile={config.MCP_TOOL_PROFILE}, "
                        f"auth_modes={','.join(multi_modes)}, read_only={config.MCP_READ_ONLY}, "
                        f"audit_log={config.ENABLE_MCP_AUDIT_LOG}, web_ui={config.ENABLE_WEB_UI}"
                    ),
                )
            )
    else:
        results.append(
            CheckResult(
                "config.mcp_security",
                "PASS",
                f"External /mcp disabled (ENABLE_MCP_HTTP=False), web_ui={config.ENABLE_WEB_UI}",
            )
        )

    # 5. Optional directories / signature CA
    sig_ca = os.getenv("CAMSTAR_SIGNATURE_CA_FILE", "").strip()
    if sig_ca and not Path(sig_ca).is_file():
        results.append(CheckResult("config.signature_ca", "FAIL", f"CAMSTAR_SIGNATURE_CA_FILE not found: {sig_ca}"))
    approved_dir = os.getenv("CAMSTAR_APPROVED_REQUEST_DIR", "").strip()
    if approved_dir and not Path(approved_dir).is_dir():
        results.append(CheckResult("config.approved_dir", "WARN", f"CAMSTAR_APPROVED_REQUEST_DIR does not exist yet: {approved_dir}"))

    # 6. Registered tool catalog integrity
    t0 = time.monotonic()
    try:
        from tools import mcp  # noqa: F401
        read_cnt = sum(1 for p in TOOL_POLICIES.values() if p.effect == "read")
        write_cnt = len(TOOL_POLICIES) - read_cnt
        results.append(
            CheckResult(
                "registry.tools",
                "PASS",
                f"{len(TOOL_POLICIES)} tools registered ({read_cnt} read, {write_cnt} write/mutation)",
                int((time.monotonic() - t0) * 1000),
            )
        )
    except Exception as exc:
        results.append(CheckResult("registry.tools", "FAIL", f"Failed to import tool registry: {exc}"))

    return results


async def _check_camstar_live() -> list[CheckResult]:
    results: list[CheckResult] = []
    t0 = time.monotonic()
    try:
        token = generate_camstar_auth_token(config.CAMSTAR_USERNAME, config.CAMSTAR_PASSWORD)
        if not token:
            return [CheckResult("camstar.auth_token", "FAIL", "Auth token generator returned empty token")]
        results.append(CheckResult("camstar.auth_token", "PASS", "Auth token generated", int((time.monotonic() - t0) * 1000)))
    except Exception as exc:
        return [CheckResult("camstar.auth_token", "FAIL", f"Auth token generation failed: {exc}")]

    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
        "Content-Type": "application/json",
    }
    try:
        verify = _ssl_verify()
    except Exception as exc:
        return results + [CheckResult("camstar.tls_context", "FAIL", f"TLS context init failed: {exc}")]

    async with httpx.AsyncClient(
        timeout=min(config.CAMSTAR_TIMEOUT, 20),
        verify=verify,
        trust_env=config.CAMSTAR_TRUST_ENV,
    ) as client:
        # Modeling read-only probe
        t1 = time.monotonic()
        try:
            url = f"{config.CAMSTAR_BASE_URL.rstrip('/')}/api/Specs/$count"
            resp = await client.get(url, headers=headers)
            ms = int((time.monotonic() - t1) * 1000)
            if resp.status_code == 200:
                results.append(CheckResult("camstar.modeling_api", "PASS", f"HTTP 200 (Specs count={resp.text.strip()[:32]})", ms))
            else:
                results.append(CheckResult("camstar.modeling_api", "FAIL", f"HTTP {resp.status_code}: {resp.text[:160]}", ms))
        except Exception as exc:
            results.append(CheckResult("camstar.modeling_api", "FAIL", f"Request failed: {exc}", int((time.monotonic() - t1) * 1000)))

        # Shopfloor read-only probe (Swagger index is lightweight & fast even on large Camstar deployments)
        t2 = time.monotonic()
        try:
            url = f"{config.CAMSTAR_SHOPFLOOR_BASE_URL.rstrip('/')}/swagger/index.html"
            resp = await client.get(url, headers=headers)
            ms = int((time.monotonic() - t2) * 1000)
            if resp.status_code == 200 and ("swagger" in resp.text.lower() or "configobject" in resp.text.lower()):
                results.append(CheckResult("camstar.shopfloor_api", "PASS", "HTTP 200 (Shopfloor Swagger index reachable)", ms))
            else:
                results.append(CheckResult("camstar.shopfloor_api", "FAIL", f"HTTP {resp.status_code}: {resp.text[:160]}", ms))
        except Exception as exc:
            results.append(CheckResult("camstar.shopfloor_api", "FAIL", f"Request failed ({type(exc).__name__}): {exc}", int((time.monotonic() - t2) * 1000)))

        # Query API read-only probe (Camstar AdHoc SQL requires a FROM clause)
        t3 = time.monotonic()
        try:
            url = f"{config.CAMSTAR_QUERY_BASE_URL.rstrip('/')}/api/AdHoc"
            resp = await client.post(url, headers=headers, json={"QueryText": "SELECT TOP 1 1 AS Ok FROM UOM"})
            ms = int((time.monotonic() - t3) * 1000)
            if resp.status_code == 200:
                results.append(CheckResult("camstar.query_api", "PASS", "HTTP 200 (AdHoc read-only query ok)", ms))
            else:
                results.append(CheckResult("camstar.query_api", "FAIL", f"HTTP {resp.status_code}: {resp.text[:160]}", ms))
        except Exception as exc:
            results.append(CheckResult("camstar.query_api", "FAIL", f"Request failed ({type(exc).__name__}): {exc}", int((time.monotonic() - t3) * 1000)))

    return results


async def _check_mcp_server(mcp_url: str, api_key: str) -> list[CheckResult]:
    results: list[CheckResult] = []
    base = mcp_url.rstrip("/")
    async with httpx.AsyncClient(timeout=15, trust_env=False) as client:
        # 1. /health
        t0 = time.monotonic()
        health_data: dict = {}
        try:
            resp = await client.get(f"{base}/health")
            ms = int((time.monotonic() - t0) * 1000)
            if resp.status_code == 200:
                health_data = resp.json()
                results.append(
                    CheckResult(
                        "server.health",
                        "PASS",
                        (
                            f"HTTP 200 (web_ui={health_data.get('web_ui_enabled')}, "
                            f"mcp_http={health_data.get('mcp_http_enabled')}, "
                            f"read_only={health_data.get('mcp_read_only')}, "
                            f"tools={health_data.get('registered_tool_count')})"
                        ),
                        ms,
                    )
                )
            else:
                results.append(CheckResult("server.health", "FAIL", f"HTTP {resp.status_code}: {resp.text[:160]}", ms))
                return results
        except Exception as exc:
            results.append(CheckResult("server.health", "FAIL", f"Cannot reach {base}/health: {exc}"))
            return results

        if not health_data.get("mcp_http_enabled"):
            results.append(CheckResult("server.mcp_endpoint", "WARN", "Server reports mcp_http_enabled=False; skipped /mcp protocol checks"))
            return results

        mcp_path = (health_data.get("mcp_http_path") or config.MCP_HTTP_PATH).rstrip("/") + "/"
        endpoint = f"{base}{mcp_path}"
        base_headers = {
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
        }
        init_payload = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-11-25",
                "capabilities": {},
                "clientInfo": {"name": "verify_deployment", "version": "1.0"},
            },
        }

        # 2. Verify unauthorized rejection (401)
        t1 = time.monotonic()
        try:
            unauth = await client.post(endpoint, headers=base_headers, json=init_payload)
            ms = int((time.monotonic() - t1) * 1000)
            if unauth.status_code == 401:
                results.append(CheckResult("server.mcp_auth_gate", "PASS", "Unauthenticated /mcp rejected with HTTP 401", ms))
            else:
                results.append(CheckResult("server.mcp_auth_gate", "FAIL", f"Expected 401 without token, got HTTP {unauth.status_code}", ms))
        except Exception as exc:
            results.append(CheckResult("server.mcp_auth_gate", "FAIL", f"Request failed: {exc}"))
            return results

        if not api_key:
            results.append(CheckResult("server.mcp_protocol", "WARN", "MCP_API_KEY not provided; skipped authenticated /mcp checks"))
            return results

        auth_headers = {**base_headers, "Authorization": f"Bearer {api_key}"}

        # 3. initialize + tools/list + get_mcp_server_status
        t2 = time.monotonic()
        try:
            init_resp = await client.post(endpoint, headers=auth_headers, json=init_payload)
            if init_resp.status_code != 200:
                results.append(CheckResult("server.mcp_initialize", "FAIL", f"HTTP {init_resp.status_code}: {init_resp.text[:160]}"))
                return results
            server_name = init_resp.json().get("result", {}).get("serverInfo", {}).get("name")
            results.append(CheckResult("server.mcp_initialize", "PASS", f"Initialized server={server_name}", int((time.monotonic() - t2) * 1000)))

            t3 = time.monotonic()
            list_resp = await client.post(
                endpoint,
                headers=auth_headers,
                json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            )
            if list_resp.status_code != 200:
                results.append(CheckResult("server.mcp_tools_list", "FAIL", f"HTTP {list_resp.status_code}"))
                return results
            listed = [t["name"] for t in list_resp.json().get("result", {}).get("tools", [])]
            if health_data.get("mcp_read_only"):
                leaked = [n for n in listed if TOOL_POLICIES.get(n) and TOOL_POLICIES[n].effect != "read"]
                if leaked:
                    results.append(CheckResult("server.mcp_tools_list", "FAIL", f"Read-only mode leaked write tools: {leaked[:5]}"))
                else:
                    results.append(CheckResult("server.mcp_tools_list", "PASS", f"{len(listed)} read-only tools exposed (0 write tools)", int((time.monotonic() - t3) * 1000)))
            else:
                results.append(CheckResult("server.mcp_tools_list", "PASS", f"{len(listed)} tools exposed", int((time.monotonic() - t3) * 1000)))

            t4 = time.monotonic()
            status_resp = await client.post(
                endpoint,
                headers=auth_headers,
                json={"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "get_mcp_server_status", "arguments": {}}},
            )
            body = status_resp.json().get("result", {})
            if status_resp.status_code == 200 and not body.get("isError"):
                results.append(CheckResult("server.mcp_status_call", "PASS", "get_mcp_server_status succeeded", int((time.monotonic() - t4) * 1000)))
            else:
                results.append(CheckResult("server.mcp_status_call", "FAIL", f"HTTP {status_resp.status_code}, isError={body.get('isError')}"))
        except Exception as exc:
            results.append(CheckResult("server.mcp_protocol", "FAIL", f"MCP protocol probe failed: {exc}"))

    return results


async def run_checks(*, config_only: bool = False, mcp_url: str = "", api_key: str = "") -> list[CheckResult]:
    results = _check_config()
    if not config_only:
        results.extend(await _check_camstar_live())
    if mcp_url:
        results.extend(await _check_mcp_server(mcp_url, api_key or config.MCP_API_KEY))
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Read-only deployment verifier for CamstarModelingMCP.")
    parser.add_argument("--config-only", action="store_true", help="Only validate local configuration and tool registry (no MES network requests).")
    parser.add_argument("--mcp-url", default="", help="Optional running server origin to verify /health and /mcp (e.g. http://127.0.0.1:8030).")
    parser.add_argument("--api-key", default="", help="Optional Bearer token override for --mcp-url (defaults to MCP_API_KEY from .env).")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Emit machine-readable JSON output.")
    args = parser.parse_args(argv)

    results = asyncio.run(run_checks(config_only=args.config_only, mcp_url=args.mcp_url, api_key=args.api_key))
    passed = sum(1 for r in results if r.status == "PASS")
    warned = sum(1 for r in results if r.status == "WARN")
    failed = sum(1 for r in results if r.status == "FAIL")

    if args.as_json:
        print(json.dumps({"passed": passed, "warned": warned, "failed": failed, "checks": [asdict(r) for r in results]}, ensure_ascii=False, indent=2))
    else:
        print("CamstarModelingMCP Deployment Verification (Read-Only)")
        print("=" * 60)
        for item in results:
            ms_str = f" ({item.duration_ms}ms)" if item.duration_ms else ""
            print(f"[{item.status:4s}] {item.name:28s} {item.detail}{ms_str}")
        print("-" * 60)
        print(f"Summary: {passed} PASS, {warned} WARN, {failed} FAIL")

    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
