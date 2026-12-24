"""High-performance, multi-mode per-request authentication for external MCP clients.

Supports 5 authentication patterns with O(1) in-memory hot paths and zero extra
network round-trips per request:
1. Primary `MCP_API_KEY` (`service_account`, 100% backward compatible)
2. Multi-client / multi-role JSON registry (`MCP_CLIENTS_FILE`, mtime-cached)
3. `ManufacturingAgents` `user_credential` mode (`Authorization: Bearer <pwd_or_camstar_token>`
   + `X-Acting-User: <username>`)
4. Dual-header gateway mode (`Authorization: Bearer <MCP_API_KEY|client_key>` +
   `X-Camstar-Auth` or `X-Camstar-Username`/`X-Camstar-Password`)
5. `ManufacturingAgents` `sso_passthrough` OIDC JWT verification with in-memory cached JWKS

Never logs secrets, passwords, JWTs, or Camstar tokens.
"""

from __future__ import annotations

import base64
from contextvars import ContextVar
from dataclasses import dataclass
import hashlib
import hmac
import json
import logging
import os
from pathlib import Path
import threading
from typing import Any

from core.auth import generate_camstar_auth_token

logger = logging.getLogger("camstar-mcp.auth")


def _normalize_profile(profile: str) -> str:
    from core.mcp_directory import directory_profile

    return directory_profile(profile)


class MCPAuthError(ValueError):
    """Authentication or authorization rejection at the MCP transport boundary."""

    def __init__(self, message: str, *, status_code: int = 401):
        super().__init__(message)
        self.status_code = status_code


@dataclass(frozen=True)
class RequestIdentity:
    """Per-request authenticated identity bound via ContextVar."""

    auth_mode: str  # service_account | client_registry | user_credential | dual_header | oidc_jwt
    client_id: str
    profile: str
    read_only: bool
    camstar_user: str = ""
    camstar_token: str = ""
    allow_default_camstar_fallback: bool = True


# None means an internal Web UI / local Python call outside external /mcp HTTP.
current_identity: ContextVar[RequestIdentity | None] = ContextVar("mcp_request_identity", default=None)


def parse_camstar_base64_token(raw: str) -> tuple[str, str] | None:
    """If `raw` is a valid Camstar Base64 JSON credential token, return (username, clean_token)."""
    token = (raw or "").strip()
    if not token or len(token) < 16 or len(token) > 4096:
        return None
    if token.lower().startswith("bearer "):
        token = token[7:].strip()
    # Camstar Base64 JSON always starts with '{' -> base64 starts with 'ey'
    if not token.startswith("ey"):
        return None
    # Distinguish from 3-segment JWT (which has two dots)
    if token.count(".") == 2:
        return None
    try:
        padded = token + "=" * (-len(token) % 4)
        decoded = base64.b64decode(padded.encode("ascii"), validate=True)
        payload = json.loads(decoded.decode("utf-8"))
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None
    username = payload.get("username") or payload.get("Username")
    pwd = payload.get("Password") or payload.get("password")
    if not isinstance(username, str) or not username.strip():
        return None
    if not isinstance(pwd, dict) or not isinstance(pwd.get("value"), str) or not pwd.get("value"):
        return None
    return username.strip(), token


def _resolve_secret(entry: dict[str, Any], key: str, env_key: str) -> str:
    direct = str(entry.get(key) or "").strip()
    if direct:
        return direct
    env_name = str(entry.get(env_key) or "").strip()
    return os.getenv(env_name, "").strip() if env_name else ""


@dataclass(frozen=True)
class _ClientRecord:
    client_id: str
    api_key_bytes: bytes
    profile: str
    read_only: bool
    camstar_user: str
    camstar_token: str
    allow_default_fallback: bool


@dataclass(frozen=True)
class _MappedUserRecord:
    username: str
    profile: str
    read_only: bool
    camstar_user: str
    camstar_token: str


