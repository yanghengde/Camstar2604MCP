# Modeling Swagger 与 MCP 工具差距及开发计划

## P6-1 人员与质量分流引用反查（2026-12-14）

沿用[建模开发计划](modeling-mcp-development-plan.md)第六阶段的业务范围，先扩展已有 MCP 入口。用 `get_catalog_item(entity="Roles", name="示例角色", view="where_used")` 反查，也可使用 instance_id 精确定位。

| entity | 直接引用字段 | 统计含义 |
| --- | --- | --- |
| Employees | EmployeeRole.EmployeeId、TriageSpecDetail.OwnerId、Event.OwnerId | 角色关联、分流负责人、事件负责人 |
| Roles | EmployeeRole.RoleId、TriageSpecDetail.RoleId、Event.RoleId | 员工关联、分流角色、事件角色 |
| TriageSpecs | CategoryMap.TriageSpecId、TriageSpecDetail.TriageSpecId | 类别映射及规范自身的明细行 |

每个字段分别计数，不返回引用方名单。事件未按状态过滤，明细行也计入结果。两轮身份、变更次数和计数一致才返回完整结果。unknown 表示未核实，零行仅表示所列字段无匹配，不能据此判断有效权限或允许删除。字段依据见 tools/catalog_context_events.py 和 tools/quality_event_triage.py。现场表列及非空样本待核实，可对上表每个实体单独调用 scripts.validate_modeling_p3_5.sample 做只读核查。

本轮扩展已有查询视图，Swagger 路径覆盖仍为 3,783 / 3,836，工具数仍为 399。

## P5-36 部署审批限定的 50 条原路径（2026-12-15）

[50 条 MCP 映射及现场契约](modeling-p5-36-routes.csv) · [调用、单次审批与虚拟机核查](modeling-p5-36-approval.md)

基于 P5-35 待补证快照，复用 5 个现有写工具，覆盖新增 14、修改 3、删除 11、普通事件 9、高级事件 5、原生 PUT 8。事件仅提供 Load。入口均要求 approved_request，执行由部署管理员事先绑定完整请求和回读摘要。未设置审批时保持关闭。

常规覆盖口径仍为 3,786 / 3,836，另外 50 条有审批适配器。scripts/validate_modeling_p5_36.py 独立核对原路径、注册参数和现场 Swagger。未进行现场提交。模拟通过不证明现场可创建抽象类型、可读取权限或可按名称定位审计记录。保留原 P5-35 状态用于追溯。

## P5-35 剩余新增、修改与升版（2026-12-15）

[20 条逐项结果](modeling-p5-35-writes.csv) · [统计](modeling-p5-35-review.json) · [虚拟机核查清单](modeling-p5-35-vm-handoff.md)

新增 3 条原路径受限封装。当前覆盖 3,786 / 3,836（98.70%），剩余 50 条。现场只读核实 Swagger 和零行 SQL，写入及回读仅模拟。尚未确认服务端是否接受空任务数组或继承保养日期。

| 原路径 | MCP 工具 | 条件 |
| --- | --- | --- |
| PUT /api/ProcessLists/{key} | update_catalog_item | 仅空 TaskLists 当前版，保留执行模式 |
| PATCH /api/ProcessLists | revise_catalog_item | 单版本空 TaskLists，不切换当前版 |
| PATCH /api/MaintenanceReqs | revise_catalog_item | 单版本 DateReqs，无清单、提醒、分配或历史关联，回读核实原因和日程 |

先通过 get_catalog_contract 设置 typed_base=true、concrete_entity 和 operation，按 preflight_fields 提供 preflight。实际提交同样指定基类及子类，fields 仅接受 description、notes。升版使用 create_revision，提交前复核原版本，回读不符返回 unknown，禁止重发。服务端拒绝加载时不改道。

## P5 待办（按 P5-34 基线保留）

[53 条待办及映射备注](modeling-p5-backlog.csv)按分组和归一化操作定位。按 P5-35状态 筛选待补证可查看当前 50 条。

- **P5-35 原 20 条剩余 17 条**。新增 14、修改 3。逐条核实基类与具体类型、定位、查重或源版本、确认及回读。仅有契约或子类替代路径时不计入覆盖。
- 其余 33 条。删除 11 条按 [P5-34 核查单](modeling-p5-34-vm-handoff.md) 补证。普通事件 9 条、高级事件 5 条、原生 PUT 8 条按 [P5-33 路径表](modeling-p5-33-routes.csv) 核实上下文与持久化效果。

## P5-34 受限 DELETE（2026-12-14）

P5-31 留下的 25 条中新增 14 条条件式封装，11 条继续关闭。399 个 MCP 工具覆盖 3,783 / 3,836 条归一化操作（98.62%）。剩余 53 条包括 11 条删除、14 条新增、4 条修改、2 条升版、9 条普通事件、5 条高级事件和 8 条原生 PUT。覆盖按原始路径及可调用参数统计，未做现场删除验收。

[25 条路径及引用检查](modeling-p5-34-delete.csv) · [统计](modeling-p5-34-review.json) · [虚拟机只读任务](modeling-p5-34-vm-handoff.md)

- 12 条基类路径限定 24 个基类与子类组合。先用 `get_catalog_contract(entity=基类, operation="delete", typed_base=true)` 查看 concrete_entities，再带 concrete_entity 查具体约束。未指定子类时保持关闭。
- 2 条直接路径包括无已知关联的 ActivityTmpltDisps 和无文件、无附件的 isImages 非当前版。直接路径不传 typed_base 和 concrete_entity。
- `get_catalog_item(view="deletion_impact")` 传 entity、instance_id、name，版本对象加 revision，基类加 concrete_entity。仅核实已知引用范围。文本、外部系统及级联行为需要另行核实。
- `delete_catalog_item` 使用 instance_id、expected_name、适用时的 expected_revision。基类须同时传 typed_base=true 和 concrete_entity，只向原基类路径提交。先核实 TLS、现场契约、具体 CDO、身份、锁、冻结、引用及版本，提交前再查一次。预查与提交之间仍存在并发窗口。
- 部署端 CAMSTAR_DELETE_TARGET 严格绑定 base_url、query_url、entity、instance_id、name、revision、change_count。非版本对象 revision 为 null。基类另须 concrete_entity，子类单独授权无效。执行仍需确认。基类或子类读取失败即停止，包括 2424886、13369354。提交后核实原路径及适用的子类路径 404、子类精确查询和数据库记录消失、原当前版保留。结果不明不重试。
- `scripts/validate_modeling_p5_34.py` 只读检查 25 条 Swagger、49 组 MCP 契约、19 组零行 SQL 和 19 组元数据引用列。未设置删除目标，未修改证书或权限。上轮客户端证书验证问题和基类现场加载能力仍需独立核实。

## P5-33 受限原生 Maintenance 路径（2026-12-14）

对 P5-30 保留的 26 条路径逐条核对。本轮新增 4 条带键事件的受限调用入口，其余 22 条仅提供契约和缺失证据。399 个 MCP 工具覆盖 3,769 / 3,836 条归一化操作（98.25%）。剩余 67 条包括 25 条 DELETE、14 条新增、4 条修改、2 条升版，以及 9 条普通事件、5 条高级事件和 8 条原生 PUT。

[26 条路径与证据](modeling-p5-33-routes.csv) · [统计](modeling-p5-33-review.json) · [虚拟机证书与服务核查任务](modeling-p5-33-vm-handoff.md)

### 调用范围

在 `get_catalog_contract` 查询时指定 `maintenance=true`、`keyed=true`、`native_scope="bound_load"` 和 `operation="perform_event"` 或 `"advanced_event"`。以下示例仅读取接口契约。

```json
{"entity":"WIPMsgMaint","operation":"advanced_event","maintenance":true,"keyed":true,"native_scope":"bound_load"}
```

`perform_catalog_maintenance_event` 仍需确认。沿用 entity、native_scope，执行时传 event_name=Load、instance_id 和 expected_name。高级事件用 advanced=true。不接受第二事件、额外参数、业务变更或任意前后数据。

- SetSessionFilterTagMaint 仅加载当前配置登录名对应的员工。要求 Employees 和 SetSessionFilterTags 两个集合均能按名称及 ID 双向核对，详情允许登录、未冻结、未锁定。使用独立可信客户端，拒绝已有会话 Cookie。禁止设置过滤标签。
- WIPMsgMaint 仅加载未指定类型的 WIPMsgDefMgr 管理记录。instance_id 为管理记录 ID，expected_name 为父对象名。另传 context.parent_entity 和 context.parent_id。支持 Operations、Factories、Resources、ContainerLevels。提交前复核双向关联、类型、冻结、锁定及变更次数。回执必须回显目标及父对象，随后复查关联。未开放消息正文、明细和 PUT。

仅在回显与身份复查通过时标记 acknowledged，effect_verified 仍为 false。Load 可能产生审计，结果 unknown 时禁止重试或改道。其他受限路径可用 native_scope=review 查看 missing_evidence。

### 验证情况

现场 GET 核对到相同员工 ID。只读 SELECT 确认四类父对象共 75 条符合条件的管理记录关联（工序 48、工厂 2、设备 14、容器层级 11）。这些数值不代表服务已接受 Load。可信 HTTPS 预查返回 certificate_verify_failed，未提交事件或 PUT。未修改证书或配置。复核脚本 `scripts/validate_modeling_p5_33.py` 在本地 MCP 核对 48 个契约组合，包含两种实例键格式。

## P5-32 剩余新增、修改与升版路径（2026-12-14）

以 P5-28 剩余 32 条写入路径为基线，新增 10 条基类 PUT 和 2 条基类 PATCH 的受限执行入口。399 个工具覆盖 3,765 / 3,836 条归一化操作（98.15%）。尚余 71 条，包括 14 条 POST、4 条普通 PUT、2 条 PATCH、25 条 DELETE 及 26 条原生 Maintenance 操作。

[32 条逐项清单](modeling-p5-32-writes.csv) · [统计](modeling-p5-32-review.json) · [虚拟机只读任务](modeling-p5-32-vm-handoff.md)

### 选择路径

使用 `get_catalog_contract` 指定 `typed_base=true` 与 `operation=create/update/revise` 查看原路径及限制。未选类型时不开放提交。仅从返回的 concrete_entities 选择具体类型，字段仅允许非空 description、notes。选择后可按 preflight_fields 预查。已有子类分派和专用计划保留原行为，不传 typed_base 时不会启用本轮路径。

以下示例仅查询契约，不提交修改。

```json
{"entity":"UserCodeWithWMs","operation":"update","concrete_entity":"PriorityCodes","typed_base":true}
```

- `update_catalog_item` 使用相同的 entity、concrete_entity、typed_base，并传 instance_id、expected_name、fields。版本对象另传 expected_revision，须为当前版。DateReqs 额外回查并保留原保养原因。这里只允许更新文本，不支持传入对象引用、凭据、子表、改名或切换当前版。
- `revise_catalog_item` 限 Bills 和 RevisionedObjectEntitySubEntities，传 typed_base=true、concrete_entity=ERPBOMs、action=create_revision、name、instance_id、expected_revision、revision 和 fields。要求唯一源版本、无外部控制、无物料行及指定关联，提交后复核源版本、新版本、当前版和版本数量。标准 BOM 仍走专用计划。
- 两类执行均要求可信 HTTPS，提交前重查具体 CDO、冻结、锁、变更包和并发变化。只向指定基类路径发一次请求。回读范围限身份、指定字段与已检查的约束，不证明所有未提交字段和子表均保持不变。结果 unknown 时禁止自动重试和切换路径。

14 条新增路径均未开放基类直写。基类引用类型字段不足以证明新对象的实际类型。另 4 条 PUT 及 2 条 PATCH 缺少可验证的凭据保留、持久身份、会话或继承规则。原有具体子类入口列在清单末列，不计入直接覆盖。

复核脚本 `scripts/validate_modeling_p5_32.py` 使用现场 Swagger GET、零行 SELECT 和本地 MCP 检查 32 条路径及 21 个子类组合。未向 MES 提交新增、修改或升版。实际服务是否接受基类类型绑定及版本继承仍待现场验收。

## P5-31 剩余 DELETE 深度适配（2026-12-14）

以 P5-27 的 40 条未映射删除路径为基线。新增 15 条受限执行映射，25 条保留限制。399 个工具覆盖 3,753 / 3,836 条归一化操作（97.84%），剩余 83 条，包括删除 25 条、原生维护 26 条、新增和修改各 14 条、升版 4 条。

[40 条逐项清单及检查字段](modeling-p5-31-delete.csv) · [统计](modeling-p5-31-review.json) · [虚拟机只读任务](modeling-p5-31-vm-handoff.md)

| 范围 | 实体 | 主要限制 |
| --- | --- | --- |
| 连接与传输 | AIServers、TargetSystems、FTPTransports、MSMQTransports、SMTPTransports、WebServiceTransports、SignalRConfigurations | 仅取身份与保护状态，检查共享表的实际 CDO、来源系统标记、站点、队列和部署引用 |
| 表达式与汇总 | Computations、TextVariables、UserConstants、SummaryTableDefs | 检查已知引用，汇总定义要求停用、无上次及下次运行日期且不是视图。外部脚本与文本引用需单独核实 |
| 抽检与采集 | SampleDataPoints、SampleTests、SamplingPlans、DataCollectionDefs | 只允许明确非当前版，核实版本基表、当前版、明细及历史。采集定义只接受实际类型 DataCollectionDef |

### 使用与边界

1. 用 `get_catalog_contract(entity=..., operation="delete")` 查看 deletion_profile_required、expected_revision_required 和 checked_references。write_enabled 表示有执行入口，不能证明目标可删。
2. 用 `get_catalog_item(view="deletion_impact", entity=..., name=..., instance_id=...)` 做只读检查，版本对象另传 revision。需要可信 HTTPS 及同一 MES 环境的 Modeling 和 Query。若 deployment_target 阻塞，预查仍会返回已核实的引用及 change_count。
3. 部署端默认关闭这 15 条删除。管理员先核实外部引用、备份、目标和影响，再根据审批决定是否为单一目标设置 `CAMSTAR_DELETE_TARGET`。它是 JSON 对象，必须精确包含 base_url、query_url（均不含末尾斜杠）、entity、instance_id、name、revision（非版本对象为 null）、change_count（整数）。该配置不接受 MCP 参数覆盖，使用后应撤销。不要在聊天中粘贴真实配置。
4. `delete_catalog_item` 仍要求确认，传 entity、instance_id、expected_name，版本对象还需 expected_revision。执行前重复核对 ID、名称、类型、冻结与锁、变更次数、依赖和当前版。没有跨接口事务锁，检查与删除之间仍可能发生并发变更。只发一次 DELETE，不清除关联。仅在回执明确、原 ID 返回 404、精确名称及版本查询无记录、物理表原 ID 消失且原当前版仍在时确认结果。unknown 时禁止重发。

`scripts/validate_modeling_p5_31.py` 通过 Swagger GET、Query/AdHoc 的零行 SELECT 和本地 MCP 检查 40 条契约及 15 套查询。没有实际删除或改变部署配置。SQL 编译通过不证明现场可删除，也不证明文本引用、外部使用和级联行为已经核实。

## P5-30 原生 Maintenance 事件与 PUT 深度适配（2026-12-14）

以 P5-26 保留的 85 条路径为基线，覆盖 35 个服务。本轮 32 条事件和 27 条 PUT 新增受限调用入口。另 26 条仅可查询阻塞原因，不计入覆盖。当前 399 个工具覆盖 3,738 / 3,836 条归一化操作（97.45%）。剩余 98 条包含 26 条原生操作、40 条 DELETE、14 条新增、14 条修改和 4 条升版。

[85 条路径及子类清单](modeling-p5-30-routes.csv) · [统计](modeling-p5-30-review.json) · [虚拟机核查任务](modeling-p5-30-vm-handoff.md)

### 调用约定

沿用 `get_catalog_contract`、`perform_catalog_maintenance_event` 和 `update_catalog_maintenance`，保留不传 `native_scope` 时的限制。用服务名作 entity，查询契约时传 maintenance=true。执行工具仍需确认，使用可信 HTTPS，结果未知时不自动重发。

| native_scope | 路径数 | 可用动作 |
| --- | ---: | --- |
| draft | 21 | 无键普通或高级事件，只传 New 初始化空表单。禁止指定父对象或保存，不保证服务接受缺少业务上下文的表单 |
| identity | 6 | ResourceMaint、SPCControlMaint、SubentityMaintenance 的带键 Load。前两者核实 ID 和名称，后者核实具体子类型与父子关系。SPC 持久化查询仍可能被拒 |
| collection_load | 5 | DelegationTaskMaint、EmployeeRoleMaint、MfgCalendarUpdateCalShiftMaint、UIPersonalizationMaint、RolePermissionsMaint 的无键高级 Load，传 advanced=true 和精确实例及 context，以 beforeEventData.objectToChange 绑定目标 |
| package | 27 | PUT 仅允许 comments、可选 dataVersion 和单个 changePackageToAssign 或 changePackagesToRemove。禁止 objectChanges、连接参数、成员或授权修改。提交前复查，提交后核对身份回显和直接包成员关系 |
| review | 26 | 仅查询契约和 support_note，未提供执行入口。V4 安全服务 16 条、ProcessTimerMaint、SetSessionFilterTagMaint、WIPMsgMaint 各 3 条、RolePermissionsMaint 1 条 |

例如查询 `get_catalog_contract` 的父子对象 PUT 契约可使用以下参数，返回 context_fields 和 preflight_fields。预查时在同一调用的 preflight 内传入字段，不会执行 PUT。

```json
{"entity":"EmployeeRoleMaint","operation":"update","maintenance":true,"keyed":true,"native_scope":"package"}
```

子记录的 expected_name 为父对象或受派员工名称，instance_id 为子记录 ID，日历窗口则指定日历 ID。SubentityMaintenance 实例操作和 DataTransportMaint 的 PUT 须先按返回的 concrete_entities 选择 concrete_entity。包引用须提供 name 与 instanceId，移除用单元素数组。核对直接包成员变化只证明本次关联效果，不能据此判断子对象一定可独立打包、配置可安全导出或下游已部署。

`scripts/validate_modeling_p5_30.py` 只向 MES 请求 Swagger GET，按 35 份契约在本地 MCP 核对 97 个路径与子类组合。模拟调用覆盖全部 59 条新增路径，未向 MES 提交事件、PUT、权限变更或变更包操作。现场授权、实际回显和业务效果均待实测。

## P5-29 剩余查询、选择值及文件接口（2026-12-14）

本次新增 14 条 Swagger 路径映射。3,836 条归一化操作中已有 3,679 条 MCP 映射（95.91%），注册工具 399 个。剩余 157 条包括原生 Maintenance 事件与 PUT 85 条、删除 40 条、新增和修改各 14 条、升版 4 条。详见[逐条映射和现场证据](modeling-p5-29-routes.csv)、[统计](modeling-p5-29-review.json)和[虚拟机核查任务](modeling-p5-29-vm-handoff.md)。

| 范围 | 调用方式 | 实测边界 |
| --- | --- | --- |
| SPCControls 的 3 条 GET | 列表和详情用 `list_quality_references`、`get_quality_reference_details`，传 `kind=spc_control`，详情传明确 instance_id。计数用 `count_catalog_items` 传 `entity=SPCControls`。三者均需 `native_query=true` | 列表和计数返回 2424886，工具标记不完整。没有可信实例 ID，未发详情请求。只投影名称与 ID 或计数 |
| 7 条选择值 | 先调用 `get_catalog_contract`，指定 `operation=selection_values`。再按 selection_scope 调用 `request_catalog_selection_values`。普通 RolePermissionses、SPCControls 传 name 查询 ObjectToChange。四个 V4 安全服务传 maintenance=true 和空表单查询 MaintenanceLevel 或 Factory。RolePermissionsMaint 传 maintenance=true、objectToChange 的 name 与 instanceId 及整数 permissionType，先核实身份再查 PermissionType | 已核对 Swagger 并模拟候选响应。现场可选字段和返回结构待确认，身份预查被拒即停止 |
| 3 条指定服务的文件路径 | 部署端设置单个 `CAMSTAR_DOCUMENT_SERVICE` 后，`create_document_with_file`、`verify_document_upload` 和 `download_document_file` 传匹配的 service_name。下载指定 revision，或用 use_ror=true 与可信 expected_sha256 走名称路径 | 仅模拟传输。创建后按版本 1 在相同服务回读并核对摘要。未配置时不启用指定服务路径 |
| 1 条独立暂存 | 新工具 `stage_modeling_file` 使用 filename 和 content_base64。默认隐藏、要求确认，部署开关 `CAMSTAR_ALLOW_FILE_STAGING` 默认关闭 | 仅模拟传输。即使 HTTP 200，也保留 unknown 和日志，不能据此认定存储或清理成功。创建与暂存共享重名保护，禁止换路径重试 |

复核脚本 `scripts/validate_modeling_p5_29.py` 仅向 MES 发送 GET。本轮没有真实上传、下载、候选 POST 或权限变更。

## P5-28 独立采集定义与基类升版分派（2026-12-14）

在 35 条新增、修改和升版缺口中，DataCollectionDefs 的 POST、PUT、PATCH 各增加 1 条直接映射。按 3,836 条归一化操作计，覆盖 3,665 条（95.54%），剩余 171 条，工具总数仍为 398。另有 32 条原始写入路径受限。子类替代路径不计为原始路径覆盖。[逐条清单](modeling-p5-28-writes.csv)列出了各路径的直接入口、限制和可选子类。

### 直接操作独立 DataCollectionDef

显式指定 `entity="DataCollectionDefs", direct_definition=true`，不可同时传 concrete_entity。普通调用保持原有子类分派行为。独立定义只支持 description、notes 基础字段，至少提供一个。采集点、分组和绑定仍走采集专用计划。

- 创建使用 create_catalog_item，fields 还需 name、revision，要求名称未被任一类型占用，请求首版为 ROR。
- 修改使用 update_catalog_item，提供 instance_id、expected_name、expected_revision，要求准确匹配当前 ROR。
- 升版使用 revise_catalog_item，传 action="create_revision"、name、instance_id、expected_revision 和新 revision，请求新版本为非当前版，核实原 ROR 未变化。
- 仅预查时，调用 get_catalog_contract，传相同 entity 和 direct_definition，operation 选 create、update 或 revise。按 preflight_fields 构造 preflight。升版预查使用 expected_name 表示源名称。示例为 `{"entity":"DataCollectionDefs","direct_definition":true,"operation":"create","preflight":{"fields":{"name":"P528-READONLY-UNUSED","revision":"A","description":"P528"}}}`。

