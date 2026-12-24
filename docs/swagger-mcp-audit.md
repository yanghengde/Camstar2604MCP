# Electronics 2604 公开 Swagger 与 MCP 覆盖审计

2026-12-23，分支 OpcenterEXEL2604。现场读取三个 Swagger 目录，用仓库契约快照和补取的现场契约对照当前注册表。逐操作结论见 [覆盖表](swagger-mcp-audit.csv)，补取的路径、请求模型和摘要见 [契约索引](swagger-supplement.json)。

## 范围与证据

| 模块 | 归一化操作 | 已映射 | 审批适配 | 仅契约 | 仅草稿 | 未映射 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Modeling | 5,112 | 4,883 | 229 | 0 | 0 | 0 |
| Shopfloor | 1,837 | 1,468 | 307 | 0 | 36 | 26 |
| Query | 221 | 148 | 73 | 0 | 0 | 0 |
| 合计 | 7,170 | 6,499 | 609 | 0 | 36 | 26 |

上轮按[批次记录](swagger-batches.md)连续复核。覆盖表的范围列记录各未开放操作的原因。306 个 Shopfloor 根 POST 中 243 个有受限执行链、34 个非抽象服务接入部署审批适配（277/277 全部非抽象根 POST 已覆盖，总计 90.52%），剩余 29 个均为设计器抽象基类，见 [29 个抽象主事务](swagger-shopfloor-pending.csv)。

- 现场目录有 Modeling 780 组、Shopfloor 306 组、Query 75 组。Modeling 使用 P5 的 586 组、ES-01/02 的 49 组快照及 145 组新契约。Shopfloor 使用 P6 的 249 组、ES-03 的 26 组及 31 组新契约，另复核 P6 中 87 组。Query 全部取自现场。合计 338 份现场契约、823 组快照。匿名 Swagger GET 沿用项目现场配置，未校验服务器证书。快照行未逐一向现场重新请求。
- 同一模块、分组、HTTP 方法与路径为一项，普通键和 OData 括号键合并。原始 Query 294 条路径归并后是 221 项。工具数量不能直接换算覆盖率。已映射指有受限调用链，不代表所有事件、字段、权限或业务结果均已验证。审批适配、仅契约和仅草稿单列。
- 注册检查核对 FastMCP 名称、显式策略、Agent 函数和关键参数。466 个注册工具，标准外部目录排除 32 个兼容入口。CSV 的默认隐藏列指 Agent 策略。静态映射依赖既有逐项评审及服务分派表，不能证明现场执行成功。
- 上一轮现场业务抽查读取 Feeders、CIOBindings、isDevices、FeederPlans 的列表和计数。列表均为空，详情、候选值和 PUT 使用模拟验证。未向现场提交业务事务、候选 POST 或写入。

## 本批收官：剩余全部 48 条非抽象接口封装完成

本批补齐剩余全部 **48** 条具体（非抽象）公开接口，全站非抽象操作达成 **7,108 / 7,108（100.00%）** 覆盖（Modeling **5,112 / 5,112**、Query **221 / 221**、Shopfloor 全部非抽象接口 **1,775 / 1,775**），总计新增 1 个默认隐藏且强制确认的审批入口 `execute_approved_shopfloor_transaction`（466 个注册工具）：

- **Modeling 剩余 9 条（100% 收官）**：
  - `CIOListProcessors` 的 `POST`、`PUT /{key}`、`PATCH`（3 条 `审批适配`）接入 `approved_request`，`listExpression` 须由部署端在单次审批单中预审签发，并校验非空可打印文本（≤255 字符、禁含凭据关键词），调用方不可自由传入表达式。
  - `ES_NDOses` 与 `ES_RDOses` 的 `GET`、`GET /{key}`、`GET /$count`（6 条 `已映射`）接入 `list_catalog_items`、`get_catalog_item`、`count_catalog_items`，指定 `concrete_entity` 按具体子类身份查询，未指定时返回 `2424886` 非持久化字段指引及可选 `concrete_entities`。
