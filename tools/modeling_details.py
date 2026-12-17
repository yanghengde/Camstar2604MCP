"""Bounded, field-preserving read views backed by verified OData navigation."""
import json
from typing import Literal
from urllib.parse import quote

from core.http_client import BoundSessionChanged, request
from tools import mcp

RelationView = Literal["related", "deep"]
SpecView = Literal[RelationView,
    "summary", "full", "scheduling", "overrides", "rules", "wip_messages", "documents",
    "transactions", "labels", "signatures", "timers",
]
ProductView = Literal[RelationView,"summary", "full", "attributes"]
OperationView = Literal[RelationView,
    "summary", "full", "disallowed_transactions", "scheduling", "wip_messages", "documents",
]
MfgOrderView = Literal[RelationView,"summary", "full", "materials", "attributes", "executed_tasks"]

VIEWS = {
    "Specs": {
        "summary": [],
        "full": ["SchedulingDetail", "BillOfProcessAssignments", "TxnMap", "WIPMsgDefMgr", "ChangeHistory"],
        "scheduling": ["SchedulingDetail"],
        "overrides": ["BillOfProcessAssignments"],
        "rules": ["BPSpecBizRuleTxnMap", "ContainerAutoHoldReqTxnMap", "AssociateActionTxnMap"],
        "wip_messages": ["WIPMsgDefMgr"],
        "documents": ["AttachDocumentDetails", "Params", "TDATxnMap", "TDAList"],
        "transactions": ["TxnMap"],
        "labels": ["LabelTxnMap"],
        "signatures": ["ESigTxnMap"],
        "timers": ["StartTimerTxnMap", "EndTimerTxnMap"],
    },
    "Products": {"summary": [], "full": ["Attributes"], "attributes": ["Attributes"]},
    "Operations": {
        "summary": [],
        "full": ["SchedulingDetail", "DisallowedTxns", "WIPMsgDefMgr", "AttachDocumentDetails", "ChangeHistory", "TDAList"],
        "disallowed_transactions": ["DisallowedTxns"],
        "scheduling": ["SchedulingDetail"],
        "wip_messages": ["WIPMsgDefMgr"],
        "documents": ["AttachDocumentDetails", "ChangeHistory"],
    },
    "MfgOrders": {
        "full": ["MaterialList", "Attributes", "MfgOrderExecutedTask", "MfgOrderExecutedTaskList"],
        "summary": [], "materials": ["MaterialList"], "attributes": ["Attributes"],
        "executed_tasks": ["MfgOrderExecutedTask", "MfgOrderExecutedTaskList"],
    },
}


def raw_json(data) -> str:
    return json.dumps(data, ensure_ascii=False)


def _compact(data):
    """Omit nulls, but retain empty arrays and all actual references/fields."""
    if isinstance(data, dict):
        return {k: _compact(v) for k, v in data.items() if v is not None}
    if isinstance(data, list):
        return [_compact(v) for v in data]
    return data


def _has_next_link(data):
    if isinstance(data, dict):
        return any(("nextlink" in k.lower() and bool(v)) or _has_next_link(v) for k, v in data.items())
    if isinstance(data, list):
        return any(_has_next_link(v) for v in data)
    return False