提交前核对 Swagger、CDO 物理类型、基表、源版本及重复版本。修改和升版要求源对象未冻结、未锁定。提交后核对明确版本、实例、当前版及指定字段。结果不明禁止重发。现场 Swagger 的名称字段标注对应变更类型 DataCollectionDefChanges（6340），持久对象为 DataCollectionDef（1790）。现场已有 12 条采集定义均为派生类型，没有可用的独立定义样本。创建预查不证明能成功创建独立定义。

### 通过基类入口指定实际升版对象

先查询 `get_catalog_contract(entity="Bills", operation="revise")` 的 concrete_entities 与 plan_entities。对 5 个基类共核对 43 个分派组合，包括 Bills 3 个、DataCollectionDefs 2 个、MaintenanceReqs 3 个、ProcessLists 3 个、RevisionedObjectEntitySubEntities 32 个。不同基类可能指向同一子类。

调用 revise_catalog_item，传入具体 concrete_entity 和 action="create_revision"。普通子类复用已有升版逻辑。BOMs、UserDataCollectionDefs、DataPointCollectionDefs 仅生成待确认计划，fields 使用 changes，核对源实例 ID 后才保存计划。标准 BOM 升版按原有策略让新版本成为 ROR。基类分派不支持直接切换 ROR。

[核验报告](modeling-p5-28-review.json)由 `venv/Scripts/python.exe -X utf8 scripts/validate_modeling_p5_28.py` 生成。仅执行 Swagger、只读查询及预查，未提交 MES 写入。实际写入及异常回读采用模拟测试。产品限制核对见[虚拟机任务单](modeling-p5-28-vm-handoff.md)。

## P5-27 删除依赖与单实例删除（2026-12-14）

P5-26 留下的 63 条 DELETE 路径均可通过 `get_catalog_contract(entity=..., operation="delete")` 查看现场契约和开放状态。23 条已接入 `delete_catalog_item`，另 40 条只提供契约、限制原因，不计入可执行覆盖。398 个工具合计映射 3,662 / 3,836 条归一化操作（95.46%），剩余 174 条。详见[路径及检查项](modeling-p5-27-delete.csv)、[只读核查结果](modeling-p5-27-review.json)。

| 新增范围 | 数量 | 实体 |
|---|---:|---|
| 原因与联签历史 | 4 | ComponentDefectReasons、LocalReworkReasons、RemoveDifferenceReasons、ESigCosignReasons |
| 空分组 | 7 | CompDefectReasonGroups、ContDefectReasonGroups、ReworkReasonGroups、LocalReworkReasonGroups、NamedObjectGroups、UserCodeGroups、SPCChartDefGroups |
| 抽检和 SPC | 3 | AQLLevels、InspectionLevels、SPCViolations |
| 门户与界面 | 9 | ActionsMenus、Dictionaries、MenuDefinitions、PortalTabs、PortalMessageCategories、UIPageFlows、UIPreferences、UIVirtualPages、WebParts |

1. 查契约的 write_enabled、checked_references 和 empty_group_required。通过专用查询获得实际 ID 与预期名称，再用 `get_catalog_item(entity=..., instance_id=..., name=..., view="deletion_impact")` 预查。抽检等级的普通详情仍使用 get_quality_reference_details。
2. 预查核对真实 CDO 类型和物理表映射。发现额外的直接引用列、派生类型不符、读数不一致或状态未知时停止。分组核对直接成员、子组、解析成员和默认对象类型。SPC 违例另按名称核对历史。仅核查列明的引用与可见记录，不能排除脚本、文本、自定义系统或检查后出现的并发变化。
3. 经明确授权后，执行入口接受 entity、instance_id 和 expected_name。执行前重跑检查，单次删除后按原 ID 和同名列表回查。回执不明时禁止重发。无引用发现不代表具备权限。
4. 可用 `venv/Scripts/python.exe -X utf8 scripts/validate_modeling_p5_27.py` 复查。脚本仅请求现场 Swagger、列表、详情及只读 SELECT。抽查 9 条被拦截，12 条无可见样本，1 条通用组因无法按目标类型核实而停止，1 条 WebParts 在检查范围内未发现引用。未提交 DELETE，真实删除权限与效果未验收。

下一步参见[虚拟机只读核查单](modeling-p5-27-vm-handoff.md)。优先查明版本对象基表、当前版本和历史关联，再评估活动模板及共享标签的删除边界。

## P5-26 原生维护集合事件和单包 PUT（2026-12-14）

在 P5-25 的 120 条原生维护缺口中新增 35 条映射。按 P5-6 的 3,836 条归一化操作重算，已映射 3,639 条（94.86%），剩余 197 条。MCP 工具仍为 398 个。详见[120 条路由对照表](modeling-p5-26-routes.csv)和[具体子类清单](modeling-p5-26-review.json)。

### 基类集合事件

16 个基类服务各增加一个普通和一个高级集合入口。预查示例为 `get_catalog_contract(entity="BillMaint", operation="advanced_event", maintenance=true, keyed=false, preflight={"event_name":"New"})`。通过后可调用 `perform_catalog_maintenance_event(entity="BillMaint", event_name="New", advanced=true)`。普通事件使用 `advanced=false`。工具只构造 New 单事件，不接受具体子类、目标键、字段、参数或第二事件，不调用保存。可能产生审计记录。只返回声明过的非敏感字段名，不返回业务值。实例 Load 仍需指定具体子类和精确身份。

### 单包维护

`update_catalog_maintenance` 扩展至 BillMaint（3 种子类）、Maintenance（161 种子类）和 ShopFloorSettingses（对应 ShopFloorSettingsMaint）。先查 `get_catalog_contract`，传 maintenance=true、operation="update"。基类再指定 concrete_entity。仅接受明确实例、预期名称、必要版本、维护备注和单包关联或移除。提交前复核目标、冻结、锁定及包成员关系。提交后核实回显与成员变化，结果未知禁止自动重发。禁止通过这些路径修改 objectChanges。

### 证据范围

`venv/Scripts/python.exe -X utf8 scripts/validate_modeling_p5_26.py` 只读取现场 Swagger 和 EDM，并在本地构造请求、核对注册表与确认策略。现场未提交任何事件或 PUT。Maintenance 和 BillMaint 的 New 预查在受信任通道返回 certificate_verify_failed。客户端确认自签名证书未受信任（verify_code=18），未设置 CAMSTAR_CONNECTION_CA_FILE，运行时结果仍待核实。参见[虚拟机只读核实单](modeling-p5-26-vm-handoff.md)。

剩余 85 条原生维护缺口包括 29 条普通事件、21 条高级事件和 35 条 PUT。优先核实父子上下文与不可独立持久化的服务。安全管理、连接参数及目标回显不可靠的接口保留限制。

## P5-25 剩余 248 条分类与首批封装（2026-12-14）

以 P5-6 留存的 3,836 条归一化操作为分母，按 P5-24 注册表固定 248 条基线。[逐条分类](modeling-p5-25-gaps.csv) 记录起始状态、当前映射、入口、限制及下一步。[现场核对摘要](modeling-p5-25-review.json) 由 `venv/Scripts/python.exe -X utf8 scripts/validate_modeling_p5_25.py` 生成。沿用 398 个工具，将已映射操作从 3,588 提升到 3,604（93.95%）。每条操作只计一次，支持部分字段即可计为映射，现场业务成功率另计。

### 使用方式

- 先调用 `get_catalog_contract(entity="BillMaint", operation="selection_values", maintenance=true)`，从 `allowed_expressions` 选择一个字段。例如 `request_catalog_selection_values(entity="BillMaint", maintenance=true, selection_values_expression="ObjectChanges.BillType", fields={})`。只返回名称、ID 和分页信息。原有 `alternative` 仍用于通过具体子类查询 ObjectToChange。
- 13 个服务均可选择 WhereUsedConfig 或 ChangePackageToAssign，后者只查询候选。BillMaint 还支持 ObjectChanges.BillType 和 ObjectChanges.DefaultProductType，ProcessListMaint 还支持 ObjectChanges.Workstation 和 ObjectChanges.WorkstationGroup。共 30 种服务与字段组合。现场检查了 Swagger，响应仅做模拟测试。
- 对 ContainerDefectReasons、ReworkReasons、KPIMatrixs，先用 `get_catalog_item(entity=..., instance_id=..., view="deletion_impact")` 核查 11、13、8 项引用。两类原因的列表和详情沿用质量专用工具。删除用 `delete_catalog_item`，必须给出 ID 和预期名称。提交前复核锁定、冻结、引用及变更计数，提交后核对 ID 和同名记录。结果不明不重发。检查范围不包括所有自定义脚本、外部或文本引用。
- 现场两类原因各一个样本均被拦截，矩阵无可见样本。未执行删除、事件、权限或变更包操作。详见[虚拟机只读核实单](modeling-p5-25-vm-handoff.md)。

### 剩余 232 条开发顺序

| 建议顺序 | 操作 | 数量 | 下一步 |
|---|---|---:|---|
| 1 | PerformEvent、AdvancedPerformEvent、原生 PUT | 45 + 37 + 38 | 先核实父子记录的目标绑定和回执，再处理基类及权限上下文 |
| 2 | DELETE | 63 | 按实体补反向引用、历史依赖与删除后核验 |
| 3 | 新增、修改、升版 | 15 + 15 + 5 | 其中 26 条新增或修改已有子类分派，保留原基类缺口 |
| 4 | 选择值、列表、详情、计数 | 7 + 3 | 核实安全服务身份、权限和 SPC 持久化对象 |
| 5 | 文件 | 4 | 核实 serviceName、暂存归属、清理及哈希 |

## P5-24 员工、角色和安全服务上下文（2026-12-14）

扩展 `get_catalog_contract` 和 `perform_catalog_maintenance_event`，使用服务名作为 entity。7 个服务共增加 14 条归一化事件映射，工具总数保持 398。沿用事件工具的显式确认策略。只开放表内事件，不开放安全服务 PUT、保存、授权、撤权、复制、第二事件或自定义业务字段。已有 EmployeeRoleMaint 关联加载继续使用 P5-22 的父子记录校验。

| 服务 | 可用路径与事件 | 明确输入 |
|---|---|---|
| EmployeeMaint、RoleMaint | 普通及高级集合 New、实例 Load | New 无参数。Load 传 instance_id 与 expected_name |
| RolePermissionsMaint | 普通及高级实例 Load | 按 RolePermissionses 的 ID 和名称核验，另传 context.permission_type。只校验非负 int32，实际分类须由部署确认 |
| V4_InstanceSecurity、V4_ObjectTypeSecurity、V4_Security | 高级集合 Load | context 指定 subject_entity、subject_id、subject_name |
| V4_ServiceSecurity | 高级集合 LoadPermissionsUser 或 LoadPermissionsGroup | 同上，另传 service_name。仅接受现有映射内且有维护事件契约的服务名 |

V4 的 subject_entity 只接受 Employees 或 V4_SystemSecurityGroups。按 ID 回读名称并按名称查验唯一性，自动构造 maintenanceLevel=1 与 userName，或 maintenanceLevel=2 与 groupName。不使用复制级别 3。未证实 V4 路径键含义，因此仅支持携带 beforeEventData 的集合高级事件。返回摘要不包含原始员工、组、权限条目或服务器报文。returned_permission_count 仅为实际返回数组长度，不证明有效授权、组织适用性或完整性。

### 预查示例

以下为 `get_catalog_contract` 参数，使用前替换模拟主体身份。省略 preflight 可只查契约。实际调用需显式确认，将 preflight 内参数平铺到事件工具，并保留 entity、传 advanced=true。V4 不传外层 instance_id。预查不会提交事件。New 仅请求草稿初始化，事件可能产生审计，回执冲突、主体漂移或超时按 unknown 处理，禁止自动重发。

```json
{
  "entity": "V4_ServiceSecurity",
  "operation": "advanced_event",
  "maintenance": true,
  "keyed": false,
  "preflight": {
    "event_name": "LoadPermissionsUser",
    "context": {
      "subject_entity": "Employees",
      "subject_id": "1111111111111111",
      "subject_name": "P524_SAMPLE",
      "service_name": "EmployeeMaint"
    }
  }
}
```

### 覆盖与现场限制

按 P5-6 快照合并键格式，累计事件 1,114 / 1,196，PUT 261 / 299，总映射 3,588 / 3,836（93.53%），余 248 项。现场 Swagger、EDM 与 24 次本地请求构造已核对。实际 EmployeeMaint、RolePermissionsMaint、V4_ServiceSecurity 预查均在读取契约阶段返回 certificate_verify_failed。未提交 MES 安全事件，未修改员工或权限。历史 RolePermissionses 详情拒绝 13369354、权限类别枚举与 V4 回显语义仍需独立证据。

运行 `venv\Scripts\python.exe -X utf8 scripts\validate_modeling_p5_24.py` 可复查契约和工具注册。详见[路径和事件明细](modeling-p5-24-review.json)与[虚拟机只读任务](modeling-p5-24-vm-handoff.md)。

## P5-23 基类与抽象 Maintenance 实例操作（2026-12-14）

扩展 `get_catalog_contract`、`perform_catalog_maintenance_event`、`update_catalog_maintenance`，工具总数保持 398。16 个基类服务均支持按实例调用普通或高级 Load，13 个支持有维护备注的单包关联或移除。仅开放现有具体服务已支持的操作。BillMaint、DataTransportMaint 和 Maintenance 不开放基类 PUT。所有基类均禁止透传业务字段、第二事件或集合 New。

**覆盖口径**　以 P5-6 Swagger 快照为分母，合并普通键和括号键。新增 32 个事件映射和 13 个 PUT 映射。事件累计 1,100 / 1,196，原生 PUT 累计 261 / 299，整体 3,574 / 3,836（93.17%），余 262 项。类型组合、键格式和包操作方向不重复计入路径数量。

### 如何调用

1. 先使用 `get_catalog_contract`，entity 填基类**服务名**，传 maintenance=true、keyed=true，并选 perform_event、advanced_event 或 update。此时 write_enabled=false，查看该操作的 concrete_entities。空列表代表该操作未开放。
2. 在外层指定 concrete_entity，再查一次契约，核对 cdo_type_name、preflight_fields、allowed_events 或 allowed_actions。下例为模拟身份，实际预查请替换为同一条子类记录的 ID、名称及固定版本。

```json
{
  "entity": "MaintenanceReqMaint",
  "operation": "perform_event",
  "maintenance": true,
  "keyed": true,
  "key_format": "odata",
  "concrete_entity": "DateReqs",
  "preflight": {
    "event_name": "Load",
    "instance_id": "1111111111111111",
    "expected_name": "P523_SAMPLE",
    "expected_revision": "A"
  }
}
```

3. 经确认后，调用事件工具时保留 entity、concrete_entity、key_format，将 preflight 内参数平铺。高级事件另传 advanced=true。PUT 的 fields 必须包含 comments 和一项单包动作，可选原始 dataVersion。预查不证明授权。原有具体子类入口、专用准备与执行工具保持不变。

工具通过具体集合按 ID 读取目标，名称和适用版本必须匹配。实际调用保留基类路径，引用类型由允许的子类映射确定。普通引用带 name、instanceId 和 cdoTypeName，版本引用另加 revision、useROR=false。通用 Maintenance 的 BaseObjectRef 只传 instanceId 和 cdoTypeName，仍按具体子类核实身份。响应缺失类型、目标不符或回读异常时标记 unknown，不自动切换服务、子类或键格式重发。

### 核查和现场限制

读取现场 Swagger 与 EDM，核对 415 个 Load 组合（170 个不同子类）及 247 个包操作组合（163 个不同子类），完成 2,648 次本地请求构造。用 `venv\Scripts\python.exe -X utf8 scripts\validate_modeling_p5_23.py` 可复查契约和 MCP 注册。实际 cdoTypeName 取自具体维护服务名移除 Maint 后缀，并与 EDM 类型名移除 Entity 后缀对照，尚待服务器回显证实。

BillMaint 和 MaintenanceReqMaint 预查在受信任 HTTPS 通道返回 certificate_verify_failed，未发出业务事件或 PUT。P5-4 的服务授权问题仍需独立核实。变更包关联效果仅模拟，路径映射不代表现场写入通过。

[具体类型与路径清单](modeling-p5-23-review.json) · [虚拟机只读核查任务](modeling-p5-23-vm-handoff.md)

## P5-22 父子对象与上下文维护事件（2026-12-14）

扩展 `perform_catalog_maintenance_event` 和 `get_catalog_contract`，使用原生服务名作为 entity，以 context 传递业务上下文。工具总数保持 398。下表各服务均支持普通及高级实例 Load，仅前三行支持高级集合 New。集合普通 PerformEvent 无数据槽，继续关闭。高级事件仅提交 firstEvent 和 beforeEventData，禁止第二事件、保存、授权、转派、启停及任意字段透传。PUT 范围保持不变。

| 服务 | context 字段与约束 | 高级 New |
|---|---|---|
| AssignedMaintReqMaint | parent 指定 Resources 或 MaintenanceClasses，related 指定保养要求具体子类和固定版本 | 支持 |
| ResourceMaintReqMaint、MaintClassMaintReqMaint | parent 分别为设备、保养类，related 同上 | 支持 |
| TrainingRecordMaint | parent 为 Employees，related 为带 revision 的 TrainingRequirements | 支持 |
| EmployeeRoleMaint | parent 为 Employees，related 为 Roles，定位既有 EmployeeRoleId | 关闭 |
| DelegationTaskMaint | assigned_employee 与 target_employee 均为 Employees，仅变更管理委托，核实双方并只传子记录引用 | 关闭 |
| UIPersonalizationMaint | parent 为 UIVirtualPages，workspace_id 为非负 int32，仅允许 OwnerId 为空且页面匹配的记录 | 关闭 |
| MfgCalendarUpdateCalShiftMaint | parent 为 MfgCalendars，shift_start、shift_end 为含时区的时间戳，按班次开始时间左闭右开，输出通过校验的返回条数 | 关闭 |

### 调用示例

以下为 `get_catalog_contract` 只读预查示例。实例 Load 须将示例 ID、名称和版本替换为真实值。instance_id 为子记录 ID，日历服务例外，使用日历自身 ID。保养要求仅接受 DateReqs、RecurringDateReqs 或 ThruputReqs。

```json
{
  "entity": "ResourceMaintReqMaint",
  "maintenance": true,
  "operation": "perform_event",
  "keyed": true,
  "key_format": "odata",
  "preflight": {
    "event_name": "Load",
    "instance_id": "3333333333333333",
    "context": {
      "parent": {"entity": "Resources", "instance_id": "1111111111111111", "name": "P522_RESOURCE"},
      "related": {"entity": "DateReqs", "instance_id": "2222222222222222", "name": "P522_REQ", "revision": "A"}
    }
  }
}
```

高级集合草稿预查使用 operation=advanced_event、keyed=false、key_format=path 和 event_name=New，省略最外层子记录 instance_id，仍需明确父对象和关联版本。提交使用同一 entity，将 preflight 内各参数平铺到事件工具，按契约传 advanced 和 key_format。New 仅请求初始化，不能代替实际创建。New、Load 均可能留下审计记录。

工具在提交前重复核对引用和持久关联，草稿要求不存在相同关联。提交后核对上下文回显和持久关系。回执缺失或冲突、窗口不符、提交后漂移均标记 unknown，不自动重发。acknowledged 不代表持久化效果已验证。只返回核验摘要，不返还角色、员工、页面内容或原始响应。

### 覆盖率与限制

按 P5-6 快照合并两种键格式后新增 20 项，含 16 项实例 Load、4 项集合 New。事件入口 1,068 / 1,196，PUT 248 / 299。总映射 3,529 / 3,836（约 92.00%），余 307 项。WIPMsgMaint 与 SubentityMaintenance 尚缺可靠的目标绑定，继续仅提供契约或既有选择值。

已读取现场 Swagger 和 EDM，验证 36 种本地请求构造，11 条只读关联 SQL 以空结果条件检查语法和列名。保养关联、培训和委托缺少现场样本。培训、班次的受信任预查均遇到 certificate_verify_failed，未越过 Swagger 读取阶段。现场未发送业务事件或写入，服务端键及回显语义仍待核实。运行 `venv\Scripts\python.exe -X utf8 scripts\validate_modeling_p5_22.py` 可复查契约和注册。

[逐服务字段及路径](modeling-p5-22-review.json) · [虚拟机核查任务](modeling-p5-22-vm-handoff.md)

## P5-21 剩余原生 Maintenance 服务（2026-12-14）

对 P5-20 后剩余 60 个服务逐项核对。扩展 `get_catalog_contract`、`perform_catalog_maintenance_event`、`update_catalog_maintenance`，MCP 仍为 398 个工具。现场 Swagger 与 EDM 取样后，在本地完成 170 个请求构造检查。新入口提交和回读仅执行模拟测试。

| 新增范围 | 服务数 | 行为 |
|---|---:|---|
| 事件 | 23 | 集合 New 或实例 Load，普通及高级事件均只允许一次无参数调用，高级事件只接受第一事件 |
| PUT 描述、备注或单个变更包 | 2 | Factories、isImages，后者要求显式版本，不改文件内容 |
| PUT 单个变更包 | 3 | Sites、SPCQueries、SummaryTableDefs，不传凭据、SQL 或配置内容 |
| PUT 绑定目标的描述、备注 | 4 | OperatorLogs、ModelingESigReqs、ExternalPermissions、V4_SystemSecurityGroups，沿用 P5-18 的 special_profile，核对关联字段未变 |

9 个 PUT 服务均在上述 23 个事件服务内。其余 14 个仅开放 New 和 Load，连接设置、成员、授权及签名相关动作沿用既有专用流程。事件不返回业务对象、配置值或已填字段清单。调用 Load 前后按实体 ID、名称和适用版本核对身份，缺少目标回显即报告未知。New 不提交保存，但可能产生审计记录。超时或结果不明时只核查原请求，不切换键格式重发。

**统计口径**　两种键格式合并。新增 92 条事件映射及 9 条 PUT 映射。按 P5-6 快照累计映射 3,509 / 3,836（91.48%），余 327 项。原生事件已映射 1,048 / 1,196，PUT 已映射 248 / 299。路径映射不说明所有字段、事件或现场写权限已通过验收。

