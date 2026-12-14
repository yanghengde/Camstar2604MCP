# P6-22 变更包批量状态管理

prepare_change_package_status_batch 支持同一责任人、同一流程版本和步骤下的 2 至 10 个独立空包。数量上限是本工具的首版限制。单包使用 [P6-21 入口](shopfloor-p6-21.md)。

| action | 批量服务 | 批量 CDO | 单包子服务 | 状态变化 |
|---|---|---:|---|---|
| reopen | OpenCPStatuses | 8736 | OpenCPStatus | 关闭 0 → 打开 1 |
| close | CloseCPStatuses | 8725 | CloseCPStatus | 打开 1 → 关闭 0 |
| void | VoidCPStatuses | 8727 | VoidCPStatus | 打开 1 → 作废 4 |

## 准备与确认

传入 action、packages、workflow_id、workflow_revision、step_id 和非空原因 comments。packages 为有序列表，每项只含 package_name 和 package_id，禁止重复名称或 ID。每个包应有独立的当前状态记录。作废后本工具无法重开。

1. 逐包复用单包身份、版本、所有者、流程规范及关联查询。审批、内容、锁定、协作、导入导出、前后依赖、部署和激活等限制与单包一致。
2. 单包子服务先逐项执行 execute=false 预检，整批再执行一次 execute=false，检查员工、签名、通知、打印、采集及有序成员回显。重读全体成员，发现任意差异则不生成计划。
3. 确认全部成员、目标状态和原因后，execute_resource_change 重建计划并校验摘要。只向对应批量服务发送一次 execute=true，正文仅含 changePackages、comments 和 printLabels。每个包沿用单包和流程移站的 trackable 锁。已有未核实尝试时禁止重叠提交。

## 部分结果与对账

reconcile_resource_change 按唯一事务标记查询 HistoryMainline。逐包接受批量主事务记录或父类型为对应批量服务的单包子事务记录，核对员工、冲销状态及 ChangePackageStatusHistory 明细，再核实包状态、版本增长和流程位置。要求同一 TxnId、主线及明细逐包唯一，且无额外历史。

结果包含 members、verified_count、member_count、unexpected_history。缺失历史、成员状态不符或事务号冲突时保持 unknown，未核实不等于失败。保留整批占用，不拆分重发，不自动回滚。待历史可见后可用原计划 ID 和摘要重复只读核实。证据始终不足时保留原始响应并逐包人工核查。

## 验收范围

[契约摘录](shopfloor-p6-22-contract.json)来自匿名 GET，TLS 证书未验证，三份 Swagger SHA256 与审计清单一致。标准库 Base_InSite.mdb 的 Services 字段核实了单包子服务类型。测试使用模拟数据库、HTTP 与本地计划库，未发起现场业务查询、预检或写入。

隔离环境需确认批量回显顺序、单包预检与批量子服务配置是否一致、标记传递、事务号共享、父子历史布局及部分失败行为。当前未假定服务端具有批量原子性。若站点使用不同的历史关联方式，自动对账将保留未知状态。

P6-21 固定基线中剩余 P1 为 Assignment、ReorderProcessObject、UpdateEventChecklist。
