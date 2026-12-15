"""External HTTP discovery only. Never rewrite a tools/call or a write target."""

from contextvars import ContextVar

from fastmcp.server.middleware import Middleware

from core.tool_catalog import DISABLED_MODELING_PATCH_TOOLS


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
    if profile not in {"standard", "legacy", "full"}:
        raise ValueError("MCP_TOOL_PROFILE must be standard, legacy or full")
    return profile


def listed_in_profile(name: str, profile: str | None) -> bool:
    return profile != "standard" or name not in STANDARD_EXCLUSIONS


class ExternalDirectory(Middleware):
    async def on_list_tools(self, context, call_next):
        tools = await call_next(context)
        profile = http_profile.get()
        if profile is None:
            return tools
        return [tool for tool in tools if listed_in_profile(tool.name, profile)]