**未开放通用提交的 37 个服务**　16 个基类或抽象服务、10 个依赖父对象或专有业务上下文的服务、7 个权限或人员安全服务、ResourceMaint、ProcessTimerMaint、SPCControlMaint 与 SetSessionFilterTagMaint。设备主数据继续使用 `prepare_resource_change` 和 `execute_resource_change`。查询受限契约可查看 blocker。详见[服务逐项报告](modeling-p5-21-review.json)。

### 预查和调用

用服务名或实体名查询维护契约。执行工具传对应实体名。以下仅预查，不向 MES 提交事件。要核对实例 Load，传 keyed=true 并在 preflight 内加入 instance_id、expected_name，isImages 还需 expected_revision。PUT 预查使用 operation=update，按 allowed_actions 提供 fields，若要求 special_profile，放在 preflight 内与 fields 同级。执行时将 preflight 内参数平铺，附加实体名。不要把 special_profile 放进 fields。

```json
{
  "entity": "FactoryMaint",
  "operation": "perform_event",
  "maintenance": true,
  "keyed": false,
  "preflight": {"event_name": "New"}
}
```

**现场限制**　新范围的预查和提交复用连接配置工具的受信任 HTTPS 客户端。普通 Swagger 读取成功，受信任客户端在 FactoryMaint 的事件与 PUT 预查均返回 certificate_verify_failed，stage=tls，submission_state=not_submitted。当前进程没有配置 CAMSTAR_CONNECTION_CA_FILE。实际服务端证书链和访问名待核实，未修改信任配置。参见[虚拟机和 MCP 部署端核查任务](modeling-p5-21-vm-handoff.md)。变更包与直接成员的关联仍需历史样本核实。

运行 `venv\Scripts\python.exe -X utf8 scripts\validate_modeling_p5_21.py` 重新读取契约并核对工具注册。该检查不执行实际服务事件、变更包操作或业务 PUT。

## P5-20 原生 Maintenance PUT（2026-12-14）

扩展 `update_catalog_maintenance` 和 `get_catalog_contract`，仍为 398 个工具。新增 225 个服务的按实例 PUT 映射。按 P5-6 快照合并路径键和 OData 括号键后，原生 PUT 从 14 / 299 增至 239 / 299，60 项仅提供契约。整体映射 3,408 / 3,836（88.84%），余 428 项。路径映射只统计已提供调用入口的操作，字段和现场效果另行核实。

| 新增范围 | fields 的操作字段，三选一 | 回读依据 |
|---|---|---|
| 175 个服务 | objectChanges 内仅 description 或 notes，可同时提供 | 目标字段值 |
| 225 个服务 | changePackageToAssign 为含 name、instanceId 的对象 | 目标包直接成员从 0 到 1 |
| 225 个服务 | changePackagesToRemove 为单元素数组，元素同上 | 目标包直接成员从 1 到 0 |

新入口要求非空 comments，可传服务原始 dataVersion，不从 ChangeCount 推算。文本不支持清空。50 个服务的 objectChanges 另有必填业务字段，保留为单包操作。普通更新仍用实体工具。旧服务沿用各自的处理逻辑。

以下为 `get_catalog_contract` 只读预查示例。将占位值替换为目标身份。版本对象另传 expected_revision，工具固定 useROR=false。提交前核对 allowed_actions 和 metadata_fields，经确认后将 entity、key_format 和 preflight 内各参数平铺传给 `update_catalog_maintenance`。

```json
{
  "entity": "ActionCategories",
  "operation": "update",
  "maintenance": true,
  "key_format": "path",
  "preflight": {
    "instance_id": "1111111111111111",
    "expected_name": "P520_SAMPLE",
    "fields": {
      "comments": "修订分类说明",
      "objectChanges": {"description": "新的分类说明"}
    }
  }
}
```

提交前重复读取身份、冻结和锁定标志、版本状态及相关字段，变更包操作另查包身份、状态、版本、成员与锁。发现漂移、无实际变更或证据不足即停止。只发一次 PUT，不切换键格式重试。回执异常、目标回显冲突或回读失败返回 unknown，按请求号核实后再决策。effect_verified 仅表示观察到业务目标值，不能证明审计备注已保存或独占事务。

[契约报告](modeling-p5-20-review.json) 记录现场 Swagger 和 EDM 对照、两种键格式共 1,250 次本地请求构造。可运行 `venv\Scripts\python.exe -X utf8 scripts\validate_modeling_p5_20.py` 重新采集。现场 ActionCategories、WorkCenters、ChangeMgtSpecs、ChangeMgtWorkflows、DataPointCollectionDefs、SamplingPlans 通过描述修改只读预查。BusinessProcessSpecs、BusinessProcessWorkflows 详情返回 HTTP 400 / MES 13369354，已复核预查在提交前阻止。当前未见变更包样本，查询语句可执行，包与成员关联键和直接成员判定仍需样本确认。所有 PUT 及其效果回读仅模拟，未验证现场写权限。详见[虚拟机只读任务](modeling-p5-20-vm-handoff.md)。

## P5-19 原生 Maintenance 事件（2026-12-14）

扩展 `perform_catalog_maintenance_event` 及 `get_catalog_contract`，工具总数保持 398。新增 225 个维护服务，其中 193 个按名称管理，32 个显式指定版本。旧入口仍按各自的契约处理，OperationMaint、SpecMaint 继续使用专用工具。

| 请求路径 | 本轮新增服务允许的事件 | 目标绑定 |
|---|---|---|
| POST /api/{service}/PerformEvent | New | 只发 event，不传业务变更 |
| POST /api/{service}/AdvancedPerformEvent | New | 只发 firstEvent |
| POST /api/{service}/{key}/PerformEvent | Load | data.objectToChange |
| POST /api/{service}/{key}/AdvancedPerformEvent | Load | beforeEventData.objectToChange |

**计数口径**　每服务有 2 条集合路径和 2 条实例路径。实例路径同时核对普通路径键和 OData 括号键，共 1,350 种请求构造，按 P5-6 规则合并键格式后新增 900 条映射。事件路径已映射 956 / 1,196，仍有 60 个服务的 240 条路径仅提供契约。整体映射 3,183 / 3,836（82.98%），余 653 项。每条路径可能声明多种事件，此统计不能代表所有事件或 MES 写入效果均已验收。

### 调用和预查

用 `get_catalog_contract` 查看 allowed_events、event_entity 和 preflight_fields。调用事件使用返回的 event_entity。以下为只读预查参数示例，实际使用时替换目标身份。

```json
{
  "entity": "TaskLists",
  "operation": "advanced_event",
  "maintenance": true,
  "keyed": true,
  "key_format": "odata",
  "preflight": {
    "event_name": "Load",
    "instance_id": "1111111111111111",
    "expected_name": "示例任务清单",
    "expected_revision": "A"
  }
}
```

- 集合预查使用 keyed=false、key_format=path，preflight 只传 event_name=New。New 初始化维护上下文，不发送 Execute 或保存动作。持久创建仍用实体创建或专用计划工具。
- 实例预查核对 ID、名称及适用版本。执行时将 preflight 参数传入事件工具，另传 entity，高级路径传 advanced=true。实例键默认使用带引号的 OData 格式，显式 path 才使用普通路径键。版本对象固定 useROR=false。
- 本轮新增服务拒绝自定义参数、第二事件、前后数据和任意对象变更。执行前再次读取 Swagger，核对事件声明、路径、引用类型和目标。不会根据失败结果切换键、服务或实体重发。ProcessTimerMaint 的历史限制保留。
- 原生调用保留确认策略。New 和 Load 均可能留下审计记录。事件返回请求证据、已填充的已知字段名及可用的目标核验状态，不回传原始响应或字段值。Load 回显缺失、与原目标冲突、回读失败或超时均按 unknown 处理。acknowledged 只代表可确认的回执，effect_verified 保持 false，按请求号复查事务。
- 本轮现场使用 GET 核对 Swagger 和 EDM。已通过认证 MCP 会话核对工具目录、策略及代表性契约。全部提交用模拟 MES 测试。没有向现场发送原生事件。

[服务与类型清单](modeling-p5-19-review.json) · [事件实现](../tools/catalog_events.py) · [只读核对脚本](../scripts/validate_modeling_p5_19.py) · [模拟测试](../tests/test_modeling_p5_19.py) · [虚拟机只读核查任务](modeling-p5-19-vm-handoff.md)

## P5-18 特殊业务实体写入（2026-12-14）

在 `create_catalog_item`、`update_catalog_item` 和 `get_catalog_contract` 中增加服务端配置别名 special_profile 及对应预查。14 条待处理路径中新增 6 条 POST、4 条 PUT，另 4 条保留限制。按 P5-6 快照重新计算，共映射 2,283 / 3,836（59.52%），剩余 1,553 项，注册工具仍为 398 个。剩余创建和修改各 15 条，其中各 13 条可按 P5-17 选择具体子类，基类本身未直连。

| 实体 | POST | PUT |
|---|---|---|
| ExternalPermissions | 创建非系统必需的外部权限定义 | 描述、备注，保留 SRC 字段和 Required |
| V4_SystemSecurityGroups | 创建绑定域与全名的组定义 | 描述、备注，保留域及全名 |
| ModelingESigReqs | 引用四项已有签名要求，核对解析结果 | 描述、备注，核对直接要求、解析结果和继承状态 |
| OperatorLogs | 创建与已有资源和日志类型组关联的定义 | 描述、备注，核对原关联 |
| SummaryTableDefs | 创建禁用的单表投影汇总定义，不接收自由 SQL | 沿用已有描述、备注工具 |
| isImages | 创建首个外部 HTTPS 引用版本 | 沿用 P5-15 元数据修改 |
| SetSessionFilterTags | 受限 | 受限 |
| SPCControls | 受限 | 受限 |

本轮新增操作仅接受具体实体名，不经通用基类转发。配置别名绑定实体、名称及适用的版本或实例 ID。预查使用 get_catalog_contract 的 preflight，传 special_profile 和 fields，修改另传 instance_id、expected_name。实际提交仅一次，结果不明确时只读复查。

SetSessionFilterTags 的 name 同时必填且只读，会话目标与持久化语义未确认。SPCControls 既往按名称定位失败，错误码 2424886。两者的写入契约返回 blocker，未开放直接提交。

现场仅核对认证 MCP 注册、Swagger 和 EDM，模拟 MES 验证提交、回读及异常分支。未使用真实配置、未修改现场权限和签名、未执行 SQL 或访问外部图像。实际授权、引用格式、业务副作用及持久化需另行验收。

[配置和调用示例](modeling-p5-18-profiles.md) · [虚拟机只读核查任务](modeling-p5-18-vm-handoff.md) · [现场报告](modeling-p5-18-review.json) · [实现](../tools/catalog_special.py) · [模拟测试](../tests/test_modeling_p5_18.py)

## P5-17 基类与具体子类写入分派（2026-12-14）

在 `get_catalog_contract`、`create_catalog_item`、`update_catalog_item` 接入可选参数 `concrete_entity`。原清单 11 组之外，Applications 和 UIProviderComponents 也有可核实的具体类型。本轮共 13 组，26 个基类与操作组合。按实际子类去重，创建可选 182 类，修改可选 184 类。工具总数仍为 398。

| 基类 | 创建可选 | 修改可选 | 示例或限制 |
|---|---:|---:|---|
| Applications | 1 | 1 | ChangeMgtApplications |
| Bills | 3 | 3 | ERPBOMs、ResourceBOMs，标准 BOMs 走计划 |
| DataCollectionDefs | 2 | 2 | UserDataCollectionDefs、DataPointCollectionDefs 均走计划 |
| DataTransports | 4 | 4 | FTP、SMTP、MSMQ、WebService，仍需 P5-16 配置别名 |
| MaintenanceReqs | 3 | 3 | DateReqs、RecurringDateReqs、ThruputReqs |
| NamedDataObjectEntitySubEntities | 148 | 149 | SummaryTableDefs 仅修改，受限权限、日志等未开放 |
| ObjectGroups | 27 | 27 | EmailGroups、UserCodeGroups 等 |
| ProcessLists | 3 | 3 | TaskLists、MfgOrderTaskLists、RecipeLists |
| ProcessObjectTemplates | 6 | 6 | ActivityTemplates 等 |
| RevisionedObjectEntitySubEntities | 32 | 33 | isImages 仅修改，标准 BOMs 走计划 |
| UIProviderComponents | 3 | 3 | UIPageFlows、UIVirtualPages、WebParts |
| UserCodes | 31 | 31 | CommentTypes 等 |
| UserCodeWithWMs | 3 | 3 | Owners、PriorityCodes、StartReasons |

### 使用方式

1. 调用 `get_catalog_contract(entity="UserCodes", operation="create")`，从 concrete_entities 选择目标。基类返回 write_enabled=false，表示禁止对基类路径直接提交。
2. 加入 `concrete_entity="CommentTypes"` 再查同一契约，读取子类路径及字段。是否支持 preflight 以该子类契约为准。若已知子类，可继续直接传原 entity。
3. 普通创建、修改使用相同的基类和具体类型组合，fields 沿用子类字段。修改须提供 instance_id、expected_name，版本化对象还须提供 expected_revision。下例仅展示参数，调用创建或修改工具会产生实际写入。

```json
{"entity":"UserCodes","concrete_entity":"CommentTypes","fields":{"name":"示例类型","description":"分类说明"}}
```

4. 若子类在 plan_entities 内，工具只准备计划。创建时 fields 传 name、revision、changes，修改时 fields 仅传 changes，并用外层身份参数核对原实例。标准 BOM 和采集定义在保存修改计划前比对实例 ID。下例准备用户采集定义创建计划。

```json
{"entity":"DataCollectionDefs","concrete_entity":"UserDataCollectionDefs","fields":{"name":"示例采集","revision":"A","changes":{"description":"采集定义"}}}
```

准备成功仍为 not_submitted。审阅并确认后才能把 plan_id、plan_digest 交给 execute_bom_change 或 execute_data_collection_change。未指定子类、不匹配、受限或执行失败时不会切换到其他子类或基类重发。

**覆盖口径**　现场只读验证了继承关系、子类 Swagger 请求体契约、MCP 注册和基类可选列表。模拟测试覆盖子类提交、回读、失配阻断及计划流程，未在 MES 真实写入。26 个分派组合复用已有子类路径，基类直连覆盖保持 2,273 / 3,836（59.25%）。剩余 21 条创建、19 条修改中各有 13 条提供子类分派。扣除这些组合后，仍有 8 条创建、6 条修改需要独立处理。

[全部类型对应表](modeling-p5-17-review.json) · [分派实现](../tools/catalog_dispatch.py) · [只读复查脚本](../scripts/validate_modeling_p5_17.py) · [模拟测试](../tests/test_modeling_p5_17.py)

## P5-16 连接配置与数据传输维护（2026-12-14）

复用 `create_catalog_item` 和 `update_catalog_item`，以下 7 个实体各新增 POST /api/{entity} 和 PUT /api/{entity}/{key}。按 P5-6 快照，已映射 2,273 / 3,836（59.25%），余 1,563 项。实体创建剩余 21 条，修改剩余 19 条。注册工具仍为 398 个。DataTransports 基类及这批对象的删除操作仍受限。

| 实体 | 本轮配置范围 |
|---|---|
| FTPTransports | 传输类型、服务器及可选端口、账号、可选口令 |
| SMTPTransports | 传输类型、服务器、端口、SSL、账号、可选口令 |
| MSMQTransports | 传输类型、Direct 队列地址、账号、口令 |
| WebServiceTransports | 传输类型、HTTPS 服务地址、账号、口令 |
| SignalRConfigurations | HTTPS 服务地址、Hub 名称、日志开关 |
| AIServers、TargetSystems | IP 地址、端口、账号、版本字段、可选口令。未开放数据库连接参数 |

**调用方式**

- 创建用 `create_catalog_item(entity, fields, connection_profile=...)`，fields 包含 name，可选 description、notes。修改用 `update_catalog_item(entity, instance_id, expected_name, fields, connection_profile=...)`，fields 仅支持 description、notes 或空字典。
- 先用 `get_catalog_contract(entity, operation, preflight=...)`。preflight 内传 connection_profile、fields，修改另传 instance_id、expected_name。返回 changed_fields 和 password_will_be_submitted。实际执行会重新查重、检查身份和配置。**即使 fields 为空，也会提交绑定配置以及已启用的口令。**
- 服务端配置别名绑定实体、名称及修改目标 ID。修改不可切换地址、账号、端口、传输类型或 Hub。工具不接收内联连接配置，不访问目标端点，不发邮件或投递消息。仅向已配置的 Modeling 服务提交。
- 回读核对非口令字段，结果仅显示字段名与核对状态。unknown 时只读复核，禁止自动重发。本轮现场只核实认证 MCP 注册、Swagger 和 EDM 字段。写入、回读与异常处理使用模拟 MES。未使用真实别名，未证明现场写权限、口令持久化及连通性。

[配置示例与虚拟机只读核查](modeling-p5-16-vm-handoff.md) · [现场契约结果](modeling-p5-16-review.json) · [只读复查脚本](../scripts/validate_modeling_p5_16.py) · [模拟测试](../tests/test_modeling_p5_16.py)

## P5-15 SPC 定义与外部图像元数据维护（2026-12-14）

本轮在 `create_catalog_item` 和 `update_catalog_item` 增加 5 个操作，仍为 398 个注册工具。按 P5-6 快照重算，累计映射 2,259 / 3,836（58.89%），余 1,577 项。其中实体创建剩 28 条，修改剩 26 条。映射只计入口，不代表现场写权限、所有字段或服务端持久化已通过验收。

| 实体 | POST /api/{entity} | PUT /api/{entity}/{key} | 现场只读预查 |
|---|---|---|---|
| SPCChartDefGroups | 创建基础图表组 | 修改描述、备注 | 创建、修改均通过 |
| SPCViolations | 创建基础违例定义 | 修改描述、备注 | 创建通过，抽样未找到合适的修改目标 |
| isImages | 未开放 | 修改当前外部图像描述、备注 | 无可见样本 |

**只读预查示例**

```python
get_catalog_contract(entity="SPCViolations", operation="create",
                     preflight={"name": "SPC示例", "description": "定义说明"})
get_catalog_contract(entity="SPCChartDefGroups", operation="update", preflight={
    "instance_id": "<ID>", "expected_name": "示例组", "fields": {"notes": "修订说明"}})
get_catalog_contract(entity="isImages", operation="update", preflight={
    "instance_id": "<ID>", "expected_name": "示例图像", "expected_revision": "A",
    "fields": {"description": "新描述"}})
```

创建时将预查字典作为 `fields` 传给创建工具。修改时将预查字典各项作为修改工具的同名参数。执行前重新核实，PUT 从目标补入 Swagger 必填的原名称和图像原版本，禁止在 fields 中改写身份。

- SPC 仅维护基础文本。保留 CDX-C6-MODEL- 隔离对象限制，不编辑组成员、规则参数或登记越限事务。创建的基础定义可能还需在 MES 中配置后才能投入使用。
- 图像使用 P5-14 的外部图像条件，要求来源和当前 ROR 唯一匹配。回读比较身份、状态、描述、备注和文件引用，不传文件、不获取外链、不核实文件内容。
- 未执行现场写入。提交超时、异常回执或回读不符时按 unknown 处理，先只读复查，不自动重发。

### 剩余创建和修改路径

以下前四组每个实体均剩 POST 和 PUT，最后一组仅剩 POST。按实体根路径统计，不重复计算括号键。

| 后续工作 | 实体 | 路径数 |
|---|---|---:|
| 核实基类与具体类型、专用工具的映射 | Bills、DataCollectionDefs、DataTransports、MaintenanceReqs、NamedDataObjectEntitySubEntities、ObjectGroups、ProcessLists、ProcessObjectTemplates、RevisionedObjectEntitySubEntities、UserCodes、UserCodeWithWMs | 22 |
| 连接参数、地址和凭据隔离 | AIServers、FTPTransports、MSMQTransports、SMTPTransports、SignalRConfigurations、TargetSystems、WebServiceTransports | 14 |
| 权限、电子签名、日志与会话语义 | ExternalPermissions、ModelingESigReqs、OperatorLogs、SetSessionFilterTags、V4_SystemSecurityGroups | 10 |
| 核实实体查重、定位和业务字段 | Applications、SPCControls、UIProviderComponents | 6 |
| 专用创建流程 | SummaryTableDefs、isImages | 2 |

[现场报告](modeling-p5-15-review.json) · [虚拟机核查任务](modeling-p5-15-vm-handoff.md) · [只读复查](../scripts/validate_modeling_p5_15.py) · [模拟测试](../tests/test_modeling_p5_15.py)

## P5-14 删除与图像升版（2026-12-14）

复用 398 个已注册工具中的 `delete_catalog_item` 和 `revise_catalog_item`，新增 6 条 Swagger 路径映射。按 P5-6 快照重算，累计 2,254 / 3,836（58.76%），余 1,582 项。映射表示存在参数匹配的入口，实际写权限和现场执行结果均未验证。

| 新增路径 | 已知引用检查项 | 现场只读抽样（每类至多一条） |
|---|---:|---|
| DELETE /api/DocumentViewers/{key} | 13 | 无可见样本 |
| DELETE /api/PortalMenuDefinitions/{key} | 15 | 两项阻断 |
| DELETE /api/EMailMessages/{key} | 15 | 检查范围内未发现阻断 |
| DELETE /api/EMailDistributions/{key} | 14 | 无可见样本 |
| DELETE /api/EmailGroups/{key} | 19 | 无可见样本 |
| PATCH /api/isImages | — | 无可见样本 |

**只读预查示例**（替换为目标实体的真实名称和 ID）

```python
get_catalog_item(entity="EmailGroups", name="示例组", instance_id="<ID>", view="deletion_impact")
get_catalog_contract(entity="isImages", operation="revise", preflight={
    "name": "示例图像", "instance_id": "<ID>", "revision": "A",
    "new_revision": "B", "fields": {"description": "修订说明"}
})
```

