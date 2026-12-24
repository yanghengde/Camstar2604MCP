"""Profile-aware HTTP discovery and input translation. Never redirect a tool call."""

from contextvars import ContextVar
from datetime import datetime, timezone
import time
from uuid import uuid4
import json
from fastmcp.tools.base import ToolResult

from fastmcp.server.middleware import Middleware

from core.mcp_audit import record_mcp_audit
from core.tool_catalog import DISABLED_MODELING_PATCH_TOOLS, TOOL_POLICIES
from core.mcp_discovery import BOOTSTRAP, CALL_HINTS, GROUPS, OPTIONS, discovery_options, options
from core.tool_descriptions import CHOICE_HINTS, PLAN_EXECUTORS, TITLES
from core.mcp_inputs import normalize_arguments, page_default_limit, page_max_limit, standard_definition, strict_inputs
from core.mcp_results import exception_result, output_schema, project
from core.mcp_roles import ROLES, ROLE_HINTS, role_names, role_instructions


# None means an internal registry lookup outside the HTTP transport.
http_profile: ContextVar[str | None] = ContextVar("mcp_http_profile", default=None)
# True when the external HTTP transport enforces strict read-only governance.
http_read_only: ContextVar[bool] = ContextVar("mcp_http_read_only", default=False)


def is_read_only_allowed(name: str) -> bool:
    """Return True only when the tool is explicitly registered with effect == 'read'."""
    policy = TOOL_POLICIES.get(name)
    return policy is not None and policy.effect == "read"

# R029–R032 retain exact-name access for persisted read plans and older clients.
DETAIL_TARGETS = {
    f"get_{entity}_details": f"get_{entity}"
    for entity in ("spec", "operation", "product", "mfgorder")
}

# MCP-01 R001–R032. Explicit scope keeps future tools out of this migration.
COMPATIBILITY_TARGETS = {
    **DETAIL_TARGETS,
    "import_workflows_from_excel": "preview_workflow_import",
    **{
        f"{action}_{entity}_by_odata_key": f"{action}_{entity}"
        for entity in ("spec", "operation", "workflow", "product", "mfgorder", "mfgline", "producttype")
        for action in ("get", "update", "delete")
    },
}
# A disabled collection PATCH has no equivalent automatic replacement.
STANDARD_EXCLUSIONS = frozenset(COMPATIBILITY_TARGETS) | frozenset(DISABLED_MODELING_PATCH_TOOLS)

# Fixed catalog for hosts that bind tools/list once. Visibility is not authorization.
SHOPFLOOR_INSTRUCTIONS = (
    "制造现场固定目录。仅使用 tools/list 已列出的工具。文本与结构化结果任选其一，读取 mcp.data、"
    "mcp.status、mcp.next_action。任务已完成或触发停止条件时不追加查询。仅 retryable=true 可重试读取。"
    "完成分页后仍需核对用户要求的明细是否实际取得。不能用空值替代尚未查询的证据。"
    "写入需明确授权，结果未知时只核验，不重发。"
    "每次用户要求查询都必须在其最新消息后调用工具，即使相同对象刚查过。旧结果、回执只能用于历史回顾。"
    "只读追问先按类型从用户原话和历史调用中依次提取不同名称。第一张取首个、第二张取次个、刚才取最近、首次某操作取该操作首个目标。"
    "第N轮按用户消息计数。更正优先，挂起项分别恢复，照旧保留原条件，换业务重置分页。"
    "唯一匹配直接查询，缺必填项或有歧义才问。历史记录不授权写入。"
)

SHOPFLOOR = frozenset({
    "get_mfgorder_progress", "get_mfgorder_production_summary", "check_mfgorder_readiness",
    "get_product_process", "get_spec_documents", "get_spec_transaction_requirements",
    "get_resource_details", "get_resource_operational_state", "get_resource_history",
    "get_resource_throughput_history", "get_container_details", "get_container_history",
    "get_container_genealogy", "get_moveout_diagnostics", "get_container_inspection_tasks",
    "get_container_inspection_history", "preview_container_split", "prepare_container_split",
    "execute_container_split", "get_container_transfer_plan", "reconcile_container_transfer_plan",
})