- **Shopfloor 导入导出事件 5 条（事件端点 100% 收官）**：
  - 核对 `Export`、`Import`、`ExportImportController`、`ExportImportTxns` 现场 Swagger 均声明 `GetWIPMsgs` 及输出字段 `wipMsgMgr`，在 `inspect_shopfloor_form` 增加固定只读动作 `wip_messages`（`PerformEvent`）与 `wip_messages_advanced`（`AdvancedPerformEvent`），仅投影有限数量与名称，不提交主事务。
- **Shopfloor 剩余 34 条非抽象根 POST（非抽象主事务 100% 收官）**：
  - 生成 [根 POST 审批清单](../core/shopfloor_root_approved.json)（严格排除 29 个设计器抽象服务），新增隐藏确认工具 `execute_approved_shopfloor_transaction(service, approved_request="describe", confirm=False)`。默认只读本地契约摘要和限制说明；提交须通过可信 TLS 核对现场 Swagger SHA-256、部署端单次审批单（24 小时有效、`.used` 排他防重放）及 `check_draft(..., keyed_put=True)` 正文校验，HTTP 200 仅标记 `http_200_unverified`，禁止重发。

## 上轮第 2 批 73 个 Shopfloor 带键 PUT 与 27 条 Modeling 补齐（合计 +100）

上轮完成剩余 **73** 个非抽象 Shopfloor 实例 PUT（`ReprintQualityObjectLabel` 至 `isUnloadMaterialQueue`，记为 [审批清单](../core/shopfloor_put_approved.json) 第 2 批）的审批适配，全部 **273** 个非抽象 Shopfloor 实例 PUT 现已 100% 接入 `update_shopfloor_instance`；未新增 MCP 工具。同时按既有服务路由、基类维护与审批模式补齐 **27** 条 Modeling 路由：

- **服务路由（10 条 `已映射`）**：`CIOUserQueryMaint`（目标 `UserQueries`）与 `ES_DictionaryMaintEx`（目标 `Dictionaries`）接入显式 `native_scope`（集合 `draft` 仅空表单 `New`、实例 `identity` 仅 `Load`、实例 `package` 仅单变更包分配/移除），不开放 `objectChanges` 且不影响原有未传 `native_scope` 时的受限契约行为。
- **ES 基类维护（10 条 `已映射`）**：`ES_NDOsMaint`（具体子类 `Computers`、`FeederSlots`、`Params`、`ProductConversionPlans`、`TDAReasons`、`TDAs`）与 `ES_RDOsMaint`（具体子类 `FeederPlans`）接入 `BASES`，集合仅空表单 `New`，实例 `Load` 与单变更包 `PUT` 均须显式指定 `concrete_entity` 并核对 `cdoTypeName`。
- **ES 基类实体审批写入（7 条 `审批适配`）**：`ES_NDOses`（`POST`/`PUT`/`DELETE`）与 `ES_RDOses`（`POST`/`PUT`/`PATCH`/`DELETE`）接入 `approved_request`，强制 `observer` 指向上述持久化具体子类（避免基类 2424886 非持久化 `Name`），删除时复核具体子类 404；基类 6 条 `GET` 路径保留 `仅契约`。

## 上轮第 1 批 200 个 Shopfloor 带键 PUT 审批适配

上轮将 273 个非抽象 Shopfloor 实例 PUT 中的前 200 项（`ActivateChangePkg` 至 `ReprintNCRLabel`，见 [审批清单](../core/shopfloor_put_approved.json)）从 `仅草稿` 升级为 `审批适配`，新增 1 个默认隐藏且强制确认的工具 `update_shopfloor_instance`。33 个设计器抽象服务禁止进入审批清单。

调用 `update_shopfloor_instance(service, instance_id, approved_request="describe", confirm=False)` 默认仅返回离线契约摘要与必填字段清单，不访问网络。提交须提供部署端单次审批摘要（存放在权限隔离绝对目录 `CAMSTAR_APPROVED_REQUEST_DIR`，字段为 `ticket`、`expires`、`base_url`、`username`、`route`、`key`、`contract`、`body`，校验 24 小时有效期与一次性 `.used` 排他锁）。工具通过可信 TLS 核对现场 Swagger SHA-256、路径键参数及正文模型（复用 `check_draft(..., keyed_put=True)`、禁止只读字段、`InstanceID`、`cio*`/`__*` 及凭据字段），`confirm=true` 时单次发送 `PUT /api/{service}/{instance_id}`。HTTP 200 仅标记 `http_200_unverified`，禁止重试或切换根 POST，须按目标独立回读核实业务结果。

