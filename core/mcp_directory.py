"""Profile-aware HTTP discovery and input translation. Never redirect a tool call."""

from contextvars import ContextVar

from fastmcp.server.middleware import Middleware

from core.tool_catalog import DISABLED_MODELING_PATCH_TOOLS, TOOL_POLICIES
from core.mcp_discovery import BOOTSTRAP, CALL_HINTS, GROUPS, OPTIONS, discovery_options, options
from core.tool_descriptions import CHOICE_HINTS, PLAN_EXECUTORS, TITLES
from core.mcp_inputs import normalize_arguments, standard_definition, strict_inputs
from core.mcp_results import exception_result, output_schema, project


# None means an internal registry lookup outside the HTTP transport.
http_profile: ContextVar[str | None] = ContextVar("mcp_http_profile", default=None)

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


def directory_profile(value: str) -> str:
    profile = value.strip().lower()
    if profile.startswith("compact:"):
        groups = [key.strip() for key in profile[8:].split(",")]
        if all(key in GROUPS for key in groups):
            return "compact:" + ",".join(dict.fromkeys(groups))
    if profile not in {"standard", "legacy", "full", "compact"}:
        raise ValueError("MCP_TOOL_PROFILE must be standard, legacy, full or compact[:group,...]")
    return profile


def listed_in_profile(name: str, profile: str | None) -> bool:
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
    if (profile == "standard" or profile.startswith("compact")) and name not in STANDARD_EXCLUSIONS:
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
    description = f"{title}。{hint}\n{source}"
    return tool.model_copy(update={"title": title, "description": description, "parameters": schema,
                                   "output_schema": output})


class ExternalDirectory(Middleware):
    async def on_call_tool(self, context, call_next):
        msg = context.message
        profile = http_profile.get()
        compact = bool(profile and profile.startswith("compact"))
        if (not compact and profile != "standard") or msg.name in STANDARD_EXCLUSIONS:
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
            return exception_result(msg.name, exc, args, fields)
        finally:
            discovery_options.reset(controls)
            http_profile.reset(directory)
            strict_inputs.reset(token)
        return project(msg.name, raw, args, fields)

    async def on_list_tools(self, context, call_next):
        tools = await call_next(context)
        profile = http_profile.get()
        if profile is None:
            return tools
        return [external_definition(tool) for tool in tools if listed_in_profile(tool.name, profile)]