- 删除使用 `delete_catalog_item(entity, instance_id, expected_name)`。执行前复核身份、锁定、冻结、已知引用和检查期间的数据变化。无法完成检查或存在阻断时停止。提交后要求原 ID 返回 404 且同名查询为空。引用清单不涵盖未知扩展，预查也不能消除并发修改风险。
- 图像仅支持 `revise_catalog_item` 的 `create_revision`。执行参数 `expected_revision` 为源版、`revision` 为目标版。只允许从当前 ROR 创建非当前版，限外部图像且无附件、上传或 XShare 引用。`fields` 仅接受 description、notes。请求不携带文件引用，依赖服务端继承。回读核对新旧身份、元数据、文件引用及原 ROR，不验证二进制内容。若引用未继承，可能已有新版本，不能自动重试。
- 两类操作遇到 `submission_state=unknown` 时只读复查，不重发。现场未执行 DELETE 或 PATCH，提交与异常分支通过模拟 MES 测试。
- 仍保留 5 条基类 PATCH 缺口。`Bills`、`ProcessLists`、`MaintenanceReqs`、`RevisionedObjectEntitySubEntities` 的升版契约返回 `revision_alternatives`，需确认具体类型后使用对应工具。标准 BOM 使用 prepare_bom_change 和 execute_bom_change。DataCollectionDefs 的 point、user 类型可走 prepare_data_collection_definition 和 execute_data_collection_change。子类入口不计为基类覆盖。

[现场结果](modeling-p5-14-review.json) · [虚拟机只读核查](modeling-p5-14-vm-handoff.md) · [复查脚本](../scripts/validate_modeling_p5_14.py) · [测试](../tests/test_modeling_p5_14.py)

## P5-13 分组成员、邮件分发和模板维护（2026-12-14）

新增 `POST /api/EmailGroups` 和 `PUT /api/EmailGroups/{key}`，分别使用 `create_catalog_item`、`update_catalog_item`。另扩展 5 类已有入口。基于 P5-6 快照，累计映射 2,248 / 3,836（58.60%），余 1,588 项。注册工具总数为 398。整组删除、邮件传输配置和发送邮件未开放。

| entity | 本轮支持的内容 |
|---|---|
| EmailGroups | entries 引用员工，groups 引用其他邮件组。禁止直接提交 emailTransport |
| NamedObjectGroups | 直接成员和同类型子组。entryType 支持 Customer、Vendor、Part、ProductFamily、DocumentSet |
| UserCodeGroups | 直接成员和同类型子组。entryType 支持 PriorityCode、CommentType、Occupation、LogEntryType |
| RevisionedObjectGroups | 直接成员须指定固定 revision，子组须同类型。entryType 支持 Document、ProcessTimer、TrainingRequirement、TaskList、Recipe |
| EMailDistributions | employeeRecipients、roleRecipients 和 externalRecipients 分别维护员工、角色和外部地址 |
| EMailMessages | 可单独更新 sender、subject 或 message。回读时核对字段，不返回邮件内容 |

通用组创建成员时须明确 entryType。更新读取原组的 EntryType，禁止切换类型。未识别类型和 SPCChartDef 的成员写入保持关闭。每个集合单次接受 1 至 100 条。服务端是否持久保留通用组的 EntryType 仍待写入验收，字段不一致会标为 unknown。

### 只读调用示例

以下均调用 `get_catalog_contract`。示例名称与 ID 需替换为原环境中允许引用的真实身份。创建时以名称或实例 ID 定位成员，若两者均提供则必须一致。工具解析后同时提交名称与 ID。

```json
{
  "entity": "EMailDistributions",
  "operation": "create",
  "preflight": {
    "name": "ShiftNotice",
    "employeeRecipients": [{"name": "EmployeeA"}],
    "roleRecipients": [{"name": "RoleA"}],
    "externalRecipients": ["example@example.invalid"]
  }
}
```

```json
{
  "entity": "RevisionedObjectGroups",
  "operation": "create",
  "preflight": {
    "name": "StandardDocuments",
    "entryType": "Document",
    "entries": [{"name": "WorkInstruction", "revision": "A"}]
  }
}
```

修改前，使用 `get_catalog_item` 的 `include_details=true` 展开明细，或用 `detail_fields` 选取 Entries、Groups、ResolvedEntries，邮件分发可选 EmployeeRecipients、RoleRecipients、ExternalRecipients。解析成员不作为直接移除目标。外部地址只显示从零开始的索引和遮蔽标记。

```json
{
  "entity": "EmailGroups",
  "operation": "update",
  "preflight": {
    "instance_id": "1111111111111111",
    "expected_name": "ShiftA",
    "fields": {
      "entries-Expanded": [
        {"listItemAction": "add", "value": {"name": "EmployeeB"}},
        {"listItemAction": "delete", "key": {"instanceId": "2222222222222222"}}
      ]
    }
  }
}
```

更新只能提交增量。外部地址单独移除时使用 `"externalRecipients-Expanded":[{"listItemAction":"delete","index":0,"value":"example@example.invalid"}]`。工具先核对地址和索引，再按索引删除。提交前复查原集合和冻结、锁定状态。复查与实际提交之间仍存在并发变更窗口，尤其应避免多人同时调整外部地址列表。回读时对照变更后完整的受影响集合，包括应保留的其他成员。未知结果不自动重发。

实际写入时，创建用 `create_catalog_item` 的 entity 和 fields，fields 取创建预查中的 preflight。修改用 `update_catalog_item` 的 entity、instance_id、expected_name、fields。预查不证明写权限。

### 验收范围

6 类创建预查均通过。现场仅 NamedObjectGroups 和 EMailMessages 有可见样本，分别验证了详情与描述、主题的更新预查。未在 MES 新建、修改、删除记录或发信。成员增删、冲突处理、层级校验和写后回读使用模拟 MES。P5-11 关于分组与分发仅支持基础字段的记录是当时范围，当前以本节为准。

[现场只读结果](modeling-p5-13-review.json) · [成员维护代码](../tools/catalog_members.py) · [验证脚本](../scripts/validate_modeling_p5_13.py) · [模拟测试](../tests/test_modeling_p5_13.py) · [虚拟机核查说明](modeling-p5-13-vm-handoff.md)

## P5-12 用户常量、计算定义与门户消息分类（2026-12-14）

新增三条创建路径，均使用 `create_catalog_item`。按 P5-6 的 3,836 项 Swagger 快照重算，已映射 2,246 项（58.55%），余 1,590 项。工具数保持 398。另支持 5 个枚举字段的选择值查询，复用已映射的选择值路径，不重复计数。

| 新增 POST 路径 | 必填业务字段，另需 name | 限制 |
|---|---|---|
| /api/UserConstants | dataType、variableExpression | 可选 variableUsage、unresolvedValue |
| /api/Computations | resultDataType、resultName、computationExpression | 数值结果可选 decimalScale、roundingRule、lowerLimit、upperLimit、displayLimits。上下限用十进制字符串。不支持参数子表、容器属性写入和越限覆盖 |
| /api/PortalMessageCategories | yellowMinRange、yellowMaxRange、categoryNotificationMap | 逐个核实 MessageCategoryLabels 引用。原始数组与 Expanded 为同一集合的两种表示，创建只传原始数组 |

### 使用示例

下列三段均为 **只读预查**，工具名为 `get_catalog_contract`。移除 preflight 可查看整份契约。确认需要实际写入时，调用 `create_catalog_item`，保留 entity，把 preflight 对象改作 fields，移除 operation。写入入口会再次校验并查重。示例中的标签须替换为现场已存在的唯一名称，可同时给出 instanceId。

```json
{
  "entity": "UserConstants",
  "operation": "create",
  "preflight": {"name": "BatchSize", "dataType": 1, "variableExpression": "42", "variableUsage": 1}
}
```

```json
{
  "entity": "Computations",
  "operation": "create",
  "preflight": {
    "name": "TotalExample", "resultName": "Total", "resultDataType": 9,
    "computationExpression": "1 + 2", "decimalScale": 2, "roundingRule": 3,
    "lowerLimit": "0", "upperLimit": "10", "displayLimits": true
  }
}
```

```json
{
  "entity": "PortalMessageCategories",
  "operation": "create",
  "preflight": {
    "name": "QualityInbox", "yellowMinRange": 0, "yellowMaxRange": 2,
    "categoryNotificationMap": [
      {"messageCategoryLabel": {"name": "ExistingLabel"}, "notificationTypes": [1],
       "sequence": 1, "displayInMessageCenter": true, "displayInConcierge": false}
    ]
  }
}
```

使用 `request_catalog_selection_values` 读取现场枚举，传 entity 和下表中的一个 selection_values_expression，省略 fields 和 maintenance。参数区分大小写。结果中的 Value 为整数。新增枚举值或名称发生变化时停止返回未经核实的映射。

| entity | selection_values_expression | 本轮候选数 |
|---|---|---|
| UserConstants | DataType、VariableUsage | 7、4 |
| Computations | ResultDataType、RoundingRule | 7、3 |
| PortalMessageCategories | CategoryNotificationMap.NotificationTypes | 5 |

两种数据类型均支持 1 整数、2 浮点、3 定点、4 字符串、6 时间戳、7 布尔、9 十进制。现场候选未包含 5 对象。表达式按文本校验并保存，工具不执行表达式，也不保证 MES 运行时语法或计算结果。门户映射拒绝重复标签、重复通知类型、重复顺序和倒置区间。提交后只返回身份和逐字段核对结果，不回显表达式及完整通知配置。超时或核对不完整时保留 unknown，不自动重发。

### 验收边界

3 个创建入口通过认证 MCP 的只读预查、模拟提交和回读。现场已核实 5 个枚举和一条已有门户分类的 4 条映射。用户常量和计算定义未取到可见样本。未在 MES 创建记录，写权限和实际运行效果未验证。本轮没有开放这三类对象的业务字段更新或删除。

[现场预查结果](modeling-p5-12-review.json) · [复核脚本](../scripts/validate_modeling_p5_12.py) · [创建规则](../tools/catalog_definitions.py) · [模拟验收](../tests/test_modeling_p5_12.py)

## P5-11 新增 9 条创建路径及写入与文件专项复核（2026-12-14）

### 本轮实际开发

`create_catalog_item` 新增 9 个 entity 选项，对应 9 条此前受限的 `POST /api/{entity}`。每次只处理一条记录。根据现场 Swagger 限制写入字段，查重后提交，按名称唯一定位后用实例 ID 回读。未知回执或回读不完整时保留 unknown，不自动重发。创建成功只证明提交字段已核对，后续业务配置仍需分别处理。

| 实体 | 开放范围 | 未开放范围 |
|---|---|---|
| EMailMessages | 必填 name、sender、subject，可选 message、description、notes。发件人和主题限非空单行，邮件内容仅内部比对 | 发信、失败自动通知 |
| EMailDistributions | name，可选 description、notes | 收件人、角色、外部地址 |
| DocumentViewers | name，可选 description、notes | 命令行、工作目录 |
| UIPageFlows、UIPreferences、UIVirtualPages | name，可选 description、notes | 页面布局、代码、子项配置 |
| NamedObjectGroups、RevisionedObjectGroups、UserCodeGroups | name，可选 description、notes | 成员、嵌套组、版本引用 |

例如，使用 `get_catalog_contract` 只读检查邮件模板。返回 preflight_input=fields 的目录允许传入完整创建字段，返回字段名、查重结果和未提交状态。checks_passed 不证明写权限。

```json
{
  "entity": "EMailMessages",
  "operation": "create",
  "preflight": {
    "name": "MaintenanceReminder",
    "sender": "notifications@example.invalid",
    "subject": "保养提醒",
    "message": "请查看本班次的保养任务。"
  }
}
```

实际创建时使用 `create_catalog_item`，将同一组待提交字段放在 fields 内。下例只创建分组基础记录，调用会向 MES 写入。

```json
{"entity":"NamedObjectGroups","fields":{"name":"LineA_Equipment","description":"A 线设备组"}}
```

9 项通过现场只读预查及带认证的 MCP 模拟提交与回读。未向现场提交写入。基于 P5-6 快照重算，归一化映射由 2,234 增至 2,243 / 3,836（58.47%），仍有 1,593 项未映射。注册工具保持 398 个。按路径统计，不能据此推断所有字段和事件均可用。

### 既有入口和文件复核

本轮共 87 项，含原计划 72 项、另 6 项文件路径及新增的 9 项。核对 43 组现场 Swagger、认证 MCP 目录、Agent 注册、参数与策略。除明确列出的模拟测试外，既有入口仅核对映射与契约，未现场写入或下载。

- 65 项业务入口中，28 项采用准备和执行分离流程，30 项直接写入，6 项删除仅收 key，1 项为固定版本下载。MfgOrders、Operations、ProductTypes、Products、Specs、Workflows 的删除仍需补充目标身份校验和删除后回读。
- 7 项基类操作展开为 30 个具体类型预查。9 项创建查重通过，21 项修改、删除或升版缺少可见样本，未验证写权限。不能将子类结果计为基类写入通过。
- 文件共 7 条路径，含上述固定版本下载。按名称下载仍使用显式 ROR 解析。4 个服务或暂存变体保持受限。原 P4 文件本地日志存在，当前未查到同名文档，重复提交保护仍在。未清除日志、上传、重试或切换服务。虚拟机可沿用[历史上传只读核查单](modeling-p5-6-vm-handoff.md)的 A 节。

[87 项明细](modeling-p5-11-review.csv) · [39 项预查](modeling-p5-11-preflight.csv) · [汇总](modeling-p5-11-summary.json) · [只读复核脚本](../scripts/validate_modeling_p5_11.py) · [模拟测试](../tests/test_modeling_p5_11.py)

后续的 SummaryTableDefs 创建涉及 SQL 和目标表，单独评审。

## P5-10 上下文依赖型选择值适配（2026-12-14）

核对 P5-9 剩余的 15 项上下文契约。复用 `request_catalog_selection_values`，通过认证的进程内 MCP 验证 8 条原生选择值路径，每条限下表一个字段。6 项有候选，2 项为空。另做 3 次带父对象的验证，同一路径仅统计一次。工具总数保持 398。

| 维护服务 | selection_values_expression | 空表单 | 可选父对象 |
| --- | --- | --- | --- |
| AssignedMaintReqMaint、MaintClassMaintReqMaint | MaintenanceReq | 均有候选 | 无 |
| ResourceMaintReqMaint | MaintenanceReq | 有候选 | Resources |
| EmployeeRoleMaint | Role | 有候选 | Employees |
| TrainingRecordMaint | TrainingRequirement | 空候选 | Employees |
| DelegationTaskMaint | ObjectChanges.DelegationReason | 空候选 | 无 |
| MfgCalendarUpdateCalShiftMaint | ObjectToChange | 有候选 | 无 |
| WIPMsgMaint | OperationToFind | 有候选 | 无 |

例如，先用 `get_catalog_contract` 指定服务名、`maintenance=true` 和 `operation=selection_values` 查看 selection_scope，再调用候选工具。

```json
{"entity":"ResourceMaintReqMaint","maintenance":true,"selection_values_expression":"MaintenanceReq","fields":{}}
```

如需传入设备或员工，fields 仅可包含 `parentDataObject.instanceId`，值为真实的 16 位十六进制实例 ID。工具先按父对象类型读取身份，匹配后才提交候选请求，失败时停止。返回行仅保留 Name、InstanceId，版本对象另保留 Revision。带设备和员工的两条非空查询以及培训空查询均验证了响应结构，**未证明服务端按父对象过滤**。候选不能用于确认已分配角色、已关联保养或培训资格。班次候选不验证班次起止时间。分页或响应裁剪不能计作通过。

Maintenance、SubentityMaintenance、UIPersonalizationMaint 及四个 V4 安全服务仍仅核对契约。加上此前的 9 个非持久化维护基类、5 项 SPCControls 和 2 项角色权限查询，共余 23 项未映射查询。

以 P5-6 的 3,836 项快照为基线，累计映射 2,234 项（58.24%），查询映射 1,412 / 1,435（98.40%）。沿用历史验收口径，累计查询通过 1,196 / 1,412（84.70%），含 485 项空响应。只统计已验证字段对应的路径，不代表整张表单、所有表达式或写入能力均已验证。

[15 项明细](modeling-p5-10-review.csv) · [汇总](modeling-p5-10-summary.json) · [验收脚本](../scripts/validate_modeling_p5_10.py) · [虚拟机只读核查任务](modeling-p5-10-vm-handoff.md)

## P5-9 选择值与受限查询适配（2026-12-14）

**50 项未映射查询中，本轮新增 19 项，余 31 项。** 对 50 项核对现场契约，使用带认证的进程内 MCP 对新增路径逐一验证。用 P5-6 Swagger 快照重新计算全部 3,836 项，只有下表前两行的映射发生变化。工具总数仍为 398。

| 范围 | 项数 | 现场结果与处理 |
| --- | ---: | --- |
| 普通选择值 | 9 | 4 项有候选，5 项空候选 |
| 原生维护选择值 | 10 | 4 项有候选，6 项空候选 |
| 非持久化维护基类 | 9 | 既往 2424886。单独验证 9 个具体类型示例，7 项有候选，2 项为空，基类仍仅契约 |
| 上下文不完整 | 15 | 9 个子记录引用、1 个通用引用、1 个班次时间范围、4 个无目标引用的安全服务。仅查契约 |
| SPCControls | 5 | 列表和计数复现 400 / 2424886，未取详情或执行两条候选。实际控制项与图定义分开处理 |
| RolePermissionses | 2 | 既往详情 Load 拒绝 13369354，维护契约要求 permissionType。本轮未执行权限候选 |

普通与原生均支持 Employees、EmployeeGroups、Roles、ShopFloorSettingses、ESigMeanings、ESigRequirements、ESigRoleGroups、SetupAccesses、SPCConnections。另支持 Sites 原生候选。调用 `request_catalog_selection_values` 时用实体名，原生路径加 `maintenance=true`。以下示例读取员工候选。

```json
{"entity":"Employees","maintenance":true,"selection_values_expression":"ObjectToChange","fields":{}}
```

新增路径限空表单，不传写入必填字段或连接参数。返回行仅保留 Name 和 InstanceId。超长时按 next_offset 传 choice_offset，分页会重新读取，不能假设为固定快照。空候选仅验证响应结构。用 `get_catalog_contract` 查看 selection_enabled 和约束。遇到非持久化维护基类时，按 alternative 显式选择具体类型，例如 `{"entity":"Bills","concrete_entity":"BOMs","selection_values_expression":"ObjectToChange"}`。不会自动切换类型或重试。

累计映射 2,226 / 3,836（58.03%），查询映射 1,404 / 1,435（97.84%）。沿用 P5-8 的历史验收结果，累计查询通过 1,188 / 1,404（84.62%），含 483 项空响应。映射不等于现场验收。未重新执行全部历史查询或任何写入。

[50 项逐条结果](modeling-p5-9-review.csv) · [汇总](modeling-p5-9-summary.json) · [虚拟机核查说明](modeling-p5-9-vm-handoff.md) · [验收脚本](../scripts/validate_modeling_p5_9.py)

## P5-8 详情样本与权限复核（2026-12-14）

**复查 217 项，新增通过 RecurringDateReqs 详情 1 项。** 在 P5-6 和 P5-7 的累计口径下，已映射查询通过数由 1,168 增至 1,169 / 1,385（84.40%），含 472 项空响应。P5-8 按详情操作计数，未重新统计此前已通过的列表和候选结果。优先处理记录由 229 项降至 228 项。

[复查明细](modeling-p5-8-review.csv) · [汇总](modeling-p5-8-summary.json) · [样本清单](modeling-p5-8-samples.csv) · [具体类型](modeling-p5-8-scoped.csv) · [字段证据](modeling-p5-8-details.json) · [权限请求](modeling-p5-8-permissions.csv) · [写入预查](modeling-p5-8-roles.csv) · [虚拟机交接](modeling-p5-8-vm-handoff.md)

| 复查范围 | 结果 | 后续处理 |
|---|---|---|
| 161 项缺样本详情 | RecurringDateReqs 列表取得样本、计数为正、详情 ID 和名称及版本一致。另 160 项列表为空且计数为零 | 只表明当前账号下无可见样本。按实际模块核对现有数据和组织范围 |
| 51 项基类相关异常 | 39 项非持久化字段错误，12 项未取得可用于详情的样本 | 保留原路径限制，按实际具体类型显式选择 |
| 3 项服务权限拒绝 | DataTransports、MaintenanceReqs、RolePermissionses 的最小字段详情仍为 HTTP 400 / 13369354 | 核实授权对象和生效组织。角色权限三项写入预查均阻断，未提交 |
| 2 项详情不完整 | 采集定义可按具体类型验证，设备有显式空值 | 保留两个原始详情的未完整状态 |

217 项中实际调用 45 项原操作。160 项无可见样本和 12 项取样失败均未构造 ID 调用详情。辅助列表、计数和具体类型查询另计。复核 P5-1 与 P5-5 的 79 个具体类型检查，70 项取得有效响应，9 项详情无样本。具体类型结果不重复计入原接口覆盖率。

对 12 个基础采集定义按实例 ID、名称、版本在两个具体集合中唯一匹配，10 个 user、2 个 point 均通过具体类型详情回读。此结论限于本轮样本。对 15 台设备逐台回读，Availability 和 CurrentSetup 全部为 null，ParentResource 11 项为 null、4 项有值，ChildResources 均有返回。工具 get_resource_details 新增 field_states，以 absent、null、present 区分字段未返回、显式空值和有值，保留 unknown_fields 与完整性检查。

使用 `python scripts/validate_modeling_p5_8.py` 复核清单、具体类型和权限，使用 `python scripts/validate_modeling_p5_8_details.py` 复核字段。填写样本清单前请另存副本，复验会重新生成文件。现场只调用读取和候选查询，未创建样本、修改授权或执行业务写入。

## P5-7 专用业务查询全量验收（2026-12-13）

**P5-6 清单中的 134 项均已核对，覆盖 57 个分组、49 个只读工具。** 通过本地鉴权 MCP 连接现场 MES，最终一轮实际调用 121 项，119 项通过，其中 22 项为空响应。另 2 项身份一致但详情不完整。13 项未取得同组样本，未发出详情请求。只读候选使用 RequestSelectionValues，未提交业务写入。

[134 项明细](modeling-p5-7-review.csv) · [15 项待跟进](modeling-p5-7-issues.csv) · [合并汇总](modeling-p5-7-summary.json)

| 范围 | 总数 | 常规通过 | 空响应通过 | 无样本 | 详情不完整 |
|---|---:|---:|---:|---:|---:|
| 质量参考 | 50 | 28 | 11 | 11 | 0 |
| 生产原因 | 17 | 10 | 7 | 0 | 0 |
| 其他业务 | 67 | 59 | 4 | 2 | 2 |
| 合计 | 134 | 97 | 22 | 13 | 2 |

列表抽查首条身份，57 项中 37 项有样本、20 项为空。44 项详情中 29 项核对通过，按列表所属实体匹配 ID、名称和适用版本。17 项计数均为非负整数。16 项候选中 14 项有记录、2 项为空。列表和计数通过不代表已逐条核对全部业务数据。

### 本轮修复

