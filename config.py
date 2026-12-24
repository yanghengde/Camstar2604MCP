"""
Camstar Modeling MCP — 统一配置中心
====================================
所有环境变量在此集中读取，其他模块通过 from config import xxx 使用。
"""

import os
from urllib.parse import urlsplit, urlunsplit
from dotenv import load_dotenv

load_dotenv()

# ---------------------------------------------------------------------------
# Camstar API 配置
# ---------------------------------------------------------------------------
CAMSTAR_BASE_URL = os.getenv("CAMSTAR_BASE_URL", "http://localhost/Modeling")


def _derive_sibling_url(modeling_url: str, service_name: str) -> str:
    """Derive a sibling Camstar API URL from a Modeling API URL."""
    parsed = urlsplit(modeling_url.rstrip("/"))
    path_parts = parsed.path.rstrip("/").split("/")
    if path_parts[-1].casefold() == "modeling":
        path_parts[-1] = service_name
    else:
        path_parts.append(service_name)
    return urlunsplit((parsed.scheme, parsed.netloc, "/".join(path_parts), "", ""))


def _derive_shopfloor_url(modeling_url: str) -> str:
    """Derive the sibling Shopfloor API URL from a Modeling API URL."""
    return _derive_sibling_url(modeling_url, "Shopfloor")


CAMSTAR_SHOPFLOOR_BASE_URL = os.getenv(
    "CAMSTAR_SHOPFLOOR_BASE_URL",
    _derive_shopfloor_url(CAMSTAR_BASE_URL),
)
CAMSTAR_QUERY_BASE_URL = os.getenv(
    "CAMSTAR_QUERY_BASE_URL",
    _derive_sibling_url(CAMSTAR_BASE_URL, "Query"),
)
CAMSTAR_USERNAME = os.getenv("CAMSTAR_USERNAME", "CamstarAdmin")
CAMSTAR_PASSWORD = os.getenv("CAMSTAR_PASSWORD", "Cam1star")
# Optional read-only Swagger metadata fallback when non-admin users lack /swagger/* access.
# NEVER applies to /api/* business reads or writes.
CAMSTAR_SWAGGER_METADATA_FALLBACK = os.getenv("CAMSTAR_SWAGGER_METADATA_FALLBACK", "False").strip().lower() in (
    "true",
    "1",
    "yes",
)
CAMSTAR_METADATA_USERNAME = os.getenv("CAMSTAR_METADATA_USERNAME", "").strip()
CAMSTAR_METADATA_PASSWORD = os.getenv("CAMSTAR_METADATA_PASSWORD", "").strip()
CAMSTAR_TIMEOUT = int(os.getenv("CAMSTAR_TIMEOUT", "30"))
CAMSTAR_TRUST_ENV = os.getenv("CAMSTAR_TRUST_ENV", "True").lower() in ("true", "1", "yes")
CAMSTAR_CONNECTION_CA_FILE = os.getenv("CAMSTAR_CONNECTION_CA_FILE", "").strip()
_raw_verify_ssl = os.getenv("CAMSTAR_VERIFY_SSL", "").strip().lower()
if _raw_verify_ssl:
    CAMSTAR_VERIFY_SSL = _raw_verify_ssl in ("true", "1", "yes")
else:
    # Configuring a custom CA bundle implicitly enables TLS verification.
    CAMSTAR_VERIFY_SSL = bool(CAMSTAR_CONNECTION_CA_FILE)

# Maximum response characters before we trim list/collection responses to key fields only
MAX_RESPONSE_LENGTH = int(os.getenv("MAX_RESPONSE_LENGTH", "4000"))
# Maximum response characters for a single-object response before falling back to key-field trimming
MAX_SINGLE_OBJECT_LENGTH = int(os.getenv("MAX_SINGLE_OBJECT_LENGTH", "32000"))

# ---------------------------------------------------------------------------
# LLM 大模型配置（兼容 OpenAI 协议的任意模型）
# ---------------------------------------------------------------------------
LLM_API_KEY = os.getenv("LLM_API_KEY", "")
LLM_BASE_URL = os.getenv("LLM_BASE_URL", "https://api.deepseek.com/v1")
LLM_MODEL = os.getenv("LLM_MODEL", "deepseek-chat")
LLM_TIMEOUT = float(os.getenv("LLM_TIMEOUT", "45"))
LLM_THINKING_MODE = os.getenv("LLM_THINKING_MODE", "").strip().lower()
MAX_READ_FAILURES = max(1, int(os.getenv("MAX_READ_FAILURES", "3")))
READ_QUERY_CONCURRENCY = max(1, min(4, int(os.getenv('READ_QUERY_CONCURRENCY', '4'))))
AGENT_PROJECT_DISCOVERY = os.getenv('AGENT_PROJECT_DISCOVERY', 'true').lower() in ('true', '1', 'yes')
AGENT_CAPABILITY_FAST_REPLY = os.getenv('AGENT_CAPABILITY_FAST_REPLY', 'true').lower() in ('true', '1', 'yes')