def read_envelope(raw: str, source: str, offset: int = 0, limit: int = 50,
                  page_fields: list[str] | None = None) -> str:
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return raw
    if not isinstance(data, dict):
        return raw_json({"error": "Unexpected non-object response", "source": source})
    if data.get("error") or data.get("ErrorCode"):
        return raw_json({"source": source, "error": data})
    has_next_link = _has_next_link(data)
    complete = not has_next_link
    warnings = ["服务端仍有后续页，当前响应不是全量数据。"] if has_next_link else []
    pages = {}
    missing = []
    for key in page_fields or []:
        key = next((k for k in data if k.casefold() == key.casefold()), key)
        values = data.get(key)
        if values is None:
            missing.append(key)
            complete = False
        if isinstance(values, list):
            data[key] = values[offset:offset + limit]
            pages[key] = {"available_count": len(values), "offset": offset,
                          "pagination": "local", "server_total_known": not has_next_link,
                          "returned_count": len(data[key]),
                          "next_offset": offset + limit if offset + limit < len(values) else None}
            complete = complete and offset == 0 and len(values) <= limit
            if offset > 0 or len(values) > limit:
                warnings.append(f"{key} 仅返回本地分页片段；available_count 是本次服务端响应中的条数。")
            if offset >= len(values) and offset > 0:
                warnings.append(f"{key} 的 offset 超出本次响应范围，空页不代表没有数据。")
    if missing:
        warnings.append("请求字段未返回或为 null，不能据此判断业务上未配置。")
    result = {"source": source, "complete": complete, "pages": pages, "missing_fields": missing,
              "warnings": warnings,
              "data": _compact(data),
              "note": "省略 null 字段；未返回/null 不等于业务上未配置。分页 complete=false 时不得宣称全量。"}
    if page_fields and any(f.casefold() == "schedulingdetail" for f in page_fields):
        raw_sched = next((v for k, v in data.items() if k.casefold() == "schedulingdetail"), None)
        if isinstance(raw_sched, dict):
            from tools.workflow_steps import _scheduling_fields
            result["scheduling_summary"] = _scheduling_fields(raw_sched)
    encoded = raw_json(result)
    if len(encoded) > 80000:
        return raw_json({"source": source, "complete": False,
                         "error": "结果过大，未裁剪字段或伪装成完整结果。请减少 limit 或选择更具体的详情分组。"})
    return encoded


async def read_object(entity: str, key: str, view: str, offset: int, limit: int, raw_request) -> str:
    """Preserve the original key path and response formatter for key-only clients."""
    if view == "raw":
        if offset != 0 or limit != 50:
            return "Error: select a detail view before specifying pagination."
        return await raw_request("GET", f"/api/{entity}/{key}")
    return await _details(entity, key, view, offset, limit)


async def _details(entity: str, key: str, view: str, offset: int, limit: int) -> str:
    if view in ("related", "deep"):
        from tools.detail_views import model_view
        return await model_view(entity, key, view, offset, limit)
    if not key.strip() or not 1 <= limit <= 200 or offset < 0 or view not in VIEWS[entity]:
        return "Error: provide InstanceID, valid view, offset>=0 and limit=1..200."
    fields = VIEWS[entity][view]
    path = f"/api/{entity}/{quote(key.strip(), safe='')}"
    source = f"{entity}/{key}:{view}"
    if view != "full":
        params = {"$expand": ",".join(fields)} if fields else None
        raw = await request("GET", path, params=params, response_formatter=raw_json)
        # Preserve root fallback for existing multi-field focused views.
        if len(fields) > 1:
            try:
                part = json.loads(raw)
                if isinstance(part, dict) and not any(k in part for k in ("Name", "error", "ErrorCode")):
                    base = json.loads(await request("GET", path, params=None, response_formatter=raw_json))
                    if isinstance(base, dict) and not base.get("error") and not base.get("ErrorCode"):
                        raw = raw_json({**base, **part})
            except (ValueError, TypeError):
                pass
        return read_envelope(raw, source, offset, limit, fields)

    # $expand can retain Name but omit most root fields. Always read the root independently.
    raw = await request("GET", path, params=None, response_formatter=raw_json)
    try:
        root = json.loads(raw)
    except (ValueError, TypeError):
        return raw_json({"source": source, "complete": False, "error": str(raw)[:500]})
    if not isinstance(root, dict) or not root or root.get("error") or root.get("ErrorCode"):
        return raw_json({"source": source, "complete": False, "error": root or "未取得主对象"})
    root_id = root.get("InstanceID") or root.get("InstanceId")
    if root_id and str(root_id).casefold() != key.strip().casefold():
        return raw_json({"source": source, "complete": False, "error": "返回对象与请求的实例 ID 不一致"})

    merged = dict(root)
    states, failures = {}, []
    groups = [fields]
    if entity == "Specs":
        groups.append([f for view_name in ("rules", "documents", "labels", "signatures", "timers")
                       for f in VIEWS[entity][view_name]])
    for group in groups:
        try:
            response = await request("GET", path, params={"$expand": ",".join(group)}, response_formatter=raw_json)
            expanded = json.loads(response)
        except BoundSessionChanged:
            raise
        except (ValueError, TypeError, OSError):
            expanded = None
        if not isinstance(expanded, dict) or expanded.get("error") or expanded.get("ErrorCode"):
            failures.append("展开读取失败：" + ", ".join(group))
            states.update(dict.fromkeys(group, "failed"))
            continue
        group_id = expanded.get("InstanceID") or expanded.get("InstanceId")
        if (group_id and str(group_id).casefold() != key.strip().casefold()) or any(
            root.get(k) is not None and expanded.get(k) is not None and root[k] != expanded[k]
            for k in ("Name", "Revision")
        ):
            failures.append("展开对象身份与主对象不一致，已丢弃该组数据")
            states.update(dict.fromkeys(group, "identity_mismatch"))
            continue
        for k, value in expanded.items():
            if k not in merged or merged[k] is None or "nextlink" in k.lower():
                merged[k] = value
        for field in group:
            actual = next((k for k in expanded if k.casefold() == field.casefold()), None)
            if actual is None:
                states[field] = "not_returned"
                continue
            value = expanded[actual]
            if actual != field:
                merged.pop(actual, None)
            merged[field] = value
            states[field] = "null" if value is None else "empty" if value == [] else "returned"

    requested = list(states)
    result = json.loads(read_envelope(raw_json(merged), source, offset, limit, requested))
    if "error" in result:
        return raw_json(result)
    for field, page in result["pages"].items():
        if page["next_offset"] is not None or offset:
            if states.get(field) == "returned":
                states[field] = "partial"
    result["coverage"] = {"scope": "root_and_requested_sections", "sections": states,
                          "root_null_fields": [k for k, v in root.items() if v is None and k not in requested and merged.get(k) is None]}
    if failures or any(v in ("not_returned", "failed", "identity_mismatch") for v in states.values()):
        result["complete"] = False
        result["warnings"].extend(failures)
    if entity == "Specs" and "ES_SNEntryDefaultMode" in result["coverage"]["root_null_fields"]:
        result["warnings"].append("序列号录入默认模式接口返回 null；Portal 可能显示默认值，不能据此判为未配置。")
    result["note"] = "complete 仅针对本次主对象及已请求分组。null 为空值，not_returned 为未返回，empty 为空列表，failed 为读取失败。未查询关联对象不能推断其配置。"
    return raw_json(result)


