# 业务能力清单

[返回 README](../README.md) · [按分组查工具](mcp-tool-index.md) · [查看能力缺口](core-capability-gaps.md)

- [生产执行与工单管理](#生产执行与工单管理)
- [建模、物料、设备与采集](#建模物料设备与采集)
- [质量、抽样检验与 SPC](#质量抽样检验与-spc)
- [查询、追溯与使用支持](#查询追溯与使用支持)
- [查询实时目录](#查询实时目录)

**如何理解支持范围**　“准备”表示生成计划，提交需满足相应执行条件。“限定现场验收”只覆盖记录中的对象和流程。“待验收”表示仍需在目标环境验证实际效果。运行中的服务可能尚未加载最新代码，详情见[目录刷新机制](capability-refresh.md)。

各场景的 Modeling 实体、维护入口和现场验收状态见 [Modeling 配置能力清单](core-capability-gaps.md#modeling-配置能力清单)。

## 生产执行与工单管理

| 业务功能 | 现在可以做什么 | 范围与限制 |
| --- | --- | --- |
| 工单维护与开工检查 | 创建、查询、修改和删除工单；检查产品工艺、设备资源、物料、采集要求，可附带前后置任务和作业文档检查 | 配置检查会列出缺失和未知项；独立“工单下发”事务尚未核实，修改工单状态不能当作下发 |
| 容器开工与编号 | 按工单、固定产品版本、数量和层级启动单个容器（显式序列号或核实后的上下文自动编号）；**大工单批量创建容器**（`prepare_bulk_container_start` → `execute_bulk_container_start` → `reconcile_bulk_container_start_plan`）支持按前缀+数量或显式清单一次预检创建最多 2,000 个独立容器，单次确认后后端受控并发执行并分批 SQL 核对；另支持单元/组/物料容器与原生批次开工 | 单容器自动编号须按实际 Start 上下文校验；大批量开工自动校验工单剩余量与全量重名（支持 `fail` / `skip_existing`），内置连续失败熔断与防重放，结果未知禁止重发旧计划，须先核对后再补建 |
| 电子制造套件交易 | 通过 `get_shopfloor_transaction_context` 查询全部已审核 Shopfloor 服务上下文、字段契约、`form_actions`、带键 PUT 与受限根 POST 审批契约；通过 `prepare_electronics_transaction` 准备拼板开工（`ES_PanelPCBStart`）、批量单件开工（`ES_BulkStart`）、产品转换（`ProductConversion`）、单容器组件局部卸载（`ResourceComponentSetup`）、空闲载具设置清除（`isLoadUnloadCarrier`）、电子缺陷登记/备注修改/删除（`isDefectDelete`）、供料器/库位/物料队列装卸与流转交易 | 按服务固定字段与现场状态前置校验，确认后单次提交并按唯一回执标记核对主历史；设计器抽象基类仅提供只读契约检查，禁止实例化或提交 |
| 进出站与加工量上报 | 按路线进站、分次上报加工量和出站。可准备独立关闭和非标准移站，含完整层级、跟踪载具及保留当前活动的受限场景 | 基础容器分步 MoveIn、Thruput 和 MoveStd 已完成限定现场验收。关闭、非标准移站及其扩展场景的实际提交待验收 |
| 良品、不良与工单进度 | 区分不良登记保留在制和报废扣量；关联已核实事务登记良品/不良；查询工单在制、工序分布、原生完工量及完成日期 | 声明的良品/不良保存在应用台账；多工序吞吐不相加作为工单产量。MES 生产完成后的应用收尾不等于关闭 MES 工单 |
| 人工工时与生产历时 | 登记员工实际分钟，通过专用采集定义落 MES；从原生进出站历史计算经过时间，分别查询两种口径 | 限定流程已验收；人工分钟与自动历时分别统计，不相加，也不猜测 TaskTime 单位 |
| 工单或产品挂起与解除 | 用 `prepare_object_hold` 准备单张普通工单或指定版本产品的挂起、解除计划 | 不适用于容器。需核对现场状态表、历史表及关联生产影响，待现场验收 |
| 工单过程任务 | 查询前后置任务、前置阻塞和历史；预览通过/失败结果，保存计划并单次提交 | 受限执行已接入，任务状态映射及非空现场执行仍待验收；不明结果保留整个工单占用 |

主要能力入口：`check_mfgorder_readiness`、`container_start`、`prepare_bulk_container_start`、`execute_bulk_container_start`、`reconcile_bulk_container_start_plan`、`prepare_electronics_transaction`、`prepare_production_station_transition`、`prepare_container_throughput`、`get_mfgorder_production_summary`、`get_production_worktime`。详见[生产过站与报工](production-reporting.md)、[工单任务](mfgorder-task-development.md)。

## 建模、物料、设备与采集

| 业务功能 | 现在可以做什么 | 范围与限制 |
| --- | --- | --- |
| 产品与工艺配置 | 维护 Spec、Operation、Workflow 和 Product；查看产品完整工艺链、路线步骤、普通/返工路径、子流程和关联配置；检查引用完整性、比较版本 | 普通字段使用实例 ID 和最小 PUT 更新；部分集合 PATCH 兼容入口已禁用。条件表达式可读取，不执行求值 |
| 业务流程与规则 | 通过 `list_catalog_items`、`get_catalog_item`、`count_catalog_items` 查询业务流程规格和工作流、活动规格和工作流、业务规则和处理器、计划规则、动作、动作规则和类别以及切换规则。用 `get_catalog_contract` 查字段，使用目录工具增删改；版本化对象可升版或设置为当前版本 | 现场已核对 Swagger 和只读列表。配置写入待现场验收，规则运行和调度状态由 MES 管理 |
| 审批模板与决策清单 | 使用目录工具对 `ApprovalSheetTemplates`、`ApprovalDecisionLists` 查询和增删改。详情可展开 `ApprovalEntries` 和 `ApprovalDecisions`，修改已有明细时使用对应的 `-Expanded` 集合定位增删改项 | 配置写入待现场验收。审批分派的可用性由现有模板核验工具检查 |
| 质量字典与流程模板 | 现有质量参考工具查询分类、优先级、处置、解决码、NCR 字典及失效字典。目录工具维护上述字典及 5 类分组，独立查询和维护计划、阶段、调查、计划处置、阶段处置模板 | 写入待现场验收。`ProcessObjectTemplates` 基类型的列表和计数返回 MES 2424886，建模按具体模板类型操作 |
| 变更管理与变更包配置 | 目录工具查询及维护变更应用、规范、工作流、协作者模板、变更包创建模板、包类型、优先级、变更原因和状态原因。变更规范和工作流支持升版及设置当前版本 | 配置写入待现场验收。实际变更包审批需另核事务契约 |
| 批量建模与表格导入 | **对话式批量创建主数据**（`prepare_bulk_modeling_create` → `execute_bulk_modeling_create` → `reconcile_bulk_modeling_create_plan`）：无需 Excel，按前缀+数量或清单一次创建最多 500 个对象，覆盖工单/产品/规范/工序/设备/工厂/产线/计量单位/容器层级/各类原因码与字典等 36 类实体；**通用 Excel/CSV 批量导入**（`inspect_excel_import` → `preview_excel_import` → `execute_excel_import_plan`）：智能识别与映射 17 类建模对象；另支持线性工艺路线模板复制与工作流导入 | 对话式批量创建单次读取现场 Swagger 严格校验、分批查重并支持 `skip_existing` 与连续失败熔断；通用 Excel 导入按依赖顺序逐阶段预览确认，复杂路线分支/子流程仍受线性模板限制 |
| 扩展目录与受控部署审批 | 覆盖 Modeling（780 组 / 5,112 条）、Shopfloor（306 组 / 1,775 条非抽象）与 Query（75 组 / 221 条）全量具体接口；扩展目录支持身份读取、计数、受限创建/更新/删除/升版（`approved_request="describe"`）、显式 `native_scope` 原生维护（`CIOUserQueryMaint`、`ES_DictionaryMaintEx`）及基类维护（`ES_NDOsMaint`、`ES_RDOsMaint`）；受限 Shopfloor 带键 PUT（273 个服务）、受限根 POST（34 个服务）与 Query 带键 PUT 走部署端单次审批摘要与严格 TLS 校验 | 审批通道强制校验现场 Swagger 摘要、单次审批票据与 HTTPS CA 证书链（`CAMSTAR_CONNECTION_CA_FILE`），禁止自动重发或改道；62 条设计器抽象 Shopfloor 服务仅作只读契约核对 |
| 基础资料 | 维护产线、产品类型和容器层级，查询编号规则及生产原因。UOM 支持列表/详情/新建/修改/按身份删除、换算方向及16类直接引用检查 | 单位删除已验证有引用会拦截，实际删除待现场验收。换算表为空，因子、舍入与配置写入待核实 |
| 容器与现场策略 | 目录工具维护容器组、自动冻结要求、普通及动态编号规则、Smart Scan 规则。普通编号和自动冻结继续使用已有查询入口 | 新建编号规则显式提供流水初值，修改已有规则保留当前流水。配置写入待现场验收 |
| 生产与物料原因字典 | 目录工具维护发退料、冻结、报废、损失、数量调整、暂停、补打及发运原因，以及损失、暂停、数量调整和发运四类原因组。列表沿用生产原因和质量参考工具 | 原因的实际交易可用性由各事务检查。配置写入待现场验收 |
| 设备与称重配置 | 目录工具维护资源状态码组、状态原因组、称重状态码与原因及退回设备动作定义。单设备保养启停沿用现有计划入口 | 配置写入待现场验收。维护类、设备组的保养分配与解绑见 [设备资源维护说明](resource-maintenance.md) |
| 培训与状态字典 | 目录工具维护培训记录状态、订单状态及工单任务状态，可配置培训权限及任务完成、失败标志 | 字典写入待现场验收。实际培训记录与日期委托继续按原入口查询，写入事件契约可通过目录工具核对 |
| 查询、追溯与报表配置 | 目录工具维护 `UserQueries`、`UserQueryGroups`、`OnlineQuerySetups`、`WhereUsedConfigs`、`HistoryViews`、`ReportTemplates`、`ReportMappingConfigs`。报表模板支持升版和设为当前版本 | 已保存的 User Query 通过 `execute_user_query` 执行。配置写入待现场验收。报表模板维护文件元数据，报表映射使用现场字符串字段 |
| 现场及合规配置 | 目录工具维护物理位置、站点、班组、终端、通知目标、邮件通知、监管机构、法规报告类型和主数据目录 | 站点口令使用服务端别名。可展开终端界面配置、法规报告映射和主数据目录明细。配置写入待现场验收 |
| 工厂建模 | 查询和维护工厂、企业、工作中心、组织、物理位置、制造日历、班次、资源组、资源类型、资源族、资源状态模型、状态码及状态码组、状态原因及状态原因组和资源布局。通过 `get_factory_modeling_contract` 查看当前部署支持的增删改、计数和选择值契约 | 资源组使用仓库内的 Swagger。其余实体的计数、选择值及维护依赖部署 Swagger；选择值查询未传表单上下文且契约声明请求体时默认发送空对象。修改和删除使用实际 InstanceID 及当前名称，提交后回读核实。现场验收待完成 |
| 工厂层级 | 通过 `list_factory_hierarchy` 查询原生工厂层级树（Enterprise → Factory → Area → Cell → Equipment）；通过 `create_factory_hierarchy_node` 和 `update_factory_hierarchy_node` 创建或调整层级节点与设备归属 | Area(1) 直接挂在 Factory 下且不能指定上级节点；Cell(2) 挂 Area(1)、Equipment(3) 挂 Cell(2)，写入时校验上级层级及所属工厂一致性并显式置 `factory=null`。修改使用实际 InstanceID 及当前名称并回读核实，现场验收待完成 |
| BOM 维护与产品绑定 | 创建 BOM，修改基本信息，增删改和重命名明细，显式复制升版，固定版本关联、换绑或解绑产品。可准备整份删除、设置 BOM 类型和固定版本幻影 BOM 引用 | 标准 BOM 的原有维护流程已完成限定现场验收。新增删除、幻影引用、ERP BOM 和资源 BOM 的实际写入待现场验收 |
| 产品与物料目录 | 按实体查询和维护产品族、零件、零件族、资源物料、ERP BOM、资源 BOM、BOM 类型和替代原因。按部署 Swagger 选择原生维护服务 | 原生事件须使用现场定义的事件名和参数。产品和特殊 BOM 的版本创建使用明确提交的配置 |
| 用料需求与投料 | 查询产品/BOM 需求及历史。模式2单来源首次完整投料已完成现场验收。已接入模式1–5投料及补投、按凭证退换料，以及模式2一源向多目标分配和逐目标核对 | 扩展写入待验收。来源模式双单位和双单位部分量未开放；分配限首次完整需求 |
| 设备主数据与生产事务 | 创建设备及更新主数据（含 `factory_level`、`factory_level_index`、`parent_resource` 层级字段），启停明确的维护要求，记录状态、吞吐及普通采集。可准备简单保养完成和独立设备维修开单、派工、计时、完工 | 五项设备核心能力已完成限定现场验收。分组采集、带附加要求的保养及复杂维修仍受限。层级字段、维修和保养完成的写入待验收 |
| 数据采集配置与执行 | 维护普通/分组采集定义、点、类型、单位、限值和采样数；升版/删除定义，绑定或解绑指定 Spec；校验普通值和分组样本、提交单次计划并核对历史 | 采集配置维护及完整提交链仍有非空现场验收待补；生产人工工时落账有独立验收，不能据此推断全部采集类型已验收 |
| 作业文档 | 查询 Spec 关联文档和文档集，维护文档主数据，上传、下载及核验文件。容器附件支持固定版本挂接和移除计划 | 当前 MES 上传返回 HTTP 400，服务端原因待查。附件挂接和移除待非空现场验收 |

主要能力入口：`get_product_process`、`get_workflow_structure`、`prepare_bulk_modeling_create`、`inspect_excel_import`、`preview_excel_import`、`prepare_bom_change`、`prepare_component_issue`、`list_factory_hierarchy`、`prepare_resource_setup`、`prepare_data_collection_definition`。详见[建模工具台](modeling-workbench.md)、[BOM 维护](bom-maintenance.md)、[设备维护](resource-maintenance.md)、[采集工具链](collection-workflow-tools.md)、[Swagger 全量映射审计](swagger-mcp-audit.md)。

## 质量、抽样检验与 SPC

| 业务功能 | 现在可以做什么 | 范围与限制 |
| --- | --- | --- |
| NCR、CAPA 与质量事件 | 查询质量对象和历史；准备 NCR 创建/更新/关闭及升级事件，CAPA 草稿/提交/关闭；受限事件创建、草稿补齐、正式提交、Pending逻辑删除、文字和标准扩展资料修改、日志追加、开启、分派、检查表首次挂接和条件关闭 | 各入口按对象、组织、状态和签名要求限制执行；既有草稿分类修改、任意自定义 EventData、复杂检查表及通用生命周期未完整开放，不能概括为完整 QMS |
| 生产事件标签 | 单项通过 `prepare_quality_lifecycle_action` 准备，批量通过 `prepare_production_event_labels` 准备，每个事件一张 | 批量限 2–8 个已分流的活动类别 3 事件，须同组织、责任人、角色和队列，模板版本固定。实际出纸待验收，部分出纸时禁止直接重发 |
| 审批与委托 | 查询审批表、条目和周期历史。支持限定条件下的路由、签批、角色替代、连续转委托、批量转派，以及日期委托查询和委托原因维护 | 连续转委托须核实本周期原生链。批量限同组织 2–5 个独立对象首次转给同一人。日期委托的创建、改期和撤销待核实，新增写入待现场验收 |
| 电子签名 | 在受支持的直接 Event/CAPA 审批中，由实际当前员工通过独立本机页面输入单人质量签名口令 | 受限链路已实现，真实 MES 签名验收待补；通用多签/协签受原生认证契约限制，执行门禁关闭，普通确认不能替代签名 |
| 检验与抽样配置 | 创建、更新、升版检验点、检验项目和抽样计划；绑定固定产品版本；查询抽样表、当前频率、计数器和检验水平并准备受限维护 | 不自动回填已有容器任务；当前采样状态不用于推算下一容器必检/免检；配置维护本身仍有现场验收待补 |
| 单容器和批检验 | 准备计数或测量检验，读取任务和历史。支持全检转换、测量扣量核对、整批处置计划和独立关联事件计划 | 计数扣量及累计已完成限定现场验收。全检、测量和整批处置新流程待验收；关联事件正向验收曾被权限拒绝 |
| 数量损失与批处置 | 基础单/双单位损失、同产品单位步骤的父子树与跟踪载具损失、无载具层级叶容器双单位部分扣量。可准备整批返工或执行受限原生抽样批报废 | 父子及载具损失和多成员抽样批报废已有现场验收。层级双单位扩展及返工仍有待验收项，真实 Batch 的 ChangeQty 受原生限制 |
| 原始趋势与本地 SPC | 从 MES 原始采集历史读取参数趋势；本地计算 I-MR、Xbar-R 和 p/np/c/u 图，按对应基线/控制配置分析信号并显示聊天图表；诊断原生 SPC 配置，准备受限注释/违例计划及独立测试模型 | 原始趋势不判异；本地分析不等于原生引擎结果。原生计算链、有效控制限、正式登记和自动处置尚未完成闭环；注释准备仍会被缺少签名回显拦截，测试模型及显示设置不等于原生已出图 |
| 原生 SPC 配置 | 目录工具维护 `SPCChartDefs`、`SPCChartTypes`、`SPCRules`、`SPCQueries`、`SPCConnections`。图定义使用 `get_quality_reference_details(kind=spc_chart, include_details=true)` 查询参数和自定义列 | 实际配置写入待现场验收。`SPCControls` 仅提供契约核对。配置与原生生效证据见 [SPC 历史与诊断](quality-spc-history.md) |

[批量生产事件标签和对象挂起](shopfloor-p6-30.md)均通过 `execute_quality_transaction` 提交确认后的计划。结果不明时使用 `inspect_quality_transaction` 核查，禁止重放。

主要能力入口：`prepare_nonconformance_report`、`prepare_quality_approval_decision`、`prepare_quality_approval_delegation`、`prepare_container_inspection`、`prepare_related_container_quantity_loss`、`prepare_sampling_lot_scrap`、`get_spc_parameter_trend`、`analyze_spc_history`。详见[质量完成清单](quality-completion-plan.md)、[数量损失](quantity-loss-complex.md)、[批报废](lot-scrap-completion.md)、[SPC 状态](c6-completion-status.md)。

## 查询、追溯与使用支持

| 功能 | 现在可以做什么 | 范围与限制 |
| --- | --- | --- |
| 跨对象查询与汇总 | 查询工单、容器、产品、工艺及历史；用已审核工具编排依赖、分页、关联与精确汇总；工单日期模板区分计划开工、原生生产开工及实际首箱开工 | 分页不完整时不输出完整汇总；元数据可缓存，生产结果不作为元数据缓存；跨查询不保证事务快照 |
| 通用 MES 查询 | 发现 Query 服务和参数，执行标准 Inquiry、Advanced Query、User Query 和受限单条只读 SELECT | 自定义 Inquiry 事件按实际效果纳入安全策略；通用查询不能绕过专用生产工具执行写入 |
| 容器追溯与拆合 | 查询容器状态和谱系，准备并执行受限拆分、合批、装箱和拆箱。多层装箱支持同工序、同单位及最多8个活动容器的双数量核对 | 多层装箱待现场写入验收。原生合批要求同产品和工序，跨单位合批仍未开放 |
| 后台聊天与记录恢复 | 流式查看回复和工具进度；多用户名称下组织多个会话；切页、刷新、返回原聊天时恢复后台输出、确认卡和记录 | 服务进程存活时后台执行继续；主动停止不回滚，重启不自动重放事务；用户名分组不等于独立登录认证 |
| 受控执行与经验复用 | 按策略预览和确认原计划，单次提交后核实历史；失败经验脱敏进入候选库，人工审核后用于相关任务；查看推理和工具耗时 | 确认取决于当前会话设置及执行策略，不是每个写操作均逐项确认；不明结果不自动重试或解锁 |
| Web 与外部 MCP 接入 | Web 工作台使用配置的 OpenAI 兼容模型；外部客户端通过带 Bearer 鉴权的 Streamable HTTP 调用同一工具集，查询目录、参数和服务状态 | 模型须支持项目使用的工具调用和流式协议；MCP 直接调用不经过 Web Agent 确认节点，客户端须落实授权 |

## 查询实时目录

能力目录会随工具注册及限制更新。使用 `get_capabilities()` 查看概览，`get_capabilities(group="material")` 查看领域工具，或 `get_capabilities(tool_name="prepare_bom_change")` 查看完整参数和该工具的具体限制。`load_tool_group` 只补充 Web Agent 下一轮可见定义，不执行业务，也不授予写入权限。
