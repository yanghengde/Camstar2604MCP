"""Bounded, field-preserving read views backed by verified OData navigation."""
import json
from typing import Literal
from urllib.parse import quote

from core.http_client import request
from tools import mcp

SpecView = Literal[
    "summary", "full", "scheduling", "overrides", "rules", "wip_messages", "documents",
    "transactions", "labels", "signatures", "timers",
]
ProductView = Literal["summary", "attributes"]
OperationView = Literal[
    "summary", "full", "disallowed_transactions", "scheduling", "wip_messages", "documents",
]
MfgOrderView = Literal["summary", "materials", "attributes", "executed_tasks"]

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
    "Products": {"summary": [], "attributes": ["Attributes"]},
    "Operations": {
        "summary": [],
        "full": ["SchedulingDetail", "DisallowedTxns", "WIPMsgDefMgr", "AttachDocumentDetails", "ChangeHistory"],
        "disallowed_transactions": ["DisallowedTxns"],
        "scheduling": ["SchedulingDetail"],
        "wip_messages": ["WIPMsgDefMgr"],
        "documents": ["AttachDocumentDetails", "ChangeHistory"],
    },
    "MfgOrders": {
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
    if not key.strip() or not 1 <= limit <= 200 or offset < 0 or view not in VIEWS[entity]:
        return "Error: provide InstanceID, valid view, offset>=0 and limit=1..200."
    fields = VIEWS[entity][view]
    params = {"$expand": ",".join(fields)} if fields else None
    path = f"/api/{entity}/{quote(key.strip(), safe='')}"
    raw = await request("GET", path, params=params, response_formatter=raw_json)
    # Camstar OData drops root scalar/ref fields on multi-property $expand (e.g. Specs).
    # Merge the plain root object so callers always get full attributes alongside sub-tables.
    if len(fields) > 1:
        try:
            parsed = json.loads(raw)
        except (TypeError, ValueError):
            parsed = None
        if isinstance(parsed, dict) and "Name" not in parsed and not parsed.get("error") and not parsed.get("ErrorCode"):
            root_raw = await request("GET", path, params=None, response_formatter=raw_json)
            try:
                root_parsed = json.loads(root_raw)
            except (TypeError, ValueError):
                root_parsed = None
            if isinstance(root_parsed, dict) and not root_parsed.get("error") and not root_parsed.get("ErrorCode"):
                raw = raw_json({**root_parsed, **parsed})
    return read_envelope(raw, f"{entity}/{key}:{view}", offset, limit, fields)


@mcp.tool
async def get_spec_details(key: str, view: SpecView = "summary", offset: int = 0, limit: int = 50) -> str:
    """Read Spec attributes and expanded sub-tables. view=full returns main attributes plus SchedulingDetail, BillOfProcessAssignments, TxnMap, WIPMsgDefMgr and ChangeHistory in one call; summary returns main attributes/refs; scheduling/overrides/rules/wip_messages/documents/transactions/labels/signatures/timers expand targeted sub-tables. key=InstanceID. Check complete/pages."""
    return await _details("Specs", key, view, offset, limit)


@mcp.tool
async def get_product_details(key: str, view: ProductView = "summary", offset: int = 0, limit: int = 50) -> str:
    """Read Product actual Workflow/BOM/BillOfProcess refs or Attributes. key=InstanceID. Follow returned Workflow via list_workflows and list_workflow_steps, never infer it from names."""
    return await _details("Products", key, view, offset, limit)


@mcp.tool
async def get_operation_details(key: str, view: OperationView = "summary", offset: int = 0, limit: int = 50) -> str:
    """Read Operation WorkCenter/DispatchRule/reason-group refs and expanded sub-tables. view=full returns main attributes plus SchedulingDetail, DisallowedTxns, WIPMsgDefMgr, AttachDocumentDetails and ChangeHistory; summary/scheduling/disallowed_transactions/wip_messages/documents expand targeted sections. key=InstanceID."""
    return await _details("Operations", key, view, offset, limit)


@mcp.tool
async def get_mfgorder_details(key: str, view: MfgOrderView = "summary", offset: int = 0, limit: int = 50) -> str:
    """Read MfgOrder actual Product/Qty/OrderStatus refs, materials, attributes or executed tasks. key=InstanceID. This is modeling configuration, not proof of completed production quantity."""
    return await _details("MfgOrders", key, view, offset, limit)
