"""Local, side-effect-free MCP server diagnostics."""

from importlib.metadata import version

from mcp.types import LATEST_PROTOCOL_VERSION

from config import ENABLE_MCP_HTTP, ENABLE_WEB_UI, MCP_HTTP_PATH
from core.mcp_auth import current_identity
from core.mcp_directory import http_read_only
from core.version import get_version_info
from tools import mcp


@mcp.tool
async def get_mcp_server_status() -> dict[str, object]:
    """Return MCP protocol/runtime information without contacting Camstar."""
    ver = get_version_info()
    identity = current_identity.get()
    return {
        "server": "CamstarModeling",
        "version": ver["version"],
        "commit": ver["commit"],
        "protocol_version": LATEST_PROTOCOL_VERSION,
        "fastmcp_version": version("fastmcp"),
        "mcp_sdk_version": version("mcp"),
        "streamable_http_enabled": ENABLE_MCP_HTTP,
        "streamable_http_path": MCP_HTTP_PATH,
        "web_ui_enabled": ENABLE_WEB_UI,
        "read_only": http_read_only.get(),
        "auth_mode": identity.auth_mode if identity else "internal",
        "client_id": identity.client_id if identity else None,
        "camstar_user": identity.camstar_user if identity else None,
    }
