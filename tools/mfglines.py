"""
MfgLine 实体 MCP 工具
=====================
Swagger: /api/MfgLines
每个 API 端点均对应一个 @mcp.tool。
"""

from typing import Literal
import json
from typing import Optional

from core.mcp_inputs import checked_extra
from tools import mcp
from core.http_client import request
from core.modeling_payload import build_update_payload
from core.tool_catalog import DISABLED_MODELING_PATCH_TOOLS


@mcp.tool
async def list_mfglines(
    filter_expr: Optional[str] = None,
    top: Optional[int] = None,
    skip: Optional[int] = None,
    select: Optional[str] = None,
    expand: Optional[str] = None,
    orderby: Optional[str] = None,
) -> str:
    """
    List MfgLines with optional OData querying.
    GET /api/MfgLines

    Optional OData Parameters:
      - filter_expr: example "Name eq 'Line-001'"
      - top: limit number of results
      - skip: skip number of results
      - select: fields to return
      - expand: navigation properties to expand
      - orderby: order sequence, e.g., "Name desc"

    Returns an array of MfgLineEntity objects. Large responses are automatically trimmed.
    """
    params = {}
    if filter_expr: params["$filter"] = filter_expr
    if top is not None: params["$top"] = top
    if skip is not None: params["$skip"] = skip
    if select: params["$select"] = select
    if expand: params["$expand"] = expand
    if orderby: params["$orderby"] = orderby

    return await request("GET", "/api/MfgLines", params=params or None)


@mcp.tool
async def get_mfgline(key: str,
        view: Literal["raw", "full", "related", "deep"] = "raw") -> str:
    """
    Get a single MfgLine by its key (instanceID or name).
    GET /api/MfgLines/{key}
    Returns the full MfgLineEntity object.
    """
    if view in ("full", "related", "deep"):
        from tools.detail_views import read_view
        return await read_view(get_mfgline, locals())
    return await request("GET", f"/api/MfgLines/{key}")


@mcp.tool
async def get_mfgline_by_odata_key(key: str) -> str:
    """
    Get a single MfgLine using OData key syntax.
    GET /api/MfgLines({key})
    Example key: 'Line-001'
    Returns the full MfgLineEntity object.
    """
    return await request("GET", f"/api/MfgLines({key})")


@mcp.tool
async def create_mfgline(
    name: str,
    description: Optional[str] = None,
    notes: Optional[str] = None,
    setup_access_name: Optional[str] = None,
    body_json: Optional[str] = None,
) -> str:
    """
    Create a new MfgLine.
    POST /api/MfgLines

    Required fields: name.
    Optional: description, notes, setup_access_name, and any additional fields via body_json
    (a JSON string merged into the payload).
    """
    payload: dict = {
        "name": name,
    }
    if description is not None:
        payload["description"] = description
    if notes is not None:
        payload["notes"] = notes
    if setup_access_name is not None:
        payload["setupAccess"] = {"name": setup_access_name}

    if body_json:
        try:
            extra = json.loads(body_json)
            payload.update(checked_extra(payload, extra))
        except json.JSONDecodeError as e:
            return f"❌ Invalid body_json: {e}"

    return await request("POST", "/api/MfgLines", body=payload)


@mcp.tool
async def update_mfgline(
    key: str,
    name: Optional[str] = None,
    description: Optional[str] = None,
    notes: Optional[str] = None,
    setup_access_name: Optional[str] = None,
    body_json: Optional[str] = None,
) -> str:
    """Update explicit fields of an existing MfgLines object using JSON PUT.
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
    }
    if description is not None:
        payload["description"] = description
    if notes is not None:
        payload["notes"] = notes
    if setup_access_name is not None:
        payload["setupAccess"] = {"name": setup_access_name}

    try:
        payload = build_update_payload("MfgLines", payload, body_json)
    except ValueError as exc:
        return f"❌ {exc}"

    return await request("PUT", f"/api/MfgLines/{key}", body=payload)


@mcp.tool
async def update_mfgline_by_odata_key(
    key: str,
    name: Optional[str] = None,
    description: Optional[str] = None,
    notes: Optional[str] = None,
    setup_access_name: Optional[str] = None,
    body_json: Optional[str] = None,
) -> str:
    """Update explicit fields of an existing MfgLines object using JSON PUT.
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
    }
    if description is not None:
        payload["description"] = description
    if notes is not None:
        payload["notes"] = notes
    if setup_access_name is not None:
        payload["setupAccess"] = {"name": setup_access_name}

    try:
        payload = build_update_payload("MfgLines", payload, body_json)
    except ValueError as exc:
        return f"❌ {exc}"

    return await request("PUT", f"/api/MfgLines({key})", body=payload)


@mcp.tool
async def patch_mfgline(body_json: str) -> str:
    """Disabled compatibility entry: collection PATCH is not ordinary update.
    Use the corresponding update tool with InstanceID and minimal JSON, then
    read back the same instance. This tool never sends an HTTP request.
    """
    return DISABLED_MODELING_PATCH_TOOLS["patch_mfgline"]


@mcp.tool
async def delete_mfgline(key: str) -> str:
    """
    Delete a MfgLine by key.
    DELETE /api/MfgLines/{key}
    """
    return await request("DELETE", f"/api/MfgLines/{key}")


@mcp.tool
async def delete_mfgline_by_odata_key(key: str) -> str:
    """
    Delete a MfgLine using OData key syntax.
    DELETE /api/MfgLines({key})
    """
    return await request("DELETE", f"/api/MfgLines({key})")


@mcp.tool
async def get_mfglines_count() -> str:
    """
    Get the total count of MfgLines.
    GET /api/MfgLines/$count
    Returns the count.
    """
    return await request("GET", "/api/MfgLines/$count")


@mcp.tool
async def request_mfgline_selection_values(
    selection_values_expression: Optional[str] = None,
    body_json: Optional[str] = None,
) -> str:
    """
    Request selection (dropdown / LOV) values for a MfgLine entity.
    POST /api/MfgLines/RequestSelectionValues

    selection_values_expression: An OData-style expression to filter
        which selection values to return (optional query parameter).
    body_json: A JSON string representing a partial MfgLineEntity whose context
        drives the selection value resolution (optional request body).
    """
    params = {}
    if selection_values_expression:
        params["selectionValuesExpression"] = selection_values_expression

    payload = None
    if body_json:
        try:
            payload = json.loads(body_json)
        except json.JSONDecodeError as e:
            return f"❌ Invalid body_json: {e}"

    return await request("POST", "/api/MfgLines/RequestSelectionValues",
                         body=payload, params=params or None)