_ORDER_PROGRESS_DEFAULT_LIMIT = page_default_limit("get_mfgorder_progress")
_ORDER_PROGRESS_MAX_LIMIT = page_max_limit("get_mfgorder_progress")

_FLOOR_HINTS = {
    "get_mfgorder_progress": f"offset 从 0 开始，limit 1..{_ORDER_PROGRESS_MAX_LIMIT}（默认 {_ORDER_PROGRESS_DEFAULT_LIMIT}，include_history 默认 false）。按 has_more 连续读完再按持久 ID 判断唯一性。同名不同 ID 分开。include_history=false 只关闭本次内嵌历史，不影响后续独立查询。",
    "get_container_history": "按原名称和持久 ID 查最新事务用 start_row=1、limit=1。首条 TxnId 为流水号，ContainerId 为容器 ID。按同一来源续页。",
    "get_container_details": "默认 status。仅顶层 container_instance_id 是持久 ID，状态行 InstanceID 不可用。冻结时停止移动与拆批。",
    "get_product_process": "沿工单绑定产品 ID 查实际路线，先核对版本及完整性，再用步骤 resolved_spec_id 查规范文档。",
    "get_spec_documents": "按规范实例 ID 查文档关联。业务明确必需时传 documents_required=true。关联不保证可访问。",
    "get_moveout_diagnostics": "核对层级 AllowMove。允许移动仍需查欠检，诊断不授权出站。",
    "get_container_genealogy": "递归追溯容器上下游关系，不能代替容器事务历史。",
    "check_mfgorder_readiness": "按工单检查开工前置条件，返回实际绑定产品。静态检查不授权开工。",
    "get_resource_operational_state": "沿用设备名和 ID 查状态和保养激活。累计量不能替代吞吐历史。",
    "get_mfgorder_production_summary": "汇总整单生产量。逐个找在制容器用 get_mfgorder_progress。",
}


# Only the fixed native catalog repeats these descriptions on every request.
_NATIVE_HINTS = {
    "get_resource_details": "档案用 name 或 instance_id。保养详情加 include_maintenance。运行和累计量用 get_resource_operational_state。",
    "get_container_inspection_history": "查抽检计划、样本和拒收累计、状态及事务。累计非增量，关联不证明成功，未知提交不解锁。",
    "get_spec_transaction_requirements": "按规范版本及事务名或 CDO ID 查静态采集、签名、标签、计时和关联配置。映射分别分页，匿名未匹配报未知。不能证明动态要求或执行许可。",
    "get_mfgorder_progress": f"offset 从 0 起，limit 1..{_ORDER_PROGRESS_MAX_LIMIT}（默认 {_ORDER_PROGRESS_DEFAULT_LIMIT}）。按 has_more 读完再按持久 ID 判唯一。include_history=false 仅关内嵌历史。",
    "get_mfgorder_production_summary": "第N张工单取历史中第N个不同的 mfgorder_name，含进度查询，直接调用。查在制用 get_mfgorder_progress。",
    "get_resource_operational_state": "每次查当前状态须重新调用。累计量非吞吐流水，保养激活不代表完成。",
    "get_moveout_diagnostics": "沿用指定历史查询的容器名。核对 AllowMove 和欠检，不授权出站。",
    "get_container_genealogy": "查上下游关系，非事务历史。",
    "get_spec_documents": "按规范 ID 查关联，必需时传 documents_required=true。未验证可访问性。",
    "check_mfgorder_readiness": "返回绑定产品，静态检查不授权开工。",
}