# ---------------------------------------------------------------------------
# Agent 配置
# ---------------------------------------------------------------------------
MAX_TOOL_LOOPS = int(os.getenv("MAX_TOOL_LOOPS", "15"))
# A graph turn traverses multiple nodes (agent, policy, and one node per tool),
# so this must be higher than MAX_TOOL_LOOPS. The agent loop guard remains the
# primary protection against runaway reasoning.
LANGGRAPH_RECURSION_LIMIT = max(
    25,
    int(os.getenv("LANGGRAPH_RECURSION_LIMIT", str(MAX_TOOL_LOOPS * 6 + 10))),
)
MEMORY_FILE = os.path.join("data", "memory.json")
SESSIONS_DIR = os.path.join("data", "sessions")

# Agent execution engine.  Keep "legacy" as a rollback option during rollout.
AGENT_ENGINE = os.getenv("AGENT_ENGINE", "langgraph").strip().lower()
LANGGRAPH_CHECKPOINT_DB = os.getenv(
    "LANGGRAPH_CHECKPOINT_DB",
    os.path.join("data", "langgraph_checkpoints.sqlite"),
)
EXPERIENCE_DB = os.getenv(
    "EXPERIENCE_DB",
    os.path.join("data", "agent_experience.sqlite"),
)
DESIGNER_SCHEMA_INDEX_DB = os.getenv(
    "DESIGNER_SCHEMA_INDEX_DB",
    os.path.join("data", "designer_schema_index.sqlite3"),
)
# Bump when MES contracts/business semantics change; old learned rules require review.
MEMORY_CONTRACT_VERSION = os.getenv("MEMORY_CONTRACT_VERSION", "1").strip() or "1"
CHAT_RUN_DB = os.getenv("CHAT_RUN_DB", os.path.join("data", "chat_runs.sqlite"))

# ---------------------------------------------------------------------------
# MCP Streamable HTTP transport
# ---------------------------------------------------------------------------
# The browser's /chat SSE route is separate from the MCP protocol endpoint.
# External MCP access is deliberately opt-in because most tools can mutate MES.
ENABLE_MCP_HTTP = os.getenv("ENABLE_MCP_HTTP", "False").lower() in (
    "true",
    "1",
    "yes",
)
MCP_TOOL_PROFILE = os.getenv("MCP_TOOL_PROFILE", "standard")
MCP_HTTP_PATH = os.getenv("MCP_HTTP_PATH", "/mcp").strip() or "/mcp"
if not MCP_HTTP_PATH.startswith("/"):
    MCP_HTTP_PATH = f"/{MCP_HTTP_PATH}"
MCP_HTTP_PATH = MCP_HTTP_PATH.rstrip("/") or "/mcp"
MCP_API_KEY = os.getenv("MCP_API_KEY", "").strip()
# Optional JSON file defining multi-client API keys and/or OIDC user-to-Camstar mappings.
MCP_CLIENTS_FILE = os.getenv("MCP_CLIENTS_FILE", "").strip()
# Allow ManufacturingAgents `user_credential` mode (Authorization: Bearer <password_or_camstar_token> + X-Acting-User).
MCP_ALLOW_USER_CREDENTIAL_AUTH = os.getenv("MCP_ALLOW_USER_CREDENTIAL_AUTH", "False").strip().lower() in (
    "true",
    "1",
    "yes",
)
# Allow authenticated platforms (MCP_API_KEY / MCP_CLIENTS_FILE) to pass per-request Camstar identity via X-Camstar-* headers.
MCP_ALLOW_CAMSTAR_HEADER_OVERRIDE = os.getenv("MCP_ALLOW_CAMSTAR_HEADER_OVERRIDE", "True").strip().lower() not in (
    "false",
    "0",
    "no",
)
# Optional OIDC / SSO passthrough (ManufacturingAgents `sso_passthrough` mode).
MCP_OIDC_JWKS_URL = os.getenv("MCP_OIDC_JWKS_URL", "").strip()
MCP_OIDC_ISSUER = os.getenv("MCP_OIDC_ISSUER", "").strip()
MCP_OIDC_AUDIENCE = os.getenv("MCP_OIDC_AUDIENCE", "").strip()
MCP_OIDC_USERNAME_CLAIM = os.getenv("MCP_OIDC_USERNAME_CLAIM", "preferred_username").strip() or "preferred_username"
# "passthrough" forwards verified OIDC JWT directly to Camstar; "mapped" maps username via MCP_CLIENTS_FILE["users"].
MCP_OIDC_CAMSTAR_MODE = os.getenv("MCP_OIDC_CAMSTAR_MODE", "passthrough").strip().lower() or "passthrough"
MCP_OIDC_JWKS_CACHE_SECONDS = max(30, int(os.getenv("MCP_OIDC_JWKS_CACHE_SECONDS", "600")))
# Hard read-only gate for external /mcp clients: hides and blocks all non-read tools.
MCP_READ_ONLY = os.getenv("MCP_READ_ONLY", "False").strip().lower() in (
    "true",
    "1",
    "yes",
)
# External /mcp tools/call audit log (JSONL, secrets redacted).
ENABLE_MCP_AUDIT_LOG = os.getenv("ENABLE_MCP_AUDIT_LOG", "True").strip().lower() in (
    "true",
    "1",
    "yes",
)
MCP_AUDIT_LOG_PATH = os.getenv(
    "MCP_AUDIT_LOG_PATH",
    os.path.join("data", "mcp_audit.jsonl"),
).strip()
# Headless deployment toggle: set False to serve only /health and /mcp without Web UI/Agent.
ENABLE_WEB_UI = os.getenv("ENABLE_WEB_UI", "True").strip().lower() not in (
    "false",
    "0",
    "no",
)


