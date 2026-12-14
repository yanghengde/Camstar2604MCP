"""Avoid repeating an identical failed read within the same user request."""
import json
import time
from core.tool_catalog import TOOL_POLICIES
from core.user_errors import tool_diagnostic


AUTO_READBACK_MAP = {
    "update_mfgorder": "get_mfgorder_details",
    "update_spec": "get_spec",
    "update_workflow": "get_workflow",
    "update_operation": "get_operation",
    "update_product": "get_product",
    "update_mfgline": "get_mfgline",
    "update_producttype": "get_producttype",
}


def _is_failed_tool_result(result: object) -> bool:
    text = str(result or "")
    lower = text.casefold()
    if text.startswith(("❌", "Error")) or "timed out" in lower or "request failed" in lower:
        return True
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict) and (parsed.get("error") or parsed.get("ErrorCode")):
            return True
    except (ValueError, TypeError):
        pass
    return False


async def maybe_auto_readback(func_name: str, func_args: dict, result: object, lookup) -> tuple[str, str | None, float]:
    """Automatically read back the updated Modeling instance to save an extra LLM round-trip."""
    raw = str(result)
    readback_name = AUTO_READBACK_MAP.get(func_name)
    if not readback_name or not isinstance(func_args, dict):
        return raw, None, 0.0
    key = func_args.get("key")
    if not isinstance(key, str) or not key.strip() or _is_failed_tool_result(raw):
        return raw, None, 0.0
    readback_fn = lookup(readback_name)
    orig_fn = lookup(func_name)
    if readback_fn is None or readback_fn is orig_fn:
        return raw, None, 0.0
    started = time.perf_counter()
    try:
        readback_raw = await readback_fn(key=key)
        elapsed = time.perf_counter() - started
        return f"{raw}\n\n[自动回读核验结果 ({readback_name}, key={key})]:\n{readback_raw}", readback_name, elapsed
    except Exception as exc:
        elapsed = time.perf_counter() - started
        return f"{raw}\n\n[自动回读核验失败 ({readback_name}, key={key})]: {exc}", readback_name, elapsed


def previous_failed_read(messages, name, arguments):
    policy = TOOL_POLICIES.get(name)
    if policy is None or policy.effect != 'read':
        return None
    start = max((i for i, m in enumerate(messages) if m.get('role') == 'user'), default=0)
    calls = {}
    for message in messages[start:]:
        for call in message.get('tool_calls', []) if message.get('role') == 'assistant' else []:
            function = call.get('function') or {}
            try:
                calls[call['id']] = (function.get('name'), json.loads(function.get('arguments') or '{}'))
            except (ValueError, TypeError, KeyError):
                continue
        if (message.get('role') == 'tool'
                and calls.get(message.get('tool_call_id')) == (name, arguments)):
            diagnostic = tool_diagnostic(message.get('content'))
            if diagnostic:
                return diagnostic
    return None