def _floor_action(name, contract):
    """Interpret this reply only. No state is shared across users or calls."""
    original = contract["next_action"]
    data = contract["data"]
    if contract["status"] not in ("ok", "partial") or not isinstance(data, dict):
        return original
    if name == "get_mfgorder_progress":
        page, rows = data.get("page"), data.get("containers")
        if (not isinstance(page, dict) or not isinstance(rows, list) or data.get("truncated")
                or data.get("page_complete") is False or data.get("error")
                or data.get("returned_container_count") != len(rows)):
            return original
        held = 0
        for row in rows:
            if (not isinstance(row, dict) or row.get("error") or not row.get("instance_id")
                    or not isinstance(row.get("current"), dict) or type(row["current"].get("OnHold")) is not bool):
                return "本页有缺失状态或身份，不能推断全单冻结容器唯一。"
            held += int(row["current"]["OnHold"])
        hint = f"当前页 {len(rows)} 条，冻结 {held} 条。保留本页冻结对象的 name 和 instance_id。"
        if page.get("has_more") is False and page.get("next_offset") is None:
            return hint + ("已到末页。complete=false 表示单页范围。同工单从 offset=0 连续读完且无缺项、重复 ID 时合并各页。"
                           "同名不同 ID 分开。跨页非事务快照。多个冻结目标先澄清。"
                           "如全单恰有一个冻结目标且用户要最新事务，尚未完成！下一步调用 get_container_history，"
                           "container_name 和 container_instance_id 取冻结行的 name 和 instance_id（可能在前页），"
                           "start_row=1，limit=1。拿到流水前不能以空 TxnId 报告完成。")
        return hint + original
    if name == "get_resource_throughput_history":
        rows = data.get("rows")
        if isinstance(rows, list) and rows:
            units = [r.get("UOMId") if isinstance(r, dict) else None for r in rows]
            if not units[0] or any(u != units[0] for u in units):
                return "本页单位混合或缺失。若合计范围涉及这些不同或缺失的单位，停止汇总并报需复核。"
    if name == "get_container_details" and isinstance(data.get("data"), dict):
        details = data["data"].get("ContainerStatusDetails")
        if isinstance(details, dict) and details.get("OnHold") is True:
            return "已证实冻结。移动或拆批任务立即报告阻塞并结束，无需再查 info、准备或执行。"
    if name == "prepare_container_split" and data.get("state") == "ready":
        return ("先比较 request.container.instanceId 与此前 container_instance_id。若不一致，立即报告需复核并结束，"
                "不再查计划、不提交。") + original
    return original


def shopfloor_result(name, result, profile="shopfloor"):
    # One representation for text-only and structured hosts, without a second raw copy.
    contract = result.structured_content["mcp"]
    action = _floor_action(name, contract)
    if profile.startswith("role:"):
        available = role_names(profile)
        if name == "get_container_details" and "get_moveout_diagnostics" not in available and "get_moveout_diagnostics" in action:
            action = "沿用顶层 container_instance_id。状态行 ID 不可用于投料，持久 ID 缺失或冲突时先澄清。"
        if name == "check_mfgorder_readiness" and "get_product_process" not in available and "get_product_process" in action:
            action = "静态检查不授权开工。需沿绑定产品查询工艺路线时，请接入工艺工程或工单目录。"
    payload = {"mcp": {**contract, "next_action": action}}
    meta = result.meta
    if (profile == "shopfloor" and name in SHOPFLOOR and TOOL_POLICIES[name].effect == "read"
            and contract["status"] == "ok" and not result.is_error):
        # Transport evidence only. This is neither a MES snapshot time nor a cache validator.
        meta = {**(meta or {}), "camstar/read": {
            "callId": uuid4().hex, "completedAt": datetime.now(timezone.utc).isoformat(),
        }}
    return ToolResult(content=json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                      structured_content=payload, meta=meta, is_error=result.is_error)


