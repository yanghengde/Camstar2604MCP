"""
Spec 实体 MCP 工具
====================
Swagger: /api/Specs
每个 API 端点均对应一个 @mcp.tool。
"""

import json
from typing import Literal, Optional

from core.mcp_inputs import checked_extra
from tools import mcp, modeling_details
from core.http_client import request
from core.modeling_payload import build_update_payload
from core.tool_catalog import DISABLED_MODELING_PATCH_TOOLS


@mcp.tool
async def list_specs(
    filter_expr: Optional[str] = None,
    top: Optional[int] = None,
    skip: Optional[int] = None,
    select: Optional[str] = None,
    expand: Optional[str] = None,
    orderby: Optional[str] = None,
) -> str:
    """
    List Specs with optional OData querying.
    GET /api/Specs
    
    Optional OData Parameters:
      - filter_expr: example "Name eq 'ABC'"
      - top: limit number of results
      - skip: skip number of results
      - select: fields to return
      - expand: navigation properties to expand
      - orderby: order sequence, e.g., "Name desc"
      
    Returns an array of SpecEntity objects. Large responses are automatically trimmed.
    """
    params = {}
    if filter_expr: params["$filter"] = filter_expr
    if top is not None: params["$top"] = top
    if skip is not None: params["$skip"] = skip
    if select: params["$select"] = select
    if expand: params["$expand"] = expand
    if orderby: params["$orderby"] = orderby
    
    return await request("GET", "/api/Specs", params=params or None)


@mcp.tool
async def get_spec(
    key: str, view: Literal["raw", modeling_details.SpecView] = "raw",
    offset: int = 0, limit: int = 50,
) -> str:
    """查询单个工艺规范。用 list_specs 返回的 InstanceID，名称加版本并非所有部署都支持。
    省略 view 或 raw 沿用原始根对象返回；view=full 一次返回主属性及排程工时(SchedulingDetail)、BOP覆盖(BillOfProcessAssignments)、事务挂接(TxnMap)、WIP消息(WIPMsgDefMgr)、变更历史(ChangeHistory)、规则、附件、参数、标签、签名与计时器。full 的 coverage 区分空列表、空值和未读取分组，检查 complete 与 pages。
    summary 仅主属性，scheduling 工时节拍，overrides BOP覆盖，rules 业务规则/自动挂起/关联动作，wip_messages WIP消息，documents 附件/参数/TDA，transactions 事务，labels 标签，signatures 电子签名，timers 起止计时器。
    非 raw 视图返回 data、complete、pages、missing_fields、warnings。关联列表本地分页从 offset=0 开始，limit=1..200。
    complete=false 时不可视为全量，缺失或 null 不代表未配置。
    """
    return await modeling_details.read_object("Specs", key, view, offset, limit, request)


@mcp.tool
async def get_spec_by_odata_key(key: str) -> str:
    """
    Get a single Spec using OData key syntax.
    GET /api/Specs({key})
    Example key: 'MySpec:001'
    Returns the full SpecEntity object.
    """
    return await request("GET", f"/api/Specs({key})")


@mcp.tool
async def create_spec(
    name: str,
    revision: str,
    operation_name: str,
    description: Optional[str] = None,
    status: Optional[int] = None,
    body_json: Optional[str] = None,
) -> str:
    """
    Create a new Spec.
    POST /api/Specs

    Required fields: name, revision, operation (by name).
    Optional: description, status (1=Active, 2=Inactive), and any
    additional fields via body_json (a JSON string merged into the payload).
    """
    payload: dict = {
        "name": name,
        "revision": revision,
        "operation": {"name": operation_name},
    }
    if description is not None:
        payload["description"] = description
    if status is not None:
        payload["status"] = status

    # Merge extra fields from caller
    if body_json:
        try:
            extra = json.loads(body_json)
            payload.update(checked_extra(payload, extra))
        except json.JSONDecodeError as e:
            return f"❌ Invalid body_json: {e}"

    return await request("POST", "/api/Specs", body=payload)


