"""
FastAPI 应用工厂
==================
创建并配置 FastAPI 应用实例。
"""

import os
import asyncio
from contextlib import asynccontextmanager,suppress
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from config import (
    AGENT_ENGINE,
    CAMSTAR_BASE_URL,
    ENABLE_MCP_HTTP,
    ENABLE_WEB_UI,
    MCP_ALLOW_CAMSTAR_HEADER_OVERRIDE,
    MCP_ALLOW_USER_CREDENTIAL_AUTH,
    MCP_ALLOWED_HOSTS,
    MCP_ALLOWED_ORIGINS,
    MCP_API_KEY,
    MCP_CLIENTS_FILE,
    MCP_HTTP_PATH,
    MCP_OIDC_AUDIENCE,
    MCP_OIDC_CAMSTAR_MODE,
    MCP_OIDC_ISSUER,
    MCP_OIDC_JWKS_CACHE_SECONDS,
    MCP_OIDC_JWKS_URL,
    MCP_OIDC_USERNAME_CLAIM,
    MCP_READ_ONLY,
    MCP_TOOL_PROFILE,
)
from core.mcp_auth import MCPAuthenticator
from core.tool_catalog import TOOL_POLICIES
from core.version import get_version_info
from agent.memory import init_memory
from agent.llm_client import oai_client, openai_tools, register_tools
from tools import mcp
from web.routes import router
from web.workbench import router as workbench_router
from web.mcp_transport import BearerTokenMiddleware
from core.quality_signature_vault import VAULT
from core import quality_signature_ui
from web.chat_runs import RUNS
from web.upload_limits import UploadLimitMiddleware
from core.retention import maintenance_loop
from agent.context_budget import initialize_context_budget


async def expire_signature_inputs():
    while True:
        await asyncio.sleep(5)
        VAULT.expire()


@asynccontextmanager
async def lifespan(app: FastAPI):
    """应用生命周期：启动时加载记忆和注册工具。"""
    if not CAMSTAR_BASE_URL or CAMSTAR_BASE_URL == "http://localhost/Modeling":
        print("[WARN] 未找到有效的 CAMSTAR_BASE_URL，请检查 .env 配置。")

    web_ui_enabled = getattr(app.state, "web_ui_enabled", ENABLE_WEB_UI)
    signature_reaper = None
    maintenance = None

    if web_ui_enabled:
        # 恢复历史记忆
        await asyncio.to_thread(initialize_context_budget)
        await asyncio.to_thread(init_memory)
        await asyncio.to_thread(RUNS.initialize)

        # 注册 MCP 工具
        await register_tools()

        if AGENT_ENGINE == "langgraph":
            from agent.langgraph_runtime import init_langgraph_runtime

            await init_langgraph_runtime(oai_client, openai_tools)

        print("[READY] Web 服务启动就绪！")
        quality_signature_ui.activate()
        signature_reaper = asyncio.create_task(expire_signature_inputs())
        maintenance = asyncio.create_task(maintenance_loop(RUNS))
    else:
        print("[READY] 无头 MCP 服务启动就绪（ENABLE_WEB_UI=False）！")

    mcp_http_app = getattr(app.state, "mcp_http_app", None)
    try:
        # Mounted Starlette applications do not run their lifespan implicitly.
        # FastMCP's session/task manager must therefore share the parent lifespan.
        if mcp_http_app is not None:
            async with mcp_http_app.router.lifespan_context(mcp_http_app):
                yield
        else:
            yield
    finally:
        if maintenance is not None:
            maintenance.cancel()
            with suppress(asyncio.CancelledError):
                await maintenance
        if web_ui_enabled:
            await RUNS.shutdown()
        if signature_reaper is not None:
            signature_reaper.cancel()
            with suppress(asyncio.CancelledError):
                await signature_reaper
        if web_ui_enabled:
            await quality_signature_ui.close()
        from core.signature_channel import close_client as close_signature_client
        await close_signature_client()
        if web_ui_enabled and AGENT_ENGINE == "langgraph":
            from agent.langgraph_runtime import close_langgraph_runtime

            await close_langgraph_runtime()
        # 应用关闭时，清理 HTTP 连接池，释放网络端口
        from core.http_client import close_client

        await close_client()



