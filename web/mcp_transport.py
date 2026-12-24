"""Security helpers for the external MCP Streamable HTTP transport."""

from __future__ import annotations

import json
from typing import Any, Awaitable, Callable

from core.mcp_auth import MCPAuthError, MCPAuthenticator, current_identity
from core.mcp_directory import directory_profile, http_profile, http_read_only


class BearerTokenMiddleware:
    """Small ASGI middleware that protects every request to the mounted MCP app.

    A pure ASGI implementation is used so streaming responses are not buffered.
    Supports multi-mode authentication via MCPAuthenticator while keeping the
    simple `(app, token, profile, read_only)` constructor backward-compatible.
    """

    def __init__(
        self,
        app: Any,
        token: str = "",
        profile: str = "standard",
        read_only: bool = False,
        *,
        authenticator: MCPAuthenticator | None = None,
    ):
        self.app = app
        self.profile = directory_profile(profile)
        self.read_only = bool(read_only)
        self.authenticator = authenticator or MCPAuthenticator(
            primary_api_key=token,
            default_profile=self.profile,
            default_read_only=self.read_only,
        )

    async def __call__(
        self,
        scope: dict[str, Any],
        receive: Callable[[], Awaitable[dict[str, Any]]],
        send: Callable[[dict[str, Any]], Awaitable[None]],
    ) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        headers = {key.lower(): value for key, value in scope.get("headers", [])}
        try:
            identity = self.authenticator.authenticate(headers)
        except MCPAuthError as exc:
            body = json.dumps(
                {"error": str(exc)},
                ensure_ascii=False,
            ).encode("utf-8")
            resp_headers = [
                (b"content-type", b"application/json; charset=utf-8"),
                (b"content-length", str(len(body)).encode("ascii")),
            ]
            if exc.status_code == 401:
                resp_headers.append((b"www-authenticate", b"Bearer"))
            await send(
                {
                    "type": "http.response.start",
                    "status": exc.status_code,
                    "headers": resp_headers,
                }
            )
            await send({"type": "http.response.body", "body": body})
            return

        profile_token = http_profile.set(identity.profile)
        ro_token = http_read_only.set(identity.read_only)
        id_token = current_identity.set(identity)
        try:
            await self.app(scope, receive, send)
        finally:
            current_identity.reset(id_token)
            http_read_only.reset(ro_token)
            http_profile.reset(profile_token)