def _csv_env(name: str, default: str) -> list[str]:
    """Read a comma-separated environment variable into a clean list."""
    return [value.strip() for value in os.getenv(name, default).split(",") if value.strip()]


# FastMCP host/origin protection prevents DNS-rebinding attacks. Add the actual
# server address explicitly when exposing the endpoint on a LAN.
MCP_ALLOWED_HOSTS = _csv_env(
    "MCP_ALLOWED_HOSTS",
    "localhost:*,127.0.0.1:*,[::1]:*",
)
MCP_ALLOWED_ORIGINS = _csv_env("MCP_ALLOWED_ORIGINS", "")

# 应用层交互确认开关与触发阈值
ENABLE_OPERATION_CONFIRMATION = os.getenv("ENABLE_OPERATION_CONFIRMATION", "true").strip().lower() not in (
    "false", "0", "no",
)
SAFE_CREATE_THRESHOLD = int(os.getenv("SAFE_CREATE_THRESHOLD", "20"))
SAFE_UPDATE_THRESHOLD = int(os.getenv("SAFE_UPDATE_THRESHOLD", "3"))
SAFE_DELETE_THRESHOLD = int(os.getenv("SAFE_DELETE_THRESHOLD", "0")) # Default 0 means >= 1 triggers it

# ---------------------------------------------------------------------------
# 日志与性能监控开关
# ---------------------------------------------------------------------------
ENABLE_PERFORMANCE_LOG = os.getenv("ENABLE_PERFORMANCE_LOG", "True").lower() in ("true", "1", "yes")

# Single-worker admission and storage budgets. Zero retention disables pruning.
CHAT_MAX_RUNNING = max(1, int(os.getenv("CHAT_MAX_RUNNING", "4")))
CHAT_MAX_RUNNING_PER_USER = max(1, int(os.getenv("CHAT_MAX_RUNNING_PER_USER", "2")))
CHAT_MAX_QUEUED = max(0, int(os.getenv("CHAT_MAX_QUEUED", "32")))
CHAT_MAX_QUEUED_PER_USER = max(0, int(os.getenv("CHAT_MAX_QUEUED_PER_USER", "8")))
CHAT_QUEUE_TIMEOUT = max(1., float(os.getenv("CHAT_QUEUE_TIMEOUT", "120")))
ENABLE_CHAT_CHARTS = os.getenv('ENABLE_CHAT_CHARTS', 'True').lower() in ('true', '1', 'yes')
CHAT_CHART_DB = os.getenv('CHAT_CHART_DB', os.path.join('data', 'chat_charts.sqlite3'))
ENABLE_CHAT_TABLES = os.getenv('ENABLE_CHAT_TABLES', 'True').lower() in ('true', '1', 'yes')
CHAT_TABLE_DB = os.getenv('CHAT_TABLE_DB', os.path.join('data', 'chat_tables.sqlite3'))
FIELD_DICTIONARY_DB = os.getenv('FIELD_DICTIONARY_DB', os.path.join('data', 'field_dictionary.sqlite3'))
AGENT_HISTORY_TOKEN_BUDGET = max(0, int(os.getenv("AGENT_HISTORY_TOKEN_BUDGET", "0")))
UPLOAD_MAX_BYTES = max(1, int(os.getenv("UPLOAD_MAX_BYTES", "20971520")))
EXCEL_MAX_SHEETS = max(1, int(os.getenv("EXCEL_MAX_SHEETS", "20")))
PERF_RETENTION_DAYS = max(0, int(os.getenv("PERF_RETENTION_DAYS", "90")))
CHAT_EVENT_RETENTION_DAYS = max(0, int(os.getenv("CHAT_EVENT_RETENTION_DAYS", "30")))
UPLOAD_RETENTION_DAYS = max(0, int(os.getenv("UPLOAD_RETENTION_DAYS", "7")))
CHECKPOINT_RETENTION_DAYS = max(0, int(os.getenv("CHECKPOINT_RETENTION_DAYS", "7")))
