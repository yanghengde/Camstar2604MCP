"""Security helpers for the external MCP Streamable HTTP transport."""

from __future__ import annotations

import hmac
import json
from typing import Any, Awaitable, Callable

from core.mcp_directory import directory_profile, http_profile, http_read_only


class BearerTokenMiddleware:
    """Small ASGI middleware that protects every request to the mounted MCP app.

    A pure ASGI implementation is used so streaming responses are not buffered.
    """

    def __init__(self, app: Any, token: str, profile: str = "standard", read_only: bool = False):
        self.app = app
        self.profile = directory_profile(profile)
        self.read_only = bool(read_only)
        self._expected = f"Bearer {token}".encode("utf-8")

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
        supplied = headers.get(b"authorization", b"")
        if not hmac.compare_digest(supplied, self._expected):
            body = json.dumps(
                {"error": "MCP endpoint requires a valid Bearer token."},
                ensure_ascii=False,
            ).encode("utf-8")
            await send(
                {
                    "type": "http.response.start",
                    "status": 401,
                    "headers": [
                        (b"content-type", b"application/json; charset=utf-8"),
                        (b"content-length", str(len(body)).encode("ascii")),
                        (b"www-authenticate", b"Bearer"),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": body})
            return

        token = http_profile.set(self.profile)
        ro_token = http_read_only.set(self.read_only)
        try:
            await self.app(scope, receive, send)
        finally:
            http_read_only.reset(ro_token)
            http_profile.reset(token)
