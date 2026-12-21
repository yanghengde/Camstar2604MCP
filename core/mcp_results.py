"""Standard HTTP output projection. Never dispatch, retry or follow a nextLink here."""
import json
import math
import re

from fastmcp.exceptions import ValidationError
from fastmcp.tools.base import ToolResult

from core.detail_contract import pending, read_state
from core.tool_catalog import TOOL_POLICIES
from core.mcp_coordination import continuation
from core.user_errors import diagnostic_text


def _object(**properties):
    return {"type": "object", "properties": properties, "required": list(properties)}


_BOOLEAN = {"type": ["boolean", "null"]}
_TEXT = {"type": "string"}
_COUNT = {"type": ["integer", "null"], "minimum": 0}
_PAGE = _object(offset=_COUNT, limit=_COUNT, returned=_COUNT, total=_COUNT, has_more=_BOOLEAN,
                next={"type": ["object", "null"], "description": "保留筛选条件，替换分页参数。null 表示无可靠续页参数。"})
_CONTRACT = _object(
    status={"enum": ["ok", "partial", "error", "unknown"]},
    data={"description": "原始业务结果，JSON 已解析。"},
    complete=_BOOLEAN, pages={"type": "object", "additionalProperties": _PAGE},
    error={"anyOf": [{"type": "null"}, _object(code=_TEXT, message=_TEXT)]},
    retryable={"type": "boolean", "description": "仅明确的暂时性只读失败可为 true。"},
    next_action=_TEXT,
)


_CONTRACT["properties"]["coverage"] = {"type": "object", "description": "当前查询范围和取数状态，未知完整性不得当作全量。"}


def output_schema(original):
    schema = original or {"type": "object"}
    return {**schema, "properties": {**schema.get("properties", {}), "mcp": _CONTRACT},
            "required": [*schema.get("required", []), "mcp"]}


def _count(*values):
    return next((v for v in values if type(v) is int and v >= 0), None)


def _finite(text):
    number = float(text)
    if not math.isfinite(number):
        raise ValueError("Non-finite JSON number")
    return number


def _page(page, args, fields, rows=None, offset_key="offset"):
    start = _count(page.get("start_row"), args.get("start_row"))
    offset = _count(page.get("offset"), start - 1 if start else None, args.get(offset_key),
                    args.get("skip"), args.get("choice_offset"), 0)
    limit = _count(page.get("limit"), page.get("requested_limit"), args.get("limit"), args.get("top"),
                   fields.get("limit", {}).get("default"))
    if rows is None:
        rows = page.get("rows")
    returned = _count(page.get("returned_count"), len(rows) if isinstance(rows, list) else None)
    total = _count(page.get("@odata.count"), page.get("odata.count"), page.get("total_count"),
                   page.get("server_total_count"), page.get("total"))
    if page.get("server_total_known") is True:
        total = _count(total, page.get("available_count"))
    more = page.get("has_more")
    more = more if type(more) is bool else None
    link = page.get("@odata.nextLink") or page.get("odata.nextLink")
    nxt = None
    for cursor in ("before_header_id", "after_delegation_id"):
        value = page.get("next_" + cursor)
        if cursor in fields and type(value) in (str, int) and value and value != args.get(cursor):
            nxt = {cursor: value}
            break
    position = _count(page.get("next_offset"), page.get("next_local_offset"))
    supports_offset = bool({offset_key, "skip", "start_row", "choice_offset"} & fields.keys())
    if position is not None and position > offset and supports_offset:
        nxt = {offset_key: position}
    if link or nxt:
        more = True
    elif more is None and total is not None and returned is not None:
        more = offset + returned < total
    elif more is None and page.get("next_offset", 0) is None and page.get("server_total_known") is True:
        more = False
    # An opaque server token is never equivalent to incrementing $skip.
    if not link and not nxt and more is not False and supports_offset:
        candidate = _count(page.get("next_start_row_to_try"))
        if candidate and candidate > offset + 1:
            nxt = {offset_key: candidate - 1}
        elif more and returned and "next_local_offset" not in page:
            nxt = {offset_key: offset + returned}
    return dict(offset=offset, limit=limit, returned=returned, total=total, has_more=more, next=nxt)


