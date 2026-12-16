# Camstar MCP

**Camstar MCP 以 Siemens Opcenter Execution Electronics 2604（EXEL 2604）为核心封装和维护版本。** 项目基于 Opcenter 原生的 Modeling、Shopfloor 和 Query API，将 MES 建模、现场生产执行和业务查询能力封装为标准 MCP 工具，供外部应用、AI Agent 和 MCP 客户端调用。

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

Electronics 2604 分支注册了 **458 个工具**，分为 **14 个业务组**。默认 `standard` 目录展示 **426 个入口**。客户端通过 `tools/list` 获取工具和输入定义，通过 `tools/call` 执行业务操作。内置 Web 问答用于联调、测试与演示，外部客户端可直接调用 MCP 工具。

### 原生接口与业务范围

| 原生接口 | 主要用途 | 典型操作 |
| --- | --- | --- |
| **Modeling API** | 维护 MES 主数据和工艺配置 | 查询产品版本、维护工序与规范、配置工艺路线和 BOM |
| **Shopfloor API** | 执行制造现场事务 | 容器开工、进出站、投料、报工、检验登记、拆批与合批 |
| **Query API** | 读取生产数据与历史记录 | 查询在制分布、设备吞吐、事务履历和生产追溯数据 |

### 制造业务场景

| 场景 | 可用能力 |
| --- | --- |
| 产品与工艺建模 | 从产品追溯到路线、步骤、规范和工序，比较版本及 BOM 差异 |
| 工单与生产准备 | 检查开工条件、核对用料需求、查看工单任务和完工证据 |
| 现场执行与物料 | 管理容器流转、投退料、拆合批、装拆箱、工时与生产数量 |
| 质量与数据采集 | 配置采集项，查询抽样检验、SPC、NCR、CAPA 和质量事件 |
| 设备与维护 | 查询设备运行状态和吞吐明细，管理保养、维修工单和备件 |
| 生产追溯与分析 | 追溯容器上下游、投料和事务历史，按业务条件汇总查询 |
| 批量建模与变更 | 预检 Excel/CSV 工艺路线，生成导入计划，跟踪变更包审批和部署 |

<details>
<summary>查看 14 个业务组及注册工具数量</summary>

| 业务组 | 注册数 | 代表能力 |
| --- | ---: | --- |
| **质量与 SPC** (`quality`) | 107 | 抽检任务与检验登记、批报废/返工/数量损失、NCR/CAPA、质量事件全生命周期、审批路由与受控电子签名、参数趋势与本地控制图 |
| **设备、保养与变更包** (`resource`) | 61 | 设备主数据与状态、保养启停与点检、维修工单、备件申请与领用、RPT 控制限、变更包审批/部署/状态流转、导入导出队列与操作日志 |
| **容器与生产执行** (`container`) | 55 | 单元/组/批次/拼板开工、分步进出站与关闭、分次吞吐报工、人工工时与自动历时、拆批/合批/装拆箱、发运/标签/计时器、电子套件交易 |
| **基础参考与策略** (`reference`) | 40 | 容器层级完整维护、UOM 单位/换算与引用反查、编号规则、产线与产品类型、生产原因与原因组字典 |
| **BOM、物料与主数据目录** (`material`) | 36 | BOM 维护与版本对比、用料需求核对、模式 2 投料/补投/退换料、电子套件/文档集/员工角色/模板等通用目录维护 |
| **工单管理** (`mfgorder`) | 30 | 工单建模属性与子表（用料/属性/已执行任务）、开工条件检查、工单进度与工序分布、前后置过程任务、整单生产完成核对 |
| **规格（Spec）** (`spec`) | 29 | 规格完整主属性与子表视图（事务/标签/签名/计时）、规格创建/更新/升版、引用反查、作业指导文档、原生 `SpecMaint` |
| **工艺路线（Workflow）** (`workflow`) | 23 | 路线结构、标准路径与分支步骤、版本对比、建模完整性检查、路线模板复制与受控路线变更 |
| **数据采集** (`collection`) | 20 | 采集定义维护与升版、容器数据采集与核实、容器采集历史与分组采集历史 |
| **工序（Operation）** (`operation`) | 16 | 工序主数据维护、禁用事务与排程明细、原生 `OperationMaint` |
| **产品（Product）** (`product`) | 13 | 产品建模属性、完整工艺链追溯（产品 → 路线 → 步骤 → 规格 → 工序）与 BOM 绑定 |
| **受控只读编排与查询** (`query`) | 12 | 受控多步骤 JSON 计划（`dataset` / `aggregate` SQL 下推聚合 / `call` / `select` / `group` / `join`）、预定义模板（`order_dates` / `step_execution_history`） |
| **Excel 批量导入** (`excel`) | 11 | Excel/CSV 线性工艺路线预检、生成不可变导入计划、受控执行与现场对账 |
| **系统与发现** (`system`) | 5 | 实时能力目录与代码新鲜度检查、领域工具按需加载、跨组只读发现、跨业务对账与服务状态 |

统计包含兼容入口。当前客户端可见的工具及参数以运行中服务返回的 `tools/list` 为准。

</details>

[业务能力清单](docs/capabilities.md) · [工具索引](docs/mcp-tool-index.md)

## 调用架构

