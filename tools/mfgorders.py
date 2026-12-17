"""
MfgOrder 实体 MCP 工具
=====================
Swagger: /api/MfgOrders
每个 API 端点均对应一个 @mcp.tool。
"""

import json
import re
from functools import lru_cache
from typing import Literal, Optional

from core.mcp_inputs import checked_extra
from tools import mcp, modeling_details
from core.http_client import request
from core.modeling_payload import _schema as _modeling_schema, build_update_payload
from core.tool_catalog import DISABLED_MODELING_PATCH_TOOLS


_REVISIONED_REF_KEYS = {
    "instanceid": "instanceId",
    "cdotypename": "cdoTypeName",
    "name": "name",
    "revision": "revision",
    "useror": "useROR",
}


def _merge_case_insensitive(payload: dict, extra: dict) -> None:
    """Merge top-level fields without creating OData case-only duplicates."""
    canonical_keys = {key.casefold(): key for key in payload}
    for key, value in extra.items():
        target_key = canonical_keys.get(key.casefold(), key)
        payload[target_key] = value
        canonical_keys[key.casefold()] = target_key


def _normalize_revisioned_ref(value: object) -> object:
    """Normalize a revisioned reference to the casing declared by Swagger."""
    if not isinstance(value, dict):
        return value

    normalized: dict = {}
    for key, item in value.items():
        target_key = _REVISIONED_REF_KEYS.get(key.casefold(), key)
        normalized[target_key] = item
    return normalized


def _merge_body_json(payload: dict, body_json: Optional[str]) -> Optional[str]:
    """Parse and merge an optional JSON object, returning an error if invalid."""
    if not body_json:
        return None

    try:
        extra = json.loads(body_json)
    except json.JSONDecodeError as exc:
        return f"❌ Invalid body_json: {exc}"

    if not isinstance(extra, dict):
        return "❌ Invalid body_json: expected a JSON object."

    _merge_case_insensitive(payload, checked_extra(payload, extra))
    if "product" in payload:
        payload["product"] = _normalize_revisioned_ref(payload["product"])
    return None


_ODATA_KEYWORDS = frozenset({
    "true", "false", "null", "and", "or", "not", "eq", "ne", "gt", "ge", "lt", "le", "in",
})
_COLLECTION_SHALLOW_NULL_FIELDS = frozenset({
    "qty", "qty2", "qtystarted", "qty2started",
    "orderstatus", "ordertype", "product", "beginproduct", "priority",
    "uom", "uom2", "mfgline", "reportingfactory",
    "plannedstartdate", "plannedstartdategmt",
    "plannedcompletiondate", "plannedcompletiondategmt",
    "releasedate", "releasedategmt",
    "productionstartdate", "productionstartdategmt",
    "productioncompletedategmt", "postproductioncompletedategmt",
    "billofprocess", "erpbom", "erproute", "containers",
})
_FILTER_COMP_RE = re.compile(
    r"\b([A-Za-z_][A-Za-z0-9_]*(?:/[A-Za-z_][A-Za-z0-9_]*)*)\s+(?:eq|ne|gt|ge|lt|le|in)\b",
    re.IGNORECASE,
)
_FILTER_FUNC_RE = re.compile(
    r"\b(?:contains|startswith|endswith|tolower|toupper|trim|length|indexof|substringof)\s*\(\s*"
    r"([A-Za-z_][A-Za-z0-9_]*(?:/[A-Za-z_][A-Za-z0-9_]*)*)",
    re.IGNORECASE,
)
_QUOTED_STRING_RE = re.compile(r"'(?:''|[^'])*'")


