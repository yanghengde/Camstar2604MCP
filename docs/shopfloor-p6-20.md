# P6-20 质量活动完成、调查与处置

复用 3 个质量工具，接入 5 个主事务与 5 个固定 Load。工具总数保持 427。接口与参数见[请求契约摘录](shopfloor-p6-20-contract.json)。

## 选择动作

| 服务 | action | 允许的业务输入 |
|---|---|---|
| CompleteActivity | submit_activity | 处理中普通活动，明确提交并写入完成说明 |
| CompleteActivityInvestigation | investigate | 处理中调查活动，提供失效模式 failure_mode 和调查结论 finding |
| CompleteActivityDisposition | disposition | 处理中处置活动，提供原处置代码名称 disposition_name、分配 ID assignment_id、事件批次 ID event_lot_id、处置总数 quantity、合格数 conforming |
| ReprocessActivity | reprocess | 已完成普通活动，说明重新处理原因 |
| CompleteRiskAssessment | risk | 首次事件风险评估，提供 severity、occurrence、detection、rpn |

前四项先用 get_quality_process_object_context 核对原事件、任务 ID、层级、阶段和当前权限。处置还需核对返回的 assignment 和 disposition。把相同的 action、event_name、event_id、organization_name、activity_id 连同 activity_name、expected_stage、comments 及表中参数交给 prepare_quality_process_object。

P6-19 的 complete 对应 CompleteProcessObject。只有明确需要提交活动完成表单时才选择 submit_activity 或相应子类，按原始类型匹配，不能对同一任务连续发两个完成事务。生产活动 ActivityComplete 另走生产流转工具。

风险评估走 prepare_quality_lifecycle_action，传 action=risk、object_name、object_id、organization_name、comments 及四个明确正整数。只支持现有生命周期入口允许的无流程基础事件。核对 RPN 等于三项评分之积，不代选分数，不豁免，不覆盖已有评估。分值范围和评分含义以现场标准为准。

## 写入及复核

- 提交普通、调查或处置活动要求阶段 45 和 Complete 权限位 32。重新处理要求阶段 50 和 Reprocess 权限位 2048。沿用 P6-19 的所有者、受派角色、活动层级及自动动作限制。调查和处置分别限制 Activity 的 CDOTypeId 为 7870 和 7800。额外核对基础事务 8030 的电子签名及禁用策略。
- 调查仅录入首条失效，写 failures，禁止写只读 serviceDetails。处置校验事件到 EventData、外部 EventLot 和 DispositionData 的归属及原生回显，仅支持未挂起、无其他分配或已有处置的单一全额整数分配，合格数不得超出总数。其他活动不放宽 EventData 限制。
- 风险评估采用事件 Edit 权限位 2 作为入口限制，另查服务 8155 和标准 BaseTxnType 8157 的签名与禁用配置。现场权限仍需由服务端裁决。
- 人工确认预览后用 execute_quality_transaction 单次提交。unknown 时调用 inspect_quality_transaction，禁止重发。前三项查 CompleteActivityHistory 并按历史类型 7744、8035、8040 区分，重处理查 ReprocessActivityHistory，风险评估按标记和历史主线关联 CompleteRiskAssessmentHistory。候选历史不能独立证明本次成功。

## 现场验收

五份 Swagger 通过匿名 GET 获取，未验证 TLS 证书，SHA256 均与原审计清单一致。类型、权限和字段参考本地 Base_InSite.mdb 和 CamstarOntology 的 Database_Fields.csv。测试使用模拟 HTTP 和数据库，未执行现场业务查询或写入。

隔离环境先核实活动表单默认值、Load 派生的 Activity、空调查清单及处置分配回显，再核实提交后的阶段、调查记录、批次数量、重新处理联动和风险评估历史类型。缺失字段、权限变化或持久身份不符时保持阻断。