MfgOrders、Operations、Products、Specs、Workflows 的 ObjectToChange 候选在通用裁剪后丢失结构。五个既有工具现对超长响应保留名称、实例 ID 和适用版本。小响应保持原格式。若返回 next_offset，将其作为 choice_offset 传给原工具，保持原表单不变。偏移量仅用于本次服务端返回集合的本地分页，每次调用会重新查询，数据变化可能影响顺序。复验五项均取得有效候选。

### 进入 P5-8 的事项

- **P1**。DataCollectionDefs 基础类型只能核实定义身份，需按具体类型核实采集点或分组。UserDataCollectionDefs 和 DataPointCollectionDefs 已分别验证。Resources 抽样的 Availability、ParentResource、CurrentSetup 为空或未返回，需确认字段适用性。保留原工具的不完整提示。
- **P2**。11 项质量参考及 DocumentSets、MfgOrderTaskLists 需取得可见样本后再次核对。未创建测试资料。

沿用 P5-6 的 1,251 项查询证据，合并本轮 134 项后，1,385 项已映射查询中 1,168 项通过（84.33%），其中 472 项为空响应。未通过或待验的 217 项包括 161 项缺样本、54 项原路径异常、2 项详情不完整。P5-6 的 50 项未开放查询不在该分母内。历史 214 项优先记录保留，新增 15 项，合计 229 项。

运行 `python scripts/validate_modeling_p5_7.py` 可重新生成上述三个报告。脚本以 P5-6 明细为基线，仅保存参数类型与结果分类，不保存实例 ID、名称或业务响应。

## P5-6 全量盘点与开发清单（2026-12-13）

**3,836 项归一化操作中，2,207 项已有 MCP 入口，覆盖率 57.53%。** 与 P4-8 按相同键和方法比较。P5 增加了具体类型选择、权限诊断与提交前检查，这些路径原已纳入矩阵，未重复计算。现场 586 组 Swagger 与历史基线逐组哈希一致。5,585 条原始 HTTP 路径按同组、同方法合并普通键与括号键，集合和实例分开统计。一个事件入口可能包含多个业务事件。

[逐项覆盖矩阵](modeling-p5-6-coverage.csv) · [未开放操作](modeling-p5-6-gaps.csv) · [优先处理项](modeling-p5-6-issues.csv) · [分批计划](modeling-p5-6-plan.csv) · [汇总数据](modeling-p5-6-summary.json)

| 范围 | 归一操作 | 有入口 | 仅契约 | 受限 | 入口覆盖率 |
|---|---:|---:|---:|---:|---:|
| 实体 | 2,035 | 1,871 | 0 | 164 | 91.94% |
| 维护服务 | 1,794 | 333 | 1,449 | 12 | 18.56% |
| 文件 | 7 | 3 | 1 | 3 | 42.86% |
| 合计 | 3,836 | 2,207 | 1,450 | 179 | 57.53% |

本地鉴权 MCP 清单与 Agent 注册的 398 个工具名称一致，函数和策略均可解析。矩阵引用 103 个工具，2,206 项操作默认可见。CreateDocuments 文件上传入口默认隐藏。覆盖率包含受控业务流程和等效路径，不代表每个字段或写入效果均已验收。

### 证据与剩余工作

列表、详情、计数和候选查询共 1,435 项，有入口 1,385 项。P5-6 直接复核 1,251 项，另有 134 项通过专用业务入口承接，尚未纳入这轮直接复验。其余 50 项为 47 项候选和 3 项 SPCControls 查询限制。

本轮直接复验 1,049 项通过（83.85%），其中 599 项通过常规检查，450 项仅验证空列表或空候选。另有 148 项无详情样本、54 项直查异常。与 P4-8 对照，映射和验收分层均无变化。

214 项优先处理记录分为 P0 两项、P1 共 64 项、P2 共 148 项。P1 的 54 项查询异常中，48 项有指定具体类型的有效响应证据（含 13 项空响应），5 项具体类型缺样本，1 项角色权限详情仍受阻。P1 另有 7 项基类写入风险及 3 项角色权限写入风险。48 项仅能按具体类型使用，不标记为已解决。

普通写入契约通过 672 项，另有 70 项原生写入待验、10 项写入前置风险。历史 ProcessTimers 只验证创建、升版、切换并恢复 ROR 三种样例，普通字段更新仍待单独验收。本轮未执行写入或原生事件。查询使用 GET 和只读 RequestSelectionValues。P5 补充证据按原阶段引用，不能用于推断所有具体类型或原基类均成功。

### 下一批工作与验收条件

| 顺序 | 范围 | 下一步与完成条件 |
|---|---|---|
| P0 | 文件上传和计时器事件 | 按 [虚拟机核查单](modeling-p5-6-vm-handoff.md) 核实原提交及事务归属。证据未齐时继续暂停，禁止自动重发。 |
| P5-7 | 134 项业务查询 | 优先处理 50 项质量参考及 17 项生产原因列表，再覆盖其余 67 项。按真实工具参数核实列表、详情身份、计数、候选，区分空响应与无样本。 |
| P5-8 | 详情样本和权限 | 先按具体类型去重收集已有可见样本。对无样本项保留未验状态。角色权限的详情与三项写入预查沿用 [P5-4 第三轮交接](modeling-p5-4-vm-metadata.md)。 |
| P5-9 | 受限查询与候选表单 | 24 项仅契约候选先区分非持久化基类和缺上下文。另 23 项敏感候选及 SPCControls 三项查询保留限制，核对最小字段和可用数据源。 |
| P5-10 | 上下文依赖型选择值 | 核查 15 个服务，按可验证字段接入，父对象过滤规则另行核实。 |
| P5-11 | 写入与文件专项 | 已复核 7 项基类操作、65 项业务入口及文件路径。新增 9 项创建，原 150 项受限实体写入余 141 项。 |
| 按业务需求 | 维护事件及更新 | 1,140 项仅契约事件加 285 项维护更新，先按业务效果去重。P0 的计时器事件在其中，不能再次相加。仅对有明确场景的动作开放。 |

复验命令为 `python scripts/validate_modeling_p5_6.py`。脚本保留 P4-8 原始报告，在 P5-6 单独输出。分批计划按跟进类别和动作汇总，每条操作仅计一次。优先处理项与未开放清单分别按验收风险和映射状态筛选，存在交集。

## P5-5 保养要求与数据传输具体子类查询（2026-12-13）

**七个具体类型已接入现有目录工具。** 现场 EDM 已核实继承关系。28 项检查中 23 项取得有效响应，含 5 个空列表和 5 个空候选。其余 5 项详情缺少可见样本。见 [逐项记录](modeling-p5-5-review.csv)。

| 基类 entity | 可用的 concrete_entity | 本次按 ID 核对成功 | 仍缺详情样本 |
|---|---|---|---|
| MaintenanceReqs | DateReqs、RecurringDateReqs、ThruputReqs | DateReqs | RecurringDateReqs、ThruputReqs |
| DataTransports | FTPTransports、MSMQTransports、SMTPTransports、WebServiceTransports | SMTPTransports | FTPTransports、MSMQTransports、WebServiceTransports |

### 查询步骤

1. 调用 `get_catalog_contract(entity="MaintenanceReqs", operation="list")` 获取 `concrete_entities`。按实际对象选择一种类型。省略 `concrete_entity` 时仍访问原基类，拒绝后不会重试其他类型。
2. 调用 `list_catalog_items`，例如使用以下参数查询日期保养要求。

```json
{"entity":"MaintenanceReqs","concrete_entity":"DateReqs","limit":10}
```

3. 调用 `get_catalog_item` 时保留相同的两个实体参数，并传入列表返回的真实 `instance_id`。也可传入 `name`，保养要求须同时提供 `revision`。列表和详情只返回实例 ID、名称及适用版本，不展开连接配置或明细。
4. `count_catalog_items` 仅统计选定类型。`request_catalog_selection_values` 仅支持普通 `ObjectToChange` 空表单，按允许字段返回候选。以下示例查询 SMTP 候选。

```json
{"entity":"DataTransports","concrete_entity":"SMTPTransports","selection_values_expression":"ObjectToChange"}
```

运行 `python scripts/validate_modeling_p5_5.py` 可复核。除普通候选查询向 `RequestSelectionValues` 提交空表单外，现场验证均使用 GET。未执行原生维护事件或业务写入。P5-4 的三个服务授权问题继续保留，未扩展写入权限。

## P5-4 服务权限排查与虚拟机交接（2026-12-13）

**已定位 3 个按 ID 读取详情时被拒绝的维护服务。** 初次检查时列表均有样本，最小身份字段详情均返回 HTTP 400 和 MES 13369354。第二轮已确认员工映射，服务授权映射及组织生效范围待核实。未修改 MES 权限或提交业务写入。

| 实体 | MES 返回的服务名 | 当前影响 |
|---|---|---|
| DataTransports | Data Transport Maintenance | 详情不可读。连接配置相关写入仍按既有工具限制处理。 |
| MaintenanceReqs | Maintenance Req Maint | 基类详情不可读。具体保养要求的权限需分别核实。 |
| RolePermissionses | Role Permissions Maint | 创建的样本回读、修改与删除的目标检查受阻，三项预查均未提交。 |

将 [虚拟机操作单](modeling-p5-4-vm-handoff.md) 全文转交给虚拟机内 ChatGPT。初次 [请求证据](modeling-p5-4-review.csv) 中的请求号由客户端生成。服务端未返回可核实的关联号。后续涉及本机修复时，沿用独立操作单，包含复现条件、现场证据、待核实事项、变更范围、验收、回退和脱敏回传要求。

### 虚拟机首轮回传复核

虚拟机报告显示 API 10.6.0.0 在调用下列服务的 Load 时收到 13369354。下表按北京时间将回传的 Windows 应用事件（.NET Runtime，事件 ID 1000）与原始 CSV 对照。三个事件均落在各自客户端请求区间内。IIS 没有记录 X-Request-ID，关联依据为时间、请求顺序、路径、字段与错误内容。

| 服务 | 应用事件记录号 | 事件时间 | 客户端区间 |
|---|---|---|---|
| DataTransportMaint | 31749、31750 | 20:18:12.858 | 20:18:12.846453–12.860310 |
| MaintenanceReqMaint | 31751、31752 | 20:18:12.987 | 20:18:12.974535–12.989596 |
| RolePermissionsMaint | 31753、31754 | 20:18:13.140 | 20:18:13.126929–13.143589 |

首轮未改权限。按 [第二轮只读操作单](modeling-p5-4-vm-access-review.md) 核实员工映射、组织、有效角色及模式隔离。经批准修复后，先保留初次 CSV，再运行 `python scripts/validate_modeling_p5_4.py` 更新 CSV。对每个 `identity_verified` 的实体再用原 MCP 身份调用 `get_catalog_item` 验证常规字段。对 RolePermissionses 分别重跑创建、修改和删除的只读预查。仅当原身份复验通过，才关闭对应读取问题。写入权限另行验证。

### 第二轮权限核查与派生类型复验

虚拟机已核实 API-U1 与 MES-E1 对应同一员工。11 个角色的 Modeling 列表未见三项同名权限。Modeling Advanced 仅查 R3、R11，Security Administration 仅查 R2、R3、R11。未找到同名条目不能证明服务不可授权。R2、R3、R11 均为共享角色，不建议改动。R2 的 Role Maint 权限不能证明 RolePermissionsMaint 也已授权。请求组织、传播状态及 Load 对应访问模式仍未知。

工作区确认当前登录名已显式配置，与项目默认登录名一致。现有资料无法证明此账号已被指定为测试身份。2026-12-13 北京时间 21:02:52–21:02:53 用当前连接运行 `python scripts/validate_modeling_p5_4.py --derived`，共 9 次 GET。七个集合均返回 200，详见 [独立复验记录](modeling-p5-4-derived.csv)。未覆盖初次 CSV。

| 实际具体类型 | 身份字段验证 |
|---|---|
| DateReqs | 按 ID 读取 200，ID、名称、版本一致 |
| SMTPTransports | 按 ID 读取 200，ID、名称一致，未请求连接参数 |
| RecurringDateReqs、ThruputReqs、FTPTransports、MSMQTransports、WebServiceTransports | 无可见样本，详情未验证 |

具体业务明确时优先指定实际类型。两条成功记录不代表基类权限已修复，也无法证明写入可用。保留三项原有限制，按 [第三轮只读操作单](modeling-p5-4-vm-metadata.md) 核实安全元数据。

## P5-3 具体持久化类型写入路径适配（2026-12-13）

**P5-2 的 7 个基类操作对应 9 个具体类型、30 条现场 Swagger 路径。** 9 项创建预查均能按名称查重，21 项修改、删除或升版预查均无可见样本。未执行 MES 写入，写权限及实际提交效果尚未验证。基类直接查询的 2424886 限制仍在，RolePermissionses 的 3 项详情权限问题另行跟进。

| 基类 | 可显式指定的 entity | 操作 | 路径数 |
|---|---|---|---:|
| JobControls | JobCauseCodes、JobModels、JobOrders、JobRepairCodes、JobStages、JobSymptomCodes | 创建、修改、删除 | 18 |
| ProductionProcesses | ElectronicProcedures、MasterRecipes、MfgOrderProcedures | 创建、修改、删除、升版 | 12 |

### 按具体类型预查

1. 用 `get_catalog_contract(entity="JobControls", operation="create")` 查看 `concrete_entities`。按业务对象选择类型，例如维修模型对应 JobModels，维修订单对应 JobOrders。
2. 把具体类型直接传给 `entity`，重新读取该类型的字段和写入要求。以下参数仅用于 `get_catalog_contract` 的只读预查。

```json
{"entity":"JobModels","operation":"create","preflight":{"name":"P53_READ_ONLY_PROBE"}}
```

```json
{"entity":"ElectronicProcedures","operation":"create","preflight":{"name":"P53_READ_ONLY_PROBE","revision":"A"}}
```

3. 核对 `path`、`base_entity` 和 `preflight.checked_entity`。查重仅覆盖选定类型。创建预查不校验完整业务载荷，例如 JobOrders 提交时还需要 jobModel。已有对象可按 P5-2 的参数传入真实 ID、名称及适用版本，无需依赖列表样本。
4. 确认写入时，在已有的 `create_catalog_item`、`update_catalog_item`、`delete_catalog_item` 或 `revise_catalog_item` 中使用相同的具体类型。工具会重新检查查重或目标状态，不会从基类自动跳转、遍历其他类型或在超时后重发。

详见 [30 条现场记录](modeling-p5-3-review.csv)。运行 `python scripts/validate_modeling_p5_3.py` 可只读复核并更新记录。

## P5-2 写入前置检查与权限验证（2026-12-13）

**P4-8 的 10 项写入风险均已接入只读预查。本次 3 项创建检查与 7 项样本检查全部受阻，未提交 MES 写入。** 现场结果见 [逐项记录](modeling-p5-2-review.csv)。用当前账号运行 `python scripts/validate_modeling_p5_2.py` 可按 P4-8 清单重新核对 Swagger 路径并更新记录。

| 实体 | 检查范围 | 本次阻断原因 | 解除条件 |
|---|---|---|---|
| JobControls | 创建、修改、删除 | 创建查重及列表取样返回 2424886 | 核实实际持久化类型、查重范围和可回读的实例 ID |
| ProductionProcesses | 创建、修改、删除、升版 | 创建查重及列表取样返回 2424886 | 核实具体类型、源版本身份、ROR 和目标版本唯一性 |
| RolePermissionses | 创建、修改、删除 | 探测名称查重通过，样本按 ID 读取详情被拒绝 | 核对账号详情读取权限及所需权限明细的可见性 |

### 如何使用

沿用只读工具 `get_catalog_contract`。省略 `preflight` 时仅查询契约。创建预查按名称查重，版本对象还需提供 `revision`。例如可传入

```json
{"entity":"RolePermissionses","operation":"create","preflight":{"name":"P52_READ_ONLY_PROBE"}}
```

修改、删除或升版传 `preflight={}` 仅检查一个可见样本。样本失败无法判定所有实例的访问权限。指定目标时传 `name` 和 `instance_id`，ProductionProcesses 还需 `revision`，升版加 `new_revision`。不会把样本用于实际提交，也不会自动换成具体类型写入。

- `blocked` 表示当前预查受阻，返回 `write_enabled=false` 和错误分类。`sample_readable` 仅说明样本可读，`checks_passed` 仅说明指定参数通过了本轮检查。三种状态均保留 `write_permission=unverified`。
- 实际提交会重新检查查重或目标身份、冻结与锁定状态。角色权限创建还会用样本核对提交字段的读取能力，提交后按名称定位，再按 ID 回读。提交结果不明时应先复核，避免重发。

## P5-1 非持久化基类查询与取样复核（2026-12-13）

**P4-8 的 54 项查询异常中，46 项通过具体类型取得预期响应，其中 13 项为空列表或空候选。** 5 项没有可见详情样本，3 项仍需核对读取权限。基类直接访问仍可能返回 MES 2424886。替代查询只覆盖选定类型，保留原基类接口的限制与 P4-8 历史数据。

| P4-8 原结果 | 数量 | 本轮验证 |
|---|---:|---|
| 非持久化字段 | 39 | 12 项列表、12 项计数、12 项普通候选和 3 项原生候选均取得有效响应。 |
| 详情取样失败 | 12 | 7 项按真实 ID 核对名称及适用版本。ChangeMgtApplications、JobModels、TaskLists、ActivityTemplates、ElectronicProcedures 暂无可见样本。 |
| 详情权限不足 | 3 | DataTransports、MaintenanceReqs、RolePermissionses 仍拒绝详情读取，未切换身份或改道重试。 |

### 查询示例

1. 用 `get_catalog_contract(entity="ProcessLists", operation="list")` 查看 `concrete_entities`。遇到 2424886 时也可从错误结果查看当前操作可选的具体类型。
2. 用 `list_catalog_items(entity="ProcessLists", concrete_entity="TaskLists")` 或 `count_catalog_items(entity="ProcessLists", concrete_entity="TaskLists")` 查询指定类型。计数仅包含 TaskLists。
3. 用 `get_catalog_item(entity="RevisionedObjectEntitySubEntities", concrete_entity="ProcessTimers", name="P44-MCP-20261213-TIMER", revision="B")` 读取 B 版。标准 BOM 沿用 `get_bom_details(instance_id=实际实例ID)`。
4. 用 `request_catalog_selection_values(entity="JobControls", concrete_entity="JobModels", maintenance=true, selection_values_expression="ObjectToChange")` 查询具体维护服务的候选。普通表单省略 maintenance。

现场元数据核对了 12 个基类的 272 条基类与具体类型关系。每个基类选择一个代表类型复验，并未逐个实测全部组合。未指定具体类型时沿用原路径，不跨类型扫描或合并结果。该参数不用于写入、复制、删除影响或变更包预查。写入前的基类查重与回读风险仍按 P4-8 清单保留。

[54 项逐条复验](modeling-p5-1-review.csv) · [具体类型清单](../core/catalog_subtypes.json) · [复验脚本](../scripts/validate_modeling_p5_1.py) · [回归测试](../tests/test_modeling_p5_1.py)

运行 `venv/Scripts/python.exe -X utf8 scripts/validate_modeling_p5_1.py` 读取现场元数据、列表、详情、计数和候选值，重新生成清单。脚本不保存业务行，不调用维护事件。

## P4-8 全量覆盖率与交付结论（2026-12-13）

**建议按操作分批上线。** 本次盘点中 3,836 项操作有 2,207 项找到 MCP 入口，映射率 **57.53%**。实体操作映射率为 **91.94%**。入口统计包括参数匹配、受控流程和等效业务路径，不能据此推断端到端验收已通过。

[全量矩阵](modeling-p4-8-coverage.csv) · [未开放清单](modeling-p4-8-gaps.csv) · [优先处理清单](modeling-p4-8-issues.csv) · [汇总 JSON](modeling-p4-8-summary.json)

### 契约与工具注册

北京时间 19:31 完成现场 Swagger 采集。586 份契约均成功读取，哈希与 P3 基线逐组相同。5,585 条原始 HTTP 操作按同分组、同方法合并括号键与路径键，集合和单实例分别计数。单个事件路由不按事件名展开。路径合并不表示两种键均通过现场验收。

| 类型 | 分组 | 归一操作 | 有入口 | 仅契约 | 受限 | 映射率 |
|---|---:|---:|---:|---:|---:|---:|
| 实体 | 284 | 2,035 | 1,871 | 0 | 164 | 91.94% |
| 维护服务 | 299 | 1,794 | 333 | 1,449 | 12 | 18.56% |
| 文件 | 3 | 7 | 3 | 1 | 3 | 42.86% |
| 合计 | 586 | 3,836 | 2,207 | 1,450 | 179 | 57.53% |

有入口的操作中，201 项为业务入口，333 项为原生入口，1,673 项通过工具参数和路由匹配。认证 MCP 工具清单与 Agent 注册表的 398 个名称一致，矩阵引用 103 个不同工具，均能解析函数和工具策略。Agent 默认路由排除 `create_document_with_file`，默认可见策略覆盖 2,206 项。按名称下载经当前有效版本解析后走固定版本下载，保留为业务替代路径。

未开放的 1,629 项均有分类。1,450 项仅契约包含 1,140 项普通或高级维护事件、285 项维护更新、24 项维护选择值、1 项独立上传。另有 179 项受限，其中实体删除 71 项、创建 43 项、更新 30 项、升版 6 项，其余为查询、选择值与文件服务变体。不同路径可能由同一工具承接，不能按缺口数估算新工具数量。

### 现场查询复验

本轮调用 988 项参数匹配查询和 263 项原生维护候选查询。选择值只读取 ObjectToChange，详情最多取一条样本。未提交维护事件、业务写入或文件传输。

| 查询范围 | 计数、样本或非空候选 | 空列表或空候选 | 无详情样本 | 异常 | 合计 |
|---|---:|---:|---:|---:|---:|
| 参数匹配 | 494 | 295 | 148 | 51 | 988 |
| 原生候选 | 105 | 155 | 0 | 3 | 263 |
| 合计 | 599 | 450 | 148 | 54 | 1,251 |

1,049 项取得预期响应（83.85%）。非负计数包括零。空响应只说明当前上下文无可见条目。上轮 200 项查询遗留中，ProcessTimers 详情已按测试样本核实，剩余 199 项。本轮另在 JobControlMaint、ProcessObjectTemplateMaint、ProductionProcessMaint 的原生候选查询遇到非持久化字段问题。

### 上线条件与开发顺序

