# P2 受控写入评估

2026-12-12 现场复核。**设备删除暂缓，采集定义的四项写入继续按具体子类处理，首批 8 个 Maint 服务不新增通用事件执行工具。** 这次完成的是写入评估。未更改生产工具注册、角色、签名策略或业务数据。

## 现场证据

[取证结果](modeling-p2-review.json)记录了 12 个实体和 8 个维护服务的契约摘要、OData 类型、可见数量及按实例核对的关联。仅 GET，未执行 PerformEvent、预演、删除或其他写入。以下统计限定在当前账号和本次读取时段，跨请求读取不具备事务快照保证。

| 范围 | 已验证 | 限制 |
|---|---|---|
| 资源 | 13 个实例中，2 个有子资源，3 个有父资源。已展开的 PMStatus 均为空。两个资源组的直接成员、子组和解析成员均为空。 | 父子统计可能重叠。未穷尽历史、在制品、维修、工装、任务和外部引用。不能据此选定可删除设备。 |
| 采集定义 | 基类 9 个 ID 与 user 8 个、point 1 个的并集完全一致，两子类无交集。9 个基类详情均按 ID 读到。 | 未找到仅属于基类的样本。元数据未标记抽象类型，不能据此断定支持单独创建。 |
| 工序规范 | 44 个 Spec 逐个展开 TxnMap，3 个含 DataCollectionDef 引用。 | 这是有引用的 Spec 数量。没有逐版本归属、历史追溯和全量反向引用证明。 |
| 保养要求 | 基类 1 个 ID 与 DateReqs 的 1 个相同，其余两类各 0 个。日期子类可读。 | MaintenanceReqs 详情返回 HTTP 400，服务明确拒绝 Maintenance Req Maint 授权。普通键和括号键结果相同。保留失败记录，不能用集合可读推断维护权限。 |
| 日历 | 1 个制造日历、2 个班次。按日历 ID 展开 MfgCalendarShifts 为空。 | 暂缺非空日历班次样本，不能验收移动、覆盖或删除班次的结果。 |

## 五项 REST 决定

| 操作 | 决定与主入口 | 如需扩展，必须验证的效果 |
|---|---|---|
| DELETE Resources/{key} | 暂不开放。现有 [prepare_resource_change](../tools/resource_operations.py) 只有 create、update。 | 明确物理删除或逻辑失效、是否级联、历史记录可追溯性、同名重建及审计保留。不能把 HTTP 200 或随后查不到对象单独当成删除成功。 |
| POST DataCollectionDefs | 不新增基类创建。按业务选择 [prepare_data_collection_definition](../tools/collection_modeling.py) 的 user 或 point。 | 基类只有通用字段。user 还要求 dataPointLayout 并有 dataPoints，point 有 groups 和 instructions。要求独立类型定义、创建权限、无冲突名称和版本、回读实际类型及明细。 |
| PUT DataCollectionDefs/{key} | 使用已确认子类的 update。只给基类名称时先确定实际版本与类型。 | 校验 ID、名称、版本、锁定及冻结状态、依赖与并发变化。确认未请求修改的采集点、分组、约束和引用保持原样。 |
| PATCH DataCollectionDefs | 使用子类 revise。保留现有源版本 ROR 检查。 | 核实新版本、原版本、明细继承和 ROR 去向。不可将 PATCH 用作普通字段更新。 |
| DELETE DataCollectionDefs/{key} | 不新增基类删除。现有子类 delete 的适用范围保持不变。 | 确认单版本范围、ROR、Spec、保养、设备采集、历史和未决计划。依赖未知时不删除，不转调 DeleteAllRevisions。 |

**资源操作分流**。登记设备不可用走 `prepare_resource_setup`，指定保养要求停用和解绑走 `prepare_resource_activation`。均不删除主数据。详见[设备维护说明](resource-maintenance.md)。若确有设备删除需求，建议先开发只读影响检查，复用 `get_resource_details`、`get_resource_operational_state`、`get_resource_group_details` 及历史查询。明确列出未覆盖的引用范围。WhereUsed 配置和元数据中的 ExecuteWhereUsedQuery 名称都不足以证明反查完整。

