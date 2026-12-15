"""Avoid repeating an identical failed read or querying hallucinated InstanceIDs."""
import json
import re
import time
from core.tool_catalog import TOOL_POLICIES
from core.user_errors import tool_diagnostic

_CAMSTAR_HEX_ID = re.compile(r'^000[0-9a-f]{13}$', re.I)
_ID_ARG_KEYS = ('key', 'instance_id', 'workflow_id', 'spec_id')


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


def unverified_instance_id(messages, name: str, arguments: dict) -> str | None:
    """Catch LLM-hallucinated 16-char hex InstanceIDs before sending HTTP 400 to Camstar."""
    policy = TOOL_POLICIES.get(name)
    if policy is None or policy.effect != 'read' or not isinstance(arguments, dict) or not messages:
        return None
    candidates = [
        (arg_name, val.strip())
        for arg_name in _ID_ARG_KEYS
        if isinstance((val := arguments.get(arg_name)), str) and _CAMSTAR_HEX_ID.fullmatch(val.strip())
    ]
    if not candidates:
        return None
    corpus = "\n".join(
        str(m.get("content") or "")
        for m in messages
        if m.get("role") in ("user", "tool", "assistant")
    ).casefold()
    for arg_name, hex_id in candidates:
        if hex_id.casefold() not in corpus:
            return (
                f"参数 {arg_name}='{hex_id}' 未出现在本对话任何前序查询结果或用户输入中（疑似十六进制 ID 抄写错误/臆造），"
                "已拦截未发往 MES。请严格复制前序工具实际返回的 InstanceID，或改用 execute_camstar_read_plan 批量筛选。"
            )
    return None