优先处理清单共 214 项，按验收风险排序，与未开放清单有交集，不能相加。以下优先级仅用于本轮收口。

| 优先级 | 数量 | 处理建议及验收条件 |
|---|---:|---|
| P0 | 2 | 暂停 CreateDocuments 上传，核对原 HTTP 400、目录权限和下载哈希。ProcessTimerMaint 单实例事件保持关闭，核对 Load 请求、实际目标与 MES 事务的关联。两者都不得自动重发。 |
| P1 | 64 | 解决 39 项非持久化字段、12 项取样失败和 3 项详情权限问题。优先核实 JobControls、ProductionProcesses、RolePermissionses 涉及的 10 项写入前置风险，检查查重、定位与回读。 |
| P2 | 148 | 为详情无样本的实体提供可见实例，逐项按 ID、名称及版本比对，避免用空列表代替详情验收。 |

查询优先放行已复核的范围。涉及非空业务值的场景应补充样本验证。写入按隔离样例逐项放行。本表仅将 P4 已有明确现场证据的 ProcessTimers 创建、升版、ROR 往返切换标为现场写入样例，PUT 只覆盖切换 ROR。另有 672 项通过契约或离线请求验证，10 项存在前置查询风险，70 项原生写入缺少逐动作验收。199 项业务入口需关联历史专项记录或补验，不能把注册成功当成现场通过。

运行 `venv/Scripts/python.exe -X utf8 scripts/validate_modeling_p4_8.py` 可重建三张 CSV 和汇总。脚本读取现场 Swagger，复核注册、查询和候选值，沿用 P3、P4 的写入证据，保留历史基线。验收分层中的“目标未核实”属于映射分类中的“仅契约”，因此两列的仅契约计数相差一项。

[复验脚本](../scripts/validate_modeling_p4_8.py) · [对账测试](../tests/test_modeling_p4_8.py)

## P4-7 服务端审计核验与事件追踪（2026-12-13）

**已确认 B 版有两笔独立的 Update 审计记录，尚不能将它们归因于 P4-6 的 OData Load。** ProcessTimerMaint 原生写入继续关闭。P4-7 只复核既有证据，未再提交维护事件。下表时间为北京时间 UTC+8。

| 客户端时间 | P4-6 请求 | 前后各 2 秒内，同一测试对象的审计记录 |
|---|---|---|
| 19:13:46 | 路径键 Load | 未发现匹配的审计头 |
| 19:14:04 | OData 键 Load | 19:14:03.963，B 版 Update，事务 `4000000000012b69` |
| 同一次请求的观察窗口 | OData 键 Load | 19:14:04.293，B 版 Update，事务 `4000000000012b6a` |

### 证据与边界

- 两次查询 ModelingAuditTrailHeader 均获得 6 条一致的审计头。按实例指纹、版本、对象类型与服务名核验，最近两笔均为原 B 版实例。它们间隔 330 毫秒，在 ModelingAuditTrail 中各有 0 条可见明细。此前 A、B 两次 ROR 切换各有 2 条明细。没有字段明细不足以证明没有写入。
- 两笔事务在 ProcessedTxnGUID 中均无对应记录。检查 19:08–19:15 及对应 UTC 时间范围，CLFErrorLog 和 CLFTraceLog 均无可见记录。未取得应用或 IIS 跟踪日志，无法确认 HTTP 请求与事务的一一对应关系。观察窗口仅用于查找候选记录。
- 对象 `P44-MCP-20261213-TIMER` 复查仍为 A 当前、B 非当前，MinTime 为 1 和 2，均未冻结或锁定，变更包及锁计数为 0。不能用当前值推断历史事件是否执行过。

### 事件追踪

目录、Spec 和 Operation 的原生普通及高级事件调用生成独立的 X-Request-ID。返回的 request_evidence 包含客户端请求 ID、UTC 起止时间、有响应时的 HTTP 状态码及格式合法的响应标识。该字段不保存凭据、Cookie 或报文正文。客户端 ID、服务端回传 ID、MES 事务号分别核对，回传同一个 ID 也不证明业务效果。仅当服务端日志记录了对应标识与实际目标、事务时，才能据此核对归属。此改动无法追溯补齐 P4-6 的请求标识。

Load 继续按需确认的原生维护事件处理，不作为只读探测。遇到空回显或超时，使用原请求证据查日志和审计记录，不自动重发。

[审计记录](modeling-p4-7-review.json) · [复验脚本](../scripts/validate_modeling_p4_7.py) · [回归测试](../tests/test_modeling_p4_7.py)

运行 `venv/Scripts/python.exe -X utf8 scripts/validate_modeling_p4_7.py` 输出复查结果。脚本只读取原实例、指定时段的审计记录和日志计数，不重放 Load。

## P4-6 原生事件目标绑定（2026-12-13）

**已修复客户端按实例调用时可能省略 ObjectToChange 的问题。ProcessTimerMaint 的服务端目标仍未核实，原生写入继续关闭。** 本次只获准对隔离对象 `P44-MCP-20261213-TIMER` 的 B 版执行 Load 诊断。两次请求均使用同一份 data.objectToChange，明确名称、实例 ID、版本 B 和 useROR=false。以下为客户端时间（UTC+8）。

| 时间 | Load 键格式 | 结果 |
|---|---|---|
| 19:13:46 | 路径 /{key}/PerformEvent | HTTP 400，错误码 13500645。提示找不到名为 21 的计时器的当前版本，和 P4-5 相同。显式引用未消除定位错误。 |
| 19:14:04 | 带引号的 OData 键 ('{key}')/PerformEvent | 返回维护对象，InstanceID 为空字符串，ObjectToChange 为 null。无法确认加载了 B。 |

两次诊断前后均按原实例指纹核查。A 仍是当前版，两版均未冻结或锁定，变更包和锁记录为 0。未执行冻结、解冻、保存或包变更。下一步按时间、路由和错误码核对 MES 服务端日志中的键解析及实际加载实例。未取得服务端证据前，不能断言名称 21 的来源或将 OData 回执视为完成现场验收。

### 现有工具的行为变化

- 目录、Spec、Operation 的原生普通及高级事件工具默认 `key_format="auto"`。指定实例时选择带引号的 OData 键，集合事件沿用无键路径。显式 path、odata 参数保留。每次只发一个事件请求，失败后不换键重发。PUT、选择值和普通实体 CRUD 保持原路由。查询对应契约时可显式指定 `key_format="odata"`。
- 按实例执行事件前，工具先从详情核实目标，再向 data 或 beforeEventData 填入名称与 ID。版本对象同时指定版本并禁用 ROR 代选。显式传入的 afterEventData.objectToChange 同样要与目标一致。冲突或空引用在本地拦截。冻结、解冻必须指定实例。
- target_echo 表示回执中目标引用的匹配情况。matched 表示身份完整一致，missing 表示证据不足，conflict 表示冲突并将提交状态置为 unknown。维护对象根 ID 不能证明目标身份。事件效果仍需独立核验。

### 契约排查

现场读取 299 份 Swagger。238 个名称引用和 47 个版本引用通过两种键与两类事件共 1,140 次本地请求构造，覆盖已有工具的 14 个维护服务。9 个子实体引用、1 个基础对象引用及 4 个未声明目标引用的服务不套用该结构。未据此新增写入口或推断其他服务也出现相同运行时错误。

[诊断记录](modeling-p4-6-review.json) · [逐服务清单](modeling-p4-6-binding.csv) · [只读复验脚本](../scripts/validate_modeling_p4_6.py) · [回归测试](../tests/test_modeling_p4_6.py)

运行 `venv/Scripts/python.exe -X utf8 scripts/validate_modeling_p4_6.py` 读取 Swagger 并生成清单，不会重放现场 Load 请求。

## P4-5 版本切换、冻结与变更包（2026-12-13）

**ROR 往返切换通过，冻结现场验收未通过。** 隔离环境中的 ProcessTimers 测试对象 `P44-MCP-20261213-TIMER` 已恢复 A 为当前版本。客户端时间为 UTC+8。

| 时间 | 操作 | 结果 |
|---|---|---|
| 19:07:35 | revise_catalog_item 切换至 B | 单次提交。按实例、版本和 UseROR 确认 B 为当前版。 |
| 19:07:36 | 切回 A | 单次提交。A 已恢复，B 为非当前版。 |
| 19:09:11 | B 版 Freeze | 单次提交返回 HTTP 400，错误码 13500645，保留 unknown。未重发。 |
| 回查 | 按原实例指纹核实 A、B | 两版均未冻结、未锁定，MinTime 分别为 1、2，变更包明细和锁记录均为 0。未执行 UnFreeze。 |

本次 Freeze 请求使用 `POST /api/ProcessTimerMaint/{key}/PerformEvent`，路径传入 B 的实例 ID，请求体只传事件。错误详情提示找不到名为 `21` 的计时器的当前版本，与指定名称不符。原因尚未确认。应按时间、路径和错误码核对服务端日志及路径键、ObjectToChange 的解析。未使用其他路径或协议再次提交。

通过 `get_catalog_contract(entity="ProcessTimers", operation="perform_event", maintenance=true)` 可见声明事件，原生写入保持关闭。普通实体升版和切换 ROR 仍使用 revise_catalog_item。变更包仅做只读检查及离线验证。change_package_impact 在两次读取之间比对身份、版本标记、冻结与锁定状态、变更包及锁计数，发生变化时返回 unknown。

运行 `venv/Scripts/python.exe -X utf8 scripts/validate_modeling_p4_5.py` 可复查恢复状态，并在本地构造带显式 objectToChange 的冻结、解冻、关联、移除请求。脚本不提交事件。通过请求校验无法证明服务端绑定成功。

[验收记录](modeling-p4-5-review.json) · [只读复验](../scripts/validate_modeling_p4_5.py) · [回归测试](../tests/test_modeling_p4_5.py)

## P4-4 现场创建与升版（2026-12-13）

**ProcessTimers 的创建、升版和回读已通过现场验收。** 在隔离 MES 保留 `P44-MCP-20261213-TIMER` 两个版本。提交前按名称查询无冲突。通过 create_catalog_item 创建 A 后，核对其为当前版、未冻结且未锁定，变更包明细与锁记录均为 0，再调用 revise_catalog_item 创建 B。两个操作各提交一次，无重发。时间为 UTC+8。

| 回执时间 | 操作 | 版本 | 当前 ROR | TimerType | MinTime | 变更包明细行 | 锁记录 |
|---|---|---|---|---:|---:|---:|---:|
| 19:03:28 | POST | A | 是 | 1 | 1 | 0 | 0 |
| 19:03:41 | PATCH | B | 否 | 1 | 2 | 0 | 0 |

认证 MCP 分别按版本读取详情，核对实例、名称、版本、说明、计时类型与时长。现场列表中的 TimerType 和 MinTime 为空，验收以实例详情为准。原提交时的 field_checks 未包含 MinTime，本次通过独立回读核实，并在工具中补充最小、最大时长与两项预警时长的检查。再次按 UseROR 读取时仍为 A。

本轮未切换 ROR、未分配或移除变更包、未审批、未删除、未重传文件。P4-1 原文件仍未找到唯一可核验的版本 1。故障恢复使用模拟测试。上述现场结论限于本次 ProcessTimers 样例。

[现场记录](modeling-p4-4-review.json) · [只读复验](../scripts/validate_modeling_p4_4.py) · [回归测试](../tests/test_modeling_p4_4.py)

运行 `venv/Scripts/python.exe -X utf8 scripts/validate_modeling_p4_4.py` 按原实例指纹、详情、ROR、变更包和锁记录复查，并单独复查旧文件。任一项未通过时退出码为 1。当前 timer_verified 为 true，upload_verified 为 false。遇到异常先查原记录和服务日志，不自动重提。

## P4-3 专用写入参数与回读验收（2026-12-13）

**43 项创建和 16 项升版已通过本地契约验证。** 现场仅 GET 读取 Swagger。59 项样例都通过工具请求构造，21 项集合同时验证了普通数组与 `-Expanded` 的 add 写法。逐个删去必填字段后，189 个顶层缺项和 51 个子项缺失均被拦截。详见[逐操作字段清单](modeling-p4-3-review.csv)和[复验脚本](../scripts/validate_modeling_p4_3.py)。

| 场景 | 入口与参数 |
|---|---|
| 目录创建 | 调用 `get_catalog_contract(operation="create")`，按 `write_requirements` 准备 `create_catalog_item` 的 fields。Sites、SPCConnections 单独传服务端别名 password_secret，口令不参与回读。 |
| 资源状态码和模型 | 调用 `get_factory_modeling_contract(operation="create")`，通过 `create_factory_modeling_object` 创建。availability 取 1 或 2，initStatusCodes 引用 ResStatusCodeGroups。 |
| 升版 | 用 `get_catalog_contract(operation="revise")` 查字段。调用 `revise_catalog_item(action="create_revision")` 时单独传 name、revision、instance_id 和 expected_revision。源须为当前 ROR，目标版本须不同，工具设置 isRevOfRcd=false。 |
| 集合 | required_fields 与每组 choose_one_per_collection 都要填写。每组只选普通数组或增量数组，增量使用 listItemAction=add。nested_required 列出每行或子对象必填项，references 标明引用类型。 |

例如 MasterRecipes 升版需要 executionMode，并提供 eProcedureDetails 或 eProcedureDetails-Expanded。每行包含 sequence、subSequence、spec 和 taskList。提交前核实规格及流程列表引用。Parts 核实产品，TrainingRequirements 核实培训人员。

[模拟回归](../tests/test_modeling_p4_3.py)覆盖必填业务字段、升版后源 ROR 保持不变、变更包计数变化和失败恢复。提交超时、明细不完整或回读不一致时，先查询原目标和当前版本，禁止自动重发。变更包及锁定记录两次读取不稳定时返回 unknown。包归属、审批权限和真实写入仍需隔离环境验收。P4-1 上传失败保持原状。

运行 `venv/Scripts/python.exe -X utf8 scripts/validate_modeling_p4_3.py` 重新生成清单。脚本只读取 Swagger，不解析真实口令或提交业务请求。

## P4 首轮业务验收（2026-12-13）

**文件上传验收未通过。** 12:55:22（UTC+8）通过 CreateDocuments 单次提交 76 字节的隔离测试文本 `P4-MCP-20261213-7c31fa.txt`，返回 HTTP 400。按原文件名及去掉扩展名的名称核对，Modeling 和 DocumentBase 均为 0 条匹配。未找到可下载的版本 1 文档，无法核验下载哈希。保留原提交记录，状态为 unknown，未重传、未清除占用、未调用独立 Upload，也未创建其他业务对象。[本次上传及回查证据](modeling-p4-upload.json)

### P4-1 文件流程

| 入口 | 当前核对结果 |
|---|---|
| POST /api/Upload | Swagger 声明 multipart 二进制数组 files。仅有 HTTP 200 描述，未声明可核实暂存文件归属、生命周期或内容的返回模型。仅开放契约检查。 |
| POST /api/CreateDocuments | multipart 字段为 Documents。复用 create_document_with_file，在同一环境对文件全名和去扩展名两者查重，提交一次，按文档版本 1 与下载哈希验收。 |
| GET /api/Download/{documentName}/{revision} | 已核对固定版本下载契约。上传文件的内容回读仍待验收。 |

- 上传前可调用 `verify_document_upload(filename="<文件名>", view="preflight")` 核对三份契约、重名及本地上传记录。该视图无需文件内容，不上传、不下载、不创建日志。no_conflicts_detected 仅表示预查未发现冲突，不能证明写入权限或远端目录可用。
- 本次提交前预查未发现冲突，提交后通过认证 MCP 再查为 blocked，原因为已有本地提交记录。后续只读核对使用 `verify_document_upload(filename="P4-MCP-20261213-7c31fa.txt")`。即使匹配文件也需核实原请求归属。
- [历史 T09 记录](spec-documents-development.md)提示服务器上传目录曾缺失。本次未取得可确认具体原因的响应详情。后续按上述时间、路由、文件名和哈希核对 MES 服务日志、上传目录配置及运行账号权限。新代码对后续非 200 响应返回摘要、可用的数字错误码及请求标识，不返回原始错误正文。修复后另行授权新的隔离验收，禁止以改名规避原记录。
- [文件工具](../tools/document_files.py) · [预查和诊断测试](../tests/test_modeling_p4.py)

### P4-2 遗留项复核

[438 项逐条复查](modeling-p4-recheck.csv) · [12 类最小字段探测](modeling-p4-identity.csv) · [只读复验脚本](../scripts/validate_modeling_p4.py)

| P3 范围 | 复查结论 | 验收条件 |
|---|---|---|
| 200 项查询 | 149 项无可见样本，36 项非持久化字段错误，12 项详情无法取样，3 项权限不足 | 准备适用子类或有效样本并复核读取角色。12 类实体分别只取实例 ID 和取 ID 加名称均失败。 |
| 59 项写入 | 43 项创建、16 项升版仍需要专用参数 | 按表中必填声明准备业务上下文，集合和增量字段按实体工具规则选用。未执行写入。 |
| 179 项受限 | 现场 Swagger 路径均存在，当前工具限制与 P3 一致 | 逐项补齐权限、身份、关联和回读依据。路径存在不代表可执行。 |

运行 `venv/Scripts/python.exe -X utf8 scripts/validate_modeling_p4.py` 只复查遗留项，不执行文件传输。59 项专用参数的后续结果见 P4-3。复制、审批及真实变更需要单独明确的隔离测试目标与授权。

## P3-6 基础字段复制、版本回读与变更包检查（2026-12-13）

**299 份维护服务 Swagger 已逐组检查。** 295 份声明 NewCopy、SaveAs、ExecuteAddRev、变更包关联与移除、冻结与解冻，同时包含变更包、数据版本和电子签名要求字段。只有 47 份声明 NewRev、NewRevCopy 和 SaveAsRev。按 ObjectChanges 目标类型与实际实体 PATCH 路由核对，未将 ExecuteAddRev 单独计为版本能力。

[逐服务写入核对表](modeling-p3-6-maintenance.csv) · [11 类复制范围与预览抽查](modeling-p3-6-copy.csv) · [写入核对实现](../tools/catalog_write_checks.py) · [只读复验脚本](../scripts/validate_modeling_p3_6.py) · [回归测试](../tests/test_catalog_write_checks.py)

### 基础字段复制

1. 用 `get_catalog_contract(entity="Occupations", operation="create")` 确认 write_enabled 和 copy_preview_supported。再按实际来源调用 `get_catalog_item(entity="Occupations", instance_id="<源实例ID>", view="copy_preview")`，检查 copy_fields 和 has_values。
2. 支持职业、评论类型、优先级代码、CAR 严重程度、KPI 类型与时间段、日志条目类型、Bonus、Buy、Rollup 和 Sell 原因。仅复制非空描述、备注及优先级代码的 relativePriority。集合、权限、版本、变更包和历史不随新记录创建。
3. 明确新名称并按原创建策略确认后，调用 `create_catalog_item(entity="Occupations", fields={"name":"<新名称>"}, copy_from=<预览返回的copy_from对象>)`。工具按 ID 与原名称重读来源，比较预览摘要、冻结、锁定和包关联，检查重名后再次核对来源，只提交一次普通实体 POST。摘要用于识别字段变化，不代表用户授权。
4. 仅当回执、目标新 ID、名称与全部复制字段一致时返回 `copy_verified=true`。源数据为空、变动、受保护或查询不完整时不复制。读取与写入之间没有事务快照保证。

### 版本与变更包

| 范围 | 处理方式 |
|---|---|
| 34 个目录版本对象 | 沿用 revise_catalog_item。create_revision 创建明确配置的新版本，复核新 ID、版本及原 ROR 保持。set_current 复核原目标 ID、版本和 ROR 唯一定位。检查 revision_verified，已是 ROR 时返回 not_needed。 |
| 7 个专用版本对象 | 标准 BOM、Spec、3 类抽检定义和 2 类采集定义沿用原准备与执行流程。 |
| 6 个受限目标 | Bills、DataCollectionDefs、MaintenanceReqs、ProcessLists、RevisionedObjectEntitySubEntities、isImages 保留既有限制。 |
| 变更包预查 | get_catalog_item 和 get_factory_modeling_object 使用 `view="change_package_impact"`。两次核对详情身份及 CPModelingInstance 和 ModelingInstanceLock 的行数。零记录仅代表所查实例在检查范围内未发现明细或锁。 |
| 已有原生维护更新和事件 | 变更包关联或移除需明确实例，提交前检查关联与锁计数，获得回执后按原身份回读并附计数。计数变化不能证明确切的包归属、审批或签名结果。effect_verified=false 时需另核实原事务与审计记录。 |

本轮沿用 398 个 MCP Tools 和现有确认策略。未新增原生复制、批量变更、冻结解冻或审批入口。组合能力未增加归一化路径数，入口匹配率仍为 57.5%。提交超时、回执不明或版本与复制结果无法核实时，按原目标取证，禁止自动重发。

### 现场验证边界

运行 `venv/Scripts/python.exe -X utf8 scripts/validate_modeling_p3_6.py` 可复查契约和基础字段预览。脚本仅执行 Swagger、Modeling 查询与固定的只读计数，报表不保留业务行。11 类创建契约均通过字段核对。10 类无可见样本，CommentTypes 抽取的记录无可复制字段。认证 MCP 已验证工厂和评论类型的包关联预查。现场 CPModelingInstance 无可见记录。所有写入与故障用模拟响应验证，未在 MES 创建、升版、切换 ROR、关联或移除变更包。真实权限、签名与持久化效果仍需隔离环境验收。

## P3-5 直接引用反查（2026-12-13）

**4 个现有工具新增 `view="where_used"`，支持 24 类对象、69 个固定引用字段。** 通过 Modeling 确认身份，再用 Query/AdHoc 只读统计直接关联行。未新增工具名，未调用维护事件或写入 MES。该组合查询没有新增 Swagger 路径映射，全量入口匹配率仍为 57.5%。

| 现有工具 | 支持对象 | 定位参数 |
|---|---|---|
| `get_factory_modeling_object` | 工厂、企业、组织、工作中心、物理位置、日历、班次、资源类型与系列、布局及状态类共 15 类 | entity 与 name 或 instance_id |
| `get_resource_group_details` | 资源组 | name 或 instance_id |
| `get_catalog_item` | 文档查看器、门户菜单、邮件消息、邮件分发、容器缺陷原因组、返工原因组 | entity 与 name 或 instance_id |
| `get_quality_reference_details` | 容器缺陷原因、返工原因 | kind 为 defect_reason 或 rework_reason，与 name 或 instance_id |