## 原生维护事件

[逐事件决策表](modeling-p2-events.csv)按名称列出 69 项事件及其声明服务，共 485 个服务与事件组合。58 个名称由全部 8 个服务共享。共享名称不能证明权限、事务边界或执行效果一致。事件来自 Swagger 的说明文字，未验证可调用性。

| 服务 | 决定 |
|---|---|
| ResourceMaint | CheckAssignedReqs、CreateMaintenanceStatuses、RemoveMaintenanceStatuses 仅作保养流程内部候选。ResetResourceUOM 涉及吞吐单位和保养阈值，待验证。ValidateDelete、Delete、ExecuteDelete 均不作为删除试探入口。 |
| DataCollectionDefMaint、UserDataCollectionDefMaint、DataPointCollectionDefMaint | 三者均列出 61 个事件。NewRev、NewRevCopy、SaveAsRev 的复制和 ROR 效果未验证，沿用子类计划，不给通用事件任意传参。 |
| MaintenanceReqMaint | 授权未通过。保留具体类型 DateReqs、RecurringDateReqs、ThruputReqs 的现有目录入口。维护类或直接分配变更须单独验证，不能用父类权限作推断。 |
| MfgCalendarMaint、MfgCalendarUpdateCalShiftMaint | 两者均列出 CheckShiftAction。后者必填日期时间 shiftStart 和 shiftEnd，注释按班次开始时间筛选左闭右开窗口。优先验证时区、跨日和端点、并发冲突、窗口外班次保留及非空回读。未证明需要独立写工具。 |
| ShiftMaint | 班次主数据沿用工厂目录工具。修改日历中的班次分配需要单独验证，不能假定编辑班次主档等效。 |

集合 PerformEvent 的请求模型仅含 event，按键时还有 data。AdvancedPerformEvent 容纳两段事件和前后数据。上述 8 个维护模型均有 eSigDetails、eSigRequirement、dataVersion、changePackageToAssign 和 whereUsed。字段存在不代表已授权、必签或免签。普通 GET、契约读取与事件执行权限分别核实。

## 后续实施与验收

1. **先做只读影响检查，估计 2–3 人日。** 针对明确对象和版本，区分已发现依赖、已查范围内无依赖及未能检查。权限拒绝、分页不全、目标变化或未决计划均阻止放行。保留证据来源和检查时间。
2. **准备隔离验收样本，估计 1–2 人日。** 使用获准测试角色，分别覆盖允许及拒绝、签名与变更包要求。验证带父子关联或历史的资源、含点位的固定采集版本、跨日班次。先核对目标、依赖、锁定状态和回读条件，再决定是否开发独立动作。以上估算不含现场等待和真实写入实现。
3. **写入验收仅在明确授权的隔离样本上执行。** 计划应绑定环境、实例 ID、当前名称、版本、变更摘要和依赖。执行前重新读取并校验签名、权限及并发版本。确认后只提交一次，保存时间、操作者、计划摘要、事务标识及脱敏回执。禁止将凭据或签名口令写入计划。
4. **不确定结果先取证。** 超时、回执缺失、回读冲突均进入 unknown，停止重试。现有流程按原计划使用 [reconcile_resource_change](../tools/resource_execution.py) 或 [reconcile_data_collection_change](../tools/collection_modeling.py)。新动作必须先具备相应核对能力。按原 ID 和事务历史核实，区分权限变化、对象迁移和真实删除。不能通过换键、换协议或改用 Maint 再提交。

## 复核

项目根目录运行 `venv\Scripts\python.exe scripts\audit_modeling_p2.py` 会更新 [JSON 报告](modeling-p2-review.json)。每类最多读取 100 个标识，不保存业务行或实例 ID。重复标识、分页未尽、计数不符、请求失败或缺字段均保留失败状态。本次因上述保养基类详情拒绝，`complete=false` 且退出码为 1。该标志仅表示取证完整性。事件表为本次人工评估，契约变化后需要重新核对。见[审计脚本](../scripts/audit_modeling_p2.py)和[离线测试](../tests/test_audit_modeling_p2.py)。
