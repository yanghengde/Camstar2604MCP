# Designer 全表 SQL 认知体系融合开发计划

## 1. 目标与核心约束

在 **不新增任何独立 MCP 工具** 的前提下，将 Siemens Opcenter（Camstar）Designer 元数据库（`InSite.mdb`）的全表结构、外键关系、枚举常量与官方标准查询范例，融合进现有的 [CamstarModelingMCP](file:///d:/Deepseek/camstar/CamstarModelingMCP) 共享只读体系中，达成两大目标：

1. **业务问答更聪明**：跨模块、长尾及客户二开字段查询不再依赖模型盲猜表名/列名/关联键，通过精准子图召回 + 业务口径规则伴随 + 动态外键翻译，一次命中正确结果。
2. **问答直接生成准确可运行 SQL**：用户直接询问“查某某的 SQL 怎么写 / 哪两张表怎么联 / 给我刚才查数的 SQL”时，基于同一套 Designer 认知图谱与口径红线输出带注释的标准 SQL，并支持用 `SELECT TOP` 经 `execute_adhoc_query` 实跑验真。

### 严格边界（保证原有问答零退化）
- **零新增 MCP 工具**：不改变 `tools/list` 工具总数，不影响 `standard` / `shopfloor` 目录及外部客户端绑定。
- **既有路由优先级不变**：`run_camstar_read_template`（4 个确定性模板）→ 单对象专用工具 → `execute_camstar_read_plan`（11 张审核表）→ `get_camstar_read_metadata(kind="schema")` + `execute_adhoc_query`（全表兜底与 SQL 生成）。
- **静态优先、动态补齐**：现有 [core/read_catalog.py](file:///d:/Deepseek/camstar/CamstarModelingMCP/core/read_catalog.py) 的 11 张审核表及 [core/ref_resolver.py](file:///d:/Deepseek/camstar/CamstarModelingMCP/core/ref_resolver.py) 的 21 个手写外键和中文列名永远最高优先级；Designer 认知索引仅做覆盖扩展与兜底补齐。
- **不破坏原始返回契约**：`execute_adhoc_query` 成功时继续原样返回 JSON 数组文本；运行时仅依赖 Python 标准库 `sqlite3`，不引入 ODBC/Access 运行时开销。

---

## 2. 四层架构设计

| 层级 | 来源与存储 | 核心能力 |
| :--- | :--- | :--- |
| **L1 物理结构与关系图谱** | 从 `InSite.mdb` 离线抽取 `DBTableDefinition`（1,198 表）、`DBColumns`（16,311 列）、`DBIndexDefinition/Entries`（1,066 索引）、`CDODefinition`（3,507 CDO）、`CDOFields`/`FieldDefinitions`（精确外键与 `Base↔Revision` 对）、`Labels`、`Enumeration`/`Constants`、`QueryDef`/`QueryText`（1,630 官方查询范例）写入 `data/designer_schema_index.sqlite3` | 覆盖全部标准表与二开表，毫秒级本地查询 |
| **L2 现场校准与大表画像** | 可选独立只读校准命令（比对现场 `INFORMATION_SCHEMA` 与分区行数估算）+ 内置高危大表清单 | 避免查不存在的列、标记千万行大表及推荐过滤列 |
| **L3 业务语义与口径护栏** | 复用 `core/read_catalog.py` `SEMANTICS`、高危表口径规则（冲销 `ReversalStatus=1`、在制口径、已关闭容器、父子容器防重、GMT 时区等）并融合 `agent/learning.py` 当前环境 `active` 知识 | 规则绑定到具体表/字段节点，召回表结构时自动伴随下发 |
| **L4 零新增工具融合层** | 融合进 `get_camstar_read_metadata(kind="schema")`、`core/ref_resolver.py`、`tools/queries.py`、`agent/context_budget.py` 及路由/提示词 | 不膨胀上下文（每次仅召回 3～6 张表 + 自动轮次折叠），兼顾查数与出 SQL |

---

## 3. 分阶段开发任务清单

### Phase 1：Designer 全表认知索引抽取脚本
- **新增** `scripts/build_designer_schema_index.py`
  - 读取 Designer `InSite.mdb`（只读 `READONLY=1`，按 `Workspace.Sequence` 解析激活工作区定义，保留 CDO 继承链合并字段映射）。
  - 构建本地 SQLite 索引 `data/designer_schema_index.sqlite3`：
    - `index_meta`：源 MDB 路径、SHA-256、构建时间、活跃工作区、统计计数。
    - `tables`：表名、表类型（Instance/List/RI/System）、主 CDO、父 CDO、`Base↔Revision` 关联表、主键列、名称列、版本列、Label、描述、是否大表提示、现场校准状态。
    - `columns`：物理列、SQL 类型、精度、是否主键、列角色（`InstanceId`/`BaseID`/`RevisionID`/`InstanceIdRef`）、CDO 字段名、Label、外键目标表/目标主键/目标 CDO、枚举 CDO、是否已建索引。
    - `relations`：规范化外键边（`from_table`, `from_column`, `to_table`, `to_column`, `relation_kind`, `cdo_field_name`, `label`）。
    - `indexes`：索引名、是否唯一、索引列顺序。
    - `enums`：来自 `Enumeration` 子类与 `Constants` 的枚举名、成员名、数值、标签。
    - `reference_queries`：来自 `QueryDef` + `QueryText`（SQLServer/Generic）的官方标准 SQL 范例及涉及表清单。
  - 支持 `--calibrate-live` 选项：通过现有只读 Query API 校准现场 `INFORMATION_SCHEMA` 与表行数估算。
  - 实跑生成当前环境的 `data/designer_schema_index.sqlite3`（归入 `data/` 本地数据，不污染 Git）。

### Phase 2：运行时只读认知引擎 (`core/schema_cognition.py`)
- **新增** `config.py` 配置项 `DESIGNER_SCHEMA_INDEX_DB`（默认 `data/designer_schema_index.sqlite3`）。
- **新增** `core/schema_cognition.py`（纯 `sqlite3` 零外部依赖，无索引文件时优雅降级）：
  - **双语业务词典与同义词展开**：将中文制造词汇（工单、容器、在制、过站、投料、发料、退料、报废、不良、抽检、质量事件、审批、设备、保养、采集、工艺路线、规格、工序、变更包等）映射至 Camstar 物理表与 CDO 关键词。
  - **`search_schema_subgraph(query, max_tables=6)`**：
    - 召回最相关的 3～6 张物理表（加权表名、CDO、Label、列名、业务同义词，降权 RI/System 噪声表）；
    - 自动补齐版本对象的 `Base` 表（如召回 `Product` 自动附带 `ProductBase`）及召回表之间的 1～2 跳最短 JOIN 路径；
    - 每张表只输出紧凑关键列（主键、名称/版本、外键、核心业务状态/数量/时间/索引列 + 命中关键词列）；
    - 自动附带命中的 **L3 业务口径规则**（含内置表级红线 + `agent/learning.py` 已审核激活规则）、相关枚举值及 1～2 条最相关的官方 `QueryDef` SQL 参考。
  - **`inspect_table_schema(table_name)`**：单表完整列定义、主键、索引、出向/入向外键、`Base↔Revision` 对、枚举、口径规则及官方 SQL 参考。
  - **`resolve_dynamic_fk(column_name)` & `column_display_label(column_name)`**：为 `ref_resolver` 提供基于 Designer 图谱的动态外键解析元数据（目标表、主键列、名称列、可选 Base/Revision 关联）。
  - **`check_adhoc_sql_safety(sql)`**：轻量静态护栏，拦截对已知大表（如 `HistoryMainline`、`DataPointHistoryDetail`、`MoveHistory`、`AuditTrailHeader` 等）既无 `TOP`/`OFFSET FETCH`、无聚合又无 `WHERE` 的无界全表扫描。

### Phase 3：零新增工具融合接入
- **修改** `tools/read_orchestration.py`：
  - `get_camstar_read_metadata` 参数 `kind` 扩展为 `Literal['overview', 'dataset', 'entity', 'tool', 'schema']`；
  - `kind='schema'` 按 `name` 自动识别“精确表名/CDO 名”或“自然语言业务关键词”分别走 `inspect_table_schema` / `search_schema_subgraph`；
  - `overview` 中附带轻量 `schema_cognition` 可用状态摘要（索引表数、关系数、使用提示），不增加冗余字段。
- **修改** `core/ref_resolver.py`：
  - 保留全部手写 `FIELD_TO_KIND` 和 `COLUMN_LABELS` 为最高优先级；
  - 未命中的 16 位 `*Id` 外键列自动咨询 `schema_cognition.resolve_dynamic_fk`，经标识符严格白名单校验后批量 `IN` 查询翻成可读名称（支持普通表与 `Base+Revision` 版本表）。
- **修改** `tools/queries.py`：
  - 在 `execute_adhoc_query` 中增加 `check_adhoc_sql_safety` 保护，阻止明显无界大表全表扫，不改变正常合法 `SELECT` 的返回格式。
- **修改** `agent/context_budget.py`：
  - 在 `_project_completed_read` 中补充折叠 `get_camstar_read_metadata(kind="schema")` 的已完成轮次载荷，防止多轮问答 Token 膨胀。
- **修改** `agent/tool_routing.py`、`core/mcp_guidance.py`、`agent/prompts.py`：
  - 保持既有路由优先级；补充指导：跨表长尾查询或用户明确要求生成 SQL / 询问表关系时，先调 `get_camstar_read_metadata(kind="schema", name=...)` 获取真实表结构、JOIN 路径与口径规则，输出带注释的准确 SQL，需要时用 `SELECT TOP` 实跑验真。

### Phase 4：自动化测试与实盘验收
- **新增** `tests/test_schema_cognition.py`：
  - 构造隔离测试 SQLite 索引库，覆盖中文/英文子图召回、精确表查询、`Base↔Revision` 自动补齐、JOIN 路径推导、L3 口径规则自动伴随、`get_camstar_read_metadata(kind="schema")` 输出体积控制、`ref_resolver` 动态外键补齐且不覆盖静态映射、`execute_adhoc_query` 大表无界拦截与正常查询放行、`context_budget` 自动折叠、无索引文件优雅降级。
- **实盘索引验证**：运行真实 `InSite.mdb` 抽取脚本，验证生成的 `data/designer_schema_index.sqlite3` 覆盖规模及多组典型业务/SQL 问答召回质量。
- **回归验证**：执行 `test_schema_cognition.py`、`test_read_orchestration.py`、`test_ref_resolver.py`、`test_queries.py`、`test_context_budget.py`、`test_tool_routing.py` 等全部相关测试，确认零回归。