例如 `get_factory_modeling_object(entity="Factories", name="<工厂名称>", view="where_used")` 会分别核对资源、工单的报告工厂、发货目的地和位置引用。查返工原因组用 `get_catalog_item(entity="ReworkReasonGroups", name="<组名>", view="where_used")`，查原因本身用 `get_quality_reference_details(kind="rework_reason", name="<原因名称>", view="where_used")`。默认 details、班次窗口及原有删除影响检查不变。

### 现场依据与边界

- [299 组元数据核对](modeling-p3-5-services.csv)中，285 组的 ObjectChanges 目标类型在 EventList 声明 ExecuteWhereUsedQuery，295 组带 WhereUsed 字段。维护服务自身声明该事件的数量为 0。P3-4 的 107 份 Swagger 事件清单也未见该事件。无法由实体事件名推断维护事件的可调用路径、参数或业务效果。
- [24 类引用字段与抽查结果](modeling-p3-5-usage.csv)中，所有固定查询均通过空集检查。每类最多抽取一条样本，20 类按名称与实例 ID 分别核对一致，8 类查到关联行，12 类在检查范围内未发现。DocumentViewers、EMailDistributions、ResStatusReasonGroups、ResourceLayouts 无可见样本，仍需有数据时复验。
- `complete=true` 表示已核实 checked_links 所列字段。返回 references 按字段计数，可能含对象所属明细、组成员和历史记录，不能相加作为唯一引用对象数。未覆盖自定义扩展、间接继承、文本和外部系统。两次身份、变更次数与计数一致也不构成事务快照。
- `references_found` 说明存在关联，`no_findings_in_scope` 仅表示所查字段未发现关联。身份不唯一、权限不足、响应缺失或数据变化时返回错误或 `unknown`，不得据此执行删除。设备、采集定义、工艺规范继续沿用 get_resource_details 的 deletion_impact、get_data_collection_details 的 change_impact 和 get_spec_usage。
- [实现](../tools/modeling_usage.py) · [回归测试](../tests/test_modeling_usage.py) · [现场复验脚本](../scripts/validate_modeling_p3_5.py)。在仓库根目录运行 `venv/Scripts/python.exe -X utf8 scripts/validate_modeling_p3_5.py`，需要 Modeling 和 Query 只读权限，报表不保存样本名称、实例 ID 或业务计数。

## P3-4 原生维护服务契约和候选值（2026-12-13）

**新增 88 项可调用的原生候选查询。** 原 106 组未映射服务的 636 项操作，加上 FactoryMaint 的 6 项待核实操作，共 642 项。107 组均可用服务名查看现场 Swagger，未新增 MCP 工具。核对了 963 条原始路径，合并括号键和路径键后每组保留 6 项。

| 范围 | 项数 | 当前能力 |
|---|---:|---|
| RequestSelectionValues | 88 | 仅查询 ObjectToChange，返回身份字段。首轮现场 46 组有候选，42 组为空。 |
| RequestSelectionValues | 9 | 现场报非持久化字段错误 2424886，仅供查契约。 |
| RequestSelectionValues | 10 | 涉及父对象、班次时间或缺少独立目标引用，仅供查契约。 |
| PerformEvent 和 AdvancedPerformEvent | 428 | 分别核对集合、单实例请求模型，未执行事件。 |
| PUT | 107 | 仅核对单实例更新契约，未写入。 |

[642 项逐条证据](modeling-p3-4-review.csv) · [115 个事件名和服务范围](modeling-p3-4-events.csv) · [服务范围](../core/maintenance_catalog.py) · [只读复验](../scripts/validate_modeling_p3_4.py) · [回归测试](../tests/test_maintenance_catalog.py)

### 调用示例

- 查看集合事件契约用 `get_catalog_contract(entity="FactoryMaint", maintenance=true, operation="perform_event", keyed=false)`。单实例事件改为 `keyed=true`，括号键另传 `key_format="odata"`。支持的 operation 还包括 advanced_event、update 和 selection_values。
- 当返回 `selection_enabled=true` 时，可调用 `request_catalog_selection_values(entity="FactoryMaint", maintenance=true, selection_values_expression="ObjectToChange")`。省略 fields，按现场引用类型核实后发送空表单。空列表仅说明本次上下文没有可见候选。
- 这些服务名均返回 `write_enabled=false`，不进入现有原生事件、更新或实体写入范围。此前 FactoryMaint 的载具 WCF 逻辑继续使用原业务入口。此次未执行维护事件、PUT 或安全配置变更。

### 事件去重与复验

现场共 6,137 条服务与事件名组合。按名称归并为 115 项，其中 69 项沿用 P2 同名评审作参考，46 项来自 9 个服务的专项声明。相同名称可能依赖不同的父对象、授权或提交时机，事件表保留每项的声明服务。仅凭服务声明无法确认事件可独立执行或持久化。

在仓库根目录运行 `venv/Scripts/python.exe -X utf8 scripts/validate_modeling_p3_4.py`。脚本读取 107 份 Swagger 并从工具复验已接入的 88 项候选查询。其余 19 项沿用评审限制。报表保留契约元数据和结果类别，不保存业务行。

## P3-3 参数匹配验证与目录工具修复（2026-12-13）

**267 个实体、15 个既有工具、1,673 项参数匹配均已逐项核对。** [逐项结果](modeling-p3-3-review.csv)列出查询状态、样例字段、契约必填、回读逻辑和关联查询风险。[复验脚本](../scripts/validate_modeling_p3_3.py)需现场只读访问，在仓库根目录运行 `venv/Scripts/python.exe -X utf8 scripts/validate_modeling_p3_3.py`。结果仅保留状态和字段名。

### 查询与权限

| 操作 | 项数 | 现场结果 |
|---|---:|---|
| 列表 | 226 | 72 有样本，142 空列表，12 报非持久化字段错误 |
| 单项 | 239 | 75 按实例 ID 返回完整详情且身份一致，149 无样本，12 取样失败，3 权限不足 |
| 计数 | 266 | 254 返回非负整数，12 报非持久化字段错误 |
| 表单选择值 | 257 | 90 有候选，155 空候选，12 报非持久化字段错误 |

本次 988 项查询中，788 项取得符合预期的响应（含空列表和空候选）。13 个原因实体通过集合 GET 只取身份供详情抽查。每个实体最多抽一条详情，选择值只查 ObjectToChange。上述结果受当前账号、样本与表单上下文限制。

- 在 [catalog_modeling.py](../tools/catalog_modeling.py) 修复普通表单省略 fields 时的请求体。契约声明请求体时发送空 JSON 对象，保留用户显式字段和原生维护分支。首轮 159 项未核实，修复后同批 156 项返回候选列表，另 3 项报非持久化字段错误。
- 12 个实体的列表、计数和选择值均失败，详情也无法取样。JobControls 和 ProductionProcesses 的按名称查重另经只读调用确认失败，创建及升版会受到影响。DataTransports、MaintenanceReqs 和 RolePermissionses 的详情被拒绝。逐项表为上述实体涉及的 10 项写操作标记风险。

### 写入契约与回读

| 操作 | 项数 | 现场契约及离线参数核对 |
|---|---:|---|
| 创建 | 221 | 178 项基础字段通过，43 项需专用参数 |
| 更新 | 234 | 234 项基础字段通过 |
| 删除 | 199 | 199 项确认单实例路径键及无请求体 |
| 升版 | 31 | 15 项基础字段通过，16 项需专用参数 |

- 685 项均通过工具实际使用的契约入口核对。427 项在本地用样例校验基础字段。59 项需补专用上下文，涉及作业指导明细、必填引用、维护计划、审批、凭据等。契约必填列保留原始声明，集合和对应的增量字段可能互为替代。仅基础目录列出开放字段，其余实体的样例只表示本次校验范围。
- 普通目录统一记录提交回执，核对描述和备注等指定字段。超时、回读失败、字段不一致或删除后未确认原 ID 返回 404 时标记需要复核。回执只代表服务器响应，遇到未核实结果须查原目标和事务记录，避免重复提交。
- 本轮未提交 MES 写入。回读逻辑列描述代码路径，写入权限、业务关联及持久化结果仍需在授权测试环境验收。已按当前路由规则比对原 179 项受限判定和理由，未放宽限制。认证 HTTP MCP 和 Agent 均列出 398 个工具，15 个相关入口默认可见。全量入口匹配率维持 55.2%。

## P3-2 普通实体与文件变体（2026-12-13）

**27 组实体的 154 项操作和 4 项文件变体已逐项复核。** 复用已有工具，新增 107 项参数匹配和 1 项业务入口，另有 50 项受限。[158 项逐项结果](modeling-p3-2-review.csv)列出工具、字段、限制和抽查结果。[复验脚本](../scripts/validate_modeling_p3_2.py)仅执行查询和契约核对，下载由[离线测试](../tests/test_document_files.py)覆盖。

| 范围 | 新增映射 | 验证情况 |
|---|---:|---|
| 列表与详情 | 18 + 18 | 17 组列表可读，其中 8 组为空。9 组有样本，8 组按 ID 和名称均能读取，DataTransports 详情被服务拒绝。 |
| 计数与表单选择值 | 26 + 25 | 25 项计数和 24 项 ObjectToChange 查询成功。ProcessLists 列表、计数和选择值均报非持久化字段错误 2424886。SPCControls 计数同样报错，保留受限，未计入 26 项。 |
| 创建、更新、删除 | 6 + 12 + 2 | 已核对现场契约、允许字段和删除检查查询，未在 MES 执行写入。 |
| 按名称下载 | 1 | 现场无可见的当前记录版本文档。模拟测试覆盖版本切换和缓存清理，未传输现场文件。 |

- 用 `get_catalog_item(entity="SPCChartDefGroups", instance_id=实际ID, include_details=True)` 分别读取直接成员和解析成员。SPC 图组只读。传输和邮件配置仅返回基础字段。质量抽检定义沿用原有详情工具，新增计数与表单候选查询。
- CommentTypes、ESigCosignReasons、LogEntryTypeGroups、PortalMenuDefinitions、ContainerDefectReasons 和 ReworkReasons 支持创建与更新。日志类型组可维护成员。DocumentViewers、EMailDistributions、EMailMessages、UIPageFlows、UIPreferences 和 UIVirtualPages 仅开放描述与备注更新。写入前用 `get_catalog_contract` 查询允许字段。
- CommentTypes 和 LogEntryTypeGroups 支持受控删除。用 `get_catalog_item` 的 `view="deletion_impact"` 查看影响范围，引用检查不完整、有引用或锁定时阻止删除。
- [下载工具](../tools/document_files.py)支持指定 revision 或显式传入 `use_ror=true`。后者先定位当前记录版本，再按固定版本下载并核对身份。要求 serviceName 的两条下载和一条创建路径缺少服务范围与权限依据，暂不开放。

## P3-1-4 单实例删除与升版评估（2026-12-13）

**现场核对 51 份 DELETE 和 4 份 PATCH 契约，接入 14 个受控删除入口，剩余 41 项保留受限。** 复用已注册工具，保留原有删除确认策略。[逐项结论](modeling-p3-1-4-contracts.csv)含可见样本情况、查询表字段及限制原因。

| 范围 | 结论 |
|---|---|
| Occupations、PriorityCodes、CARSeverities、KPITypes、KPITimeframes、LogEntryTypes | 允许按 ID 和预期名称删除一个明确实例，先检查关联配置及历史。 |
| Bonus、Buy、Rollup、Sell 四类原因和对应的四类原因组 | 检查工序配置、数量历史、成员及父组引用。组中有直接成员、子组、解析成员或默认类型时阻断。只想移除成员时使用修改组的增量操作。 |
| 其他 37 个实体 | 删除依赖、身份、权限或专用维护语义未核实。可查询契约，不进入删除工具的允许范围。 |
| Bills、MaintenanceReqs、RevisionedObjectEntitySubEntities、isImages | PATCH 仅核对模型。前两类版本基类定位或权限存在缺口，通用版本对象无法核实实际子类，图像缺少文件继承样本。未接入升版、切换 ROR 或整族删除。 |

### 如何预查

以下调用只读取契约或查询影响。名称应替换为现场实际名称，也可以使用列表返回的实例 ID。

```python
get_catalog_contract(entity="PriorityCodes", operation="delete")
get_catalog_item(entity="PriorityCodes", name="示例优先级", view="deletion_impact")
get_catalog_contract(entity="isImages", operation="revise")
```

1. 先读 `write_enabled`、`support_note` 和 `checked_references`。启用表示工具支持该类操作，实际权限由 MES 判定。
2. 影响检查核对 Modeling 与 Query 的 ID、名称、冻结状态，以及锁定状态、变更次数、变更包和所列反向引用。命中引用或保护状态时返回 `blocked`，数据缺失、分页、权限不足或复查不一致时返回 `unknown`。只有 `complete=true` 且 `decision=no_findings_in_scope` 才允许继续。检查仅覆盖已列字段，不覆盖所有自定义、外部或文本引用。读取与提交之间没有事务快照保证。
3. 明确确认后，`delete_catalog_item` 使用 `entity`、`instance_id` 和 `expected_name` 重新检查，单次提交，不接受版本参数。只有收到有效回执、原 ID 回读为 404 且原名称查询完整为空时才确认原实例消失。结果为 `unknown` 时复核原记录，不自动重发。

### 验收范围

运行 `venv/Scripts/python.exe scripts/validate_catalog_deletion.py` 可刷新逐项表。脚本只读取 Swagger、目录列表并执行不匹配任何目标的固定 SELECT。14 类查询均通过表和字段校验，但现场列表均为空，没有非空引用检查或真实删除回读样本。引用命中、并发变化、分组保护、回执丢失和删除后双重回读均通过离线模拟验证。现场未发送 DELETE 或 PATCH。

[检查与提交逻辑](../tools/catalog_deletion.py) · [只读验收脚本](../scripts/validate_catalog_deletion.py) · [离线测试](../tests/test_catalog_deletion.py)

## P3-1-3 目录创建与修改（2026-12-13）

**51 组共 102 项创建与修改契约均已核对，57 项已接入受控写入，45 项保留受限。** [逐项范围表](modeling-p3-1-3-contracts.csv)列出路径、字段和限制。使用现有 `create_catalog_item` 和 `update_catalog_item`，保持原有确认策略。现场仅读取 Swagger 及样本，写入、异常处理和回读使用离线模拟，尚未在 MES 执行写入验收。

| 允许的操作 | 实体数 | 字段范围 |
|---|---:|---|
| 创建及修改 | 25 | 新建须提供 name。支持 description 和 notes，修改须给出 instance_id 与 expected_name，暂不支持改名。 |
| 仅修改 | 7 | Computations、NamedObjectGroups、PortalMessageCategories、RevisionedObjectGroups、SummaryTableDefs、UserCodeGroups、UserConstants 仅可修改 description 和 notes。 |
| 仅核对写入契约 | 19 | 8 组现场同名查询失败、MaintenanceReqs 基类详情拒绝授权，其余 10 组涉及连接、授权、签名、会话、日志或文件等专用流程。 |

在调用前按操作查询允许字段。以下示例只读 Swagger，不会创建或修改业务记录。

```python
get_catalog_contract(entity="Occupations", operation="create")
get_catalog_contract(entity="PriorityCodes", operation="update")
get_catalog_contract(entity="BuyReasonGroups", operation="update")
```

检查 `write_enabled`、`writable_fields` 和 `support_note`。表中的 Swagger required 来自共用模型，修改只提交明确变动的字段。PriorityCodes 支持整数 relativePriority。UserLabels 和 MessageCategoryLabels 新建须提供非空 labelValue。菜单、模板等目录只处理表中列出的基础字段，不配置其完整业务明细。

Bonus、Buy、Rollup、Sell 四类原因组可用 `get_catalog_item(include_details=True)` 核对 Entries、Groups、ResolvedEntries 和 DefaultForObjectTypes。新建可指定同类成员与子组。修改通过 entries-Expanded 或 groups-Expanded 增量添加或移除。移除仅解除组内引用。以下为添加一个成员的 fields 示例。

```json
{"entries-Expanded":[{"listItemAction":"add","value":{"name":"示例原因"}}]}
```

创建前检查重名。修改前核实实例 ID、名称、锁定和冻结状态。提交后核对 `field_checks`。如果 `submission_state` 为 unknown 或 `readback_required` 为真，先按名称或 ID 复核原对象，避免重复提交。

[字段规则](../tools/catalog_changes.py) · [模拟测试](../tests/test_catalog_changes.py) · [只读契约复核脚本](../scripts/validate_catalog_changes.py)。运行 `venv/Scripts/python.exe scripts/validate_catalog_changes.py` 可核对两类契约并刷新范围表。

## P3-1-2 目录计数与普通表单选择值（2026-12-13）

[51 个实体](../core/catalog_reads.py)复用 `count_catalog_items` 和 `request_catalog_selection_values`，新增 102 项参数匹配。保持原有 398 个工具及写入边界。选择值 POST 只读取普通表单候选，不调用维护事件。

```python
count_catalog_items(entity="PriorityCodes")
request_catalog_selection_values(entity="PriorityCodes", selection_values_expression="ObjectToChange")
request_catalog_selection_values(entity="MaintenanceReqs", selection_values_expression="DataCollectionDef")
```

- 总数直接读取 `$count`，校验非负整数。需要选择表单中的对象时显式传 `ObjectToChange`。关联字段须为 Swagger 声明的 NamedObjectRef 或 RevisionedObjectRef。使用单个字段名，不支持路径、多个表达式或 maintenance 模式。
- 省略 fields 时发送空对象。上下文限于名称、实例 ID 和适用版本。响应保留目标字段下的 SelectionValuesEx 及服务返回的 RecordCount、RowCount，过滤编辑人、描述及其他非身份字段。若 RecordCount 大于返回行数，当前结果仅覆盖部分候选。候选受上下文影响，不可替代实体总数。
- 现场通过本地认证 MCP 调用全部 51 组。43 组计数和 ObjectToChange 均成功，其中 10 组计数为正且有候选，33 组计数为零且候选为空。其余 8 组与 P3-1-1 记录相同，两类请求均返回 HTTP 400 和错误码 2424886。这 16 项保留为现场未通过。另查 Bills.BillType 返回空候选，MaintenanceReqs.DataCollectionDef 返回非空候选。两次抽查不重复计入接口总数。

[实现](../tools/catalog_reads.py) · [离线测试](../tests/test_catalog_forms.py) · [现场验收脚本](../scripts/validate_catalog_forms.py)。运行 `venv/Scripts/python.exe scripts/validate_catalog_forms.py` 会生成本机逐实体状态文件 `docs/modeling-p3-1-2-validation.json`。只保存校验结果，不保存业务记录。任一查询失败或候选不完整时退出码为 1。

## P3-1-1 只读目录列表和详情（2026-12-13）

已将 P3-0 的 [51 个未映射实体](../core/catalog_reads.py) 接入现有两个工具，增加 102 项参数匹配。读权限沿用现场账号。计数和选择值见 P3-1-2。

```python
list_catalog_items(entity="PriorityCodes", offset=0, limit=20)
get_catalog_item(entity="PriorityCodes", name="示例优先级")
get_catalog_item(entity="Bills", name="示例清单", revision="1")
```

列表按名称和 ID 排序，limit 为 1 到 100，续页用 next_offset。详情可传列表返回的 instance_id，或按唯一名称查询。Bills、MaintenanceReqs、RevisionedObjectEntitySubEntities、isImages 按名称定位时须同时给出版本。详情只返回允许的基础字段，例如 PriorityCodes 的 RelativePriority。除 P3-1-3 新增的四类原因组外，此批不支持 include_details 或 detail_fields。请求和返回均限制字段，避免暴露凭据、连接信息或脚本。complete 只适用于本次字段范围。

### 现场验收

在本地认证 MCP 下对每个实体读取首条记录，有样本时按 ID 查询详情，再按名称复核。43 个列表请求成功，其中 33 个为空。10 个有样本的实体中，9 个按两种方式定位结果一致。另 1 个 MaintenanceReqs 详情返回 HTTP 400，服务明确拒绝授权。4 个版本化实体均未完成非空详情现场验收。

另 8 个列表返回 HTTP 400，错误码 2424886，服务端不支持查询非持久化 Name 字段。仅选择 InstanceID 复测时仍返回同一错误。受影响对象为 Applications、Bills、NamedDataObjectEntitySubEntities、ObjectGroups、RevisionedObjectEntitySubEntities、UIProviderComponents、UserCodeWithWMs、UserCodes。错误不计为空列表。这些对象的详情尚无真实 ID 可验证。

[读取逻辑](../tools/catalog_reads.py) · [离线测试](../tests/test_catalog_reads.py) · [只读验收脚本](../scripts/validate_catalog_reads.py)。在项目根目录执行 `venv/Scripts/python.exe scripts/validate_catalog_reads.py` 可生成本地逐组结果 `docs/modeling-p3-1-1-validation.json`，仅保存状态和统计。已知服务拒绝单列，脚本退出码为零只表示没有未分类异常。

## P3-0 全量接口盘点与最新映射（2026-12-13）

**现场 586 个 Swagger 分组均读取成功。** 5,585 条 HTTP 方法与路径记录归并为 3,836 项操作。P3-0 基线有 1,736 项找到入口、998 项未见映射。P4 使用同一份契约缓存重算后，2,207 项找到业务入口、原生入口或参数匹配，1,629 项进入复核清单。后者包括 1,450 项仅契约和 179 项受限。Upload 已归入仅契约。原 17 个对象的 127 项逐操作评审作为历史依据保留。

[逐接口矩阵](modeling-p3-operations.csv) · [分组统计](modeling-p3-groups.csv) · [待复核清单](modeling-p3-review.csv) · [统计及未映射分组名称](modeling-p3-summary.json) · [生成脚本](../scripts/audit_modeling_p3.py) · [测试](../tests/test_audit_modeling_p3.py)

| 契约类别 | 分组 | 归一操作 | 业务入口 | 原生入口 | 参数匹配 | 仅契约 | 受限 | 待核实 | 未见映射 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 实体 | 284 | 2,035 | 198 | 0 | 1,673 | 0 | 164 | 0 | 0 |
| 文件 | 3 | 7 | 3 | 0 | 0 | 1 | 3 | 0 | 0 |
| 维护服务 | 299 | 1,794 | 0 | 333 | 0 | 1,449 | 12 | 0 | 0 |
| 合计 | 586 | 3,836 | 201 | 333 | 1,673 | 1,450 | 179 | 0 | 0 |

