# Camstar MCP

**Camstar MCP 以 Siemens Opcenter Execution Electronics 2604（EXEL 2604）为核心封装和维护版本。** 项目基于 Opcenter 原生的 Modeling、Shopfloor 和 Query API，将 MES 主数据建模、电子制造与现场生产执行、批量建单/开工/导入、以及受控业务查询分析能力封装为标准 MCP 工具，供外部应用、AI Agent 和 MCP 客户端调用。

![Opcenter Execution Electronics 2604](https://img.shields.io/badge/Opcenter-EXEL%202604-007D80)
![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB)
![MCP Streamable HTTP](https://img.shields.io/badge/MCP-Streamable%20HTTP-263238)
[![Apache License 2.0](https://img.shields.io/badge/License-Apache%202.0-3B7352)](LICENSE)

[版本选择](#版本选择) · [核心能力](#核心能力) · [调用架构](#调用架构) · [快速部署](#快速部署) · [客户端接入](#客户端接入) · [工具调用示例](#工具调用示例) · [配置与安全](#配置与安全)

## 版本选择

| Opcenter 产品 | GitHub 分支 | 适用范围 |
| --- | --- | --- |
| **Opcenter Execution Electronics 2604** | [`OpcenterEXEL2604`](https://github.com/yanghengde/CamstarModelingMCP/tree/OpcenterEXEL2604) | 核心开发与维护分支，本文对应版本 |
| Opcenter Execution Core 2604 | [`OpcenterEXCR2604`](https://github.com/yanghengde/CamstarModelingMCP/tree/OpcenterEXCR2604) | Core 2604 独立封装，请使用该分支的代码和配置 |

请按现场安装的产品选择分支。两个版本的业务对象、接口和可用功能可能不同。下文的工具数量、部署示例和调用参数均以 **Electronics 2604** 为准。

## 核心能力

Electronics 2604 分支注册了 **474 个 MCP 工具**，划分为 **14 个业务组**；默认 `standard` 目录展示 **442 个标准化入口**。客户端通过 `tools/list` 获取工具和输入契约，通过 `tools/call` 执行业务操作。内置 Web 工作台提供自然语言联调、建模工具台、分页明细表与图表展示，外部客户端可直接对接 MCP 服务。

### 原生接口与覆盖范围

| 原生接口 | 服务组 / 具体接口覆盖 | 核心用途 |
| --- | --- | --- |
| **Modeling API** | 780 组 / 5,112 条接口（具体接口全覆盖） | 维护 MES 主数据、工艺路线、BOM、设备与工厂模型、电子套件主数据、原生维护事件及变更包关联 |
| **Shopfloor API** | 306 组 / 1,775 条非抽象业务接口（具体接口全覆盖；62 条抽象基类仅提供只读契约校验） | 执行容器开工、进出站、报工与工时、拆合批与装拆箱、投退料、电子套件制造事务、质量检验/事件/审批、设备维修保养与受控审批实例更新 |
| **Query API** | 75 组 / 221 条接口（全覆盖） | 查询在制分布、工单进度与日期、设备吞吐、事务履历、多层族谱追溯、User Query / Advanced Query 与受控只读编排分析 |

### 制造业务场景

| 场景 | 具备的核心能力 |
| --- | --- |
| **产品与工艺建模** | 产品 → 工艺路线 → 步骤/分支 → 工艺规范 → 工序全链路查询与维护；版本对比、BOM 差异对比、建模引用完整性检查与反查 |
| **工单与生产准备** | 工单属性与用料查询、活动工单总进度与单单工步分布、开工就绪检查、前后置过程与待办任务、工单计划/首箱日期、生产汇总与整单完工就绪评估 |
| **现场执行与电子制造** | 单容器与大工单批量开工、分步进出站与出站诊断、吞吐报工与不良处置（记录/报废）、人工工时与自动历时、拆批/合批/装拆箱/转移/序列化/分切/计时器；拼板开工、产品转换、供料器/载具装卸、组件局部卸载、电子缺陷与物料队列交易 |
| **大批量创建与 Excel 导入** | **大工单批量创建容器**（按前缀+数量或清单一次预检创建最多 2,000 个独立容器，单次确认 + 受控并发 + 分批 SQL 核对）；**对话式批量创建主数据**（无需 Excel，支持工单/产品/规范/工序/设备/工厂/原因码等 36 类对象一次最多 500 个）；**通用 Excel/CSV 批量导入**（智能识别与映射 17 类建模对象，逐阶段预览与核对） |
| **质量、抽检、审批与 SPC** | 抽样计划与检验任务、整批/单容器数量损失与报废/返工、NCR/CAPA 全流程、质量事件草稿/资料/日志/检查表/关闭、审批路由/转派/委托/角色替代与受控电子签名、SPC 数据源发现/参数原始走势/本地控制图判异 |
| **设备、保养与变更包** | 工厂层级与主数据维护、设备运行状态/事件历史/吞吐与采集历史、保养要求启停与维护类激活、维修工单与备件、RPT 控制限、变更包创建/成员/状态/审批/部署/激活、建模导入导出队列与表单动作检查 |
| **生产追溯与受控只读分析** | 容器单跳父子追溯与多层递归族谱、投料与事务冲销历史；受控多步骤 JSON 编排查询（`dataset` / SQL 下推 `aggregate` / `join` / `group`）与预置业务模板（`active_order_progress` / `order_dates` / `product_wip_progress` / `step_execution_history`） |
| **受控写入与审计治理** | 高风险写操作统一采用“只读预检生成不可变计划（`plan_id` + `plan_digest`）→ 单次确认提交 → 只读现场核对（`reconcile` / `verify`）”闭环，内置连续失败熔断、防重放锁与未知结果禁重发保护；受限原生/带键 PUT/根 POST 路径支持部署端单次审批摘要与严格 TLS 证书校验 |

<details>
<summary>查看 14 个业务组及注册工具数量（共 474 个）</summary>

| 业务组 | 注册数 | 代表能力 |
| --- | ---: | --- |
| **质量与 SPC** (`quality`) | 111 | 抽检任务与检验登记、批报废/返工/数量损失、NCR/CAPA、质量事件全生命周期、审批路由/委托与受控电子签名、参数原始趋势与本地控制图 |
| **容器与生产执行** (`container`) | 62 | 单容器与大工单批量开工（最多 2,000 个）、单元/组/批次/拼板开工、分步进出站与诊断、吞吐报工与工时、拆批/合批/装拆箱/序列化/分切、计时器、电子套件与物料队列交易、Shopfloor 表单动作检查与受控审批实例更新/根事务提交 |
| **设备、保养与变更包** (`resource`) | 61 | 工厂层级与主数据、设备主数据与运行状态、保养启停与维护类激活、维修工单与备件、RPT 控制限、变更包审批/部署/状态流转、导入导出队列控制、SignalR 广播与操作日志 |
| **BOM、物料与主数据目录** (`material`) | 40 | BOM 维护与版本对比、用料需求核对、多模式投料/补投/退换料、36 类主数据对话式批量创建（最多 500 个）、通用与扩展目录读写/升版/原生维护事件与基类维护 |
| **基础参考与策略** (`reference`) | 40 | 容器层级完整维护与字段契约、UOM 单位/换算与引用反查、编号规则、产线与产品类型、各类生产原因与原因组字典 |
| **工单管理** (`mfgorder`) | 30 | 工单属性与用料/任务子表、开工条件检查、工单进度与全单工步分布、前后置过程与待办任务、报工台账/工时与整单完工就绪核对 |
| **规格（Spec）** (`spec`) | 29 | 规格完整属性与子表视图（事务/标签/签名/计时）、规格创建/更新/升版、引用反查、作业指导文档下载与上传预查、原生 `SpecMaint` |
| **工艺路线（Workflow）** (`workflow`) | 23 | 路线结构、标准路径与分支/子流程步骤、版本对比、建模完整性检查、线性路线模板复制与受控路线变更 |
| **数据采集** (`collection`) | 20 | 采集定义维护与升版、容器待采集要求与值校验、普通/分组数据采集提交、历史记录与核对 |
| **工序（Operation）** (`operation`) | 16 | 工序主数据维护、禁用事务与排程明细、原生 `OperationMaint` |
| **产品（Product）** (`product`) | 13 | 产品建模属性、完整工艺链追溯（产品 → 路线 → 步骤 → 规格 → 工序）与 BOM 绑定 |
| **受控只读编排与查询** (`query`) | 13 | 受控多步骤 JSON 编排计划、预定义业务模板、User Query / Advanced Query / Inquiry 查询、AdHoc 只读 SQL 与 Query 受控带键更新 |
| **Excel 批量导入** (`excel`) | 11 | 通用 Excel/CSV 智能识别与字段映射（17 类建模对象）、工作流导入预览、不可变计划执行与现场对账 |
| **系统与发现** (`system`) | 5 | 实时能力目录与代码新鲜度检查、领域工具按需加载、Shopfloor 全量服务上下文查询、跨业务批量对账与服务状态 |

统计包含隐藏/兼容入口。外部客户端实际可见的工具及参数以运行中服务返回的 `tools/list` 为准。

</details>

[业务能力清单](docs/capabilities.md) · [工具索引](docs/mcp-tool-index.md) · [Swagger 全量映射审计](docs/swagger-mcp-audit.md)

## 调用架构

外部客户端通过 Streamable HTTP 和 Bearer 认证接入 FastMCP，再由业务工具访问 Opcenter。内置 Web 工作台通过 Agent 或建模工具台复用同一套工具。图中模型、会话与反馈组件服务于内置演示路径。

```mermaid
flowchart TD
    Browser["浏览器：制造助手 / 建模工具台 / 操作记录 / 运行日志与反馈看板"] --> Web["FastAPI · web/"]
    Web --> Runs["后台任务队列与 SSE 事件恢复 · chat_runs.py"]
    Runs --> Agent["Agent：领域路由 / LangGraph / 确认策略 / 经验注入"]
    Agent <--> LLM["支持工具调用的 OpenAI 兼容模型"]
    Agent --> Tools["业务工具层（474 个工具）· tools/"]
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
    Sidecar --> Storage[("SQLite / 批量与事务计划 / 会话 / 检查点 / 经验库 / 日志")]
    Runs --> Storage
```

## 快速部署

以下示例使用 Windows PowerShell。建议使用 Python 3.11 或更高版本，并准备可访问的 Opcenter 服务地址和具备相应业务权限的 MES 账号。

### 1. 获取代码并安装依赖

```powershell
git clone --branch OpcenterEXEL2604 https://github.com/yanghengde/CamstarModelingMCP.git
Set-Location CamstarModelingMCP
python -m venv venv
.\venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
```

已有部署请保留现有 `.env`。Core 2604 用户在克隆时将分支名替换为 `OpcenterEXCR2604`，随后按该分支的说明部署。

### 2. 配置 Opcenter 连接

编辑项目根目录的 `.env`，填写现场地址及 MES 凭据。以下示例假设三个接口部署在同一主机，若现场路径不同，请分别填写实际 URL。

```dotenv
CAMSTAR_SERVER_ORIGIN=https://your-camstar-host
CAMSTAR_BASE_URL=${CAMSTAR_SERVER_ORIGIN}/Modeling
CAMSTAR_SHOPFLOOR_BASE_URL=${CAMSTAR_SERVER_ORIGIN}/Shopfloor
CAMSTAR_QUERY_BASE_URL=${CAMSTAR_SERVER_ORIGIN}/Query
CAMSTAR_USERNAME=your-username
CAMSTAR_PASSWORD=your-password
```

如使用部署端单次审批写入链路（Modeling 受限写/升版、Shopfloor 带键 PUT/受限根 POST、Query 带键 PUT），请在 `.env` 中配置可信 CA 证书链 `CAMSTAR_CONNECTION_CA_FILE` 与审批清单目录 `CAMSTAR_APPROVED_REQUEST_DIR`。

### 3. 启用 MCP 服务

在同一份 `.env` 中配置外部访问。将 `MCP_API_KEY` 替换为独立生成的随机密钥。下列主机列表用于本机联调。

```dotenv
ENABLE_MCP_HTTP=True
# 仅对外提供 MCP 服务时设为 False，隐藏 Web 界面/日志/记录路由（也无需配置 LLM_API_KEY）
ENABLE_WEB_UI=True
# 初期上线或只读分析场景可设为 True，在协议层隐藏并拦截所有写入类工具
MCP_READ_ONLY=False
MCP_HTTP_PATH=/mcp
MCP_TOOL_PROFILE=standard
MCP_API_KEY=replace-with-a-long-random-secret
MCP_ALLOWED_HOSTS=localhost:*,127.0.0.1:*,[::1]:*
MCP_ALLOWED_ORIGINS=
```

默认配置关闭 MCP HTTP 入口。启用后若未设置 `MCP_API_KEY`，服务会拒绝启动。外部客户端仅需获得 MCP 地址和访问令牌，MES 账号保留在服务端。

### 4. 启动与一键只读自检

在项目根目录执行以下命令启动服务：

```powershell
.\venv\Scripts\python.exe main.py
```

服务默认监听 `0.0.0.0:8030`，健康检查地址为 `http://127.0.0.1:8030/health`，本机 MCP 地址为 `http://127.0.0.1:8030/mcp/`。部署完成后可运行只读自检脚本，快速校验 `.env` 配置、TLS 证书、Camstar 三类 API 连通性以及 `/health` 与 `/mcp/` 鉴权状态（全程不执行任何写操作）：

```powershell
.\venv\Scripts\python.exe -m scripts.verify_deployment --mcp-url http://127.0.0.1:8030
```

向其他主机开放前，请先检查[配置与安全](#配置与安全)。

## 客户端接入

### 连接与验证

在支持 Streamable HTTP 的 MCP 客户端中填写服务地址和请求头。以下 JSON 展示连接参数，具体配置文件的外层结构由客户端决定。

```json
{
  "url": "http://127.0.0.1:8030/mcp/",
  "headers": {
    "Authorization": "Bearer <MCP_API_KEY>"
  }
}
```

1. 连接后完成 `initialize` 和初始化通知。支持服务端说明的客户端可将 `instructions` 传给模型。
2. 调用 `tools/list` 检查目录。在默认 `standard` 配置下应能看到 `get_mcp_server_status` 和 `get_capabilities`。
3. 先用下列 `tools/call` 参数验证 MCP 连接。该工具返回服务与协议版本，不访问 MES。
4. 再用[工单进度示例](#查询工单进度)核对一张已知工单，确认 MES 地址、身份认证、业务权限和返回数据。

```json
{
  "name": "get_mcp_server_status",
  "arguments": {}
}
```

### 选择工具目录

通过服务端 `MCP_TOOL_PROFILE` 选择目录。修改配置后重启服务，并让客户端重新读取 `tools/list`。

| 配置 | 可见入口 | 适用场景 |
| --- | ---: | --- |
| `standard` | 442 | 默认选择，提供标准输入定义和结构化返回 |
| `shopfloor` | 21 | 现场生产固定工具列表，含拆批执行 |
| `role:maintenance` | 按业务组 | 按岗位提供固定列表，可用 `role:production,quality` 合并多个业务组 |
| `compact` | 4 | 客户端支持按名称调用列表以外的工具，可先发现再调用 |
| `compact:product,workflow` | 31 | 预先列出产品与工艺路线工具 |
| `legacy` / `full` | 474 | 需要完整注册目录（含隐藏审批/兼容入口）或旧返回格式的客户端 |

`role:` 支持 `orders`、`production`、`maintenance`、`quality`、`materials`、`modeling`、`engineering`。**目录控制展示范围，不能用作权限隔离。** 实际操作权限需在接入层和 MES 侧控制。

### 常见连接问题

| 现象 | 优先检查 |
| --- | --- |
| 找不到 MCP 端点 | 检查 `ENABLE_MCP_HTTP`、端口、`MCP_HTTP_PATH` 和代理转发路径 |
| 认证失败 | 核对 Bearer 令牌及代理是否转发 `Authorization` 请求头 |
| 本机可用，外部连接失败 | 核对访问域名、端口、允许的主机及来源、HTTPS 和网络策略 |
| 服务状态正常，业务工具失败 | 核对 MES 接口地址、账号权限、对象名称及版本 |
| 审批契约或受限通道提示证书校验失败 | 核对自签名/内网 CA 证书链并配置 `CAMSTAR_CONNECTION_CA_FILE` |

## 工具调用示例

以下示例均为 `standard` 目录中可用的只读/预检调用，展示 MCP `tools/call` 的 `params` 内容。请将示例名称和版本替换为现场数据。

### 发现工具

```json
{
  "name": "get_capabilities",
  "arguments": {"query": "工单生产进度", "limit": 3}
}
```

默认搜索只读工具。可传 `brief=true` 查看业务组，或传 `tool_name` 查询指定工具的详细定义。调用前请核对 `inputSchema` 中的必填项和可选参数。

### 查询指定版本的产品

```json
{
  "name": "get_product",
  "arguments": {"name": "PCB-100", "revision": "A", "view": "summary"}
}
```

### 查询工单进度

```json
{
  "name": "get_mfgorder_progress",
  "arguments": {"mfgorder_name": "MO-001", "limit": 10}
}
```

### 查询设备运行状态

```json
{
  "name": "get_resource_operational_state",
  "arguments": {"resource_name": "SMT-01"}
}
```

### 查询容器最近五条事务

```json
{
  "name": "get_container_history",
  "arguments": {"container_name": "LOT-001", "start_row": 1, "limit": 5}
}
```

### 预检大工单批量创建容器（只读计划，不写入）

```json
{
  "name": "prepare_bulk_container_start",
  "arguments": {
    "mfgorder_name": "MO-001",
    "level_name": "UNIT",
    "owner_name": "OWNER-01",
    "start_reason_name": "NORMAL",
    "prefix": "SN2026",
    "count": 1000,
    "qty_per_container": 1
  }
}
```

确认返回的 `plan_id`、`plan_digest`、首尾编号及工单余量后，再调用 `execute_bulk_container_start` 单次授权批量创建，并用 `reconcile_bulk_container_start_plan` 核对现场结果。

### 预检批量创建主数据对象（只读计划，不写入）

```json
{
  "name": "prepare_bulk_modeling_create",
  "arguments": {
    "entity": "Resources",
    "prefix": "SMT-EQ",
    "count": 20,
    "description_template": "SMT 产线设备 {name}"
  }
}
```

确认计划摘要后，再调用 `execute_bulk_modeling_create` 批量创建，并用 `reconcile_bulk_modeling_create_plan` 核对现场结果。

### 读取结果与处理错误

标准目录下先检查 `isError`，再读取 `structuredContent.mcp`。`shopfloor` 目录的文本与结构化通道提供相同的业务契约，客户端选择其中一个即可。

| `status` | 客户端处理 |
| --- | --- |
| `ok` | 读取 `data`，核对对象与请求范围 |
| `partial` | 检查 `complete`、`pages` 和 `next_action`，有续页参数时保留原筛选条件继续读取 |
| `error` | 查看 `error.code` 和 `error.message`，仅对 `retryable=true` 的读取操作重试 |
| `unknown` | 先核实现场执行记录和计划状态，避免重复提交写操作 |

## 内置测试与演示

Web 工作台提供工具联调、自然语言问答、分页表格和图表演示。要使用内置问答，在 `.env` 中配置支持工具调用和流式输出的 OpenAI 兼容模型接口。外部 MCP 客户端可以自行选择模型。

```dotenv
LLM_BASE_URL=https://your-model-host/v1
LLM_API_KEY=your-model-api-key
LLM_MODEL=your-model-name
```

| 本机页面 | 用途 |
| --- | --- |
| [制造助手](http://127.0.0.1:8030/) | 体验自然语言查询与批量预检，例如“查看工单 MO-001 的在制容器分布” |
| [建模工具台](http://127.0.0.1:8030/modeling) | 检查建模对象、预览操作计划 |
| [操作记录](http://127.0.0.1:8030/records) | 查阅历史会话与任务进度 |
| [运行日志](http://127.0.0.1:8030/logs) | 排查调用问题、查看演示反馈 |

## 配置与安全

- **多模式认证与 Camstar 权限绑定（兼容 ManufacturingAgents）**。外部 `/mcp` 支持 5 种低延迟内存认证模式，按单请求 `ContextVar` 隔离 Camstar 身份并复用无 Cookie 的 TCP/TLS Keep-Alive 连接池（避免并发串号且不增加握手开销）：
  - **共享服务令牌（`MCP_API_KEY`）**：兼容 `service_account` 及 `tools/list` 同步。
  - **多客户端/多岗位映射（`MCP_CLIENTS_FILE`，参考 [docs/mcp-clients.example.json](docs/mcp-clients.example.json)）**：不同 Bearer Token 分别绑定独立的 Camstar 最小权限账号、`profile` 与 `read_only` 门禁。
  - **个人外部凭证透传（`MCP_ALLOW_USER_CREDENTIAL_AUTH=True`）**：直接对接 ManufacturingAgents 的 `user_credential` 模式（`Authorization: Bearer <个人 Camstar 密码或 Base64 Token>` + `X-Acting-User: <用户名>`），以真实员工权限与审计身份访问 Camstar，绝不回退默认账号。
  - **双头网关模式（`MCP_ALLOW_CAMSTAR_HEADER_OVERRIDE=True`）**：已通过 `MCP_API_KEY` / `MCP_CLIENTS_FILE` 鉴权的平台可通过 `X-Camstar-Auth`（或 `X-Camstar-Username` + `X-Camstar-Password`）按请求切换 Camstar 用户。
  - **企业 OIDC / SSO 透传（`MCP_OIDC_JWKS_URL`）**：对接 ManufacturingAgents 的 `sso_passthrough` 模式，JWKS 公钥驻留内存缓存验签，支持直传 Camstar 或通过 `MCP_CLIENTS_FILE` 映射账号。
- **Swagger 元数据与业务权限解耦**。所有 `/api/*` 业务读写严格遵循当前用户的 Camstar RBAC 权限；若普通用户缺少只读 `/swagger/*` 权限，可按需开启 `CAMSTAR_SWAGGER_METADATA_FALLBACK=True` 并配置只读元数据账号（`CAMSTAR_METADATA_USERNAME` / `PASSWORD`），仅用于拉取只读接口定义，绝不用于业务读写。
- **访问边界与无头部署**。仅提供外部 MCP 服务时，建议设置 `ENABLE_WEB_UI=False`，此时服务端仅暴露 `/health` 和 `/mcp`（不挂载 Web 工作台、日志与操作记录路由，也无需配置 `LLM_API_KEY`）。对外部署时请使用 HTTPS，并严格配置 `MCP_ALLOWED_HOSTS` 与 `MCP_ALLOWED_ORIGINS`。
- **只读门禁与外部调用审计**。需要严格只读接入时可设置 `MCP_READ_ONLY=True`（全局硬门禁，不可被单客户端配置放宽）。外部 `/mcp` 的每次 `tools/call` 默认以 JSONL 记录至 `MCP_AUDIT_LOG_PATH`（默认 `data/mcp_audit.jsonl`），包含 `auth_mode`、`client_id`、`camstar_user` 及脱敏参数，不落盘密码与令牌原文。
- **凭据与 TLS 证书**。分别保管 MES 账号、MCP 令牌和演示模型密钥，勿将真实凭据提交到仓库。生产环境建议开启 `CAMSTAR_VERIFY_SSL=True` 或配置内网 CA 证书链 `CAMSTAR_CONNECTION_CA_FILE`；受限部署审批通道与电子签名通道始终强制 HTTPS 证书校验。
- **运行数据与监控**。服务提供轻量级 `GET /health` 健康检查接口供负载均衡或容器探针使用。内置后台任务按单 Web worker 部署，`data/` 保存业务计划、批量任务审计、MCP 调用审计日志、会话与检查点，迁移前请连同 `.env` 安全备份。

完整配置见 [.env.example](.env.example)，默认值见 [config.py](config.py)。

## 项目结构

```text
CamstarModelingMCP/
├── main.py          # 服务启动入口
├── config.py        # 环境变量与默认配置
├── tools/           # FastMCP 注册及各业务领域/批量工具封装
├── core/            # MES 请求、工具策略、输入与返回契约、只读编排
├── web/             # MCP HTTP 传输、FastAPI 应用及 Web 路由
├── agent/           # 内置问答、领域路由与安全确认编排
├── static/          # Web 工作台前端资源
├── Swagger/         # Camstar API 接口资料
├── docs/            # 业务清单、Swagger 映射审计和接口文档
├── tests/           # 自动化测试
├── scripts/         # 开发、审计与验证脚本
└── data/            # 本地运行数据与批量计划审计库
```

## 许可证与免责声明

本项目采用 [Apache License 2.0](LICENSE)，按现状提供。生产环境的部署、权限配置、业务数据核对和现场验收由使用方负责。

Siemens、Opcenter、Camstar 等名称及商标归各自权利人所有。本项目为独立开源项目，与 Siemens Digital Industries Software 无官方关联，未获得其官方授权或背书。