def create_app() -> FastAPI:
    """创建并返回配置完毕的 FastAPI 实例。"""
    if not ENABLE_WEB_UI and not ENABLE_MCP_HTTP:
        raise RuntimeError(
            "ENABLE_WEB_UI and ENABLE_MCP_HTTP cannot both be False; "
            "at least one interface must be enabled."
        )

    app = FastAPI(
        title="Siemens Opcenter Modeling AI Agent",
        lifespan=lifespan
    )
    app.state.web_ui_enabled = ENABLE_WEB_UI

    # 轻量级健康检查（无头 MCP 模式和 Web 模式均始终可用）
    @app.get("/health")
    async def health_check():
        ver = get_version_info()
        return {
            "status": "ok",
            "service": "CamstarModelingMCP",
            "version": ver["version"],
            "commit": ver["commit"],
            "web_ui_enabled": ENABLE_WEB_UI,
            "mcp_http_enabled": ENABLE_MCP_HTTP,
            "mcp_http_path": MCP_HTTP_PATH if ENABLE_MCP_HTTP else None,
            "mcp_tool_profile": MCP_TOOL_PROFILE if ENABLE_MCP_HTTP else None,
            "mcp_read_only": MCP_READ_ONLY if ENABLE_MCP_HTTP else None,
            "registered_tool_count": len(TOOL_POLICIES),
        }

    if ENABLE_WEB_UI:
        app.add_middleware(UploadLimitMiddleware)

        # 挂载静态资源
        svg_dir = os.path.join("static", "svg")
        if os.path.isdir(svg_dir):
            app.mount("/svg", StaticFiles(directory=svg_dir), name="svg")

        # 注册路由
        app.mount("/static", StaticFiles(directory="static"), name="static")
        app.include_router(router)
        app.include_router(workbench_router)

    if ENABLE_MCP_HTTP:
        has_any_auth = bool(
            MCP_API_KEY
            or MCP_CLIENTS_FILE
            or MCP_ALLOW_USER_CREDENTIAL_AUTH
            or MCP_OIDC_JWKS_URL
        )
        if not has_any_auth:
            raise RuntimeError(
                "ENABLE_MCP_HTTP=True requires MCP_API_KEY "
                "(or MCP_CLIENTS_FILE / MCP_OIDC_JWKS_URL / MCP_ALLOW_USER_CREDENTIAL_AUTH). "
                "Refusing to expose Camstar write tools without authentication."
            )

        authenticator = MCPAuthenticator(
            primary_api_key=MCP_API_KEY,
            default_profile=MCP_TOOL_PROFILE,
            default_read_only=MCP_READ_ONLY,
            clients_file=MCP_CLIENTS_FILE,
            allow_user_credential_auth=MCP_ALLOW_USER_CREDENTIAL_AUTH,
            allow_camstar_header_override=MCP_ALLOW_CAMSTAR_HEADER_OVERRIDE,
            oidc_jwks_url=MCP_OIDC_JWKS_URL,
            oidc_issuer=MCP_OIDC_ISSUER,
            oidc_audience=MCP_OIDC_AUDIENCE,
            oidc_username_claim=MCP_OIDC_USERNAME_CLAIM,
            oidc_camstar_mode=MCP_OIDC_CAMSTAR_MODE,
            oidc_jwks_cache_seconds=MCP_OIDC_JWKS_CACHE_SECONDS,
        )

        mcp_http_app = mcp.http_app(
            path="/",
            transport="streamable-http",
            stateless_http=True,
            json_response=True,
            allowed_hosts=MCP_ALLOWED_HOSTS,
            allowed_origins=MCP_ALLOWED_ORIGINS or None,
        )
        app.state.mcp_http_app = mcp_http_app
        app.mount(
            MCP_HTTP_PATH,
            BearerTokenMiddleware(
                mcp_http_app,
                MCP_API_KEY,
                MCP_TOOL_PROFILE,
                read_only=MCP_READ_ONLY,
                authenticator=authenticator,
            ),
            name="mcp",
        )
        mode_note = " [READ-ONLY]" if MCP_READ_ONLY else ""
        print(f"[MCP] Streamable HTTP endpoint: {MCP_HTTP_PATH}/{mode_note}")
    else:
        app.state.mcp_http_app = None
        print("[MCP] 外部 Streamable HTTP 未启用（ENABLE_MCP_HTTP=False）。")

    return app
