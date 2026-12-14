# P6-31 变更包审批流程路由与撤销

新增 prepare_change_package_approval，扩展 get_change_package_context。当前注册 435 个工具，[审计](shopfloor-swagger-review.md)覆盖 181/249 个主事务，[剩余 68 项](shopfloor-primary-gaps.csv)。P6-28 快照中的 P1 和 P2 均已有受限调用链。

| 动作 | 服务 | 前置要求 | 预期结果 |
| --- | --- | --- | --- |
| route | RouteApproval 8567 | 原表 Pending，无原周期，当前规范 AssignApprovers | 原表 Routed，产生审批周期 |
| cancel | CancelApproval 8566 | 原表 Routed，当前规范 RequiresApproval，明确原周期 | 原表回到 Pending，核对 RoutingCanceled 记录 |

## 操作流程

1. 调用 get_change_package_context，传 package_name、package_id 和 include_approval=true，核对 workflow_id、workflow_revision、step_id、直接成员、唯一审批表、目标系统和路径。
2. 准备时传原包与流程身份、action、approval_sheet_id、target_system_id、path_id、to_step_id 以及 comments。撤销须原样提供 approval_cycle_gmt。仅在明确允许原生通知后传 allow_notifications=true。两个动作都可能通过 AutoMove 触发 MoveStdChangePkg，须确认目标步骤。
3. 确认后由 execute_resource_change 重读并绑定当前登录会话，按原计划单次提交。对账使用 reconcile_resource_change。核对主事务标记、包责任人、原表及审批周期、决策历史和实际步骤。未知时不自动解锁或重发，人工核实后按已有 review_resource_change 流程记录结论。

## 适用范围

- 限已打开、含受支持直接成员、单一有效目标系统的变更包。仅支持固定生效流程版本、唯一正常前向默认路径、无锁定、附加校验、审批重置或子流程栈。禁止自动建表、改派、重提、签署及覆盖已有结论。
- 只接受原包责任人、唯一直接审批表、1 至 20 条未决具名审批条目及有效决策列表。审批人须有未冻结的直接全局角色，步骤限定角色时亦检查责任人。实际权限仍由 MES 校验。
- 质量事件和 CAPA 继续使用 prepare_quality_approval_action 的 RouteApprovalSheet / CancelApprovalSheet。禁止跨服务重试。

## 契约与验收

标准 Designer 的 RouteApproval.PreValidate（CLF 2802）可能调用 ClearApprovals。准备时仅使用固定 PerformEvent/Load 获取原生身份和包头，禁止 execute=false 主事务预览。路由与撤销涉及 CLF 2803、2808 和 ChangePackage.AutoMove（2759）。撤销表状态按 ApprovalSheet.Cancel（1709）回到 Pending，RoutingCanceled 决策码为 30。

[离线契约](shopfloor-p6-31-contract.json)取自部署 Swagger，两个服务 SHA-256 均与审计清单匹配。仅执行离线模拟，未在现场加载或修改审批表。测试环境需验证 Load 返回的员工、包头、审批表及签名要求，确认原生通知范围、自动移站和周期历史。若站点未返回完整证据，工具拒绝准备或保留未知状态。