### 如何使用矩阵

- 原始行按分组、HTTP 方法、路径区分。汇总仅合并同组同方法的 `({key})` 与 `/{key}`。保留集合和单项事件的区别。原始路径共享同一业务映射，不保证每种键写法均可调用。单个 PerformEvent 路径可以承载多个事件，本表不对每个事件的执行效果计数。
- 业务入口依据原逐项评审、专项工具或业务参数映射，部分写入需要准备和执行两个工具。原生入口包括专用服务、目录维护事件、维护更新和维护表单选择值。参数匹配依据工具注册的实体范围和已知路由限制，仍需核对具体字段与运行条件。三类合计占 57.5%，仅表示找到入口线索。
- 仅契约表示可通过 get_catalog_contract 查看维护契约，或通过 verify_document_upload 的 preflight 查看独立上传契约。受限表示已有明确限制或沿用子类。待核实表示存在分组或内部引用线索。未见映射表示本轮规则没有匹配到入口。上述四类都纳入复核清单，不能直接按行数估算新增工具数。
- 本地 Agent 和认证 HTTP MCP 均列出 398 个工具，矩阵引用 103 个不同工具，均在两侧存在。默认隐藏的 create_document_with_file 在矩阵单独标记。未对远端 MCP 部署、全部业务权限、请求参数或 MES 写入逐项验收。MfgLines 缺少现场契约，历史 7 项未计入本次分母。

### 后续开发范围

1. **P3-1** 原 51 组 361 项操作已逐项归类，275 项匹配工具，86 项受限（45 项增改、37 项删除、4 项升版）。仍需跟踪现场查询异常及写入验收。Upload 单列文件流程评估。
2. **P3-2** 154 项实体操作和 4 项文件变体已归类。当时剩余的 FactoryMaint 6 项已于 P3-4 归类。
3. **P3-3** 已完成 1,673 项参数匹配的查询抽查或写入契约核对。继续跟踪 200 项未核实查询、59 项专用参数及现场写入验收。
4. **P3-4** 已复核 107 组服务，88 个原生候选查询可调用，其余 554 项可查契约。
5. **P3-5** 已核对维护服务与目标类型的事件声明并接入 24 类对象的直接引用反查。仍有 4 类缺少可见样本。
6. **P3-6** 已实现基础字段复制预览及受控创建、版本回读和变更包检查。后续用隔离样本验收复制、ROR、实际包归属、授权与审计，Upload 在 P4-1 单列核对。

在仓库根目录运行 `venv/Scripts/python.exe scripts/audit_modeling_p3.py`。脚本只 GET 索引和各组 Swagger，缓存方法、路径、请求模型名称和哈希。追加 `--cached` 可使用本地 `tmp/mreview/p3.json` 重算。契约拉取失败时分组表记录错误并返回非零退出码，失败组不计作零缺口。重新生成后运行 `venv/Scripts/python.exe -m pytest -q tests/test_audit_modeling_p3.py` 检查统计一致性。

## P2-3 制造日历与班次窗口（2026-12-13）

[工厂建模详情](../tools/factory_modeling.py) 新增只读视图 `view="shift_window"`。按班次开始时间筛选，另列跨入窗口的排班、重叠和工厂直接引用。[使用说明及事件评估](calendar-window.md) · [现场汇总](calendar-window-summary.json)

现场可见 1 个日历、2 个班次主档及 2 个工厂。日历展开为空，未见工厂直接引用。锁定及冻结状态未知。非空排班仅通过离线验证，未新增维护事件或班次调整写入入口。

## P2-2 采集定义变更影响分析（2026-12-12）

[采集定义详情](../tools/data_collection.py) 新增只读视图 `view="change_impact"`，沿用既有工具及权限。[使用说明](data-collection-tools.md#p2-2-采集定义变更影响分析)列出引用、历史及未决计划的检查范围。未新增基类写入入口。

[现场验收](collection-impact-summary.json)覆盖当前账号可见的 9 个定义（user 8 个、point 1 个），均为当前版本，均需人工复核。3 个定义各有 1 条固定版本的工序交易映射，未发现跟随 ROR 的引用。3 个定义命中历史、活动模板或 SPC 检查，两组定义可能重叠。

## P2-1 设备引用与删除影响分析（2026-12-12）

已扩展 [get_resource_details](../tools/resources.py) 的 `view="deletion_impact"`，沿用只读权限与原有工具名。[检查说明](resource-maintenance.md#设备引用与删除影响分析)和[现场验收汇总](resource-impact-summary.json)记录检查边界。当前账号可见 13 台设备，6 台有阻断项，另 7 台在检查范围内未发现引用。设备删除保持关闭。

## P2 受控写入评估（2026-12-12）

[逐项决定与验收条件](modeling-p2-decisions.md) · [69 项维护事件表](modeling-p2-events.csv) · [现场取证结果](modeling-p2-review.json)

已完成 5 项 REST 写入及 8 个原生维护服务评估。设备删除暂缓，采集定义 9 个可见实例均匹配具体子类，继续按 user、point 处理。保持现有写入边界，不新增通用事件执行工具。MaintenanceReqs 基类详情因服务权限被拒绝，现场报告保留此缺口。建议优先补齐资源及采集定义的只读引用检查。

## P1-2 生产原因第二批（2026-12-12）

本批新增三个对象的目录查询、新建和修改，沿用首批的字段限制、引用校验和增量维护方式。保留容器缺陷、返工的原有原因查询与事务校验。未增加工具名，未开放删除原因或组。

| 现场对象 | 列表入口 | 关联与用途 | 当前账号可见数量 |
|---|---|---|---:|
| ContDefectReasonGroups | `list_catalog_items(entity="ContDefectReasonGroups")` | 成员引用 ContainerDefectReasons，候选用 `list_production_reasons(kind="container_defect")` | 1 |
| ReworkReasonGroups | `list_catalog_items(entity="ReworkReasonGroups")` | 成员引用 ReworkReasons，候选用 `list_production_reasons(kind="rework")` | 2 |
| RemoveDifferenceReasons | `list_production_reasons(kind="remove_difference")` | 移除差异原因。普通移除原因沿用 removal，发料差异原因沿用 issue_difference | 0 |

现场集合查询可能把已有成员的组返回为空数组。两个组列表只返回 Name、InstanceID，读取成员请用 `get_catalog_item(entity="ReworkReasonGroups", instance_id=实际组ID, include_details=true)`。Entries 为直接成员，Groups 为子组，ResolvedEntries 为解析后的成员。不能用组清单替代当前工序的返工适用性检查。

**验证结果**。本地认证的 HTTP MCP 调用现场 Modeling，三个对象的列表、计数、ObjectToChange 选择值及详情、创建和修改契约均成功读取。每种组抽查一条实际记录，直接成员及解析后的成员各有一条，子组为空。移除差异原因没有非空样本。新增、修改、成员增删及回读均使用离线模拟，未在 MES 写入。见[现场契约摘录](../tests/fixtures/production_contracts.json)和[原因组测试](../tests/test_production_reason_catalog.py)。

## P1-2 生产原因首批（2026-12-12）

已接入 4 类目录对象。复用现有 398 个工具中的生产原因列表、目录查询及增改工具。原 127 项操作表限定在先前有完整文件的 17 个对象，本批 4 类计入分组表，未混入该统计。

| 对象 | 列表入口 | 成员类型 |
|---|---|---|
| ComponentDefectReasons | `list_production_reasons(kind="component_defect")` | 组件缺陷原因 |
| CompDefectReasonGroups | `list_catalog_items(entity="CompDefectReasonGroups")` | 组件缺陷原因和同类型子组 |
| LocalReworkReasons | `list_production_reasons(kind="local_rework")` | 局部返工原因 |
| LocalReworkReasonGroups | `list_catalog_items(entity="LocalReworkReasonGroups")` | 局部返工原因和同类型子组 |

- 详情使用 `get_catalog_item`。组可设 `include_details=true`，分别读取 Entries、Groups、ResolvedEntries、DefaultForObjectTypes。默认类型和解析结果只读。列表和计数仅反映当前账号的可见范围，不代表某个生产事务允许使用这些原因。
- `get_catalog_contract` 可核对现场请求模型和 writable_fields。四类对象均支持 `count_catalog_items` 和 `request_catalog_selection_values`。普通表单使用 `selection_values_expression="ObjectToChange"`，未提供上下文时发送空对象。
- 创建使用 `create_catalog_item`，可写 name、description、notes，组可附 entries、groups。更新使用 `update_catalog_item`，指定实际 instance_id 和 expected_name。检查同名、锁定、冻结、成员身份、重复和子组循环。读不全时拒绝修改成员。未开放删除原因、删除组或升版。
- 修改组使用增量。以下示例为 `fields` 的格式，示例名称不代表现场已有数据。新增使用 value，移除使用能够唯一匹配的 key。移除成员保留原因对象。写入仍需确认，单次提交后回读。回执不明或字段不符需核查原对象，不能直接重发。

```json
{
  "entries-Expanded": [
    {"listItemAction": "add", "value": {"name": "ExampleReason"}}
  ],
  "groups-Expanded": [
    {"listItemAction": "delete", "key": {"name": "ExampleSubgroup"}}
  ]
}
```

**验收范围**。通过本地认证的 MCP 调用现场 Modeling，四类列表、计数、ObjectToChange 选择值和详情、创建、修改的 Swagger 契约均读取成功。四个计数均为 0。非空详情、成员展开及真实增改仍待现场样本验证，未发起 MES 写入。离线测试使用[现场契约摘录](../tests/fixtures/production_contracts.json)和[模拟读写](../tests/test_production_reason_catalog.py)，同时补齐原生产原因列表测试缺少的 8 份路由记录。

## P1-1 使用与验收

| 入口 | 参数示例 | 结果 |
|---|---|---|
| `count_catalog_items` | `entity="UOMs"` | 非负整数。错误、空响应和数组均不当作零。 |
| `request_catalog_selection_values` | `entity="Resources", selection_values_expression="Factory"` | 返回原始表单响应。表达式须为现场契约声明的单个字段，示例见下表。无上下文时发送空对象，禁止 maintenance=true。 |
| `list_data_collections` | `kind="base", offset=0, limit=20` | 基础定义分页，按 next_offset 继续。默认仍为 user，point 仍可用。 |

前两项均支持 UOMs、Resources、DataCollectionDefs、UserDataCollectionDefs、DataPointCollectionDefs。范围仅限普通查询，未扩展目录维护或基类写入权限。选择值沿用原始 RecordCount、RowCount、SelectionValuesEx，调用方需要检查是否截断。

通过本地认证的 HTTP MCP 调用配置的现场 Modeling 服务，5 个计数均返回整数，5 组各两种选择值均返回列表，基础定义前两页取得不同实例。测试未保存业务数据，未执行 MES 写入。除空表单外，另用基础定义的实际名称与版本验证 SPCChartDefGroup 可返回列表，未比较过滤效果。相关离线回归共 242 项通过。代码见 [目录查询](../tools/catalog_modeling.py) 和 [采集列表](../tools/collection_modeling.py)，回归用例见 [只读查询测试](../tests/test_modeling_form_queries.py) 和 [认证传输测试](../tests/test_mcp_transport.py)。

## P0 执行记录（2026-12-12）

**现场已连通，5 组通过，MfgLines 在当前部署不可用。** [现场复核记录](modeling-p0-live-review.json)显示 Swagger 索引与 2026-11-01 的 586 组完全一致。除 MfgLines 外，其余 5 份契约归一化后与本地一致，均在 OData 元数据中列出。5 组列表按 `$top=1&$select=InstanceID` 均取得样本，计数均返回 HTTP 200 和整数。未提交任何业务写入。

**MfgLines 部署差异**。索引和 OData EntitySet 均未列出该对象，直接访问 Swagger JSON、集合和计数均返回 HTTP 404。这也是审计脚本仍报 incomplete 的原因。建议保留兼容工具，当前环境不向 Agent 推荐，待部署提供契约后再验收。未修改工具注册或可见性。

| 对象 | 现场索引 | 本地去重操作数 | 选择值请求引用的实体模型必填字段 | 处理意见 |
|---|---|---:|---|---|
| MfgLines | 未列出 | 7 | name | 保留 [现有工具](../tools/mfglines.py)。当前现场不可用。 |
| UOMs | 有 | 7 | name | 计数及选择值已通过现场抽查，可进入 P1。 |
| Resources | 有 | 7 | name | 同上。删除仍归 P2。 |
| UserDataCollectionDefs | 有 | 8 | dataPointLayout、name、revision | 对应 kind=user，选择值须区分表单上下文和创建校验。 |
| DataPointCollectionDefs | 有 | 8 | name、revision | 对应 kind=point，不套用 user 的布局要求。 |
| DataCollectionDefs | 有 | 8 | name、revision | 已有 kind=base 详情，其他动作见下表。 |

六份文件均为 OpenAPI 3.0.1。`info.version` 填的是实体类型名称，不能用它推断 MES 产品版本。脚本对去除示例和服务器位置的契约计算 SHA-256，并记录变动字段。无现场契约时 `changed_fields=null`，只有成功比较且相同时才是空数组。

**P1 接口约束**。六份本地契约将 GET `$count` 描述为实体数组，现场可用的 5 组均实际返回整数。不得用数组长度或默认零替代失败结果。

5 组的 POST `RequestSelectionValues` 均已做只读抽查。未传表达式时，空对象返回 400，省略请求体返回 500。明确 `selectionValuesExpression` 并发送 JSON `{}` 后，下列 10 次请求均返回 200。P1 应在本地拒绝空表达式，无上下文时发送空对象。仅在已验证范围采用这一默认值，带表单上下文的筛选效果仍待验证。

| 表达式 | 适用对象 | 响应定位 |
|---|---|---|
| ObjectToChange | 全部 5 组 | ObjectToChange 下有 RecordCount、RowCount、SelectionValuesEx |
| Factory | Resources | ObjectChanges.Factory |
| WIPMsgDefMgr | UOMs | ObjectChanges.WIPMsgDefMgr |
| SPCChartDefGroup | 3 个采集定义组 | ObjectChanges.SPCChartDefGroup |

### DataCollectionDefs 七项判定

| 操作 | 当前证据 | 决定 |
|---|---|---|
| GET 集合 | 现场列表 200，有样本 | 扩展 list_data_collections 的 base 读取。 |
| GET $count | 现场 200，整数 | 直接查询基类，不合计两个子类的结果。 |
| POST RequestSelectionValues | ObjectToChange、SPCChartDefGroup 均成功 | 可复用选择值只读入口。 |
| POST 集合 | 声明 DataCollectionDefEntity，未证明可直接实例化 | 当前只走具体子类创建。独立创建需另验原生约束。 |
| PATCH 集合 | 声明 PATCH，未证明基类升版效果 | 当前只走子类 revise。核对源 ROR、目标版本和明细继承。 |
| PUT 单项 | 基类详情可读，未证明可写 | 当前只走子类 update。确认真实子类型及子类字段保留规则。 |
| DELETE 单项 | 仅有契约，未证明删除语义 | 当前只走子类 delete。独立核对引用、版本及删除影响。 |

现场存在 DataCollectionDefs 实体集，DataCollectionDefEntity 未标记为抽象类型。三种采集实体均未声明 OData BaseType，不能从名称推断继承或独立写入能力。P1-1 已追加 3 项读取。P2 决定不新增 4 项基类写入。

### 复核方式

在项目根目录运行 `venv\Scripts\python.exe scripts\audit_modeling_p0.py`。[脚本](../scripts/audit_modeling_p0.py)仅 GET 索引、目标 Swagger、元数据和计数，在本地生成 `docs/modeling-p0-evidence.json`（按仓库规则忽略），不保存令牌、主机名或业务行。退出码 1 表示取证不完整。退出码 0 仅说明成功取得对比所需信息，仍需检查索引增删、契约差异、类型和计数格式。选择值与写入均未纳入脚本。

离线回归通过 108 项，覆盖 [审计脚本](../tests/test_audit_modeling_p0.py)、Modeling 更新、采集建模、采集读取及 UOM。另行执行的列表及选择值抽查见现场复核记录。

## 评审依据与限制

- 首次审查时连接超时，重连后已验证现场分组与历史记录一致。分组表依据为 [2026-11-01 保存的索引](core-capability-gaps.json) 中的 `catalogs.Modeling.groups`。只有 [Swagger 目录](../Swagger/) 中的 19 份 Modeling 文件做了逐操作比对。Workflows、ContainerLevels 各有两份，按方法和路径取并集。MfgLines 有文件和工具，现场缺失，详见 P0 记录。
- 本地运行 [register_tools](../agent/llm_client.py) 校验显式策略和函数解析。使用 FastAPI TestClient 在本地启用认证，初始化 `/mcp/` 后调用 `tools/list`，两侧名称集合相同，共 398 个工具，包含非 Modeling 工具。本次连接的是 Modeling 服务，未验证现场 MCP 服务或 MES 写入。
- [127 项操作明细](modeling-operations-review.csv) 中，普通路径键和 OData 括号键按同一动作合并。开发前 111 项找到入口，P1-1 后 17 组共 122 项找到入口，剩余 5 项均为写入。已映射项含现场不可用的 MfgLines 7 项。详情可由按名称或实例 ID 解析的工具承接。该口径不承诺所有参数、字段、权限或两种键写法均可用。不能外推为全部 586 组的覆盖率。
- [586 组排查表](modeling-groups-review.csv) 根据注册参数、[目录维护映射](../tools/catalog_modeling.py)、专项实现和 tools、core 源码中的完整名称归类。工具列含参数命中，实际可执行范围受函数体限制。例如管理目录选择值会被拒绝，部分选择值转给专用入口。默认隐藏项依据 [ToolPolicy](../core/tool_catalog.py)，外部注册仍保留。空白表示未列出证据。

## 有完整契约的原始缺口和进展

| 优先级 | 分组 | 未找到入口的 Swagger 操作 | 现状与开发决定 |
|---|---|---|---|
| 已完成 | UOMs、Resources、UserDataCollectionDefs、DataPointCollectionDefs | 每组已补 GET /api/{实体}/$count 和 POST /api/{实体}/RequestSelectionValues，共 8 项 | 已扩展两个普通 REST 查询入口，保持写入范围不变。 |
| P0 | DataCollectionDefs | GET 集合、GET $count、POST RequestSelectionValues、POST 集合、PATCH 集合、PUT 和 DELETE 单项，共 7 项 | [详情](../tools/data_collection.py)已有 `kind=base`。[列表及变更计划](../tools/collection_modeling.py)中列表支持 base，变更只支持 user、point。3 项读取已接入，4 项写入沿用具体子类。 |
| P2 | Resources | DELETE /api/Resources/{key}，共 1 项 | [prepare_resource_change](../tools/resource_operations.py)仅接受 create、update。先核实停用与删除的业务差异及历史引用保留规则。确需删除时扩展原计划、执行和核对流程。 |

查询范围由 FormQueryEntity 和 _route 单独控制，未将这 5 个实体加入 EntityService。

**避免重复开发。** `patch_spec`、`patch_product`、`patch_workflow` 是停用的兼容入口。Spec 升版走 `prepare_spec_revision` 和 `execute_spec_revision`，Products、Workflows 走 `revise_catalog_item`。BOMs 的写入走 `prepare_bom_change` 和 `execute_bom_change`。Spec 普通选择值已由 `request_selection_values` 承接。资源组已有工厂目录与专项读取，保留兼容入口。

## 历史索引中值得继续核查的分组

| 分类 | 数量 | 判断 |
|---|---:|---|
| 非 Maint 后缀 | 293 | 199 组命中目录参数，19 组有专项或有限入口，17 组仅找到引用或内部使用线索，58 组未见直接映射。 |
| Maint 后缀 | 293 | 14 组有原生动作入口，173 组有维护契约映射，5 组仅开放契约，FactoryMaint 有载具相关 WCF 实现，100 组未见直接映射。 |

在分组表筛选“未见直接映射”可查看全部 158 组。名称缺失可能来自动态路由、别名或其他协议。维护服务常与实体配套，契约查询不代表能提交维护事件。以下为按生产配置依赖建议的复核顺序。

| 批次 | 代表分组 | 处理建议 |
|---|---|---|
| 保养与现场配置 | MaintenanceReqs、MfgCalendarUpdateCalShiftMaint、PriorityCodes、Occupations | 先对照 DateReqs、RecurringDateReqs、ThruputReqs 和 MfgCalendars、Shifts，确认独立的父类查询或日历调整效果。 |
| 日志、通知与报表 | LogEntryTypes、LogEntryTypeGroups、CommentTypes、EMailMessages、EMailDistributions、KPITypes、KPITimeframes、KPIMatrixs | 先分清关联解析和独立维护。按实际使用顺序补列表、详情、引用校验及受控修改。 |
| 平台、文件和权限 | Upload、isImages、ModelingESigReqs、ExternalPermissions、V4_*、FTPTransports、MSMQTransports | 对照 CreateDocuments、Download 和既有签名配置。确认独立用途、敏感字段与权限边界后再决定是否开放。 |

## 原始排期和验收（P0、P1 两批及 P2 评估已执行）

按一名熟悉项目的开发人员估算。现场等待、未知契约和正式写入验收另计。

| 顺序 | 工作量 | 交付及完成标准 |
|---|---:|---|
| P0 刷新证据 | 1–2 人日 | 对配置服务 GET 索引与目标分组 JSON，记录版本、摘要、失败项及索引差异。核实 MfgLines、DataCollectionDefs 和 4 个查询对象。每个基类动作标记可执行、仅子类适用或待验证。 |
| P1 补齐查询 | 2–3 人日 | 实现已核实的 8 项查询。离线测试覆盖方法、路径、空结果、分页计数、上下文、非法表达式、无权限和超时。用非空样本核对返回值。验证新实体不能绕过写入白名单。 |
| P1-2 生产原因首批 | 3–5 人日 | 先做组件缺陷原因与组、局部返工原因与组。核实现场契约后补查询、成员展开和必要的目录增改。测试重复名称、无效成员、引用保护和修改后回读。 |
| P2 受控写入评估 | 1–2 人日 | 输出资源删除、采集基类写入和首批 Maint 事件的逐项决定。记录权限、签名、引用、事务效果以及失败取证方式。实现工期按确认后的动作另估。 |

首轮 P0 与查询工作合计 **3–5 人日**。每批运行注册、函数解析、认证后工具列表和 Agent 可见性回归。写入须核对实例 ID、名称或版本，确认后单次提交并回读。超时或结果不明时先查原对象与事务记录，禁止换协议重发。