def _pages(obj, args, fields):
    data = obj["data"] if isinstance(obj.get("data"), dict) else {}
    if "container_offset" in fields and "sample_offset" in fields:
        return {key: _page(obj[key], args, fields, offset_key=param)
                for key, param in (("containers", "container_offset"), ("samples", "sample_offset"))
                if isinstance(obj.get(key), dict)}
    selection = obj.get("selection")
    if "candidate_offset" in fields and isinstance(selection, dict) and "next_offset" in selection:
        return {"selection": _page(selection, args, fields, selection.get("candidates"), "candidate_offset")}
    pages = obj.get("pages")
    if isinstance(pages, dict) and pages:
        result = {key: _page(p, args, fields, data.get(key, obj.get(key)))
                  for key, p in pages.items() if isinstance(p, dict)}
        history = result.get("Histories", {})
        if history.get("next") and "history_source" in fields:
            history["next"]["history_source"] = ("mainline" if obj.get("history_scope") == "direct_container_only"
                                                  else "inquiry")
        return result
    if isinstance(obj.get("sections"), dict) and "section" in fields:
        result = {}
        for key, section in obj["sections"].items():
            if isinstance(section, dict) and "has_more" in section:
                result[key] = _page(section, args, fields)
                if result[key]["next"]:
                    result[key]["next"]["section"] = key
        if result:
            return result
    rows = next((obj[k] for k in ("value", "rows", "items", "records", "results", "data")
                 if isinstance(obj.get(k), list)), None)
    if "start_row" in fields and rows is None:
        rows = data.get("Histories")
    for key in ("page", "pagination"):
        if isinstance(obj.get(key), dict):
            return {"default": _page(obj[key], args, fields, rows)}
    if (rows is not None or {"next_offset", "has_more", "next_before_header_id",
                             "next_after_delegation_id", "@odata.nextLink"} & obj.keys()):
        return {"default": _page(obj, args, fields, rows)}
    return {}


def _failure(text, obj, read, kind):
    # Use transport evidence only. A timeout mentioned in a business field is not evidence.
    http = re.match(r"^(?:❌\s*)?HTTP\s+(\d{3})\b", text)
    status = int(http[1]) if http else None
    if not read and (kind in ("exception", "timeout") or status in (408, 500, 502, 503, 504)
                     or text.startswith(("❌ Request failed", "❌ Request timed out"))
                     or obj.get("submitted") is True or obj.get("writes_executed") is True
                     or obj.get("submission_attempted") is True):
        return "OUTCOME_UNKNOWN", "核对原目标、计划及事务记录，禁止重发或切换入口重试。", False
    if kind == "invalid" or obj.get("stage") == "plan_validation":
        return "INVALID_ARGUMENT", "请按 inputSchema 核对必填项、参数类型及互斥条件。", False
    if status in (401, 403) or obj.get("error_code") in ("authentication_required", "permission_denied"):
        return "ACCESS_DENIED", "核对登录会话与目标权限。", False
    if status == 404:
        return "NOT_FOUND", "核对对象实例 ID、版本和查询范围。", False
    if status == 409:
        return "CONFLICT", "回读最新状态，核对版本和并发变更。", False
    if read and (status in (408, 429, 502, 503, 504) or text.startswith("❌ Request timed out") or kind == "timeout"):
        return "TRANSIENT_READ", "等待后可重试原只读请求一次，持续失败请检查服务。", True
    if status in (400, 422):
        return "INVALID_ARGUMENT", "核对参数、对象引用和业务校验条件。", False
    return ("TOOL_ERROR" if kind else "BUSINESS_ERROR",
            "核对原始错误、输入和业务前置条件。" if read else "先回读目标与事务记录，核实执行状态，不要自动重发。", False)