## 上轮 4 个 Shopfloor 主事务与 4 条 Modeling 审批升版

上轮按现场设计器 CLF 逻辑与导出 Swagger 复核，新增 4 项 Shopfloor 受限主事务（`仅草稿` 转 `已映射`）和 4 条 Modeling 集合 `PATCH` 审批升版（`未映射` 转 `审批适配`），未新增 MCP 工具。现场只读运行 11 条 SQL 确认表结构与字段可解析，未提交真实业务写入，实际回执仍须在隔离环境验收。

### 4 个 Shopfloor 主事务

复用 `prepare_electronics_transaction` → `execute_production_station_transition` → `verify_production_transaction`，执行前复核前置状态和版本，未知结果禁止重发。

| 服务 | 设计器依据与受限范围 | 提交后核验 |
| --- | --- | --- |
| isDefectDelete | 689963501、689963718、689963433、689963380。单独立容器删除一条开放且非致败、未维修、无组件关联的电子缺陷；由计划固定绑定 `isCurrentDefectsToDelete` 和 `isOldDefectHistoryDetail`，防止空列表触发全表删除 | 唯一主历史、`isDefectHistory`/`isDefectHistoryDetail` 新记录、`isDefectOldValue` 指向旧历史，且原 `isCurrentDefects` 记录已删除 |
| ProductConversion | 689963134、689963135、689963136。单独立无子容器仅按工单或产品已绑定的 `ProductConversionPlan` 转换 `toProduct`，必须 `skipMove=true` 且计划明细 `ToProductForChildId IS NULL`，禁止跨工艺路线触发 `MoveNonStd` | 唯一主历史、`A_ProductConversionHistory` 匹配计划及新旧产品、无 `MoveNonStd` 子历史、容器 `ProductId` 更新且数量/工单/工序未变 |
| isLoadUnloadCarrier | 689963635、702546130、702546161。仅开放 `isCarrierLoadType=4`（Clear Setup）清除空闲载具已绑定的 `isResource` 与 `isSpec`，要求存在跟踪容器且无子容器，禁止创建载具或装卸容器 | 唯一主历史（绑定跟踪容器）、`isLoadUnloadCarrierHistory` 匹配载具及 `isCarrierLoadType=4`、无明细行、`ResourceDef` 的 `isResourceId`/`isSpecId` 清空且版本增加 |
| ResourceComponentSetup | 689963397、689963040、689969293、689969321。仅开放单容器局部卸载（`allowPartialSetup=true`、`isUnload=true`、`eS_ValidateOnly=false`），限非供料器直挂的 Bulk(1) 或 Serialized(2) 非载具在制容器，禁止全量清料或解绑供料器 | 唯一主历史（绑定设备）、`A_ResourceComponentSetupHist`（`IsUnload=1`）及明细匹配容器与 `IssueControl`、原 `A_ResourceComponents` 记录删除且设备组件总数减 1 |

### 4 条 Modeling 集合 PATCH 审批升版

为 `CIOMessageMaps`、`CIOTemplates`、`CIOWorkflows`、`FeederPlans` 复用 `revise_catalog_item(action="create_revision", approved_request=...)`（先以 `get_catalog_contract(..., operation="revise", approved_request="describe")` 获取契约摘要）。审批正文限定契约必填项、`description` 及 `isRevOfRcd=false`。提交前同时核对：目标新版本不存在（`before == digest([])`）、存在唯一未冻结未锁定的现行 ROR 源且与 `instance_id`/`expected_revision` 一致、目标版本与源版本不同；提交后核对新版本 `Description` 与 `IsRevOfRcd=false`。`CIOListProcessors` 因必填可执行表达式 `listExpression` 继续保留限制。