@lru_cache(maxsize=1)
def _mfgorder_odata_schema() -> tuple[dict[str, str], frozenset[str]]:
    """Return (casefolded_name -> schema_name, expandable_casefolded_names) for MfgOrderEntity."""
    schema, _ = _modeling_schema("MfgOrders")
    props = schema.get("properties", {})
    valid: dict[str, str] = {}
    expandable: set[str] = set()
    for name, prop_schema in props.items():
        if name.casefold().endswith("-expanded"):
            continue
        key = name.casefold()
        valid[key] = name
        if isinstance(prop_schema, dict):
            items = prop_schema.get("items")
            if "$ref" in prop_schema or (
                prop_schema.get("type") == "array" and isinstance(items, dict) and "$ref" in items
            ):
                expandable.add(key)
    return valid, frozenset(expandable)


def _split_top_level_csv(expr: str) -> list[str]:
    parts: list[str] = []
    depth = 0
    start = 0
    for idx, ch in enumerate(expr):
        if ch == "(":
            depth += 1
        elif ch == ")" and depth > 0:
            depth -= 1
        elif ch == "," and depth == 0:
            parts.append(expr[start:idx].strip())
            start = idx + 1
    tail = expr[start:].strip()
    if tail:
        parts.append(tail)
    return [part for part in parts if part]


def _extract_odata_fields(
    filter_expr: Optional[str],
    select: Optional[str],
    expand: Optional[str],
    orderby: Optional[str],
) -> dict[str, list[str]]:
    extracted: dict[str, list[str]] = {
        "select": [],
        "orderby": [],
        "expand": [],
        "filter_expr": [],
    }
    if select:
        for item in _split_top_level_csv(select):
            if item == "*":
                continue
            root = item.split("/", 1)[0].strip()
            if root:
                extracted["select"].append(root)
    if orderby:
        for item in _split_top_level_csv(orderby):
            token = item.split(None, 1)[0].strip()
            root = token.split("/", 1)[0].strip()
            if root:
                extracted["orderby"].append(root)
    if expand:
        for item in _split_top_level_csv(expand):
            head = item.split("(", 1)[0].strip()
            root = head.split("/", 1)[0].strip()
            if root:
                extracted["expand"].append(root)
    if filter_expr:
        cleaned = _QUOTED_STRING_RE.sub("''", filter_expr)
        seen: set[str] = set()
        for pattern in (_FILTER_COMP_RE, _FILTER_FUNC_RE):
            for match in pattern.finditer(cleaned):
                root = match.group(1).split("/", 1)[0].strip()
                low = root.casefold()
                if root and low not in _ODATA_KEYWORDS and low not in seen:
                    seen.add(low)
                    extracted["filter_expr"].append(root)
    return extracted


def _validate_mfgorder_odata_params(
    filter_expr: Optional[str],
    select: Optional[str],
    expand: Optional[str],
    orderby: Optional[str],
) -> tuple[Optional[str], dict[str, list[str]]]:
    """Reject unknown MfgOrderEntity OData properties locally before calling MES."""
    valid_props, expandable_props = _mfgorder_odata_schema()
    extracted = _extract_odata_fields(filter_expr, select, expand, orderby)

    invalid_by_param: list[str] = []
    for param_name in ("select", "orderby", "filter_expr", "expand"):
        unknown = [f for f in extracted[param_name] if f.casefold() not in valid_props]
        if unknown:
            invalid_by_param.append(f"{param_name}: {', '.join(unknown)}")

    if invalid_by_param:
        return (
            "❌ Invalid MfgOrderEntity OData property ("
            + "; ".join(invalid_by_param)
            + "). MfgOrderEntity uses Qty/QtyStarted (not Quantity/PlannedQty), OrderStatus (not Status), "
            "and has no Workflow/ProductRevision properties. "
            "Note: GET /api/MfgOrders only reliably populates summary fields (InstanceID, Name, Description, IsFrozen) "
            "and returns null for Qty/OrderStatus/Product/dates in collection queries. "
            "For filtering or sorting orders by Qty/dates, use execute_camstar_read_plan(dataset='orders'); "
            "for a single order's full fields, use get_mfgorder(key=InstanceID, view='summary').",
            extracted,
        )

    non_expandable = [f for f in extracted["expand"] if f.casefold() not in expandable_props]
    if non_expandable:
        return (
            f"❌ Invalid MfgOrderEntity $expand property: {', '.join(non_expandable)}. "
            "Only navigation subentity lists (e.g. MaterialList, Attributes, MfgOrderExecutedTask, "
            "MfgOrderExecutedTaskList) can be expanded; Containers is a string list, not expandable. "
            "Use get_mfgorder(key=InstanceID, view=...) for order details or "
            "execute_camstar_read_plan(dataset='containers') for linked containers.",
            extracted,
        )

    return None, extracted