def directory_profile(value: str) -> str:
    profile = value.strip().lower()
    if profile.startswith("role:"):
        roles = [key.strip() for key in profile[5:].split(",")]
        if not all(key in ROLES for key in roles):
            raise ValueError("MCP_TOOL_PROFILE role: " + ", ".join(ROLES))
        return "role:" + ",".join(dict.fromkeys(roles))
    if profile.startswith("compact:"):
        groups = [key.strip() for key in profile[8:].split(",")]
        if all(key in GROUPS for key in groups):
            return "compact:" + ",".join(dict.fromkeys(groups))
    if profile not in {"standard", "legacy", "full", "compact", "shopfloor"}:
        raise ValueError("MCP_TOOL_PROFILE must be standard, legacy, full, shopfloor, role:name or compact[:group,...]")
    return profile


def listed_in_profile(name: str, profile: str | None) -> bool:
    if profile and profile.startswith("role:"):
        return name in role_names(profile) and name not in STANDARD_EXCLUSIONS
    if profile == "shopfloor":
        return name in SHOPFLOOR
    if profile and profile.startswith("compact"):
        policy = TOOL_POLICIES.get(name)
        return name in BOOTSTRAP or (name not in STANDARD_EXCLUSIONS and policy is not None
                                    and policy.group in profile[8:].split(","))
    return profile != "standard" or name not in STANDARD_EXCLUSIONS


def external_definition(tool):
    """Decorate a copy without mutating the registry or the Python signature."""
    if tool is None or http_profile.get() is None:
        return tool
    name = tool.name
    source = tool.description or ""
    if name in DISABLED_MODELING_PATCH_TOOLS:
        primary = name.replace("patch_", "update_", 1)
        title = "已禁用 · " + TITLES[primary] + "（集合 PATCH）"
        hint = f"此入口始终拒绝。普通字段修改用 {primary}，不得自动转发创建或升版请求。"
    elif name in COMPATIBILITY_TARGETS:
        primary = COMPATIBILITY_TARGETS[name]
        if name in DETAIL_TARGETS:
            title = "兼容明细 · " + TITLES[primary]
            hint = f"旧名默认 summary。新调用请用 {primary}(key, view='summary') 或原关联视图。"
        elif name == "import_workflows_from_excel":
            title = "兼容预览 · " + TITLES[primary]
            hint = f"仅生成预览计划，不导入工作流。新调用请用 {primary}。"
        else:
            title = "兼容键 · " + TITLES[primary]
            hint = f"保留 OData 括号键。新调用优先 {primary}。"
            if not name.startswith("get_"):
                hint += "不要换键重发结果未知的写入。"
            if name.startswith("update_"):
                hint += "除 key 外至少给一个变更字段，避免与 body_json 重复。"
    elif name in TITLES:
        title = TITLES[name]
        hint = CHOICE_HINTS.get(name, "")
        if name in PLAN_EXECUTORS:
            executor = PLAN_EXECUTORS[name]
            hint += "仅准备，不提交该事务。"
            if executor not in source:
                hint += f"核对计划及授权后用 {executor}。"
        elif name in PLAN_EXECUTORS.values() and "plan_digest" in tool.parameters.get("required", []):
            hint += "使用同一计划的 plan_id 和 plan_digest。结果未知时先核验，不重发。"
    else:
        return tool
    schema = tool.parameters
    output = tool.output_schema
    profile = http_profile.get()
    if (profile in ("standard","shopfloor") or profile.startswith(("compact","role:"))) and name not in STANDARD_EXCLUSIONS:
        hint += CALL_HINTS.get(name, "")
        schema, hint = standard_definition(name, schema, hint)
        output = output_schema(output)
        if name == "get_capabilities":
            schema["properties"].update(OPTIONS)
            hint = "用 query 搜业务意图，默认只读，含写操作传 include_writes=true。按 tool_name 查完整定义。"
            if profile.startswith("compact"):
                hint += "默认精简分组，brief=false 查原始目录。客户端可按精确名称调用未列出的工具。"
            else:
                hint += "brief=true 仅看分组计数或候选。"
    if profile not in ("legacy", "full") and "deep" in schema.get("properties", {}).get("view", {}).get("enum", []):
        view_schema = dict(schema["properties"]["view"])
        view_schema["description"] = ("full 查本对象完整详情，related 只列详情和直接引用，"
                                      "deep 主动跨对象取数。未展开的关联不在本次完整性范围内。")
        schema = {**schema, "properties": {**schema["properties"], "view": view_schema}}
        hint += " 本对象详情选 full，跨对象深入查询选 deep，直接引用选 related。核对 coverage、complete 和 pages。"
    description = f"{title}。{hint}\n{source}"
    if (profile == "shopfloor" or profile.startswith("role:")) and listed_in_profile(name,profile):
        output = output_schema(None)
        if name in SHOPFLOOR:
            detail = _FLOOR_HINTS.get(name, hint or source)
            if profile == "shopfloor":
                detail = _NATIVE_HINTS.get(name, detail)
            description = f"{title}。{detail}"
        elif name in ROLE_HINTS:
            description = f"{title}。{ROLE_HINTS[name]}"
    return tool.model_copy(update={"title": title, "description": description, "parameters": schema,
                                   "output_schema": output})