class ClientRegistryCache:
    """Lock-protected, mtime-cached O(1) lookup table loaded from MCP_CLIENTS_FILE."""

    def __init__(self, path: str, *, default_profile: str, default_read_only: bool):
        self._path = (path or "").strip()
        self._default_profile = _normalize_profile(default_profile)
        self._default_read_only = bool(default_read_only)
        self._lock = threading.Lock()
        self._stat_sig: tuple[int, int] | None = None
        self._clients_by_hash: dict[str, list[_ClientRecord]] = {}
        self._users_by_name: dict[str, _MappedUserRecord] = {}
        if self._path:
            self._reload_if_changed()

    def _reload_if_changed(self) -> None:
        if not self._path:
            return
        file_path = Path(self._path)
        try:
            st = file_path.stat()
        except OSError as exc:
            logger.warning("MCP_CLIENTS_FILE unreadable (%s): %s", self._path, exc)
            return
        sig = (st.st_mtime_ns, st.st_size)
        with self._lock:
            if self._stat_sig == sig:
                return
        try:
            data = json.loads(file_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            logger.error("Failed to parse MCP_CLIENTS_FILE %s: %s", self._path, exc)
            return
        if not isinstance(data, dict):
            logger.error("MCP_CLIENTS_FILE %s must be a JSON object.", self._path)
            return

        by_hash: dict[str, list[_ClientRecord]] = {}
        for idx, item in enumerate(data.get("clients") or ()):
            if not isinstance(item, dict) or item.get("enabled", True) is False:
                continue
            api_key = _resolve_secret(item, "api_key", "api_key_env")
            if not api_key:
                continue
            client_id = str(item.get("id") or f"client-{idx}").strip()
            profile = _normalize_profile(str(item.get("profile") or self._default_profile))
            # Global read-only gate cannot be relaxed by a per-client record.
            read_only = self._default_read_only or bool(item.get("read_only", False))
            c_user, c_token = _build_camstar_binding(item)
            allow_fallback = bool(item.get("allow_default_camstar_fallback", not bool(c_token)))
            rec = _ClientRecord(
                client_id=client_id,
                api_key_bytes=api_key.encode("utf-8"),
                profile=profile,
                read_only=read_only,
                camstar_user=c_user,
                camstar_token=c_token,
                allow_default_fallback=allow_fallback,
            )
            digest = hashlib.sha256(rec.api_key_bytes).hexdigest()
            by_hash.setdefault(digest, []).append(rec)

        users_map: dict[str, _MappedUserRecord] = {}
        raw_users = data.get("users") or {}
        if isinstance(raw_users, dict):
            for uname, item in raw_users.items():
                if not isinstance(item, dict) or item.get("enabled", True) is False:
                    continue
                profile = _normalize_profile(str(item.get("profile") or self._default_profile))
                read_only = self._default_read_only or bool(item.get("read_only", False))
                c_user, c_token = _build_camstar_binding(item, default_username=str(uname).strip())
                if not c_token:
                    continue
                users_map[str(uname).strip().lower()] = _MappedUserRecord(
                    username=str(uname).strip(),
                    profile=profile,
                    read_only=read_only,
                    camstar_user=c_user,
                    camstar_token=c_token,
                )

        with self._lock:
            self._clients_by_hash = by_hash
            self._users_by_name = users_map
            self._stat_sig = sig

    def match_client(self, bearer_token: str) -> _ClientRecord | None:
        if not self._path or not bearer_token:
            return None
        self._reload_if_changed()
        raw_bytes = bearer_token.encode("utf-8")
        digest = hashlib.sha256(raw_bytes).hexdigest()
        with self._lock:
            candidates = self._clients_by_hash.get(digest, ())
        for rec in candidates:
            if hmac.compare_digest(raw_bytes, rec.api_key_bytes):
                return rec
        return None

    def match_mapped_user(self, username: str) -> _MappedUserRecord | None:
        if not self._path or not username:
            return None
        self._reload_if_changed()
        with self._lock:
            return self._users_by_name.get(username.strip().lower())


def _build_camstar_binding(entry: dict[str, Any], *, default_username: str = "") -> tuple[str, str]:
    direct_token = _resolve_secret(entry, "camstar_token", "camstar_token_env")
    if direct_token:
        parsed = parse_camstar_base64_token(direct_token)
        if parsed:
            return parsed[0], parsed[1]
        return str(entry.get("camstar_username") or default_username).strip(), direct_token
    c_user = str(entry.get("camstar_username") or "").strip()
    c_pass = _resolve_secret(entry, "camstar_password", "camstar_password_env")
    if c_user and c_pass:
        return c_user, generate_camstar_auth_token(c_user, c_pass)
    return c_user or default_username, ""


class OIDCVerifier:
    """In-memory cached JWKS verifier for OIDC/SSO passthrough tokens."""

    def __init__(
        self,
        *,
        jwks_url: str,
        issuer: str = "",
        audience: str = "",
        username_claim: str = "preferred_username",
        cache_seconds: int = 600,
    ):
        self.jwks_url = (jwks_url or "").strip()
        self.issuer = (issuer or "").strip()
        self.audience = (audience or "").strip()
        self.username_claim = (username_claim or "preferred_username").strip()
        self.cache_seconds = max(30, int(cache_seconds))
        self._jwk_client: Any = None
        self._lock = threading.Lock()

    @property
    def enabled(self) -> bool:
        return bool(self.jwks_url)

    def _get_jwk_client(self):
        if self._jwk_client is None:
            with self._lock:
                if self._jwk_client is None:
                    import jwt

                    self._jwk_client = jwt.PyJWKClient(
                        self.jwks_url,
                        cache_keys=True,
                        cache_jwk_set=True,
                        lifespan=self.cache_seconds,
                    )
        return self._jwk_client

    def verify(self, token: str) -> tuple[str, dict[str, Any]]:
        import jwt

        signing_key = self._get_jwk_client().get_signing_key_from_jwt(token)
        options = {
            "verify_signature": True,
            "verify_exp": True,
            "verify_aud": bool(self.audience),
            "verify_iss": bool(self.issuer),
        }
        kwargs: dict[str, Any] = {
            "algorithms": ["RS256", "RS384", "RS512", "ES256", "ES384", "ES512", "PS256"],
            "options": options,
        }
        if self.audience:
            kwargs["audience"] = self.audience
        if self.issuer:
            kwargs["issuer"] = self.issuer
        claims = jwt.decode(token, signing_key.key, **kwargs)
        username = (
            claims.get(self.username_claim)
            or claims.get("preferred_username")
            or claims.get("upn")
            or claims.get("email")
            or claims.get("sub")
            or ""
        )
        return str(username).strip(), claims


def _extract_dual_header_camstar(headers: dict[bytes, bytes]) -> tuple[str, str] | None:
    """Extract optional per-request Camstar override headers from a trusted platform."""
    raw_auth = headers.get(b"x-camstar-auth", b"").decode("utf-8", errors="ignore").strip()
    if raw_auth:
        parsed = parse_camstar_base64_token(raw_auth)
        if parsed:
            return parsed
        raise MCPAuthError("X-Camstar-Auth 头格式无效，需为合法的 Camstar Base64 凭证令牌。", status_code=401)

    c_user = (
        headers.get(b"x-camstar-username", b"").decode("utf-8", errors="ignore").strip()
        or headers.get(b"x-acting-user", b"").decode("utf-8", errors="ignore").strip()
    )
    c_pass = headers.get(b"x-camstar-password", b"").decode("utf-8", errors="ignore").strip()
    if c_pass:
        if not c_user:
            raise MCPAuthError("传入 X-Camstar-Password 时必须同时提供 X-Camstar-Username 或 X-Acting-User。", status_code=401)
        return c_user, generate_camstar_auth_token(c_user, c_pass)
    return None


class MCPAuthenticator:
    """Unified, O(1) fast-path authenticator for external `/mcp` HTTP requests."""

    def __init__(
        self,
        *,
        primary_api_key: str = "",
        default_profile: str = "standard",
        default_read_only: bool = False,
        clients_file: str = "",
        allow_user_credential_auth: bool = False,
        allow_camstar_header_override: bool = True,
        oidc_jwks_url: str = "",
        oidc_issuer: str = "",
        oidc_audience: str = "",
        oidc_username_claim: str = "preferred_username",
        oidc_camstar_mode: str = "passthrough",
        oidc_jwks_cache_seconds: int = 600,
    ):
        self.default_profile = _normalize_profile(default_profile)
        self.default_read_only = bool(default_read_only)
        self._primary_key_bytes = primary_api_key.encode("utf-8") if primary_api_key else b""
        self.allow_user_credential_auth = bool(allow_user_credential_auth)
        self.allow_camstar_header_override = bool(allow_camstar_header_override)
        self.oidc_camstar_mode = (oidc_camstar_mode or "passthrough").strip().lower()
        self.registry = ClientRegistryCache(
            clients_file,
            default_profile=self.default_profile,
            default_read_only=self.default_read_only,
        )
        self.oidc = OIDCVerifier(
            jwks_url=oidc_jwks_url,
            issuer=oidc_issuer,
            audience=oidc_audience,
            username_claim=oidc_username_claim,
            cache_seconds=oidc_jwks_cache_seconds,
        )

    def authenticate(self, headers: dict[bytes, bytes]) -> RequestIdentity:
        """Resolve HTTP headers into an immutable RequestIdentity or raise MCPAuthError."""
        auth_raw = headers.get(b"authorization", b"").decode("utf-8", errors="ignore").strip()
        if not auth_raw:
            raise MCPAuthError("MCP endpoint requires a valid Bearer token.", status_code=401)

        if auth_raw.lower().startswith("bearer "):
            bearer = auth_raw[7:].strip()
        else:
            raise MCPAuthError("MCP endpoint requires a valid Bearer token.", status_code=401)
        if not bearer:
            raise MCPAuthError("MCP endpoint requires a valid Bearer token.", status_code=401)

        acting_user = headers.get(b"x-acting-user", b"").decode("utf-8", errors="ignore").strip()

        # 1. Primary MCP_API_KEY (service_account, or upgraded to dual_header when X-Camstar-* present)
        if self._primary_key_bytes and hmac.compare_digest(bearer.encode("utf-8"), self._primary_key_bytes):
            if self.allow_camstar_header_override:
                override = _extract_dual_header_camstar(headers)
                if override is not None:
                    c_user, c_token = override
                    return RequestIdentity(
                        auth_mode="dual_header",
                        client_id=f"platform:{c_user}",
                        profile=self.default_profile,
                        read_only=self.default_read_only,
                        camstar_user=c_user,
                        camstar_token=c_token,
                        allow_default_camstar_fallback=False,
                    )
            return RequestIdentity(
                auth_mode="service_account",
                client_id=f"default:{acting_user}" if acting_user else "default",
                profile=self.default_profile,
                read_only=self.default_read_only,
                camstar_user=acting_user,
                camstar_token="",
                allow_default_camstar_fallback=True,
            )

        # 2. Multi-client / multi-role JSON registry (MCP_CLIENTS_FILE)
        client_rec = self.registry.match_client(bearer)
        if client_rec is not None:
            if self.allow_camstar_header_override:
                override = _extract_dual_header_camstar(headers)
                if override is not None:
                    c_user, c_token = override
                    return RequestIdentity(
                        auth_mode="dual_header",
                        client_id=f"{client_rec.client_id}:{c_user}",
                        profile=client_rec.profile,
                        read_only=client_rec.read_only,
                        camstar_user=c_user,
                        camstar_token=c_token,
                        allow_default_camstar_fallback=False,
                    )
            return RequestIdentity(
                auth_mode="client_registry",
                client_id=client_rec.client_id,
                profile=client_rec.profile,
                read_only=client_rec.read_only,
                camstar_user=client_rec.camstar_user or acting_user,
                camstar_token=client_rec.camstar_token,
                allow_default_camstar_fallback=client_rec.allow_default_fallback,
            )

        # 3. OIDC / SSO JWT passthrough (ManufacturingAgents `sso_passthrough`)
        if self.oidc.enabled and bearer.count(".") == 2:
            try:
                username, _claims = self.oidc.verify(bearer)
            except Exception as exc:
                raise MCPAuthError(f"OIDC 令牌校验失败，请重新登录 SSO：{type(exc).__name__}", status_code=401) from exc
            if not username:
                raise MCPAuthError("OIDC 令牌缺少用户身份声明（username/sub）。", status_code=401)
            if self.oidc_camstar_mode == "mapped":
                mapped = self.registry.match_mapped_user(username)
                if mapped is None:
                    raise MCPAuthError(
                        f"SSO 用户「{username}」未在 MCP_CLIENTS_FILE 映射到 Camstar 账号，已拒绝访问。",
                        status_code=403,
                    )
                return RequestIdentity(
                    auth_mode="oidc_jwt",
                    client_id=f"oidc:{username}",
                    profile=mapped.profile,
                    read_only=mapped.read_only,
                    camstar_user=mapped.camstar_user,
                    camstar_token=mapped.camstar_token,
                    allow_default_camstar_fallback=False,
                )
            return RequestIdentity(
                auth_mode="oidc_jwt",
                client_id=f"oidc:{username}",
                profile=self.default_profile,
                read_only=self.default_read_only,
                camstar_user=username,
                camstar_token=bearer,
                allow_default_camstar_fallback=False,
            )

        # 4. ManufacturingAgents `user_credential` direct Camstar passthrough
        if self.allow_user_credential_auth:
            parsed_b64 = parse_camstar_base64_token(bearer)
            if parsed_b64 is not None:
                token_user, clean_token = parsed_b64
                if acting_user and acting_user.casefold() != token_user.casefold():
                    raise MCPAuthError("X-Acting-User 与 Camstar 凭证中的用户名不一致。", status_code=401)
                return RequestIdentity(
                    auth_mode="user_credential",
                    client_id=f"user:{token_user}",
                    profile=self.default_profile,
                    read_only=self.default_read_only,
                    camstar_user=token_user,
                    camstar_token=clean_token,
                    allow_default_camstar_fallback=False,
                )
            if acting_user:
                camstar_token = generate_camstar_auth_token(acting_user, bearer)
                return RequestIdentity(
                    auth_mode="user_credential",
                    client_id=f"user:{acting_user}",
                    profile=self.default_profile,
                    read_only=self.default_read_only,
                    camstar_user=acting_user,
                    camstar_token=camstar_token,
                    allow_default_camstar_fallback=False,
                )

        raise MCPAuthError("MCP endpoint requires a valid Bearer token.", status_code=401)