def _annotate_shallow_collection_result(raw: str, extracted: dict[str, list[str]]) -> str:
    """Append a factual warning if collection GET returned empty/all-null for detail-only fields."""
    filter_detail = [f for f in extracted["filter_expr"] if f.casefold() in _COLLECTION_SHALLOW_NULL_FIELDS]
    select_or_order_detail = [
        f for f in (*extracted["select"], *extracted["orderby"])
        if f.casefold() in _COLLECTION_SHALLOW_NULL_FIELDS
    ]
    if not filter_detail and not select_or_order_detail:
        return raw
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return raw
    if not isinstance(parsed, dict) or not isinstance(parsed.get("value"), list):
        return raw
    rows = parsed["value"]
    note_needed = False
    if filter_detail and len(rows) == 0:
        note_needed = True
    elif select_or_order_detail and rows:
        target_lows = {f.casefold() for f in select_or_order_detail}
        for target in target_lows:
            if all(
                isinstance(r, dict) and next((v for k, v in r.items() if k.casefold() == target), None) is None
                for r in rows
            ):
                note_needed = True
                break
    if not note_needed:
        return raw
    return (
        raw
        + "\n\n⚠️ 注意：GET /api/MfgOrders 集合接口通常不填充 Qty、OrderStatus、Product、日期等明细字段"
        "（返回空列表或 null 不代表业务上无匹配工单）。"
        "按数量/日期批量筛选或排序请改用 execute_camstar_read_plan（dataset='orders'），"
        "查询单个工单明细请用 get_mfgorder(key=InstanceID, view='summary')。"
    )


@mcp.tool
async def list_mfgorders(
    filter_expr: Optional[str] = None,
    top: Optional[int] = None,
    skip: Optional[int] = None,
    select: Optional[str] = None,
    expand: Optional[str] = None,
    orderby: Optional[str] = None,
) -> str:
    """
    List MfgOrders with optional OData querying.
    GET /api/MfgOrders

    IMPORTANT — Collection endpoint limitations & real MfgOrderEntity fields:
      - Reliable summary fields on collection GET: InstanceID, Name, Description, IsFrozen.
      - Detail fields (Qty, QtyStarted, OrderStatus, Product, PlannedStartDate, PlannedCompletionDate, etc.)
        typically return null on GET /api/MfgOrders collection queries, so filtering/sorting by Qty/OrderStatus/dates
        here returns empty or null results.
      - MfgOrderEntity has NO Quantity, PlannedQty, Status, Workflow, or ProductRevision properties,
        and Containers cannot be $expanded.
      - To filter/sort orders in bulk by Qty or dates, use execute_camstar_read_plan (dataset='orders').
      - Use get_mfgorder(key=InstanceID, view='summary') for Qty/Product/OrderStatus, view='materials' for material lines or view='executed_tasks' for task records.

    Optional OData Parameters:
      - filter_expr: example "Name eq 'MO-00123'" or "contains(Name,'MO-')"
      - top: limit number of results
      - skip: skip number of results
      - select: comma-separated MfgOrderEntity fields, e.g. "InstanceID,Name,Description,IsFrozen"
      - expand: expandable navigation lists only (e.g. MaterialList, Attributes)
      - orderby: order sequence, e.g., "Name desc"

    Returns an array of MfgOrderEntity objects. Large responses are automatically trimmed.
    """
    validation_error, extracted = _validate_mfgorder_odata_params(
        filter_expr=filter_expr,
        select=select,
        expand=expand,
        orderby=orderby,
    )
    if validation_error:
        return validation_error

    params = {}
    if filter_expr: params["$filter"] = filter_expr
    if top is not None: params["$top"] = top
    if skip is not None: params["$skip"] = skip
    if select: params["$select"] = select
    if expand: params["$expand"] = expand
    if orderby: params["$orderby"] = orderby

    raw = await request("GET", "/api/MfgOrders", params=params or None)
    return _annotate_shallow_collection_result(raw, extracted)