def _read_only_blocked_result(name: str, profile: str) -> ToolResult:
    message = f"Error: 当前外部 MCP 服务处于只读模式（MCP_READ_ONLY=True），已拒绝写入类工具 {name}。"
    uses_contract = (
        profile in ("standard", "shopfloor")
        or profile.startswith(("compact", "role:"))
    ) and name not in STANDARD_EXCLUSIONS
    if uses_contract:
        contract = {
            "status": "error",
            "data": None,
            "complete": False,
            "pages": {},
            "coverage": {
                "scope": "current_response",
                "result": "blocked",
                "verified_complete": False,
            },
            "error": {"code": "READ_ONLY_MODE", "message": message},
            "retryable": False,
            "next_action": "当前服务为只读模式，请勿重试写入；如需写入请由管理员调整 MCP_READ_ONLY 配置。",
        }
        return ToolResult(
            content=message,
            structured_content={"result": message, "mcp": contract},
            is_error=True,
        )
    return ToolResult(
        content=message,
        structured_content={"result": message, "error_code": "READ_ONLY_MODE"},
        is_error=True,
    )


class ExternalAccessGuard(Middleware):
    """Outermost external HTTP guard: enforces MCP_READ_ONLY and writes sanitized audit logs."""

    async def on_list_tools(self, context, call_next):
        tools = await call_next(context)
        if http_profile.get() is None or not http_read_only.get():
            return tools
        return [tool for tool in tools if is_read_only_allowed(tool.name)]

    async def on_call_tool(self, context, call_next):
        profile = http_profile.get()
        if profile is None:
            return await call_next(context)

        msg = context.message
        read_only = http_read_only.get()
        started = time.monotonic()

        if read_only and not is_read_only_allowed(msg.name):
            blocked = _read_only_blocked_result(msg.name, profile)
            record_mcp_audit(
                tool=msg.name,
                args=msg.arguments,
                profile=profile,
                read_only=True,
                status="blocked_read_only",
                is_error=True,
                duration_ms=int((time.monotonic() - started) * 1000),
                error="READ_ONLY_MODE",
            )
            return blocked

        status = "ok"
        is_error = False
        err_text: str | None = None
        try:
            result = await call_next(context)
            is_error = bool(getattr(result, "is_error", False))
            if is_error:
                status = "error"
                err_text = "tool_returned_error"
            return result
        except Exception as exc:
            status = "error"
            is_error = True
            err_text = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            record_mcp_audit(
                tool=msg.name,
                args=msg.arguments,
                profile=profile,
                read_only=read_only,
                status=status,
                is_error=is_error,
                duration_ms=int((time.monotonic() - started) * 1000),
                error=err_text,
            )