## 上轮 306 个带键 PUT 和 1 个附件下载

本批核对 307 项，新增 306 项本地草稿校验、1 项受限下载。没有新增 PUT 写入能力，主事务数量不变。合并回归 1,233 项通过，包含 306 个服务逐项校验、质量活动权限、下载响应边界、目录和既有事务。

### 实例 PUT

[逐服务证据](shopfloor-put-review.csv)合并了 118 份已补取的现场 Swagger、188 份摘要匹配的快照，以及本次读取的现场 Shopfloor OData 元数据和设计器 CDODefinition。306 项均声明唯一键 InstanceID，类型为 Edm.String，非空、只读、系统生成。33 个服务为抽象类型，273 个为非抽象类型。所有服务的 DefaultTableID 和 MaintenanceTypeID 均为 0。这些证据可以识别表单键，无法证明实例可恢复、可持久化或可重复提交。2510+ REST API 手册第 3-2 页列出的 GetListValuesFor 是候选查询，不能据此推定 2604 的实例 PUT 有相同语义。

通过 get_shopfloor_transaction_context 指定 service、put_instance_id 和 request_draft。实例 ID 按现有项目限制为非零 16 位十六进制字符串，不能把容器 ID 或历史事务 ID 直接当作服务实例。默认从[压缩模型](shopfloor-put-models.json.gz)读取，live_contract=true 时用现场 GET 核对摘要。校验不发送 PUT、不查实例存在性、不产生提交计划。返回 keyed_put.validation、request_required 和 response_only_required。禁止只读字段、凭据、额外字段和混用候选查询。EmptyCarrier、EmptyMaterialContainer、PrintContainerLabel、ReprintContainerLabel、ExportImportController 的只读必填字段仅对响应生效。

使用 python -m scripts.review_shopfloor_put --refresh-evidence 读取现场元数据及设计器清单并按原始 Swagger 导出重建校验模型。去掉参数则复用 tmp/put-meta.xml 和 tmp/put-cdos.json。模型保留各服务同名结构的差异。

### 质量活动附件

对照 2510+ REST API 手册第 3-7 至 3-8 页与现场 DocAttachmentsTxn/Download 的请求模型，扩展 get_quality_process_object_context。只在 action=update_attachment 时显式提供 download_attachment_id，定位已授权活动的单个附件。以附件集 ID、唯一文档名和版本调用固定 action=0，返回 Base64 和 SHA-256。下载前后复核成员身份与归属，禁止跨会话、重定向、超限或类型不符的内容。限 256 KiB 以内 PDF、PNG、JPEG，不落盘。实际下载使用可信 TLS，现场未读取业务附件或提交写入，响应行为仅经模拟测试。

## 上轮 72 个主事务的设计器复核

[现场设计器清单](shopfloor-root-designer.csv)记录 72 个服务的原状态、CDO 编号、父类及抽象标志。现场只读查询 CDODefinition 返回 29 个抽象服务、43 个非抽象服务。21 个草稿中有 5 个接入现有 prepare_electronics_transaction、execute_production_station_transition 和 verify_production_transaction。未增加 MCP 工具。51 个未映射服务继续按子类、专用入口或审批要求处理，未把父类转派计作根 POST。

| 服务 | 按设计器限制输入 | 提交后核验 |
| --- | --- | --- |
| FeederContainer | 689963062、689963063 确认 resource 为供料器。currentContainer 只作计划前置条件，请求省略新旧容器。绑定仍走 ContainerFeeder | 设备主历史、旧容器 ID、新容器为空、供料器与容器两端解除 |
| isAssignUnassignLocation | 702546335 按已有库位决定释放。只传 container，限有明确位置及容量的关联，库存移除仍由 isRemoveInventory 处理 | LocationUnassigned 历史、容器库位与明细清空、原位置容量增加 1 |
| isOrderStatusChange | 689963532、702546095 核对 isSelectedOrder 与当前状态。仅允许工单报告工厂模型中唯一可达的 Started，不开放 Finished | 排程版本增加、目标状态 ID 匹配，工单、产线、顺序与备注未变 |
| isDefect | 689963559、689963330 的开放缺陷分支。限独立容器且无当前缺陷，使用新 GUID、非致败且未配置原因邮件的 isDefectReason、isInspectNote、isStatus=0。常规原因码仍用原入口 | 以主历史、容器、GUID、原因、备注、状态比对唯一当前缺陷与历史 |
| isDefectUpdate | 689963576 明确区分 Update 和 Resolve。只允许 Update，绑定一条当前缺陷及旧历史，按 689963369 的版本替换规则生成两组旧引用，仅接受同一原因的新检查备注 | 必须生成新历史并保留 GUID、原因与开放状态，验证当前记录唯一。禁止合并、解决、删除或换料 |