def project(name, raw, args, fields, kind=None):
    """Preserve native text and fields, including FastMCP's wrapped string result."""
    original = raw.structured_content or {}
    text = next((c.text for c in raw.content if c.type == "text"), "")
    data = original.get("result", original or text)
    trimmed = text.startswith("⚠")
    if isinstance(data, str):
        try:
            data = json.loads(data.split("\n\n", 1)[-1] if trimmed else data,
                              parse_constant=_finite, parse_float=_finite)
        except (ValueError, RecursionError):
            pass
    obj = data if isinstance(data, dict) else {}
    policy = TOOL_POLICIES.get(name)
    read = bool(policy and policy.effect == "read")
    uncertain = (obj.get("submission_state") in ("unknown", "in_flight")
                 or (obj.get("state") in ("unknown", "in_flight") and ("plan_id" in obj or not read))
                 or (not read and (obj.get("status") in ("unknown", "in_flight") or not text.strip()))
                 or (obj.get("submitted") is True and obj.get("transaction_verified") is False))
    failed = bool(raw.is_error or obj.get("error") or obj.get("ErrorCode") not in (None, "", 0, "0")
                  or obj.get("error_code") not in (None, "", 0, "0") or obj.get("ok") is False
                  or obj.get("success") is False or obj.get("status") in ("error", "failed")
                  or text.startswith(("❌", "Error:", "HTTP 4", "HTTP 5")))
    complete = obj.get("complete") if type(obj.get("complete")) is bool else None
    pages = _pages(obj, args, fields)
    if ((read and pending(obj)) or trimmed or obj.get("truncated") is True or obj.get("requested_sections_complete") is False
            or obj.get("page_complete") is False or any(p["has_more"] or p["next"] for p in pages.values())):
        complete = False
    retryable = False
    error = None
    action = ""
    if failed or uncertain:
        evidence = obj.get("error") if isinstance(obj.get("error"), str) else text
        code, action, retryable = _failure(evidence, obj, read and not uncertain, "exception" if uncertain else kind)
        if retryable and (obj.get("retry_allowed") is False or obj.get("retryable") is False):
            retryable, action = False, "原工具禁止重试，请核对原始结果和服务状态。"
        status = "unknown" if code == "OUTCOME_UNKNOWN" else "error"
        message = str(obj.get("error") or obj.get("message") or (text if not obj else code))
        if code == "OUTCOME_UNKNOWN" and not obj.get("error"):
            extra = obj.get("readback_error") or obj.get("mes_response")
            if isinstance(extra, str) and extra.strip():
                flat = " ".join(part.strip() for part in extra.splitlines() if part.strip())
                message = f"未确认事务最终结果。{flat}"
            else:
                message = "未确认事务最终结果。"
        elif code == "TRANSIENT_READ":
            message = "只读服务暂不可用、限流或超时。"
        error = {"code": code, "message": diagnostic_text(message.split("\n", 1)[0])[:300]}
        complete = False
    elif complete is False:
        status = "partial"
        action = ("按 pages 中的 next 替换分页参数，保留筛选和来源。" if any(p["next"] for p in pages.values())
                  else "结果不完整，请检查原始说明、缩小范围或核对来源。")
    else:
        status = "ok"
    action = continuation(name, obj, pages, status, error, action)
    contract = dict(status=status, data=data, complete=complete, pages=pages, error=error,
                    retryable=retryable, next_action=action)
    if read:
        contract["coverage"] = {"scope": "current_response", "result": read_state(data, failed, complete),
                                "verified_complete": complete is True}
    # Saved read plans consume validation reports as normal protocol results.
    report = name == "execute_camstar_read_plan" and obj.get("stage") == "plan_validation"
    return ToolResult(content=raw.content, structured_content={**original, "mcp": contract},
                      meta=raw.meta, is_error=raw.is_error or ((failed or uncertain) and not report))


def exception_result(name, exc, args, fields):
    from core.mcp_inputs import InputError
    if isinstance(exc, InputError):
        kind, message = "invalid", diagnostic_text(exc)
    elif isinstance(exc, ValidationError):
        kind, message = "invalid", "参数校验失败，请核对工具定义。"
        from pydantic import ValidationError as ArgumentError
        if isinstance(exc.__cause__, ArgumentError):
            errs = exc.__cause__.errors(include_input=False)
            invalid = {str(e["loc"][0]) for e in errs if e["loc"] and e["loc"][0] in fields}
            extra = {
                str(e["loc"][0]) for e in errs
                if e["loc"] and e.get("type") in ("extra_forbidden", "unexpected_keyword_argument")
                and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", str(e["loc"][0]))
            }
            missing = {
                str(e["loc"][0]) for e in errs
                if e["loc"] and e.get("type") == "missing" and e["loc"][0] in fields
            }
            literals = []
            for e in errs:
                if e["loc"] and e["loc"][0] in fields and e.get("type") == "literal_error":
                    exp = str((e.get("ctx") or {}).get("expected") or "").strip()
                    if exp and len(exp) <= 160:
                        literals.append(f"{e['loc'][0]} 可选值：{exp}")
            if missing:
                message += "缺少必填参数：" + "、".join(sorted(missing)) + "。"
            if invalid - missing:
                message += "请检查 " + "、".join(sorted(invalid - missing)) + "。"
            if literals:
                message += "；".join(sorted(set(literals))) + "。"
            if extra:
                allowed = "、".join(sorted(str(k) for k in fields)[:16])
                message += f"不支持的参数：{'、'.join(sorted(extra))}。" + (f"可用参数：{allowed}。" if allowed else "")
    elif isinstance(exc, TimeoutError) or isinstance(exc.__cause__, TimeoutError):
        kind, message = "timeout", "调用超时。"
    else:
        kind, message = "exception", "调用异常，请核对服务状态。"
    return project(name, ToolResult(content=message, structured_content={"result": message},
                                    is_error=True), args, fields, kind)