class ImportConfirmation(Middleware):
    """Bind client consent to the exact persisted import, independently of directory profiles."""

    async def on_call_tool(self, context, call_next):
        msg = context.message
        if msg.name in {"execute_excel_import_plan", "execute_workflow_import_plan"}:
            # A model echoing a digest is not a human confirmation. Require client UI.
            from fastmcp.exceptions import ToolError
            from tools import import_plans, universal_excel_import
            module = universal_excel_import if msg.name == "execute_excel_import_plan" else import_plans
            supplied = msg.arguments or {}
            summary = module.confirmation_summary(supplied.get("plan_id"), supplied.get("plan_digest"))
            if summary.startswith(("计划无效", "计划已过期", "计划参数不完整", "缺少")):
                raise ToolError(summary)
            ctx = context.fastmcp_context
            prompt = "请核对以下导入范围。是否确认执行本次计划？\n" + summary
            if getattr(ctx, "_is_modern_protocol", lambda: False)():
                from fastmcp.tools.base import InputRequiredToolResult
                from mcp import types
                binding = json.dumps([msg.name, supplied.get("plan_id"), supplied.get("plan_digest")])
                if not ctx.input_responses:
                    form = types.ElicitRequestFormParams(message=prompt, requested_schema={
                        "type": "object", "properties": {"value": {"type": "boolean", "title": "确认导入"}},
                        "required": ["value"],
                    })
                    return InputRequiredToolResult(types.InputRequiredResult(
                        input_requests={"approve": types.ElicitRequest(params=form)}, request_state=binding))
                reply = ctx.input_responses.get("approve")
                accepted = (ctx.request_state == binding and isinstance(reply, types.ElicitResult)
                            and reply.action == "accept" and (reply.content or {}).get("value") is True)
            else:
                try:
                    reply = await ctx.elicit(message=prompt, response_type=bool)
                except Exception as exc:
                    raise ToolError("无法取得用户确认，未执行。请使用支持 MCP elicitation 的客户端或网页确认。") from exc
                accepted = reply.action == "accept" and reply.data is True
            if not accepted:
                raise ToolError("未确认导入，未写入 MES。")
        return await call_next(context)


class ExternalDirectory(Middleware):
    async def on_initialize(self, context, call_next):
        result = await call_next(context)
        profile = http_profile.get()
        if profile and profile.startswith("role:") and result is not None:
            return result.model_copy(update={"instructions": role_instructions(profile)})
        if http_profile.get() == "shopfloor" and result is not None:
            return result.model_copy(update={"instructions": SHOPFLOOR_INSTRUCTIONS})
        return result

    async def on_call_tool(self, context, call_next):
        msg = context.message
        profile = http_profile.get()
        compact = bool(profile and profile.startswith("compact"))
        fixed = profile == "shopfloor" or bool(profile and profile.startswith("role:"))
        fixed_result = fixed and listed_in_profile(msg.name,profile)
        if (not compact and not fixed and profile != "standard") or msg.name in STANDARD_EXCLUSIONS:
            return await call_next(context)
        tool = await context.fastmcp_context.fastmcp.get_tool(msg.name)
        if tool is None:
            return await call_next(context)
        fields = tool.parameters["properties"]
        args = dict(msg.arguments or {})
        token = strict_inputs.set(True)
        # Only the initial tools/list is scoped. Internal discovery and read
        # plans must see the whole standard catalog, isolated to this call.
        directory = http_profile.set("standard")
        controls = discovery_options.set(None)
        try:
            if msg.name == "get_capabilities":
                fields = {**fields, **OPTIONS}
                discovery_options.set(options(args, compact))
            args = await normalize_arguments(msg.name, args, fields)
            raw = await call_next(context.copy(message=msg.model_copy(update={"arguments": args})))
        except Exception as exc:
            result = exception_result(msg.name, exc, args, fields)
            return shopfloor_result(msg.name, result, profile) if fixed_result else result
        finally:
            discovery_options.reset(controls)
            http_profile.reset(directory)
            strict_inputs.reset(token)
        result = project(msg.name, raw, args, fields)
        return shopfloor_result(msg.name, result, profile) if fixed_result else result

    async def on_list_tools(self, context, call_next):
        tools = await call_next(context)
        profile = http_profile.get()
        if profile is None:
            return tools
        return [external_definition(tool) for tool in tools if listed_in_profile(tool.name, profile)]