上述编号为现场 CLFDefinition 的逻辑编号。库位与供料器操作先检查当前绑定，执行时重新核对计划，未知结果不重发。缺陷更新会替换当前版本，确认前应核对计划中的旧引用。现场用测试标识运行了 14 条只读查询，确认 SQL 和字段可解析，未命中业务样本。未提交真实业务写入，现场签名、事件分支执行和成功回执尚未验收。

该轮 822 项相关回归全部通过。覆盖表与上次对比，7,170 个操作键完全一致，无重复，仅上述 5 个根 POST 从仅草稿转为已映射。419 条受限路径均有具体原因。注册目录保持 464 个工具。

## 上轮 427 项复核

逐一检查 [306 份 PUT 契约](shopfloor-put-review.csv)，其中 118 份来自现场补取，188 份来自匹配摘要的快照。重建需要提供匹配 SHA-256 的文件。612 条斜杠键和括号键路径归并为 306 项，均与对应根 POST 的请求体相同。路径 key 仅规定 string，模型 instanceID 只读，成功响应只标注 200。没有可证明独立更新、重入或恢复的键语义。get_shopfloor_transaction_context 增加 keyed_put 只读契约，未开放 PUT，也不把这些路径记为已映射。

新增三项根 POST，沿用 prepare_electronics_transaction → execute_production_station_transition → verify_production_transaction。执行前复查依赖版本，按唯一历史标记回读，未知状态禁止重发。

| 服务 | 输入与限制 | 现场只读核对和回读 |
| --- | --- | --- |
| isMaterialReqUpdateStatus | isMaterialRequestStatusName、isMaterialRequestState=1，限单行未冻结、未取消且未收料的队列申请 | 设计器及事务历史明细确认 0 为 Requested、1 为 Accepted。核对同一行、申请、队列、产品、单位和版本，要求当前状态与历史均为 1，申请量和余量不变 |
| isOrderLineAssignment | isSelectedScheduledOrder.instanceId、lineAssignment.name，仅首次分配未完成的排程行 | 设计器 FieldDefID 201 对应 Resource，702545934 对应排程行。核对资源 ID、排程、工单、顺序、备注、状态和 ChangeCount |
| isDefectReopen | container 的 name、instanceId，单条 serviceDetails 指定 isOldHistDetail.instanceId 和 isGUID | 现场字段 702546003 指向缺陷历史明细。要求同容器、同 GUID 的最新有效维修记录、状态 1 且不存在当前缺陷。核对新历史及当前记录的状态 0、原因和 GUID |

现场只读查询确认了列和引用类型。测试环境未找到可用的未分配排程行、物料申请明细或已维修样本，未验证实际提交、签名与成功回执。当时 Swagger 未声明 isTransactionType 取值，本轮通过设计器确认了 Update 分支。其余主事务逐项见限制表。当时另有 46 项导入导出、下载和 Modeling 限制，附件下载已在最新批次接入。

上轮相关回归 788 项通过，涵盖新增事务的计划、版本变化拒绝、单次提交和历史核验，以及候选、契约、认证目录与工具发现。对比前后归一化键集合一致，7,170 条无重复，464 个工具无新增。仅 3 条草稿转为已映射，306 条未映射转为仅契约。当时 424 条受限操作均有原因。

## 上轮调用范围

### Shopfloor