@mcp.tool
async def get_spec_details(key: str, view: SpecView = "summary", offset: int = 0, limit: int = 50) -> str:
    """Read Spec attributes and expanded sub-tables. view=full returns main attributes plus SchedulingDetail, BillOfProcessAssignments, TxnMap, WIPMsgDefMgr, ChangeHistory, rules, attachments, labels, signatures and timers; summary returns main attributes/refs; scheduling/overrides/rules/wip_messages/documents/transactions/labels/signatures/timers expand targeted sub-tables. key=InstanceID. Check complete/pages."""
    return await _details("Specs", key, view, offset, limit)


@mcp.tool
async def get_product_details(key: str, view: ProductView = "summary", offset: int = 0, limit: int = 50) -> str:
    """Read Product actual Workflow/BOM/BillOfProcess refs or Attributes. key=InstanceID. Follow returned Workflow via list_workflows and list_workflow_steps, never infer it from names."""
    return await _details("Products", key, view, offset, limit)


@mcp.tool
async def get_operation_details(key: str, view: OperationView = "summary", offset: int = 0, limit: int = 50) -> str:
    """Read Operation WorkCenter/DispatchRule/reason-group refs and expanded sub-tables. view=full returns main attributes plus SchedulingDetail, DisallowedTxns, WIPMsgDefMgr, AttachDocumentDetails, TDAList and ChangeHistory; summary/scheduling/disallowed_transactions/wip_messages/documents expand targeted sections. key=InstanceID."""
    return await _details("Operations", key, view, offset, limit)


@mcp.tool
async def get_mfgorder_details(key: str, view: MfgOrderView = "summary", offset: int = 0, limit: int = 50) -> str:
    """Read MfgOrder actual Product/Qty/OrderStatus refs, materials, attributes or executed tasks. key=InstanceID. This is modeling configuration, not proof of completed production quantity."""
    return await _details("MfgOrders", key, view, offset, limit)
