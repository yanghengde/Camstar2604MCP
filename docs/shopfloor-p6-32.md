# P6-32 主事务重新分级与生产准备备注

2026-12-15 按 P6-31 结束时的 [68 项基线](shopfloor-p6-32-priorities.csv)逐项核查。MfgOperation 新增独立调用链，当前覆盖 182/249（73.09%），注册工具 437 个。当前进度见[滚动缺口](shopfloor-primary-gaps.csv)和[覆盖审计](shopfloor-swagger-review.md)。

## 分级结果

将 68 份现场 Swagger 的 SHA-256 与审计快照比对，全部匹配。分级表保留根必填字段、标准 Base_InSite.mdb 中的 CDO ID、父类、IsAbstract、直接子类和上轮分级。标准模型与现场扩展可能不同。下表中的优先级表示下一步核验顺序，未接入项全部保留在缺口中。

| 分类 | 数量 | 判断与后续工作 |
| --- | ---: | --- |
| 已接入 | 1 | MfgOperation 支持按工单、设备和步骤追加备注 |
| P1 | 1 | TrackTargetDeployment 先做部署状态只读核验。CLF 2749 会改部署头状态、责任人及时间，写入前须有独立交付证据并验证锁 |
| P2 | 3 | DeployChangePkg、ActivateChangePkg 分别核对目标端部署和激活结果。RPTControlLimitsUpdate 需先限定产品、步骤、时间窗和受影响控制限 |
| P3 | 11 | 跨站、冲销、权限、外发、导入导出及 SPC 等，需逐项验证权限、联动和恢复策略 |
| 契约受限 | 2 | UpdateEventChecklist 和 ModifyProcessObject 仍缺少明确的提交明细 |
| 复用现有入口 | 2 | HistoryViewTxn 通过 HistoryViewMaint 更新视图显示字段，沿用 HistoryViews 建模工具。ReprintLabel 仅复用已验证的对象专用补印范围 |
| 变体 | 7 | 6 个容器 DB 变体和 DBRPTControlLimitsUpdate，先验证与标准执行链的差异 |
| 内部或弃用 | 3 | AutoHold、RemoteReceive、V4_ChangeAttribute 不提供独立人工写入口 |
| 框架父类 | 11 | 标准库未标为抽象，但存在具体子类，未确认父类独立效果 |
| 抽象 | 27 | 按可实例化子类评估 |

原 22 个待辨明项分为已接入 1 项、复用 2 项、变体 6 项、内部或弃用 2 项、框架父类 11 项。另有 1 个变体和 1 个内部事务来自原 P3。

## 生产准备备注

Designer 的 MfgOperation.Validate_User（3232）校验工单、设备及流程步骤，PreValidate_User（3233）关联 Resource 与 TrackableObject，StartModifyingEntity（3459）写入 MfgOperationHistory。设备操作日志仍走 prepare_resource_log_entry。

1. get_mfg_operation_comments 按 mfg_order_id、resource_id 和 workflow_step_id 查询最近 1 至 50 条历史。核对 items、has_more、latest_history_id 和冲销状态。
2. prepare_mfg_operation_comment 传同一组三个 ID、mfg_order_name、resource_name、container_id 和 comments。已有记录须传 expected_history_id 对应最新历史。首次无记录可省略。限定 500 个 UTF-16 单元，拒绝重复、空值和清空操作。
3. 容器仅为当前生产关联证据。限定同厂在制、非返工、未挂起，设备当前活动工单、容器产品和固定规范步骤一致，拒绝外部控制、冻结、完工和附加工艺覆盖。仅按设备提交，容器不写入请求。
4. 绑定登录会话进行 execute=false 预检并重读。确认后通过 execute_resource_change 单次提交。reconcile_resource_change 以唯一标记关联主事务 8841 和明细 8842，核对员工、设备、工单、步骤、原文及冲销状态。回执不符时保留未知，禁止重试。

[离线契约](shopfloor-p6-32-contract.json)用于模拟测试。未向现场提交生产准备备注或业务预检。验收时须核实现场 TrackableObject 回显、备注历史顺序和主事务标记，确认真实 MES 持久化效果。