[服务清单](../core/shopfloor_forms.json)按服务记录批次、契约 SHA-256、候选字段与允许的表单动作。复用 get_shopfloor_transaction_context 的 include_candidates=true，新增 Factory 120 组、Resource 54 组，只传空表单。现场摘要与审核值不符时停止，不能用候选的新摘要放行旧草稿。

表单 POST 需单独确认。先查 get_shopfloor_transaction_context 返回的 form_actions，再用 inspect_shopfloor_form 预览，核实服务及实例后传 confirm=true。仅允许下表中的单个固定事件，不接收调用方事件名、任意字段或第二事件。该工具默认对 Agent 隐藏。

| action | 新增路径数 | 单次请求及结果范围 |
| --- | ---: | --- |
| actions | 257 | PerformEvent 调用 GetActions，仅读取空表 actionDetails 的数量和有限名称 |
| signature_requirements | 302 | 无键 AdvancedPerformEvent 调用 GetESigRequirements，仅读取空表 eSigRequirement 的数量和有限名称 |
| load_instance | 305 | 带键 AdvancedPerformEvent 调用 Load，仅比较返回的 instanceID 与指定的 16 位十六进制服务实例标识 |

只在 Swagger 明示事件名、事件槽和对应表单字段时纳入。成功响应没有定义完整结构，回包没有匹配字段时不推断为空或核验成功。空表结果不能证明实际交易的签名、动作权限或可提交性。服务实例键不能从容器号或历史事务号推断。已覆盖的专用事件保持原入口。

### Modeling

72 组原生 PUT 复用 update_catalog_maintenance，先用 get_catalog_contract 传实体名、maintenance=true、operation=update。仅允许 comments 加一个 changePackageToAssign 或单元素 changePackagesToRemove，须核对包、实体、版本、冻结与锁定状态、目标回显及关联变化。

另有 47 个实体各增加创建、更新审批路径，71 个实体增加删除审批路径。复用 create_catalog_item、update_catalog_item、delete_catalog_item。get_catalog_contract 传 approved_request=describe 获取契约摘要。审批清单格式见 [单次审批校验](../tools/catalog_approved.py)。observer 必须为该实体，projection 固定为 ["Description"]。创建和更新的审批 body 仅接受契约必填项及非空 description。部署审批人须核对所有必填业务配置与依赖，删除还须核实引用和恢复方案。调用侧不能提交自定义审批正文。删除须同时核对空结果和实例 404。审批适配均未在现场提交。

新增维护提交、审批请求和表单事件使用可信 TLS，部署须配置可信证书链。现场匿名契约读取的摘要只能用于比对，不能替代证书校验。现场未执行事务、写入、签名或候选查询。

## 第三轮调度、物料、维修与原生事件

### 5 个 Shopfloor 主事务

通过 get_shopfloor_transaction_context 确认 plan_fields 和 detail_fields。复用 prepare_electronics_transaction 生成计划，检查 targets_before 与 request 后确认。使用 execute_production_station_transition 单次提交，随后使用 verify_production_transaction 核对唯一标记、事务历史和下表中的业务证据。结果未知禁止重发。

| 服务 | 允许范围 | 核对依据 |
| --- | --- | --- |
| isOrderChangeComments | isSelectedScheduledOrder.instanceId 指向排程行，isComments 为不超过 255 字符的非空备注，isClearComments=false | 排程、工单、产线、状态与顺序未变，备注匹配，变更计数增加 |
| isOrderChangeSequence | serviceDetails 仅两行，每行传 isOrderInstanceID 和 sequence，同一排程同一产线的未完工行交换正整数序号 | 两行身份、变更计数与新顺序。实例 ID 属于排程行，不是工单 |
| isMaterialRequest | isMaterialQueue 指定启用的非套件队列，serviceDetails 单行传 product、isUOM 和 qtyRequested，产品须固定版本 | 拦截相同队列和产品的未结申请，核对申请历史、状态明细、单位与余量 |
| isMaterialReqAcknowledge_v2 | 上述字段另加 isMaterialRequestStatusDetailsID 和 receivedQty，仅支持首次、正数且不超原申请量的收料 | 核对原行、申请号、队列、产品、单位、实收与余量。设备维度仍走 ES_MaterialRequestAcknowledge |
| isDefectRepair | 指定 container 名称与 ID，单条 serviceDetails 传 isCurrentDefects、isOldHistDetail 的实例引用、isRepairNotes 和一条 isRepairActionDetails，isRepairAction 按名称引用 | 仅无需换料的动作。核对缺陷 GUID、维修历史、动作、备注和原当前缺陷移除。未开放替换物料 |