@mcp.tool
async def get_mfgorder(
    key: str, view: Literal["raw", modeling_details.MfgOrderView] = "raw",
    offset: int = 0, limit: int = 50,
) -> str:
    """查询单个生产订单。使用 InstanceID，返回 Product、Qty 和 OrderStatus。执行任务记录不能证明完工数量。
    省略 view 或 raw 沿用原始根对象返回。summary 返回非空主属性及引用，materials 用料、attributes 属性、executed_tasks 已执行任务，full 合并主属性和以上三组明细。full 的 coverage 区分空列表、空值和未读取分组，检查 complete 与 pages。
    非 raw 视图返回 data、complete、pages、missing_fields、warnings。关联列表本地分页从 offset=0 开始，limit=1..200。
    complete=false 时不可视为全量，缺失或 null 不代表未配置。
    """
    return await modeling_details.read_object("MfgOrders", key, view, offset, limit, request)


@mcp.tool
async def get_mfgorder_by_odata_key(key: str) -> str:
    """
    Get a single MfgOrder using OData key syntax.
    GET /api/MfgOrders({key})
    Example key: 'MO-00123'
    Returns the full MfgOrderEntity object.
    """
    return await request("GET", f"/api/MfgOrders({key})")


@mcp.tool
async def create_mfgorder(
    name: str,
    product_name: str,
    product_revision: str,
    qty: float,
    description: Optional[str] = None,
    order_status_name: Optional[str] = None,
    order_type_name: Optional[str] = None,
    priority_name: Optional[str] = None,
    planned_start_date: Optional[str] = None,
    planned_completion_date: Optional[str] = None,
    release_date: Optional[str] = None,
    uom_name: Optional[str] = None,
    mfg_line_name: Optional[str] = None,
    reporting_factory_name: Optional[str] = None,
    body_json: Optional[str] = None,
) -> str:
    """
    Create a new MfgOrder.
    POST /api/MfgOrders

    Required fields: name, product_name, product_revision, qty.
    Optional: description, orderStatus, orderType, priority, dates,
    UOM, mfgLine, reportingFactory, and any additional fields via body_json
    (a JSON string merged into the payload).
    """
    payload: dict = {
        "name": name,
        "product": {"name": product_name, "revision": product_revision},
        "qty": qty,
    }
    if description is not None:
        payload["description"] = description
    if order_status_name is not None:
        payload["orderStatus"] = {"name": order_status_name}
    if order_type_name is not None:
        payload["orderType"] = {"name": order_type_name}
    if priority_name is not None:
        payload["priority"] = {"name": priority_name}
    if planned_start_date is not None:
        payload["plannedStartDate"] = planned_start_date
    if planned_completion_date is not None:
        payload["plannedCompletionDate"] = planned_completion_date
    if release_date is not None:
        payload["releaseDate"] = release_date
    if uom_name is not None:
        payload["uom"] = {"name": uom_name}
    if mfg_line_name is not None:
        payload["mfgLine"] = {"name": mfg_line_name}
    if reporting_factory_name is not None:
        payload["reportingFactory"] = {"name": reporting_factory_name}

    merge_error = _merge_body_json(payload, body_json)
    if merge_error:
        return merge_error

    return await request("POST", "/api/MfgOrders", body=payload)


