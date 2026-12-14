# P6-21 主事务重新分级与空变更包状态维护

[99 项分级表](shopfloor-p6-21-priorities.csv)固定记录 P6-20 结束时的基线。当前未接入的主事务以[滚动缺口清单](shopfloor-primary-gaps.csv)为准。

## 分类结果

| 分级 | 项数 | 处理依据 |
|---|---:|---|
| 已接入 | 3 | OpenCPStatus、CloseCPStatus、VoidCPStatus 复用流程预检、对象锁及历史对账 |
| P1 | 6 | 近期开发表，逐项验证权限、明细与历史 |
| P2 | 14 | 内容锁、模板、物料、附件、采集等多对象约束 |
| P3 | 26 | 部署、打印、跨站、审批、冲销、统计控制或外部副作用 |
| 待辨明 | 23 | 非抽象的框架服务、变体、内部调用、已弃用或缺明确写入字段 |
| 抽象 | 27 | 标准库 IsAbstract 为真，按具体子类评估 |

分组和根必填字段沿用 P6-13 的 Swagger 盘点。按名称逐项关联本地 Base_InSite.mdb 的 CDODefinition 表，记录 CDO ID、父类型及抽象标志。未声明必填不代表允许空提交。分级综合标准说明、既有工具和副作用作工程判断，标准库与站点扩展可能不同。抽象及待辨明项目仍计入 96 项缺口，未从 249 项覆盖率分母扣除。

## P1 后续顺序

1. OpenCPStatuses、CloseCPStatuses、VoidCPStatuses。先确认批量事务如何锁定成员、部分失败如何返回、每个成员的状态历史如何定位。不得用客户端循环提交冒充原生批量。
2. Assignment、ReorderProcessObject。比对指定、路由和改派的差异，核实同父级完整顺序、并发变更及明细历史。
3. UpdateEventChecklist。区分挂接模板、填答和提交，核对答案是否有独立持久化效果。

## 单个变更包状态

原 P3 中的单包状态动作有独立服务、状态枚举及明细历史，且可沿用 P6-18 的流程与包校验，因此先接入限定范围。工具 prepare_change_package_status 需要 action、package_name、package_id、workflow_id、workflow_revision、step_id 和非空 comments。与 prepare_business_process_move 共用 trackable 对象锁，状态动作不移动工作流步骤。

| action | 服务 | CDO | 原状态 → 目标状态 |
|---|---|---:|---|
| reopen | OpenCPStatus | 8735 | 已关闭 0 → 打开 1 |
| close | CloseCPStatus | 8709 | 打开 1 → 已关闭 0 |
| void | VoidCPStatus | 8710 | 打开 1 → 已作废 4 |

仅允许当前所有者、有效固定流程及规范、规范要求打开状态的空包。阻断审批、协作、内容、前后依赖、实例锁、部署、激活、导入文件或导出记录等情形。PackageStatusEnum 8627 中的已部署 2、已拒绝 3、已作废 4 均不作为源状态。重开目标还依赖当前规范。保留服务自己的 LockInstances 默认值，预检要求重开为真、其余为假，不接受调用者覆盖。

确认预览后用 execute_resource_change 单次提交。结果未知时用 reconcile_resource_change 核对事务标记、员工、服务、冲销状态、ChangePackageStatusHistory.ToStatus、包版本和原流程位置。证据不一致时不确认成功，不重发。

## 验收边界

[请求字段摘录](shopfloor-p6-21-contract.json)取自匿名 GET 读取的 Swagger。未验证 TLS 证书，三份摘要与历史清单一致。历史及依赖列对照本地 CamstarOntology 的 Database_Fields.csv。离线测试模拟预检、实际提交及查询，未向现场发起业务调用。

隔离环境先用可丢弃的空包验证 execute=false 回显、LockInstances 默认值和责任人，再验证关闭与重开。另用独立空包验证作废。重点核对历史主线身份、状态记录、版本增长及原流程位置，避免把未知结果当作成功。