本轮现场仅核对表和字段，未提交真实业务。模拟覆盖申请、执行前变化、单次提交、证据冲突及确认。排程使用唯一主历史及行状态变化作为证据，未取得排程专属历史关联样本。状态已被后续交易改动、缺少唯一主历史或字段不匹配时须人工核实。

### 288 条 Modeling 事件路径

[72 组维护服务](../core/catalog_supplement_events.json)各对应 4 条路径。普通 PerformEvent 与高级 AdvancedPerformEvent 各提供集合 New 和实例 Load。按业务语义只有初始化与加载两类动作，不开放保存、任意事件、第二事件或任意变更字段。CIOUserQueryMaint 的目标模型与已有用户查询重叠，未增加入口。

用 get_catalog_contract 传实体名、maintenance=true、operation=perform_event 或 advanced_event，集合 keyed=false，实例 keyed=true。perform_catalog_maintenance_event 复用同一实体名，集合传 event_name=New，实例传 event_name=Load、instance_id、expected_name，版本对象再传 expected_revision。高级事件传 advanced=true。可选择 key_format=path，普通路径与 OData 键不重复计数。仅返回核对状态及必要身份信息，不回传连接配置和凭据。事件可能产生审计记录，仍需确认。

已对导出的 Swagger 逐条验证请求模型和模拟调用。当前 Modeling HTTPS 证书未通过本机信任校验，真实事件提交仍受阻。部署须配置可信证书链或 CAMSTAR_CONNECTION_CA_FILE。未降低事件提交的证书校验要求。

## 第二轮写入与主事务

### Modeling

[23 个实体白名单](../tools/catalog_supplement_writes.py)涵盖 Feeder、设备、库存库位、物料队列和维修措施等。使用 get_catalog_contract 查看 create 或 update 的允许字段。create_catalog_item 接受 name 以及可选的 description、notes，先按完整名称查重。update_catalog_item 要求 instance_id、expected_name，fields 仅支持非空 description 或 notes，禁止改名、换版本或修改成员。仅创建基础定义，不配置生产关联或启用设备。

沿用原工具确认策略。提交后按名称与实例 ID 核对并逐字段回读。更新前检查冻结和锁定状态。回执或回读不完整时保留 unknown，先查原目标，禁止切换路径重发。

### Shopfloor

沿用 get_shopfloor_transaction_context 查看 plan_fields，prepare_electronics_transaction 生成计划，确认后用 execute_production_station_transition 提交一次，最后由 verify_production_transaction 核对。容器引用必须同时包含 name 和 instanceId，其他引用只传 name，由计划解析并固定实例 ID。提交前重新读取参与对象和数据库基线。仅支持单容器，禁止传入任意事件、绕过校验标志或额外字段。

| 服务 | fields | 边界 |
| --- | --- | --- |
| ContainerFeeder | container、newFeeder | 双方须空闲，不替换其他容器，不另开 FeederContainer 反向入口 |
| isTransferInventory | isContainer、isInventoryLocation、isToInventoryLocation | 电子库存源、目标库位不同，核实原库存明细。普通跨工厂或位置转移仍用 prepare_container_relocation |
| isRemoveInventory | isContainer、isInventoryLocation | 核实唯一原库存明细及移除后状态 |
| isLoadMaterialQueue | isContainer、isMaterialQueue | 启用的非套件队列，容器尚无队列明细 |
| isUnloadMaterialQueue | isContainer、isMaterialQueue | 唯一目标队列明细，未冻结且消耗量为零 |

现场仅通过 Query 只读核对表结构和字段。新增业务写入使用模拟验证，未取得真实提交回执。历史核对要求唯一事务标记、容器 ID、目标关联历史与当前状态全部一致，连续两次证据一致后才释放占用。若部署未在主历史记录容器 ID，或后续交易已改变关联，结果保持待核实。数量、成本、实际库存业务规则及现场权限仍需验收。