@mcp.tool
async def update_spec(
    key: str,
    name: Optional[str] = None,
    revision: Optional[str] = None,
    operation_name: Optional[str] = None,
    description: Optional[str] = None,
    status: Optional[int] = None,
    body_json: Optional[str] = None,
    electronic_procedure: dict | None = None,
) -> str:
    """Update explicit fields of an existing Specs object using JSON PUT.
    Provide key and at least one change. Prefer the InstanceID returned by a read tool.
    Omitted fields are preserved. Supply only user-requested changes; do not
    echo a GET snapshot, read-only fields, or root UseRor. body_json accepts
    a JSON object with write fields (case normalized to the bundled schema).
    Collection PATCH is not the ordinary update path. Read back the same
    instance with the corresponding get tool and verify the changed fields.
    A timeout/unknown result requires read-only verification, never a retry.
    To bind a fixed ElectronicProcedure, pass electronic_procedure with name and revision.
    Example: update_spec(key="<InstanceID>", body_json='{"allowReprocess":true}').
    """
    payload: dict = {
        "name": name,
        "revision": revision,
        "operation": {"name": operation_name} if operation_name is not None else None,
    }
    if description is not None:
        payload["description"] = description
    if status is not None:
        payload["status"] = status

    try:
        payload = build_update_payload("Specs", payload, body_json, allow_empty=electronic_procedure is not None)
        if electronic_procedure is not None:
            from tools.catalog_modeling import bind_modeling_procedures
            await bind_modeling_procedures(payload, 'ElectronicProcedures',
                                           {'electronicProcedure': electronic_procedure})
    except (ValueError, TypeError, KeyError) as exc:
        return f"❌ {exc}"

    return await request("PUT", f"/api/Specs/{key}", body=payload)


@mcp.tool
async def update_spec_by_odata_key(
    key: str,
    name: Optional[str] = None,
    revision: Optional[str] = None,
    operation_name: Optional[str] = None,
    description: Optional[str] = None,
    status: Optional[int] = None,
    body_json: Optional[str] = None,
) -> str:
    """Update explicit fields of an existing Specs object using JSON PUT.
    Provide key and at least one change. Prefer the InstanceID returned by a read tool.
    Omitted fields are preserved. Supply only user-requested changes; do not
    echo a GET snapshot, read-only fields, or root UseRor. body_json accepts
    a JSON object with write fields (case normalized to the bundled schema).
    Collection PATCH is not the ordinary update path. Read back the same
    instance with the corresponding get tool and verify the changed fields.
    A timeout/unknown result requires read-only verification, never a retry.
    Example: update_spec(key="<InstanceID>", body_json='{"allowReprocess":true}').
    """
    payload: dict = {
        "name": name,
        "revision": revision,
        "operation": {"name": operation_name} if operation_name is not None else None,
    }
    if description is not None:
        payload["description"] = description
    if status is not None:
        payload["status"] = status

    try:
        payload = build_update_payload("Specs", payload, body_json)
    except ValueError as exc:
        return f"❌ {exc}"

    return await request("PUT", f"/api/Specs({key})", body=payload)


@mcp.tool
async def patch_spec(body_json: str) -> str:
    """Disabled compatibility entry: collection PATCH is not ordinary update.
    Use the corresponding update tool with InstanceID and minimal JSON, then
    read back the same instance. This tool never sends an HTTP request.
    """
    return DISABLED_MODELING_PATCH_TOOLS["patch_spec"]


@mcp.tool
async def delete_spec(key: str) -> str:
    """
    Delete a Spec by key.
    DELETE /api/Specs/{key}
    """
    return await request("DELETE", f"/api/Specs/{key}")


@mcp.tool
async def delete_spec_by_odata_key(key: str) -> str:
    """
    Delete a Spec using OData key syntax.
    DELETE /api/Specs({key})
    """
    return await request("DELETE", f"/api/Specs({key})")


@mcp.tool
async def get_specs_count() -> str:
    """
    Get the total count of Specs.
    GET /api/Specs/$count
    Returns the count (or a list, depending on the server implementation).
    """
    return await request("GET", "/api/Specs/$count")


@mcp.tool
async def request_selection_values(
    selection_values_expression: Optional[str] = None,
    body_json: Optional[str] = None,
    choice_offset: int = 0,
) -> str:
    """
    ObjectToChange 超长时仅返回候选身份，按 next_offset 传 choice_offset 读取后续页。
    Request selection (dropdown / LOV) values for a Spec entity.
    POST /api/Specs/RequestSelectionValues

    selection_values_expression: An OData-style expression to filter
        which selection values to return (optional query parameter).
    body_json: A JSON string representing a partial SpecEntity whose context
        drives the selection value resolution (optional request body).
    """
    from tools.catalog_reads import request_choices
    return await request_choices(request, 'Specs', selection_values_expression, body_json, choice_offset)
