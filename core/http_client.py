"""
通用 HTTP 客户端
==================
为所有 MCP 工具模块提供统一的 HTTP 请求能力。
"""

import logging
import asyncio
import http.cookiejar
import re
import ssl
import time
import httpx
from datetime import datetime, timezone
from uuid import uuid4
from contextvars import ContextVar

from config import (
    CAMSTAR_BASE_URL,
    CAMSTAR_CONNECTION_CA_FILE,
    CAMSTAR_METADATA_PASSWORD,
    CAMSTAR_METADATA_USERNAME,
    CAMSTAR_PASSWORD,
    CAMSTAR_QUERY_BASE_URL,
    CAMSTAR_SHOPFLOOR_BASE_URL,
    CAMSTAR_SWAGGER_METADATA_FALLBACK,
    CAMSTAR_TIMEOUT,
    CAMSTAR_TRUST_ENV,
    CAMSTAR_USERNAME,
    CAMSTAR_VERIFY_SSL,
    MAX_RESPONSE_LENGTH,
)
from core.auth import generate_camstar_auth_token
from core.mcp_auth import current_identity
from core.response import smart_query_response, smart_response

logger = logging.getLogger("camstar-mcp")


class _NullCookieJar(http.cookiejar.CookieJar):
    """Discard cookies so concurrent multi-user requests share TCP/TLS pools without session bleed."""

    def extract_cookies(self, response, request):
        return None

    def set_cookie(self, cookie):
        return None

    def add_cookie_header(self, request):
        return None


class CamstarAuthMissingError(ValueError):
    """Raised when an external per-user identity has no Camstar token and default fallback is disabled."""


_cached_token: str | None = None
_cached_metadata_token: str | None = None
_client: httpx.AsyncClient | None = None
_external_client: httpx.AsyncClient | None = None
_request_client=ContextVar('camstar_verified_request_client',default=None)
_SWAGGER_METADATA_PATH_RE = re.compile(r"^/swagger/(?:index\.html|[^/?#]+/swagger\.json)$")
_POOL_LIMITS = httpx.Limits(max_connections=100, max_keepalive_connections=40)


class BoundSessionChanged(ValueError):
    """A role approval cannot use an identity preview that rotates session cookies."""


def _default_auth_token() -> str | None:
    global _cached_token
    if _cached_token is None:
        _cached_token = generate_camstar_auth_token(CAMSTAR_USERNAME, CAMSTAR_PASSWORD)
    return _cached_token


def _metadata_auth_token() -> str | None:
    global _cached_metadata_token
    if CAMSTAR_METADATA_USERNAME and CAMSTAR_METADATA_PASSWORD:
        if _cached_metadata_token is None:
            _cached_metadata_token = generate_camstar_auth_token(
                CAMSTAR_METADATA_USERNAME, CAMSTAR_METADATA_PASSWORD
            )
        return _cached_metadata_token
    return _default_auth_token()


def get_headers() -> dict:
    """Build common request headers with per-request or default Bearer auth."""
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    identity = current_identity.get()
    if identity is not None:
        if identity.camstar_token:
            headers["Authorization"] = f"Bearer {identity.camstar_token}"
            return headers
        if not identity.allow_default_camstar_fallback:
            raise CamstarAuthMissingError(
                "当前外部调用身份未绑定 Camstar 凭据，且策略禁止回退到默认服务账号（HTTP 401）。"
            )
    try:
        token = _default_auth_token()
        if token:
            headers["Authorization"] = f"Bearer {token}"
    except Exception as e:
        logger.error(f"Failed to generate auth token: {e}")
    return headers


def _ssl_verify():
    """Resolve httpx TLS verification setting from config.

    When CAMSTAR_CONNECTION_CA_FILE is configured, build a strict SSLContext
    trusting that CA bundle. Otherwise use CAMSTAR_VERIFY_SSL.
    """
    if CAMSTAR_CONNECTION_CA_FILE:
        return ssl.create_default_context(cafile=CAMSTAR_CONNECTION_CA_FILE)
    return CAMSTAR_VERIFY_SSL


def get_client() -> httpx.AsyncClient:
    """Get or initialize the shared AsyncClient (cookie-free pool for external multi-user calls)."""
    global _client, _external_client
    bound=_request_client.get()
    if bound is not None:return bound
    if current_identity.get() is not None:
        if _external_client is None or _external_client.is_closed:
            _external_client = httpx.AsyncClient(
                timeout=CAMSTAR_TIMEOUT,
                verify=_ssl_verify(),
                trust_env=CAMSTAR_TRUST_ENV,
                cookies=_NullCookieJar(),
                limits=_POOL_LIMITS,
            )
        return _external_client
    if _client is None or _client.is_closed:
        _client = httpx.AsyncClient(
            timeout=CAMSTAR_TIMEOUT,
            verify=_ssl_verify(),
            trust_env=CAMSTAR_TRUST_ENV,
            limits=_POOL_LIMITS,
        )
    return _client


async def close_client():
    """Close shared AsyncClient connection pools."""
    global _client, _external_client
    if _client is not None and not _client.is_closed:
        await _client.aclose()
        logger.info("Shared HTTP client connection pool closed.")
    if _external_client is not None and not _external_client.is_closed:
        await _external_client.aclose()
        logger.info("External stateless HTTP client connection pool closed.")


