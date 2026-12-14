# P6-25 变更包专用流转与质量活动结束协作

扩展已有入口，接入 3 个主事务和 1 个固定 Load。EndCollaboration 的父类型是 ProcessObjectTxn，作用于质量事件下的流程对象。变更包的 CollaboratorData 和 CollaboratorEntry 属于另一套业务数据，本次未开放变更包协作单结束操作。

## 变更包专用流转

先用 get_change_package_context 确认原包、流程版本、当前步骤和成员。prepare_business_process_move 需要 package_name、package_id、workflow_id、workflow_revision、from_step_id、to_step_id、path_id 和 action，专用流转必须填写 comments。四个动作不会自动互相切换。

| action | 原生服务 | 包范围 | 路径 |
|---|---|---|---|
| standard | BPMoveStd | 空包 | 默认 |
| nonstandard | BPMoveNonStd | 空包 | 已配置的其他相邻路径 |
| package_standard | MoveStdChangePkg | 有直接成员的打开包 | 默认 |
| package_nonstandard | MoveNonStdChangePkg | 有直接成员的打开包 | 已配置的其他相邻路径 |

标准库 MoveStdChangePkg 的 Validate_Specific 检查实例清单非空。两个专用动作均涉及建模锁处理，因此首版统一限 1 至 20 个直接成员，类型沿用 P6-24 的 Operation、WorkCenter、Factory、UOM。逐项核对实例 ID、名称、类型、版本和锁。拒绝已有协作、依赖、审批、部署、冻结、锁定、子流程、附加规则以及需要改变包状态的步骤。

只支持原流程版本内的正常前向相邻路径。两种动作均核对唯一配置的路径 ID。标准请求传 path，非标准请求传 toStep，均使用普通导航模式。预检检查包头、当前员工、目标步骤、签名、通知及流程栈，重读并绑定全部成员。确认后 execute_resource_change 单次提交，未知时用 reconcile_resource_change 对账。除主历史、源步骤、目标、路径和当前状态版本外，要求 ChangePackageMoveHistory 类型分别为 8536、8564，原成员、建模对象版本及锁状态保持一致。证据不符时不重放。

## 结束质量活动协作

先用 get_quality_process_object_context 查询 action=end_collaboration，核对 event_name、event_id、organization_name、activity_id。prepare_quality_process_object 还需 activity_name、expected_stage=25 和 comments。仅处理普通叶活动，要求 AssigneeOption 为协作者 3，原协作者与事件所有者不同，二者属于同一角色，父计划受派人及角色与事件所有者及角色一致。复核原组织授权和 EndCollaboration 权限位 512，拒绝额外签名、通知或不匹配的原生回显。

协作者和角色由服务端派生，不在请求中覆盖。标准库结束逻辑将阶段切换至 Pending 20，并清除 Designated。确认后通过 execute_quality_transaction 单次提交。unknown 时用 inspect_quality_transaction 查询原活动及 EndCollaborationHistory 的 FromUserId、FromRoleId、ToUserId、ToRoleId。候选历史仅辅助人工确认，禁止重发。

## 验收边界

[请求契约摘录](shopfloor-p6-25-contract.json)通过匿名 GET 获取，未验证 TLS 证书，三个 Swagger 的 SHA256 与原清单一致。元数据取自标准 Base_InSite.mdb，字段对照 CamstarOntology 的 Database_Fields.csv。测试使用模拟数据库和 HTTP，未向现场执行业务查询、预检或写入。

在隔离环境核实专用预检包头回显、非标准路径记录、成员锁处理及历史类型。质量活动需核实事件所有者实际权限、协作者角色、结束后阶段、通知及历史收发方。服务端效果未验收前不能据覆盖率认定可上线。