外部客户端通过 Streamable HTTP 和 Bearer 认证接入 FastMCP，再由业务工具访问 Opcenter。内置 Web 工作台通过 Agent 或建模工具台复用同一套工具。图中模型、会话与反馈组件服务于内置演示路径。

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

### 3. 启用 MCP 服务

在同一份 `.env` 中配置外部访问。将 `MCP_API_KEY` 替换为独立生成的随机密钥。下列主机列表用于本机联调。

```dotenv
ENABLE_MCP_HTTP=True
MCP_HTTP_PATH=/mcp
MCP_TOOL_PROFILE=standard
MCP_API_KEY=replace-with-a-long-random-secret
MCP_ALLOWED_HOSTS=localhost:*,127.0.0.1:*,[::1]:*
MCP_ALLOWED_ORIGINS=
```

默认配置关闭 MCP HTTP 入口。启用后若未设置 `MCP_API_KEY`，服务会拒绝启动。外部客户端仅需获得 MCP 地址和访问令牌，MES 账号保留在服务端。

### 4. 启动服务

在项目根目录执行以下命令。

```powershell
.\venv\Scripts\python.exe main.py
```

服务默认监听 `0.0.0.0:8030`，本机 MCP 地址为 `http://127.0.0.1:8030/mcp/`。向其他主机开放前，请先检查[配置与安全](#配置与安全)。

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
| `standard` | 426 | 默认选择，提供标准输入定义和结构化返回 |
| `shopfloor` | 21 | 现场生产固定工具列表，含拆批执行 |
| `role:maintenance` | 按业务组 | 按岗位提供固定列表，可用 `role:production,quality` 合并多个业务组 |
| `compact` | 4 | 客户端支持按名称调用列表以外的工具，可先发现再调用 |
| `compact:product,workflow` | 31 | 预先列出产品与工艺路线工具 |
| `legacy` / `full` | 458 | 需要完整注册目录或旧返回格式的既有客户端 |

`role:` 支持 `orders`、`production`、`maintenance`、`quality`、`materials`、`modeling`、`engineering`。**目录控制展示范围，不能用作权限隔离。** 实际操作权限需在接入层和 MES 侧控制。

### 常见连接问题

| 现象 | 优先检查 |
| --- | --- |
| 找不到 MCP 端点 | 检查 `ENABLE_MCP_HTTP`、端口、`MCP_HTTP_PATH` 和代理转发路径 |
| 认证失败 | 核对 Bearer 令牌及代理是否转发 `Authorization` 请求头 |
| 本机可用，外部连接失败 | 核对访问域名、端口、允许的主机及来源、HTTPS 和网络策略 |
| 服务状态正常，业务工具失败 | 核对 MES 接口地址、账号权限、对象名称及版本 |

## 工具调用示例

以下示例均为 `standard` 目录中可用的只读调用，展示 MCP `tools/call` 的 `params` 内容。请将示例名称和版本替换为现场数据。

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
| [制造助手](http://127.0.0.1:8030/) | 体验自然语言查询，例如“查看工单 MO-001 的在制容器分布” |
| [建模工具台](http://127.0.0.1:8030/modeling) | 检查建模对象、预览操作计划 |
| [操作记录](http://127.0.0.1:8030/records) | 查阅历史会话与任务进度 |
| [运行日志](http://127.0.0.1:8030/logs) | 排查调用问题、查看演示反馈 |

## 配置与安全

- **访问边界**。MCP Bearer 认证仅保护 MCP 端点。对外部署时使用 HTTPS，限制允许的主机和来源。仅提供 MCP 服务时，可通过反向代理只开放 MCP 路径，限制对 Web、日志及操作记录页面的访问。
- **业务权限**。按最小权限配置 MES 账号。先在测试环境验证写入、审批及电子签名流程。外部调用方需自行落实操作授权，不能依赖演示页面的确认流程。
- **凭据管理**。分别保管 MES 账号、MCP 令牌和演示模型密钥。勿将真实凭据提交到仓库或写入客户端示例。
- **运行数据**。内置后台任务按单 Web worker 部署。`data/` 保存业务计划、会话、检查点和日志，迁移前请连同 `.env` 安全备份。

完整配置见 [.env.example](.env.example)，默认值见 [config.py](config.py)。

## 项目结构

```text
CamstarModelingMCP/
├── main.py          # 服务启动入口
├── config.py        # 环境变量与默认配置
├── tools/           # FastMCP 注册及各业务领域的工具封装
├── core/            # MES 请求、工具策略、输入与返回契约
├── web/             # MCP HTTP 传输、FastAPI 应用及 Web 路由
├── agent/           # 内置问答和工具编排
├── static/          # Web 工作台前端资源
├── Swagger/         # Camstar API 接口资料
├── docs/            # 业务清单和接口文档
├── tests/           # 自动化测试
├── scripts/         # 开发与验证脚本
└── data/            # 本地运行数据
```

## 许可证与免责声明

本项目采用 [Apache License 2.0](LICENSE)，按现状提供。生产环境的部署、权限配置、业务数据核对和现场验收由使用方负责。

Siemens、Opcenter、Camstar 等名称及商标归各自权利人所有。本项目为独立开源项目，与 Siemens Digital Industries Software 无官方关联，未获得其官方授权或背书。
