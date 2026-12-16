# Camstar Modeling MCP Agent

面向 **Siemens Opcenter（Camstar）MES** 的自然语言制造工作台与标准化 MCP 工具服务。项目基于 Camstar 原生 **Modeling**、**Shopfloor** 和 **Query** 三大 API，已完成 **14 个业务领域、458 个 MCP 工具**（外部标准目录规范化暴露 **426 个**入口）的完整封装，覆盖主数据建模、工艺路线、工单与容器生产执行、BOM 与投料、设备维护、质量检验与 SPC、变更包管理以及大表历史聚合追溯。

项目同时提供两个入口：
- **内置 Web 制造工作台**：基于 LangGraph 状态图编排领域工具，支持后台异步运行、SSE 断线恢复、执行前确认/自动确认切换、异步图表（`chat_charts`）、交互式分页明细表格与 CSV 导出（`chat_tables`），以及回答评价闭环（Good / Bad Response）。
- **标准化外部 MCP 服务**：通过 Streamable HTTP + Bearer 鉴权向任意外部 MCP 客户端暴露同一套业务工具，内置中文标题、选择边界说明、规范输入契约与统一结构化结果/错误协议（MCP-01 ～ MCP-05）。

> **说明**：能力边界以当前进程注册目录、现场 Camstar API 契约及对应验收文档为准。工具已封装、离线回归通过与真实 MES 现场业务验收属于不同阶段，本文严格区分。

