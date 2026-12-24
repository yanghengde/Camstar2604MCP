"""Sanitized JSONL audit trail for external MCP Streamable HTTP tool calls."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import threading
from typing import Any

from config import ENABLE_MCP_AUDIT_LOG, MCP_AUDIT_LOG_PATH
from core.mcp_auth import current_identity
from core.tool_catalog import TOOL_POLICIES

logger = logging.getLogger("camstar-mcp.audit")

_LOCK = threading.Lock()
_SENSITIVE_FRAGMENTS = (
    "password",
    "passwd",
    "secret",
    "token",
    "credential",
    "authorization",
    "api_key",
    "apikey",
    "signature",
    "private_key",
    "passphrase",
)
_MAX_STRING = 500
_MAX_ITEMS = 50
_MAX_DEPTH = 6


def _is_sensitive_key(key: str) -> bool:
    lowered = key.lower()
    return any(fragment in lowered for fragment in _SENSITIVE_FRAGMENTS)


def sanitize_value(value: Any, *, depth: int = 0) -> Any:
    """Recursively redact secrets and bound sizes for audit logging."""
    if depth >= _MAX_DEPTH:
        return "<truncated-depth>"
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        if len(value) > _MAX_STRING:
            return value[:_MAX_STRING] + f"...<truncated:{len(value)}>"
        return value
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for idx, (k, v) in enumerate(value.items()):
            if idx >= _MAX_ITEMS:
                cleaned["__truncated_keys__"] = len(value) - _MAX_ITEMS
                break
            key_str = str(k)
            if _is_sensitive_key(key_str):
                cleaned[key_str] = "<redacted>"
            else:
                cleaned[key_str] = sanitize_value(v, depth=depth + 1)
        return cleaned
    if isinstance(value, (list, tuple, set)):
        seq = list(value)
        items = [sanitize_value(item, depth=depth + 1) for item in seq[:_MAX_ITEMS]]
        if len(seq) > _MAX_ITEMS:
            items.append(f"<truncated:{len(seq) - _MAX_ITEMS}>")
        return items
    text = str(value)
    return text[:_MAX_STRING] + f"...<truncated:{len(text)}>" if len(text) > _MAX_STRING else text


def record_mcp_audit(
    *,
    tool: str,
    args: dict[str, Any] | None,
    profile: str | None,
    read_only: bool,
    status: str,
    is_error: bool,
    duration_ms: int,
    error: str | None = None,
) -> None:
    """Append one sanitized JSONL audit record for an external MCP tools/call."""
    if not ENABLE_MCP_AUDIT_LOG or not MCP_AUDIT_LOG_PATH:
        return
    policy = TOOL_POLICIES.get(tool)
    identity = current_identity.get()
    entry = {
        "ts_utc": datetime.now(timezone.utc).isoformat(),
        "auth_mode": identity.auth_mode if identity else None,
        "client_id": identity.client_id if identity else None,
        "camstar_user": identity.camstar_user if identity else None,
        "profile": profile,
        "read_only": read_only,
        "tool": tool,
        "group": policy.group if policy else None,
        "effect": policy.effect if policy else "unknown",
        "args": sanitize_value(args or {}),
        "status": status,
        "is_error": bool(is_error),
        "duration_ms": max(0, int(duration_ms)),
        "error": sanitize_value(error) if error else None,
    }
    line = json.dumps(entry, ensure_ascii=False, separators=(",", ":")) + "\n"
    try:
        path = Path(MCP_AUDIT_LOG_PATH)
        with _LOCK:
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(line)
                fh.flush()
    except OSError as exc:
        logger.warning("Failed to write MCP audit log to %s: %s", MCP_AUDIT_LOG_PATH, exc)