def build_url(path: str, base_url: str = CAMSTAR_BASE_URL) -> str:
    """Construct full URL from a relative API path."""
    base = base_url.rstrip("/")
    return f"{base}{path}"


async def request(method: str, path: str, body: dict | None = None,
                  params: dict | None = None,
                  base_url: str = CAMSTAR_BASE_URL,
                  response_formatter=smart_response, retry_read_only: bool = False,
                  bound_headers: dict | None = None, require_stable_session: bool = False,
                  request_evidence: dict | None = None) -> str:
    """
    Central HTTP request dispatcher.
    Returns the response text after smart truncation, or an error message.
    """
    url = build_url(path, base_url=base_url)
    # Internal session pinning: the caller keeps this copy in memory only.
    # It is not an MCP parameter and must never be serialized into a plan/log.
    headers = get_headers() if bound_headers is None else dict(bound_headers)
    if request_evidence is not None:
        request_id = str(uuid4())
        headers = {**headers, 'X-Request-ID': request_id}
        request_evidence.clear()
        request_evidence.update(client_request_id=request_id, started_utc=datetime.now(timezone.utc).isoformat())

    logger.info("%s %s", method.upper(), url)

    try:
        client = get_client()
        # Never retry a mutation or an arbitrary Query event automatically.
        attempts = 2 if method.upper() == "GET" or retry_read_only else 1
        # Large maintenance Swagger documents can take over a minute to generate.
        options = {}
        if method.upper() == "GET" and re.fullmatch(r"/swagger/\w+Maint(?:Ex)?/swagger\.json", path):
            options["timeout"] = max(CAMSTAR_TIMEOUT, 150)
        deadline = time.monotonic() + options.get("timeout", CAMSTAR_TIMEOUT)
        for attempt in range(attempts):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise asyncio.TimeoutError()
            try:
                resp = await asyncio.wait_for(client.request(
                    method, url, headers=headers, json=body, params=params, **options), timeout=remaining)
                if resp.status_code not in {429, 502, 503, 504} or attempt + 1 == attempts:
                    break
            except (httpx.ConnectError, httpx.RemoteProtocolError):
                if attempt + 1 == attempts:
                    raise
            await asyncio.sleep(min(0.25, max(0, deadline - time.monotonic())))

        # Optional read-only Swagger metadata fallback for non-admin Camstar users.
        # Strictly limited to GET /swagger/.../(swagger.json|index.html); NEVER applies to /api/*.
        if (
            resp.status_code in (401, 403)
            and CAMSTAR_SWAGGER_METADATA_FALLBACK
            and bound_headers is None
            and method.upper() == "GET"
            and _SWAGGER_METADATA_PATH_RE.fullmatch(path)
            and current_identity.get() is not None
        ):
            meta_token = _metadata_auth_token()
            if meta_token and headers.get("Authorization") != f"Bearer {meta_token}":
                meta_headers = {**headers, "Authorization": f"Bearer {meta_token}"}
                remaining = max(1.0, deadline - time.monotonic())
                resp = await asyncio.wait_for(
                    client.request(method, url, headers=meta_headers, json=body, params=params, **options),
                    timeout=remaining,
                )

        if request_evidence is not None:
            request_evidence['http_status'] = resp.status_code
            for key in ('x-request-id', 'request-id', 'x-correlation-id'):
                value = resp.headers.get(key, '')
                if re.fullmatch(r'[a-fA-F0-9]{32}|[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}', value):
                    request_evidence.setdefault('response_ids', {})[key] = value
        if require_stable_session and resp.headers.get_list('set-cookie'):
            raise BoundSessionChanged('审批核验期间会话被建立或刷新，已停止准备且未提交；核实稳定会话后重新准备，不自动重试。')

        if resp.status_code >= 400:
            return (
                f"❌ HTTP {resp.status_code} Error\n"
                f"URL: {url}\n"
                f"Response: {resp.text[:2000]}"
            )

        # Some endpoints return empty 200
        if not resp.text.strip():
            return f"✅ {method.upper()} succeeded (HTTP {resp.status_code}, empty body)."

        try:
            data = resp.json()
        except Exception:
            return resp.text[:MAX_RESPONSE_LENGTH]

        return response_formatter(data)

    except BoundSessionChanged:
        raise
    except (httpx.TimeoutException, asyncio.TimeoutError):
        return f"❌ Request timed out after {CAMSTAR_TIMEOUT}s: {method.upper()} {url}"
    except Exception as exc:
        return f"❌ Request failed: {repr(exc)}"
    finally:
        if request_evidence is not None:
            request_evidence['finished_utc'] = datetime.now(timezone.utc).isoformat()


async def request_shopfloor(method: str, path: str, body: dict | None = None,
                            params: dict | None = None) -> str:
    """Send a request to the Camstar Shopfloor API."""
    return await request(
        method,
        path,
        body=body,
        params=params,
        base_url=CAMSTAR_SHOPFLOOR_BASE_URL,
    )


async def request_query(method: str, path: str, body: dict | None = None,
                        params: dict | None = None) -> str:
    """Send a request to the Camstar Query API."""
    return await request(
        method,
        path,
        body=body,
        params=params,
        base_url=CAMSTAR_QUERY_BASE_URL,
        response_formatter=smart_query_response,
    )