[核心能力全景](#核心能力全景) · [整体架构](#整体架构) · [快速开始](#快速开始) · [外部 MCP 接入](#外部-mcp-接入) · [大历史查询与交互体验](#大历史查询与交互体验) · [安全确认与反馈闭环](#安全确认与反馈闭环) · [开发与验证](#开发与验证)

---

## 核心能力全景

当前共注册 **458 个** MCP 工具（只读 `327` / 创建 `19` / 更新 `93` / 删除 `19`），外部 `standard` 目录暴露 **426 个**规范入口，覆盖以下 **14 个业务分组**：

| 业务分组 | 工具数 | 核心覆盖能力 | 可直接尝试的只读提问 |
| --- | --- | --- | --- |
| **质量与 SPC** (`quality`) | 107 | 抽检任务与检验登记、批报废/返工/数量损失、NCR/CAPA、质量事件全生命周期、审批路由与受控电子签名、参数趋势与本地控制图 | 容器 `C001` 有哪些检验任务和历史记录？ |
| **设备、保养与变更包** (`resource`) | 61 | 设备主数据与状态、保养启停与点检、维修工单、备件申请与领用、RPT 控制限、变更包审批/部署/状态流转、导入导出队列与操作日志 | 查询当前设备运行状态、保养要求与变更包清单 |
| **容器与生产执行** (`container`) | 55 | 单元/组/批次/拼板开工、分步进出站与关闭、分次吞吐报工、人工工时与自动历时、拆批/合批/装拆箱、发运/标签/计时器、电子套件交易 | 容器 `C001` 当前状态、位置与拆合批族谱？ |
| **基础参考与策略** (`reference`) | 40 | 容器层级完整维护、UOM 单位/换算与引用反查、编号规则、产线与产品类型、生产原因与原因组字典 | 查看当前系统已配置的容器层级和 UOM 单位 |
| **BOM、物料与主数据目录** (`material`) | 36 | BOM 维护与版本对比、用料需求核对、模式 2 投料/补投/退换料、电子套件/文档集/员工角色/模板等通用目录维护 | 比较产品 `P001` 不同 BOM 版本的差异 |
| **工单管理** (`mfgorder`) | 30 | 工单建模属性与子表（用料/属性/已执行任务）、开工条件检查、工单进度与工序分布、前后置过程任务、整单生产完成核对 | 工单 `MO001` 的生产进度、完工量和开工条件？ |
| **规格（Spec）** (`spec`) | 29 | 规格完整主属性与子表视图（事务/标签/签名/计时）、规格创建/更新/升版、引用反查、作业指导文档、原生 `SpecMaint` | 查询规格 `SP-001` 的完整配置属性和关联工序 |
| **工艺路线（Workflow）** (`workflow`) | 23 | 路线结构、标准路径与分支步骤、版本对比、建模完整性检查、路线模板复制与受控路线变更 | 检查工艺路线 `WF-01/A` 的步骤顺序与分支 |
| **数据采集** (`collection`) | 20 | 采集定义维护与升版、容器数据采集与核实、容器采集历史与分组采集历史 | 查询容器 `C001` 的数据采集历史 |
| **工序（Operation）** (`operation`) | 16 | 工序主数据维护、禁用事务与排程明细、原生 `OperationMaint` | 查看工序 `OP-010` 的禁用事务和排程配置 |
| **产品（Product）** (`product`) | 13 | 产品建模属性、完整工艺链追溯（产品 → 路线 → 步骤 → 规格 → 工序）与 BOM 绑定 | 产品 `P001` 版本 `A` 经过哪些工序？ |
| **受控只读编排与查询** (`query`) | 12 | 受控多步骤 JSON 计划（`dataset` / `aggregate` SQL 下推聚合 / `call` / `select` / `group` / `join`）、预定义模板（`order_dates` / `step_execution_history`） | `010-CELL-INSP` 这个工步经历过多少容器的执行？ |
| **Excel 批量导入** (`excel`) | 11 | Excel/CSV 线性工艺路线预检、生成不可变导入计划、受控执行与现场对账 | 上传 Excel 后预览工艺路线导入计划 |
| **系统与发现** (`system`) | 5 | 实时能力目录与代码新鲜度检查、领域工具按需加载、跨组只读发现、跨业务对账与服务状态 | 请简要介绍当前支持的系统能力 |

> 示例对象名称请替换为现场真实编号。实时核对当前运行进程的能力目录可调用 `get_capabilities()`（或按领域传 `group="quality"`）。详细清单见 [业务能力清单](docs/capabilities.md) 与 [工具索引](docs/mcp-tool-index.md)。

---

## 整体架构

```mermaid
flowchart TD
    Browser["浏览器：制造助手 / 建模工具台 / 操作记录 / 运行日志与反馈看板"] --> Web["FastAPI · web/"]
    Web --> Runs["后台任务队列与 SSE 事件恢复 · chat_runs.py"]
    Runs --> Agent["Agent：领域路由 / LangGraph / 确认策略 / 经验注入"]
    Agent <--> LLM["支持工具调用的 OpenAI 兼容模型"]
    Agent --> Tools["业务工具层（458 个工具）· tools/"]
    Web --> Workbench["建模工具台 · workbench.py"]
    Workbench --> Tools
    Client["外部 MCP 客户端"] --> Transport["Streamable HTTP + Bearer · mcp_transport.py"]
    Transport --> Directory["标准目录 / 输入规范 / 返回契约 · mcp_directory/inputs/results"]
    Directory --> MCP["FastMCP · tools/__init__.py"]
    MCP --> Tools
    Tools --> Core["基础设施 · core/（HTTP / 策略 / 响应 / 只读编排 / 锁 / 签名）"]
    Core --> Modeling["Camstar Modeling API"]
    Core --> Shopfloor["Camstar Shopfloor API"]
    Core --> Query["Camstar Query API"]
    Agent --> Sidecar["旁路视图与反馈 · chat_charts / chat_tables / response_feedback"]
    Sidecar --> Storage[("SQLite / 会话 / 检查点 / 经验库 / 性能日志")]
    Runs --> Storage
```

### 核心层次与关键模块

| 层次 | 主要职责 | 关键文件 |
| --- | --- | --- |
| **应用与配置** | 服务装配、生命周期管理、环境变量集中配置 | `main.py`、`config.py`、`web/app.py` |
| **Web 与后台任务** | 页面路由、后台任务排队/取消/SSE 重连、表格分页/导出、反馈分析接口 | `web/routes.py`、`web/chat_runs.py`、`web/workbench.py` |
| **Agent 编排** | LangGraph 状态图、领域工具筛选、系统提示词、上下文预算、能力快答与自学习 | `agent/langgraph_runtime.py`、`agent/tool_routing.py`、`agent/prompts.py`、`agent/capability_query.py`、`agent/learning.py` |
| **外部 MCP 治理** | 目录 Profile 过滤、中文标题与边界说明、输入标准化、统一结构化输出与错误码 | `core/mcp_directory.py`、`core/tool_descriptions.py`、`core/mcp_inputs.py`、`core/mcp_results.py` |
| **业务工具层** | 14 个业务领域的预检、查询、只读模板、计划准备、单次提交与回读核实 | `tools/__init__.py`、`tools/modeling_details.py`、`tools/read_templates.py` 及各业务模块 |
| **公共基础设施** | MES Bearer 认证与连接池、智能响应格式化、受控 SQL/DAG 编排、旁路图表/表格、反馈库、防重锁与签名通道 | `core/http_client.py`、`core/response.py`、`core/read_plan.py`、`core/chat_charts.py`、`core/chat_tables.py`、`core/response_feedback.py` |

---

## 目录结构

```text
CamstarModelingMCP/
├── main.py                     # Web 启动入口，默认监听 0.0.0.0:8030
├── config.py                   # 统一环境变量配置
├── .env.example                # 配置模板
├── requirements.txt            # 运行依赖
├── requirements-dev.txt        # 测试与开发依赖
├── agent/                      # LangGraph 运行时、工具路由、提示词、记忆、经验与自学习
├── core/                       # HTTP、工具策略、响应格式化、受控读编排、MCP 协议层、旁路图表/表格、反馈库
├── tools/                      # FastMCP 注册与 14 个领域的业务工具实现
├── web/                        # FastAPI 应用、后台任务流、工具台、签名通道、MCP HTTP 传输
├── static/                     # 原生 HTML/CSS/JS（工作台、分页表格卡片、图表 Worker、日志与反馈看板）
├── Swagger/                    # 归档的 Camstar API Swagger 与扩展契约
├── docs/                       # 能力清单、架构设计、MCP-01~05 优化规范与验收记录
├── tests/                      # 离线单元测试、契约快照校验与回归套件
├── scripts/                    # 离线测试守卫、MCP 描述导出、评测与现场验收脚本
└── data/                       # 运行时数据（SQLite/JSON/日志，自动生成，不提交 Git）
```

---

## 快速开始

### 1. 准备环境

需要可访问的 Camstar API、具备对应权限的 MES 账号，以及支持 Tool Calling 和流式输出的 OpenAI 兼容模型接口（推荐 Python 3.11+，当前开发环境为 Python 3.13）。

```powershell
python -m venv venv
.\venv\Scripts\python.exe -m pip install -r requirements.txt
```

### 2. 配置 `.env`

```powershell
Copy-Item .env.example .env
```

按实际环境填写必要配置：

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

> 未显式填写 `CAMSTAR_SHOPFLOOR_BASE_URL` / `CAMSTAR_QUERY_BASE_URL` 时，程序会自动按 `CAMSTAR_BASE_URL` 推导同级路径。

### 3. 启动服务

必须在项目根目录启动（确保静态资源与 `data/` 相对路径正确）：

```powershell
.\venv\Scripts\python.exe main.py
```

| 入口 | 默认地址 | 说明 |
| --- | --- | --- |
| **制造助手（主页）** | [http://127.0.0.1:8030/](http://127.0.0.1:8030/) | 自然语言对话、快速场景引导卡片、分页明细表与异步图表 |
| **操作记录** | [http://127.0.0.1:8030/records](http://127.0.0.1:8030/records) | 历史对话检索、状态徽标与断点续接 |
| **建模工具台** | [http://127.0.0.1:8030/modeling](http://127.0.0.1:8030/modeling) | 面向建模对象的只读检查与本地计划预览 |
| **运行日志与反馈看板** | [http://127.0.0.1:8030/logs](http://127.0.0.1:8030/logs) | 顶部支持切换 **调用日志（Tracer）** 与 **回答反馈分析 / 好评回归集导出** |
| **外部 MCP 端点** | [http://127.0.0.1:8030/mcp/](http://127.0.0.1:8030/mcp/) | 需将 `ENABLE_MCP_HTTP=True` 并设置 `MCP_API_KEY` |

---

## 大历史查询与交互体验

针对制造现场常见的大表查询与长明细展示痛点，项目做了以下专项优化：

1. **单对象无损返回 vs 集合摘要裁剪分离**
   - 集合列表接口（`list_specs`、`list_products`、`list_mfgorders` 等）超过 `MAX_RESPONSE_LENGTH`（默认 `4000`）时裁剪为关键摘要字段并附带 `returned_count`；
   - 单个对象读取（`get_spec`、`get_product`、`get_mfgorder` 等）使用独立的 `MAX_SINGLE_OBJECT_LENGTH`（默认 `32000`），以紧凑 JSON 无损保留全部主属性（包括 `null` 项），不再因超过 4000 字符被误裁；同时支持通过 `view` 展开子表导航属性。
2. **数据库侧受控聚合下推（`op: "aggregate"`）与预定义模板**
   - `execute_camstar_read_plan` 支持 `op="aggregate"` 直接在 Camstar Query 侧执行受控 `GROUP BY` 与 `COUNT(*)` / `COUNT(DISTINCT)` / `MIN` / `MAX` / `SUM`，突破 500 行原始明细拉取上限；并已纳入 `workflow_steps` 等 9 个审核数据集。
   - `run_camstar_read_template` 内置高频预定义只读模板：
     - `order_dates`：批量核对工单计划开工、MES 生产开工/完成及含关闭容器在内的实际首箱开工日期；
     - `step_execution_history`：按工步名数据库侧精确统计去重容器数、总执行次数与事务类型分布，支持按容器去重（`view="containers"`）或事务流水（`view="transactions"`）查看。
3. **旁路交互式分页表格卡片与 CSV 导出（`chat_tables`）**
   - 当历史或批量查询返回大量明细时，大模型仅接收精确汇总与少量预览行（保持回答快速、低成本、不截断），完整明细（最多 2,000 行）经旁路存入本地 SQLite，在回答正文下方自动渲染**交互式表格卡片**；
   - 支持**表内关键词搜索、点击表头升降序排序、每页 20/50/100 条后端分页、展开/收起**，以及带防公式注入转义的 **UTF-8-BOM CSV 一键导出**（`/api/chat/tables/{id}/export`）。
4. **自适应 Markdown 表格与异步图表（`chat_charts`）**
   - 聊天正文中的 Markdown 表格自动按列宽分级（短标签列不折行、长说明列自然流式换行、宽表自动横向滚动）；
   - 参数趋势、本地 SPC 控制图（I-MR / Xbar-R / p / np / c / u）与工单工序分布通过独立 Web Worker 异步渲染，不阻塞主线程。

---

## 外部 MCP 接入

在 `.env` 中启用 Streamable HTTP 传输并配置独立访问令牌：

```dotenv
ENABLE_MCP_HTTP=True
MCP_HTTP_PATH=/mcp
MCP_TOOL_PROFILE=standard
MCP_API_KEY=replace-with-a-long-random-secret
MCP_ALLOWED_HOSTS=localhost:*,127.0.0.1:*,[::1]:*
MCP_ALLOWED_ORIGINS=
```

启用 `ENABLE_MCP_HTTP=True` 后若未设置 `MCP_API_KEY` 将拒绝启动。客户端连接示例：

```json
{
  "url": "http://127.0.0.1:8030/mcp/",
  "headers": {
    "Authorization": "Bearer <MCP_API_KEY>"
  }
}
```

### 目录 Profile 与 MCP 协议规范（MCP-01 ～ MCP-16）

[MCP-16 查询时效性与长会话复测](docs/mcp-optimization/38-freshness.md)

[MCP-15 固定目录长会话盲测与重复运行](docs/mcp-optimization/35-long-evaluation.md)

[MCP-14 多轮对话评测与客户端接入](docs/mcp-optimization/32-conversation-evaluation.md)

[MCP-13 自然语言与盲测报告](docs/mcp-optimization/30-language-evaluation.md) · [冻结场景](docs/mcp-optimization/27-language-scenarios.csv) · [模型调用记录](docs/mcp-optimization/28-language-results.csv)

使用 `get_capabilities({"adaptive":true,"query":"机台 W-09 趴窝了吗"})` 可按口语、简称或中英文混合表达发现工具。若 `structuredContent.mcp.data.clarification_hint` 提示对象或意图不明确，客户端应先向用户提问。检索词扩展不会改写实际业务入参。

[MCP-12 自适应发现与跨目录评测](docs/mcp-optimization/26-adaptive-discovery.md) · [246 条候选与实测调用记录](docs/mcp-optimization/25-adaptive-results.csv)

支持动态绑定的客户端可用 `get_capabilities({"adaptive":true,"query":"先查设备运行状态，再查工单开工条件","limit":3})`，从 `structuredContent.mcp.data.tools` 读取跨组候选、所属业务目录和输入定义。默认只读。每轮更新候选需要客户端接入，固定列表客户端仍可沿用已有 Profile。

[MCP-11 业务目录与接入示例](docs/mcp-optimization/24-role-catalogs.md) · [426 个标准入口的目录归属](docs/mcp-optimization/22-role-inventory.csv) · [202 条模型评测记录](docs/mcp-optimization/23-role-results.csv)

固定列表客户端可设置 `MCP_TOOL_PROFILE=role:maintenance`，跨业务时用 `role:production,quality`。支持 orders、production、maintenance、quality、materials、modeling、engineering。服务端按名称合并去重。role 仅决定列表和返回格式，不能授予或限制操作权限。

[MCP-10 外部客户端接入与评测](docs/mcp-optimization/21-shopfloor-clients.md) 覆盖固定工具列表、纯文本与结构化返回。制造现场客户端可选 `MCP_TOOL_PROFILE=shopfloor`。建议传递服务端初始化说明，文本与结构化结果任选一个。目录筛选不限制调用权限。

[MCP-09 任务结束检查](docs/mcp-optimization/19-completion-evaluation.md) 提供可选客户端检查、只读纠正和两批 DeepSeek Flash 复测结果。

[MCP-08 多工具协同评测](docs/mcp-optimization/17-workflow-evaluation.md) 记录了 DeepSeek Flash 在 20 个制造任务中的参数传递、异常恢复、任务成功率和 Token 消耗。

| Profile | 暴露工具数 | 说明 |
| --- | --- | --- |
| `standard`（默认） | **426** | 隐藏 21 个 OData 键兼容名、6 个禁用 PATCH、1 个 Excel 预览别名及 4 个明细别名（兼容名仍可通过 `tools/call` 调用） |
| `compact` | **4** | 仅列出发现和诊断入口。适合支持按名称调用未列出工具的客户端 |
| `shopfloor` | **21** | 固定制造现场目录，包含拆批执行。列出的工具以相同 JSON 返回文本和结构化业务契约 |
| `role:maintenance` 等 | **20–25** | 单个常用业务目录，包含写入工具。多个目录组合后数量另计，沿用 shopfloor 双通道契约 |
| `compact:product,workflow` | **31** | 预先展示产品和工作流工具，可替换为需要的分组。适合工具列表固定的客户端 |
| `legacy` / `full` | **458** | 暴露全部已注册工具，适用于依赖旧目录或旧返回格式的客户端 |

**按需发现（MCP-06）**　保留默认配置也能使用。调用 `get_capabilities({"brief":true})` 看分组，再用 `get_capabilities({"query":"工单在制品在哪些工序分布","limit":3})` 搜索，最后用 `get_capabilities({"tool_name":"get_mfgorder_progress"})` 核对参数和限制。搜索默认只读，传 `include_writes=true` 可查看写操作。发现工具不会提交业务请求、授予权限或动态改变客户端工具列表。

需要精简首屏时，在服务端设置 `MCP_TOOL_PROFILE`，重启后让客户端重新读取 `tools/list`。详见 [接入方式与 90 个业务场景评测](docs/mcp-optimization/12-discovery-evaluation.md)。

**外部模型实测（MCP-07）**　使用配置的 DeepSeek 模型执行工具发现、参数生成、隔离调用、结果解读和故障恢复。详见 [三轮对照、评分口径与复现命令](docs/mcp-optimization/14-external-model-evaluation.md) 和 [逐项调用证据](docs/mcp-optimization/13-external-model-results.csv)。离线测试可以回放已保存的记录，重新运行外部模型会产生 API 费用。

- **工具发现与边界说明（MCP-03）**：`tools/list` 提供中文显示名 `title`，首行给出业务用途与易混工具边界，快照见 [外部工具说明表](docs/mcp-optimization/07-external-tool-definitions.csv)。
- **标准输入契约（MCP-04）**：支持 `instance_id` / 按名定位（版本对象支持 `name + revision` 或 `use_ror: true`）、结构化对象/数组入参及统一 `offset / limit` 分页，详见 [标准输入清单](docs/mcp-optimization/08-standard-input-contracts.csv)。
- **统一返回与错误处理（MCP-05）**：标准目录通过 `outputSchema` 输出 `structuredContent.mcp`（含 `status: ok | partial | error | unknown`、`data`、`pages`、`error`、`next_action`），业务失败同时标记 `isError=true`，详见 [返回契约表](docs/mcp-optimization/09-result-contract.md)。
- **单对象多视图查询**：`get_spec`、`get_operation`、`get_product`、`get_mfgorder` 均支持 `view="raw" | "summary"` 及各自子表视图（如 `get_spec` 的 `transactions / labels / signatures / timers`，`get_mfgorder` 的 `materials / attributes / executed_tasks`）。

---

## 安全确认与反馈闭环

### 1. 执行确认、后台运行与恢复
- **策略显式登记**：[tool_catalog.py](core/tool_catalog.py) 为每个工具登记领域、读写类型与强制确认规则。
- **双模式确认**：
  - **标准确认（默认 `ENABLE_OPERATION_CONFIRMATION=true`）**：LangGraph 在高风险写操作或超阈值修改前暂停并展示原参数与业务影响，确认后从检查点继续（默认阈值：创建 20 / 更新 3 / 删除 0，任意删除需确认）；网页端也支持单会话切换确认模式；
  - **集成模式（`ENABLE_OPERATION_CONFIRMATION=false`）**：参数齐全且用户明确要求执行时自动推进，但 MES 原生权限、审批与电子签名要求不变。
- **计划与执行分离、绝不盲目重试**：投料、采集、导入、质量等写操作采用“准备计划 → 校验摘要/现场 → 单次提交 → 回读核实”链路；超时或 `unknown` 结果保留占用与证据，永不自动重发。
- **独立签名通道**：支持的质量电子签名通过独立本机页面短期内存输入口令，口令不进入聊天记录或 MCP 参数（详见 [签名说明](docs/quality-electronic-signature.md)）。
- **后台任务持久化**：聊天请求由服务端后台执行，切换会话或刷新浏览器可按 SSE 事件序号无损恢复。

### 2. Good / Bad Response 评价闭环与经验库
每条助手回答底部提供紧凑操作栏（**复制 / 重新生成 / 👍 Good response / 👎 Bad response / 相对时间**），评价结果与系统自学习引擎深度打通（**绝不自动改写 System Prompt 或放宽写权限**）：
- **👎 Bad response**：可选勾选 4 类 MES 原因标签（`工具选错/漏查`、`数据/口径不对`、`信息不全/格式差`、`报错多/太慢`）与文字说明，支持当场 **“按此反馈重试”**；后台自动脱敏记录完整工具调用链并进入 `learning_feedback` 待审队列。若某条已激活的 `learned_knowledge` 规则关联回答累计收到 3 次 👎，自动置为 `stale` 待人工复核。
- **👍 Good response**：一键静默记录，沉淀工具维度好评率，并可在 `/logs` 页面的 **“回答反馈”** 看板中一键导出脱敏 **好评回归评测集 JSON**（`/api/feedback/export-golden`），用于后续 Prompt/模型迭代回归。
- **经验候选人工审核**：可在 `/logs` 看板中将差评一键 **“转为经验规则候选”**，或使用 CLI 审核：

```powershell
.\venv\Scripts\python.exe -m agent.experience list
.\venv\Scripts\python.exe -m agent.experience list --status all
```

---

## 常用配置与运行数据

完整配置模板见 [.env.example](.env.example)，代码默认值见 [config.py](config.py)。

| 常用配置项 | 默认值 / 说明 |
| --- | --- |
| `CAMSTAR_TIMEOUT` / `LLM_TIMEOUT` | MES 请求 `30s` / 模型请求 `45s` |
| `MAX_RESPONSE_LENGTH` / `MAX_SINGLE_OBJECT_LENGTH` | 列表摘要裁剪 `4000` 字符 / 单对象完整属性上限 `32000` 字符 |
| `AGENT_ENGINE` / `MAX_TOOL_LOOPS` | 默认 `langgraph` / `15` 轮（`.env.example` 可覆盖） |
| `READ_QUERY_CONCURRENCY` / `MAX_READ_FAILURES` | 只读并发 `4` / 连续读取失败熔断 `3` |
| `ENABLE_OPERATION_CONFIRMATION` | 默认 `true`；`false` 为集成自动推进模式 |
| `ENABLE_CHAT_CHARTS` / `ENABLE_CHAT_TABLES` | 旁路图表与分页表格卡片开关，均默认 `True` |
| `ENABLE_PERFORMANCE_LOG` | 性能日志采集开关，默认 `True` |
| `PERF_RETENTION_DAYS` / `CHAT_EVENT_RETENTION_DAYS` / `UPLOAD_RETENTION_DAYS` | 默认 `90` / `30` / `7` 天（`0` 禁用清理） |

| 运行数据 | 默认路径 |
| --- | --- |
| 用户会话历史 | `data/sessions/` |
| LangGraph 检查点 | `data/langgraph_checkpoints.sqlite` |
| 后台任务与 SSE 事件 | `data/chat_runs.sqlite` |
| 经验候选、自学习知识库与回答反馈 | `data/agent_experience.sqlite` |
| 旁路图表快照 / 旁路分页表格快照 | `data/chat_charts.sqlite3` / `data/chat_tables.sqlite3` |
| 性能日志 | `data/logs/performance.jsonl` |
| 各领域业务计划与尝试锁 | `data/*_plans.sqlite3` |

> 当前后台任务调度面向单 Web worker 部署；备份与迁移请保留完整 `data/` 目录与 `.env`。Web 路由未内置独立登录鉴权（仅外部 MCP 端点启用 Bearer 鉴权），对外网或共享局域网部署请配置反向代理鉴权与 HTTPS。

---

## 开发与验证

安装开发依赖并使用离线网络守卫运行全部 Python 回归测试：

```powershell
.\venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\venv\Scripts\python.exe -m pytest -p scripts.offline_test_guard tests
```

修改外部 MCP 工具描述或输入 schema 后，需运行快照导出脚本保持契约一致：

```powershell
$env:PYTHONPATH = "."; .\venv\Scripts\python.exe scripts\export_mcp_descriptions.py
```

### 专题文档导航

| 主题 | 文档入口 |
| --- | --- |
| 业务能力与工具索引 | [业务能力清单](docs/capabilities.md)、[工具索引](docs/mcp-tool-index.md) |
| MCP-01～05 外部协议规范 | [优化总计划](docs/mcp-optimization/optimization-plan.md)、[工具说明表](docs/mcp-optimization/07-external-tool-definitions.csv)、[输入契约](docs/mcp-optimization/08-standard-input-contracts.csv)、[返回契约](docs/mcp-optimization/09-result-contract.md) |
| 现场验收与当前边界 | [生产验收](docs/production-acceptance.md)、[质量总清单](docs/quality-completion-plan.md)、[SPC 收尾状态](docs/c6-completion-status.md)、[发布验收](docs/c8-release-acceptance.md) |
| 架构与核心专题 | [只读编排](docs/read-orchestration.md)、[后台任务](docs/background-chat-runs.md)、[聊天图表](docs/chat-charts.md)、[学习与记忆](docs/learning-and-memory.md)、[电子签名](docs/quality-electronic-signature.md) |

---

## 许可证与免责声明

本项目基于 [MIT License](LICENSE) 开源，按“现状（AS IS）”提供，不提供任何明示或暗示的担保。

- **生产环境风险提示**：本项目包含面向 MES 的建模及生产/质量写操作，且依赖大模型进行工具编排。任何在测试或生产环境中的部署、授权、参数核对、电子签名与业务验收均由使用方自行评估并承担全部责任。
- **商标声明**：Siemens、Opcenter、Camstar 等名称及商标归其各自权利人所有。本项目为独立开源工具，与 Siemens Digital Industries Software 无任何官方关联、授权或背书关系。