@mcp.tool
async def update_mfgorder(
    key: str,
    name: Optional[str] = None,
    product_name: Optional[str] = None,
    product_revision: Optional[str] = None,
    qty: Optional[float] = None,
    description: Optional[str] = None,
    order_status_name: Optional[str] = None,
    order_type_name: Optional[str] = None,
    priority_name: Optional[str] = None,
    planned_start_date: Optional[str] = None,
    planned_completion_date: Optional[str] = None,
    release_date: Optional[str] = None,
    uom_name: Optional[str] = None,
    mfg_line_name: Optional[str] = None,
    reporting_factory_name: Optional[str] = None,
    body_json: Optional[str] = None,
    pre_production_procedure: dict | None = None,
    post_production_procedure: dict | None = None,
) -> str:
    """Update explicit fields of an existing MfgOrders object using JSON PUT.
    Provide key and at least one change. Prefer the InstanceID returned by a read tool.
    Omitted fields are preserved. Supply only user-requested changes; do not
    echo a GET snapshot, read-only fields, or root UseRor. body_json accepts
    a JSON object with write fields (case normalized to the bundled schema).
    Collection PATCH is not the ordinary update path. Read back the same
    instance with the corresponding get tool and verify the changed fields.
    A timeout/unknown result requires read-only verification, never a retry.
    Bind fixed MfgOrderProcedures with pre_production_procedure or post_production_procedure using name and revision.
    """
    if (product_name is None) != (product_revision is None):
        return "Error: 修改 Product 引用须同时明确 product_name 和 product_revision。"
    payload: dict = {
        "name": name,
        "product": {"name": product_name, "revision": product_revision} if product_name is not None else None,
        "qty": qty,
    }
    if description is not None:
        payload["description"] = description
    if order_status_name is not None:
        payload["orderStatus"] = {"name": order_status_name}
    if order_type_name is not None:
        payload["orderType"] = {"name": order_type_name}
    if priority_name is not None:
        payload["priority"] = {"name": priority_name}
    if planned_start_date is not None:
        payload["plannedStartDate"] = planned_start_date
    if planned_completion_date is not None:
        payload["plannedCompletionDate"] = planned_completion_date
    if release_date is not None:
        payload["releaseDate"] = release_date
    if uom_name is not None:
        payload["uom"] = {"name": uom_name}
    if mfg_line_name is not None:
        payload["mfgLine"] = {"name": mfg_line_name}
    if reporting_factory_name is not None:
        payload["reportingFactory"] = {"name": reporting_factory_name}

    try:
        bind_procedures = pre_production_procedure is not None or post_production_procedure is not None
        payload = build_update_payload("MfgOrders", payload, body_json, allow_empty=bind_procedures)
        if bind_procedures:
            from tools.catalog_modeling import bind_modeling_procedures
            await bind_modeling_procedures(payload, 'MfgOrderProcedures', {
                'preProductionProcedure': pre_production_procedure,
                'postProductionProcedure': post_production_procedure,
            })
    except (ValueError, TypeError, KeyError) as exc:
        return f"❌ {exc}"

    return await request("PUT", f"/api/MfgOrders/{key}", body=payload)


