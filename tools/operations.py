"""
Operation 实体 MCP 工具
========================
Swagger: /api/Operations
每个 API 端点均对应一个 @mcp.tool。
"""

import json
from typing import Literal, Optional
from core.mcp_inputs import checked_extra
from tools import mcp, modeling_details
from core.http_client import request
from core.modeling_payload import build_update_payload


@mcp.tool
async def list_operations(
    filter_expr: Optional[str] = None,
    top: Optional[int] = None,
    skip: Optional[int] = None,
    select: Optional[str] = None,
    expand: Optional[str] = None,
    orderby: Optional[str] = None,
) -> str:
    """
    List Operations with optional OData querying.
    GET /api/Operations
    
    Optional OData Parameters:
      - filter_expr: example "Name eq 'ABC'"
      - top: limit number of results
      - skip: skip number of results
      - select: fields to return
      - expand: navigation properties to expand
      - orderby: order sequence, e.g., "Name desc"
      
    Returns an array of OperationEntity objects with key fields.
    Large responses are automatically trimmed.
    """
    params = {}
    if filter_expr: params["$filter"] = filter_expr
    if top is not None: params["$top"] = top
    if skip is not None: params["$skip"] = skip
    if select: params["$select"] = select
    if expand: params["$expand"] = expand
    if orderby: params["$orderby"] = orderby
    
    return await request("GET", "/api/Operations", params=params or None)


@mcp.tool
async def get_operation(
    key: str, view: Literal["raw", modeling_details.OperationView] = "raw",
    offset: int = 0, limit: int = 50,
) -> str:
    """查询单个工序。使用 InstanceID，返回工作中心、派工规则和原因组引用。
    省略 view 或 raw 沿用原始根对象返回；view=full 一次返回主属性及排程工时(SchedulingDetail)、禁止事务(DisallowedTxns)、WIP消息(WIPMsgDefMgr)、文档附件、TDAList 与变更历史。full 的 coverage 区分空列表、空值和未读取分组，检查 complete 与 pages。
    summary 仅主属性，scheduling 排程工时，disallowed_transactions 禁止事务，wip_messages WIP消息，documents 文档附件与变更历史。
    非 raw 视图返回 data、complete、pages、missing_fields、warnings。关联列表本地分页从 offset=0 开始，limit=1..200。
    complete=false 时不可视为全量，缺失或 null 不代表未配置。
    """
    return await modeling_details.read_object("Operations", key, view, offset, limit, request)


@mcp.tool
async def get_operation_by_odata_key(key: str) -> str:
    """
    Get a single Operation using OData key syntax.
    GET /api/Operations({key})
    Example key: 'Quarantine'
    Returns the full OperationEntity object.
    """
    return await request("GET", f"/api/Operations({key})")


@mcp.tool
async def create_operation(
    name: str,
    thruput_reporting_level: str,
    description: Optional[str] = None,
    notes: Optional[str] = None,
    body_json: Optional[str] = None,
) -> str:
    """
    Create a new Operation.
    POST /api/Operations

    Required fields:
      - name: Operation name
      - thruput_reporting_level: Throughput reporting level name. Valid values: 'BOX', 'CARRIER', 'COMPONENT', 'PANEL', 'PCB'.
    Optional: description, notes, and any additional fields via body_json.
    """
    payload: dict = {
        "name": name,
        "thruputReportingLevel": {"name": thruput_reporting_level},
    }
    if description is not None:
        payload["description"] = description
    if notes is not None:
        payload["notes"] = notes

    if body_json:
        try:
            extra = json.loads(body_json)
            payload.update(checked_extra(payload, extra))
        except json.JSONDecodeError as e:
            return f"❌ Invalid body_json: {e}"

    return await request("POST", "/api/Operations", body=payload)


@mcp.tool
async def update_operation(
    key: str,
    name: Optional[str] = None,
    thruput_reporting_level: Optional[str] = None,
    description: Optional[str] = None,
    notes: Optional[str] = None,
    body_json: Optional[str] = None,
) -> str:
    """Update explicit fields of an existing Operations object using JSON PUT.
    Provide key and at least one change. Prefer the InstanceID returned by a read tool.
    Omitted fields are preserved. Supply only user-requested changes; do not
    echo a GET snapshot, read-only fields, or root UseRor. body_json accepts
    a JSON object with write fields (case normalized to the bundled schema).
    Collection PATCH is not the ordinary update path. Read back the same
    instance with the corresponding get tool and verify the changed fields.
    A timeout/unknown result requires read-only verification, never a retry.
    """
    payload: dict = {
        "name": name,
        "thruputReportingLevel": {"name": thruput_reporting_level} if thruput_reporting_level is not None else None,
    }
    if description is not None:
        payload["description"] = description
    if notes is not None:
        payload["notes"] = notes

    try:
        payload = build_update_payload("Operations", payload, body_json)
    except ValueError as exc:
        return f"❌ {exc}"

    return await request("PUT", f"/api/Operations/{key}", body=payload)


@mcp.tool
async def update_operation_by_odata_key(
    key: str,
    name: Optional[str] = None,
    thruput_reporting_level: Optional[str] = None,
    description: Optional[str] = None,
    notes: Optional[str] = None,
    body_json: Optional[str] = None,
) -> str:
    """Update explicit fields of an existing Operations object using JSON PUT.
    Provide key and at least one change. Prefer the InstanceID returned by a read tool.
    Omitted fields are preserved. Supply only user-requested changes; do not
    echo a GET snapshot, read-only fields, or root UseRor. body_json accepts
    a JSON object with write fields (case normalized to the bundled schema).
    Collection PATCH is not the ordinary update path. Read back the same
    instance with the corresponding get tool and verify the changed fields.
    A timeout/unknown result requires read-only verification, never a retry.
    """
    payload: dict = {
        "name": name,
        "thruputReportingLevel": {"name": thruput_reporting_level} if thruput_reporting_level is not None else None,
    }
    if description is not None:
        payload["description"] = description
    if notes is not None:
        payload["notes"] = notes

    try:
        payload = build_update_payload("Operations", payload, body_json)
    except ValueError as exc:
        return f"❌ {exc}"

    return await request("PUT", f"/api/Operations({key})", body=payload)


@mcp.tool
async def delete_operation(key: str) -> str:
    """
    Delete an Operation by key.
    DELETE /api/Operations/{key}
    """
    return await request("DELETE", f"/api/Operations/{key}")


@mcp.tool
async def delete_operation_by_odata_key(key: str) -> str:
    """
    Delete an Operation using OData key syntax.
    DELETE /api/Operations({key})
    """
    return await request("DELETE", f"/api/Operations({key})")


@mcp.tool
async def get_operations_count() -> str:
    """
    Get the total count of Operations.
    GET /api/Operations/$count
    """
    return await request("GET", "/api/Operations/$count")


@mcp.tool
async def request_operation_selection_values(
    selection_values_expression: Optional[str] = None,
    body_json: Optional[str] = None,
    choice_offset: int = 0,
) -> str:
    """
    ObjectToChange 超长时仅返回候选身份，按 next_offset 传 choice_offset 读取后续页。
    Request selection (dropdown / LOV) values for an Operation entity.
    POST /api/Operations/RequestSelectionValues

    selection_values_expression: An OData-style expression to filter
        which selection values to return (optional query parameter).
    body_json: A JSON string representing a partial OperationEntity whose
        context drives the selection value resolution (optional request body).
    """
    from tools.catalog_reads import request_choices
    return await request_choices(request, 'Operations', selection_values_expression, body_json, choice_offset)