## 首轮查询与审批适配

- 71 个新增实体复用 list_catalog_items、get_catalog_item 和 count_catalog_items。只投影名称、实例 ID 和适用版本，不支持扩展视图。写入仅限上述白名单。MfgLines 继续使用原专用工具。144 个实体或维护服务复用 request_catalog_selection_values，固定 ObjectToChange 与空表单。维护服务用实际服务名和 maintenance=true。例如 FeederMaint。范围见 [建模白名单](../core/catalog_supplement.json)。
- get_shopfloor_transaction_context 增加 31 组扩展服务的离线草稿校验及固定候选查询。另 24 组旧契约的路径一致、摘要变化，其中 5 组沿用既有候选入口。扩展摘要仅用于候选查询，不能解锁根事务。使用 offline=true 核对草稿，或单独用 include_candidates=true 查候选。候选字段由契约限定。不能将草稿通过视为可提交。
- Query 的 73 个带键 PUT 复用一个新增入口 update_query_inquiry。原有只读查询、事件 POST、AdHoc 和 AdvancedQuery 继续使用各自工具。两种键写法只调用普通路径一次。

## Query 的部署审批

默认调用 update_query_inquiry(cdo_name="ContainerInquiry", inquiry_key="A1") 只返回本地契约摘要。示例键仅作格式说明。服务范围见 [Query 清单](../core/query_put_contracts.json)。本机直连 Query 的 TLS 证书验证未通过。需要部署可信链或通过 CAMSTAR_CONNECTION_CA_FILE 指定可信 CA。审批提交始终验证证书，不回退到不校验的连接。

审批人须先确认该服务的 PUT 语义、目标、请求字段与事后核对方法。在权限隔离的 CAMSTAR_APPROVED_REQUEST_DIR 绝对目录中放置 UTF-8 JSON。字段为 ticket、expires、base_url、username、route、key、contract、body。ticket 为唯一审批号，expires 为 24 小时内的 Unix 秒，base_url 为不带尾斜线的 Query 地址，username 必须匹配部署身份。route 采用字面值 `PUT /api/ContainerInquiry/{key}`，key 与 inquiry_key 必须一致，contract 为已审核的摘要，body 为审批的 JSON 对象。文件名为 tools.catalog_approved.digest 对整个对象计算的摘要加 .json。不要将审批文件、凭据或业务数据提交到仓库。

传 approved_request=摘要 先核对部署身份、有效期、现场契约和请求。确认后以同一参数加 confirm=true 提交。目录中的 .used 文件在发送前排他创建，审批号不可重用。HTTP 200 只标记 http_200_unverified。无论是否收到回执均须按目标核实实际效果，超时不切换协议或路径重发。

## 保留限制的 62 条操作（全部为设计器抽象服务）

| 类别 | 条数 | 处理依据 |
| --- | ---: | --- |
| Shopfloor 抽象实例 PUT | 33 | 仅草稿。设计器标为抽象服务（`IsAbstract=true`），不可直接实例化提交（273 个非抽象服务已 100% 接入审批适配） |
| Shopfloor 抽象根事务 | 29 | 26 条未映射、3 条仅草稿，全部为设计器抽象基类（`IsAbstract=true`），须通过具体子类执行。逐项见[抽象主事务清单](swagger-shopfloor-pending.csv) |

## 复核与剩余工作

运行 `python -m scripts.audit_full_swagger` 离线重算覆盖表。加 `--refresh` 读取三套目录及补充契约，`--resume` 仅用于同一次采集中断后复用缓存。审批摘要和业务白名单不会随刷新自动扩展。新契约与已审范围发生冲突时须单独评审。

优先核对未映射的主事务是否已有 WCF 或专用计划支持，再按目标、业务效果、确认、签名与回读逐项接入。通用 PerformEvent、AdvancedPerformEvent 和带键更新不按路径自动开放。仅契约行需要补充实际业务入口。审批适配行仍需隔离样本与真实验收。