@mcp.tool
async def update_mfgorder_by_odata_key(
    key: str,
    name: Optional[str] = None,
    product_name: Optional[str] = None,
    product_revision: Optional[str] = None,
    qty: Optional[float] = None,
    description: Optional[str] = None,
    order_status_name: Optional[str] = None,
    order_type_name: Optional[str] = None,
    priority_name: Optional[str] = None,
    planned_start_date: Optional[str] = None,
    planned_completion_date: Optional[str] = None,
    release_date: Optional[str] = None,
    uom_name: Optional[str] = None,
    mfg_line_name: Optional[str] = None,
    reporting_factory_name: Optional[str] = None,
    body_json: Optional[str] = None,
) -> str:
    """Update explicit fields of an existing MfgOrders object using JSON PUT.
    Provide key and at least one change. Prefer the InstanceID returned by a read tool.
    Omitted fields are preserved. Supply only user-requested changes; do not
    echo a GET snapshot, read-only fields, or root UseRor. body_json accepts
    a JSON object with write fields (case normalized to the bundled schema).
    Collection PATCH is not the ordinary update path. Read back the same
    instance with the corresponding get tool and verify the changed fields.
    A timeout/unknown result requires read-only verification, never a retry.
    """
    if (product_name is None) != (product_revision is None):
        return "Error: 修改 Product 引用须同时明确 product_name 和 product_revision。"
    payload: dict = {
        "name": name,
        "product": {"name": product_name, "revision": product_revision} if product_name is not None else None,
        "qty": qty,
    }
    if description is not None:
        payload["description"] = description
    if order_status_name is not None:
        payload["orderStatus"] = {"name": order_status_name}
    if order_type_name is not None:
        payload["orderType"] = {"name": order_type_name}
    if priority_name is not None:
        payload["priority"] = {"name": priority_name}
    if planned_start_date is not None:
        payload["plannedStartDate"] = planned_start_date
    if planned_completion_date is not None:
        payload["plannedCompletionDate"] = planned_completion_date
    if release_date is not None:
        payload["releaseDate"] = release_date
    if uom_name is not None:
        payload["uom"] = {"name": uom_name}
    if mfg_line_name is not None:
        payload["mfgLine"] = {"name": mfg_line_name}
    if reporting_factory_name is not None:
        payload["reportingFactory"] = {"name": reporting_factory_name}

    try:
        payload = build_update_payload("MfgOrders", payload, body_json)
    except ValueError as exc:
        return f"❌ {exc}"

    return await request("PUT", f"/api/MfgOrders({key})", body=payload)


@mcp.tool
async def patch_mfgorder(body_json: str) -> str:
    """Disabled compatibility entry: collection PATCH is not ordinary update.
    Use the corresponding update tool with InstanceID and minimal JSON, then
    read back the same instance. This tool never sends an HTTP request.
    """
    return DISABLED_MODELING_PATCH_TOOLS["patch_mfgorder"]


@mcp.tool
async def delete_mfgorder(key: str) -> str:
    """
    Delete a MfgOrder by key.
    DELETE /api/MfgOrders/{key}
    """
    return await request("DELETE", f"/api/MfgOrders/{key}")


@mcp.tool
async def delete_mfgorder_by_odata_key(key: str) -> str:
    """
    Delete a MfgOrder using OData key syntax.
    DELETE /api/MfgOrders({key})
    """
    return await request("DELETE", f"/api/MfgOrders({key})")


@mcp.tool
async def get_mfgorders_count() -> str:
    """
    Get the total count of MfgOrders.
    GET /api/MfgOrders/$count
    Returns the count (or a list, depending on the server implementation).
    """
    return await request("GET", "/api/MfgOrders/$count")


@mcp.tool
async def request_mfgorder_selection_values(
    selection_values_expression: Optional[str] = None,
    body_json: Optional[str] = None,
    choice_offset: int = 0,
) -> str:
    """
    ObjectToChange 超长时仅返回候选身份，按 next_offset 传 choice_offset 读取后续页。
    Request selection (dropdown / LOV) values for a MfgOrder entity.
    POST /api/MfgOrders/RequestSelectionValues

    selection_values_expression: An OData-style expression to filter
        which selection values to return (optional query parameter).
    body_json: A JSON string representing a partial MfgOrderEntity whose context
        drives the selection value resolution (optional request body).
    """
    from tools.catalog_reads import request_choices
    return await request_choices(request, 'MfgOrders', selection_values_expression, body_json, choice_offset)
