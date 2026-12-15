# Camstar Modeling MCP Agent

面向 Siemens Opcenter（Camstar）MES 的自然语言助手与 MCP 工具服务。项目以 Modeling、Shopfloor 和 Query API 为基础，覆盖主数据建模、工艺查询、容器生产执行、数据采集、物料与设备、质量管理和历史追溯。

项目提供两个主要入口：内置 Web 工作台通过 LLM 编排业务工具；外部 MCP 客户端通过 Streamable HTTP 调用同一组工具。默认执行引擎为 LangGraph，支持检查点、执行前确认、后台任务与断线后的进度恢复。

**能力范围以当前注册工具、现场 API 契约及对应验收记录为准。** 工具已实现、离线测试通过和真实 MES 业务验收是不同状态；本文不将其合并为“全部可用”。

[快速开始](#快速开始) · [外部 MCP 接入](#外部-mcp-接入) · [业务能力清单](docs/capabilities.md) · [工具索引](docs/mcp-tool-index.md) · [开发与验证](#开发与验证)

## 功能特性

| 业务场景 | 典型任务 | 可直接尝试的只读提问 |
| --- | --- | --- |
| [生产执行与工单](docs/capabilities.md#生产执行与工单管理) | 开工检查、容器过站、报工、工时、工单或产品挂起 | 工单 MO001 还缺哪些开工条件？ |
| [建模、物料、设备与采集](docs/capabilities.md#建模物料设备与采集) | 产品与路线维护、BOM、发料、设备配置、采集定义 | 产品 P001 的 A 版本经过哪些工序？ |
| [质量、抽样检验与 SPC](docs/capabilities.md#质量抽样检验与-spc) | NCR、CAPA、审批、生产事件标签、抽样检验、趋势分析 | 容器 C001 有哪些检验任务和历史记录？ |
| [查询与追溯](docs/capabilities.md#查询追溯与使用支持) | 容器谱系、跨对象汇总、历史查询、聊天恢复 | 容器 C001 有哪些拆分和合批记录？ |

示例编号请替换为现场对象。查看当前服务的能力可调用 `get_capabilities()`，按领域查询可用 `get_capabilities(group="quality")`。如返回 `freshness.reload_required=true`，重启服务后再核对目录。

[工具索引](docs/mcp-tool-index.md)列出 14 个分组的默认展示工具，并单列隐藏和禁用入口。[Modeling 配置清单](docs/core-capability-gaps.md#modeling-配置能力清单)按实体说明维护范围。[Shopfloor 覆盖审计](docs/shopfloor-swagger-review.md)按原生事务统计覆盖情况。

## 整体架构

```mermaid
flowchart TD
    Browser[浏览器：聊天 / 建模工具台 / 操作记录 / 日志] --> Web[FastAPI · web/]
    Web --> Runs[后台任务与 SSE 事件恢复 · chat_runs.py]
    Runs --> Agent[Agent：工具路由 / LangGraph / 确认策略]
    Agent <--> LLM[支持工具调用的 OpenAI 兼容模型接口]
    Agent --> Tools[业务工具 · tools/]
    Web --> Workbench[工具台：只读查询与本地计划预览]
    Workbench --> Tools
    Client[外部 MCP 客户端] --> Transport[Streamable HTTP + Bearer]
    Transport --> MCP[FastMCP · tools/__init__.py]
    MCP --> Tools
    Tools --> Core[公共基础设施 · core/]
    Core --> Modeling[Camstar Modeling API]
    Core --> Shopfloor[Camstar Shopfloor API]
    Core --> Query[Camstar Query API]
    Agent --> Storage[(会话 / 检查点 / 经验库)]
    Runs --> Storage
    Core --> Storage
```

| 层次 | 主要职责 | 关键入口 |
| --- | --- | --- |
| 应用与配置 | 创建应用、管理生命周期、读取 `.env`、启动服务 | `main.py`、`config.py`、`web/app.py` |
| Web 与后台任务 | 页面、会话、上传、任务排队、取消、事件持久化和 SSE 重连 | `web/routes.py`、`web/chat_runs.py`、`web/workbench.py` |
| Agent | 模型调用、领域工具筛选、上下文预算、状态图、执行确认、记忆和经验注入 | `agent/llm_client.py`、`agent/tool_routing.py`、`agent/langgraph_runtime.py` |
| 业务工具 | 将 MES 查询、维护和事务封装为 MCP 工具；处理各领域的预检、计划、执行及结果核实 | `tools/__init__.py`、各业务模块 |
| 公共基础设施 | MES 认证与 HTTP 连接、工具策略目录、响应整理、查询编排、锁、签名通道和日志 | `core/http_client.py`、`core/tool_catalog.py`、`core/read_plan.py` |
| 持久化 | JSON 会话、SQLite 检查点/任务/业务计划/审计、JSONL 性能日志 | `data/`，部分路径可通过环境变量配置 |

聊天请求先进入后台任务，再由 Agent 按当前问题选择工具。LangGraph 在模型规划、策略检查和工具执行之间循环；需要确认时保存原调用及参数并暂停，收到明确确认后从检查点继续。工具层负责访问 MES，结果再流式返回并保存到会话。

外部 MCP 请求直接进入工具层，不经过 Web Agent 的 LangGraph 确认节点。工具内部的参数校验、计划校验和防重复机制仍按各工具实现生效；外部客户端需自行落实用户授权和失败停止要求。浏览器 SSE 用于聊天输出，MCP 使用独立的 Streamable HTTP 协议端点。

## 目录结构

```text
CamstarModelingMCP/
├── main.py                 # Web 启动入口，默认 8030
├── config.py               # 统一环境变量配置
├── .env.example            # 配置模板
├── requirements.txt        # 运行依赖
├── requirements-dev.txt    # 测试依赖
├── agent/                  # 模型编排、LangGraph、路由、记忆与经验审核
├── core/                   # HTTP、策略、只读编排、锁、签名与监控
├── tools/                  # MCP 注册与各业务领域工具
├── web/                    # FastAPI、后台聊天任务、工具台、MCP 传输
├── static/                 # 原生 HTML/CSS/JS、图表 Worker、本地前端库
├── Swagger/                # 归档的 API 定义及扩展契约
├── docs/                   # 专题说明、设计、验收范围与开发状态
├── tests/                  # Python 回归、契约 fixture 与 JavaScript 测试
├── scripts/                # 离线守卫、诊断、评测与现场验收脚本
└── data/                   # 运行数据，按需生成，不提交到 Git
```

后端主要使用 FastAPI、FastMCP、LangGraph、httpx、SQLite 和 OpenAI SDK；表格处理使用 pandas/openpyxl。前端为静态页面与原生 JavaScript，图表使用本地 ECharts 和独立 Worker，无需单独执行前端构建。依赖版本以 `requirements.txt` 为准。

## 快速开始

### 1. 准备环境

需要可访问的 Camstar API、具备相应业务权限的 MES 账号，以及支持工具调用和流式响应的 OpenAI 兼容模型服务。当前本地开发环境使用 Python 3.13。

在项目根目录执行以下 PowerShell 命令：

```powershell
python -m venv venv
.\venv\Scripts\python.exe -m pip install -r requirements.txt
```

### 2. 配置连接

首次配置时复制模板；已有 `.env` 时直接编辑原文件，保留现有配置。

```powershell
Copy-Item .env.example .env
```

至少填写：

```dotenv
CAMSTAR_SERVER_ORIGIN=https://your-camstar-host
CAMSTAR_BASE_URL=${CAMSTAR_SERVER_ORIGIN}/Modeling
CAMSTAR_SHOPFLOOR_BASE_URL=${CAMSTAR_SERVER_ORIGIN}/Shopfloor
CAMSTAR_QUERY_BASE_URL=${CAMSTAR_SERVER_ORIGIN}/Query
CAMSTAR_USERNAME=your-username
CAMSTAR_PASSWORD=your-password

LLM_API_KEY=your-api-key
LLM_BASE_URL=https://api.deepseek.com/v1
LLM_MODEL=deepseek-chat

AGENT_ENGINE=langgraph
ENABLE_MCP_HTTP=False
```

也可直接填写各服务完整地址；未设置 Shopfloor/Query 地址时，程序仍会从 Modeling 地址推导同级服务路径。模型服务通过 `LLM_BASE_URL`、`LLM_MODEL` 和 `LLM_API_KEY` 配置，实际工具调用及流式协议兼容性需在所选服务上验证。

### 3. 启动 Web 服务

```powershell
.\venv\Scripts\python.exe main.py
```

| 入口 | 默认地址 |
| --- | --- |
| 聊天工作台 | [http://127.0.0.1:8030/](http://127.0.0.1:8030/) |
| 操作记录 | [http://127.0.0.1:8030/records](http://127.0.0.1:8030/records) |
| 建模工具台 | [http://127.0.0.1:8030/modeling](http://127.0.0.1:8030/modeling) |
| 性能日志 | [http://127.0.0.1:8030/logs](http://127.0.0.1:8030/logs) |
| MCP 端点 | [http://127.0.0.1:8030/mcp/](http://127.0.0.1:8030/mcp/)（需启用） |

可先用只读问题检查连接，例如“列出当前支持的功能”“查询工单 MO001 的产品、在制容器和工序分布”或“检查路线 WF001/A 的引用和路径完整性”。示例名称需替换为现场实际对象。

`main.py` 默认监听 `0.0.0.0:8030`。必须从项目根目录启动，以便正确解析静态资源和运行数据路径；修改源码或环境变量后需重启进程，页面资源更新后需刷新浏览器。

## 外部 MCP 接入

在 `.env` 中显式启用端点并设置独立访问令牌：

```dotenv
ENABLE_MCP_HTTP=True
MCP_HTTP_PATH=/mcp
MCP_TOOL_PROFILE=standard
MCP_API_KEY=replace-with-a-long-random-secret
MCP_ALLOWED_HOSTS=localhost:*,127.0.0.1:*,[::1]:*
MCP_ALLOWED_ORIGINS=
```

启用后未配置 `MCP_API_KEY` 会拒绝启动。`MCP_API_KEY` 用于客户端访问本服务，与用于访问 MES 的 `CAMSTAR_USERNAME` / `CAMSTAR_PASSWORD` 分开配置。

外部 HTTP 目录由服务端的 `MCP_TOOL_PROFILE` 控制。修改配置后重启服务，并让客户端重新获取 `tools/list`。

| 配置 | 外部目录行为 |
|---|---|
| `standard`（默认） | 按 [MCP-01 迁移清单](docs/mcp-optimization/04-tool-migration.csv) 隐藏 21 个 OData 兼容名、6 个禁用 PATCH、1 个 Excel 预览别名及 4 个明细别名。MCP-02E 基线显示 421 个工具 |
| `legacy` | 恢复历史完整目录，适用于必须先发现旧名称才能调用的客户端 |
| `full` | 展示全部已注册工具，供集成核对。当前与 legacy 同为 453 个 |

目录只影响发现，不提供权限隔离。已知旧名仍可直接通过 `tools/call` 调用。OData 保留原键和请求路径，禁用 PATCH 仍返回原错误，Excel 兼容名只生成预览计划。新调用优先选择普通键工具及 `preview_workflow_import`。写入结果未知时先回读，禁止换键重发。内置 Agent 和独立 stdio 的注册表保持原样。

#### 通过工具定义选择操作

外部 HTTP 的 `tools/list` 提供中文显示名 `title`。描述首行说明业务用途，易混入口还给出选择条件或相关工具。客户端仍使用原始 `name` 和 `inputSchema` 调用。可在 [外部工具说明表](docs/mcp-optimization/07-external-tool-definitions.csv) 按名称、中文标题和准备计划对应的执行入口检索。

例如查询工单在制容器所在工序用 `get_mfgorder_progress`，全单生产数量和完成证据用 `get_mfgorder_production_summary`，本应用的良品、不良品报工台账用 `get_production_reports`。三者均使用 `mfgorder_name`。查询工单建模属性则用 `get_mfgorder` 并传 `key`。

准备计划不代表已提交。执行前先核对实际计划、授权、确认及签名条件。执行结果未知时按原计划核验，避免重新提交。

#### 标准 HTTP 目录的返回与错误处理（MCP-05）

标准目录的 `tools/list` 通过 `outputSchema` 声明统一结果。调用后读取 `structuredContent.mcp`，保留了原来的 `content`、`structuredContent.result` 和服务状态字段。JSON 业务结果已解析到 `mcp.data`，文本结果仍为字符串。

1. 先看 `status`。当值为 `unknown` 时，按原目标、计划或事务记录核验，禁止重发，也不要改用其他入口。工具返回 `ok` 只表示未检测到调用错误，业务是否提交、生效、获批仍以原始证据为准。
2. 当值为 `error` 时，按 `error.code`、`error.message` 和 `next_action` 处理。只有 `retryable=true` 才建议等待后重试一次原只读请求。服务不会据此自动重试。
3. 当值为 `partial` 时，逐项查看 `pages`。保留筛选条件，使用对应页的 `next` 替换旧分页参数。例如 `{"offset":20}` 应替换原来的 `skip` 或 `start_row`。不要把多个子表的续页参数混用。只有 `complete=true` 才有明确的完整性声明。

标准目录对识别到的业务失败也会设置 `isError=true`，历史只读计划校验报告保留原标志。客户端需读取错误响应中的结构化内容。依赖旧协议标志或严格匹配旧输出结构的客户端可继续使用 `legacy` 或 `full`。详见 [返回契约与错误处理表](docs/mcp-optimization/09-result-contract.md)。

#### 标准 HTTP 目录的输入规则（MCP-04）

可在 [421 个工具的输入清单](docs/mcp-optimization/08-standard-input-contracts.csv) 查找必填项、定位方式和分页范围。调用时以当前连接的 `tools/list` 返回的 `inputSchema` 为准。

- 已知实例 ID 时，支持 `key` 的工具也可传 `instance_id`（16 位十六进制）。两者同时提供时必须一致。更新工具的 `name` 表示新名称，不能用于定位写入目标。
- 按名查询示例为 `get_operation({"name":"OP10"})`。版本对象可用 `get_spec({"name":"S1","revision":"A","view":"summary"})`，查当前记录版本时将 `"revision":"A"` 换为 `"use_ror":true`。按名会多一次只读查询，未唯一匹配时请核对列表中的 InstanceID。
- 复杂参数可按字段定义直接传对象或数组，例如 `"step_names_json":["A","B"]`。旧 JSON 字符串仍可用。显式参数与 `body_json` 指向相同请求字段时请只传一处，异值会拒绝提交。依赖旧覆盖顺序的客户端可暂用 `legacy` 或 `full`。
- 分页示例为 `list_operations({"offset":20,"limit":10})`，等价于 `{"skip":20,"top":10}`。历史查询的 `start_row` 从 1 开始，对应 `offset + 1`。候选项的 `choice_offset` 等于 `offset`。页大小上限、固定页长和游标以各工具定义为准。

#### 单对象查询与明细视图

用查询返回的 InstanceID 作为 `key`。省略 `view` 或显式传 `raw` 时沿用主工具的根对象返回。原先调用 `get_spec_details(key)` 的客户端改用 `get_spec(key, view="summary")` 即可保持同样的明细结构。其他三个对象同理，旧名称仍可直接调用。

| 主工具 | 除 `raw`、`summary` 以外的视图 |
|---|---|
| `get_spec` | `transactions` 事务、`labels` 标签、`signatures` 电子签名、`timers` 起止计时器 |
| `get_operation` | `disallowed_transactions` 禁止事务、`scheduling` 排程 |
| `get_product` | `attributes` 产品属性 |
| `get_mfgorder` | `materials` 用料、`attributes` 属性、`executed_tasks` 已执行任务 |

例如 `get_mfgorder(key="00071c8000000053", view="materials", offset=0, limit=50)`。关联列表在单次服务端响应内分页，直接调用的 limit 范围为 1–200。查看 `pages` 中每个字段的 `next_offset`，并核对 `complete`、`missing_fields` 和 `warnings`。本地分页结束时服务端仍可能有后续页。只读编排使用主工具时显式选择 `summary` 或关联视图，沿用编排上限 100。原有计划可保留旧工具名。

#### 客户端连接参数

```json
{
  "url": "http://127.0.0.1:8030/mcp/",
  "headers": {
    "Authorization": "Bearer <MCP_API_KEY>"
  }
}
```

局域网访问需将实际服务主机名或 IP 加入 `MCP_ALLOWED_HOSTS`；浏览器型 MCP 客户端按需配置 `MCP_ALLOWED_ORIGINS`。新增工具后需重启服务并刷新客户端工具目录。

## 执行、确认与恢复

- **工具策略显式登记**：`core/tool_catalog.py` 记录工具领域、读写类型、可见性和强制确认规则。启动注册时检查策略及可执行入口；按需筛选只影响模型可见工具，不是权限控制。
- **确认绑定原参数**：LangGraph 保存待执行调用，确认绑定工具、顺序和参数摘要。更换参数或生成新计划后重新判断确认要求；普通确认不能代替 MES 原生权限或电子签名。
- **集成模式**：将 `.env` 的 `ENABLE_OPERATION_CONFIRMATION` 设为 `false` 并重启服务。聊天请求明确要求执行且参数齐全时，应用自动推进准备、校验和执行，并返回实际结果，网页隐藏确认按钮。明确要求执行前审阅的 LangGraph 请求和已有待确认计划可以用文字回复处理。MES 权限、原生审批与电子签名按业务要求处理。
- **标准确认模式**：应用层确认开启时，默认创建阈值为 20、更新阈值为 3、删除阈值为 0（任意删除需确认）。创建按任务累计判断，普通修改按本次待执行范围判断，工具登记的强制确认规则独立生效。
- **计划与执行分离**：投料、采集、导入、质量等计划型工具先生成本地计划，再按各领域规则校验环境、摘要、时效和现场状态并执行。预览、计划 ID 或 HTTP 成功均不能单独证明业务完成。
- **不明结果保留待核实状态**：写入失败或超时不自动重试；`in_flight` / `unknown` 按原计划取证、对账或人工审计。应用内锁不能提供 MES 全局排他，多个 MES 请求也不组成跨步骤原子事务。
- **后台运行与页面连接分离**：切换聊天、刷新或关闭浏览器后，只要服务进程仍运行，已接受任务可继续；返回原聊天按事件序号恢复。显式停止不会回滚已提交操作，服务重启也不会自动重放遗留事务。
- **签名口令独立输入**：受支持的质量签名使用独立本机页面和短期内存输入，口令不进入聊天或 MCP 参数。当前签名输入要求浏览器与 Web 服务位于同一台机器，具体范围见[签名说明](docs/quality-electronic-signature.md)。

后台任务状态、接口和恢复边界见[后台聊天任务](docs/background-chat-runs.md)；移动失败后的限制见[容器移动与恢复](docs/container-movement-recovery.md)。

## 配置与运行数据

完整模板见 [.env.example](.env.example)，程序默认值见 [config.py](config.py)。下表列出常用项；模板可以覆盖程序默认值，例如 `MAX_TOOL_LOOPS` 在代码中默认 15，模板设为 30。

| 配置 | 程序默认值 / 用途 |
| --- | --- |
| `CAMSTAR_TIMEOUT` / `LLM_TIMEOUT` | MES 请求 30 秒 / 模型请求 45 秒 |
| `CAMSTAR_TRUST_ENV` | `True`；是否沿用系统代理环境，内网直连可明确设为 `False` |
| `AGENT_ENGINE` | `langgraph`；`legacy` 保留为回退路径，执行确认能力有差异 |
| `MAX_TOOL_LOOPS` / `LANGGRAPH_RECURSION_LIMIT` | 默认 15 轮；状态图步数默认按 `MAX_TOOL_LOOPS * 6 + 10` 计算 |
| `READ_QUERY_CONCURRENCY` / `MAX_READ_FAILURES` | 只读并发上限默认 4；连续读取失败上限默认 3 |
| `ENABLE_OPERATION_CONFIRMATION` | 默认 `true`。`false` 用于系统集成，关闭自动触发的聊天确认并隐藏网页确认按钮 |
| `SAFE_CREATE_THRESHOLD` / `SAFE_UPDATE_THRESHOLD` / `SAFE_DELETE_THRESHOLD` | 默认 `20` / `3` / `0` |
| `CHAT_MAX_RUNNING` / `CHAT_MAX_RUNNING_PER_USER` | 单进程同时运行任务默认 4 / 每用户 2 |
| `CHAT_MAX_QUEUED` / `CHAT_MAX_QUEUED_PER_USER` / `CHAT_QUEUE_TIMEOUT` | 默认排队 32 / 每用户 8 / 等待 120 秒 |
| `AGENT_HISTORY_TOKEN_BUDGET` | `0`；关闭应用侧历史预算裁剪，正数显式启用本地估算预算 |
| `UPLOAD_MAX_BYTES` / `EXCEL_MAX_SHEETS` | 通用上传默认 20 MiB / 20 个工作表；具体工具可有更严格限制 |
| `ENABLE_CHAT_CHARTS` / `ENABLE_PERFORMANCE_LOG` | 均默认 `True` |
| `PERF_RETENTION_DAYS` / `CHAT_EVENT_RETENTION_DAYS` / `UPLOAD_RETENTION_DAYS` | 性能日志 90 天 / 聊天事件 30 天 / 上传文件 7 天；`0` 禁用对应清理 |

运行数据主要包括：

| 数据 | 默认位置 |
| --- | --- |
| 用户会话历史 | `data/sessions/` |
| LangGraph 检查点 | `data/langgraph_checkpoints.sqlite`（`LANGGRAPH_CHECKPOINT_DB`） |
| 后台任务及事件 | `data/chat_runs.sqlite`（`CHAT_RUN_DB`） |
| 经验候选与审核结果 | `data/agent_experience.sqlite`（`EXPERIENCE_DB`） |
| 图表快照 | `data/chat_charts.sqlite3`（`CHAT_CHART_DB`） |
| 性能日志 | `data/logs/performance.jsonl` |
| 业务计划、尝试记录和台账 | `data/` 下各领域 SQLite 数据库及相关锁文件 |

当前后台任务调度采用**单 Web worker**，不支持多 worker/多实例共享运行任务。备份和迁移应一并保留配置、会话、检查点、业务计划、尝试记录及锁；不要通过删除事务库或占用记录解决 `unknown`。日志清理不会自动删除业务计划、检查点和会话历史。

Web 会话按 `username` 组织，当前没有独立登录认证体系；外部 MCP 的 Bearer 鉴权不覆盖普通 Web 路由。对外部署需配置访问控制和 HTTPS。普通 MES HTTP 客户端当前使用 `verify=False`，签名专用通道强制校验证书，两条通道的 TLS 行为不同。

### 经验与记忆

工具失败会脱敏、去重并进入经验候选库，经人工审核后才在相关任务中注入；候选不会自动改写 Agent 行为。

```powershell
.\venv\Scripts\python.exe -m agent.experience list
.\venv\Scripts\python.exe -m agent.experience list --status all
```

审核命令、撤销、过期、替代及契约版本迁移见[学习与记忆生命周期](docs/learning-and-memory.md)。Container Start 还会读取项目内的 Start contract 和已知失败资料。修改业务契约后应同步核对 `MEMORY_CONTRACT_VERSION` 及已审核经验的适用性。

## 开发与验证

安装开发依赖并使用 HTTPX 离线守卫运行 Python 回归：

```powershell
.\venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\venv\Scripts\python.exe -m pytest -p scripts.offline_test_guard tests
```

守卫阻止当前测试进程中的真实 HTTPX 网络传输，允许显式 Mock 和 ASGI 测试；它不等于操作系统级网络隔离。部分契约及现场回放用例需要未纳入 Git 的本地归档，干净检出下可能跳过。JavaScript 测试和浏览器验收需另行准备 Node.js、Playwright 及对应浏览器，具体要求见专题文档。`scripts/` 同时包含真实 MES 验收脚本，执行前需核对目标环境、对象和写入范围。

新增工具通常需要：

1. 在 `tools/` 实现业务工具，并通过 `tools/__init__.py` 导入注册。
2. 在 `core/tool_catalog.py` 登记策略，确保 `get_tool_func` 可解析；按需补充 `agent/tool_routing.py` 和能力限制说明。
3. 对写入明确预检、确认、单次尝试、结果核实及不明结果恢复；复用所属领域计划与占用机制。
4. 增加相应回归和契约证据，更新专题文档；现场未验收项单独记录。

## 当前边界与文档导航

- **生产流程**：基础容器的分步进出站、吞吐、两种不良处置、人工分钟落 MES 和整单生产完成已有独立现场验收；原生复合 `MoveOut` 仍有服务端错误。已验收流程明确使用 MoveIn、独立 Thruput、独立 MoveStd，各步骤独立提交。见[生产验收](docs/production-acceptance.md)。
- **质量闭环**：部分检验、损失、批返工和报废已有受限现场证据；审批、电子签名、事件及复杂组合仍有契约、权限或现场验收缺口。见[质量总清单](docs/quality-completion-plan.md)，不以历史工具数量或离线测试数量推断业务完成。
- **SPC 原生链路**：原始参数趋势、本地分析和聊天出图已有真实端到端验证；原生引擎、编译规则、有效控制限、结果适配和自动处置尚未形成完整现场闭环。测试建模和显示字段保存不能证明原生控制图可运行。见[SPC 收尾状态](docs/c6-completion-status.md)。
- **导入与查询**：路线导入限定线性路线，预览后执行，复杂配置有阻断条件；只读编排限定已审核工具与数据集，分页不完整时不生成完整汇总，跨查询不保证事务快照。见[导入计划](docs/import-plans-and-order-progress.md)、[只读编排](docs/read-orchestration.md)。

| 阅读目的 | 文档 |
| --- | --- |
| 查看当前能力缺口与周边开发状态 | [能力缺口](docs/core-capability-gaps.md)、[周边能力进度](docs/core-surrounding-capabilities-roadmap.md) |
| 查看 Modeling 封装顺序与当前开发进度 | [Modeling MCP 开发计划](docs/modeling-mcp-development-plan.md) |
| 理解工具目录、按需加载与生效边界 | [工具加载](docs/tool-loading-and-details.md)、[能力刷新](docs/capability-refresh.md) |
| 排查延迟、查询和图表响应 | [响应性能](docs/response-performance-round.md)、[查询与追溯性能](docs/trace-and-query-performance.md)、[聊天图表](docs/chat-charts.md) |
| 查看发布核对与质量验收入口 | [发布验收记录](docs/c8-release-acceptance.md)、[质量完成清单](docs/quality-completion-plan.md) |
| 查看真实模型多轮评测 | [多轮调用评测](docs/multiturn-evaluation/README.md) |
| 了解早期设计与执行流程 | [初版设计](docs/DESIGN.md)、[MCP 执行流程](docs/mcp_execution_flow.md)；历史文档中的版本、数量和状态需与当前源码及专题更新核对 |

## 许可证与免责声明

本项目基于 [MIT License](LICENSE) 开源。

- **按“现状”提供（AS IS）**：本软件不提供任何明示或暗示的担保（包括但不限于适销性、特定用途适用性及不侵权担保）。在任何情况下，作者或版权持有人均不对因使用本软件或与本软件相关的任何直接、间接、偶然或衍生损失承担责任。
- **生产环境风险提示**：本项目包含面向 MES 的建模及生产/质量写操作，且依赖大模型进行工具编排。任何在测试或生产环境中的部署、授权、参数核对、电子签名与业务验收均由使用方自行评估并承担全部责任，请勿在未经充分验证的生产环境直接启用自动化写操作。
- **商标声明**：Siemens、Opcenter、Camstar 等名称及商标归其各自权利人所有。本项目为独立开源工具，与 Siemens Digital Industries Software 无任何官方关联、授权或背书关系。
