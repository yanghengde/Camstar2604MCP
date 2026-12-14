# P6-11 质量事件生命周期与纠正措施

[Swagger 字段摘录](shopfloor-p6-11-contract.json) · [覆盖评审](shopfloor-swagger-review.md)

## 质量动作

使用 prepare_quality_lifecycle_action，明确 object_name、object_id、organization_name、comments 和 action。object_id 为持久对象 ID。四种事件动作要求已提交、已分流、活动且未冻结的基础事件，不覆盖现有流程、检查表、扩展资料、审批、关联 NCR 或法规报告。

| action | 服务 | 额外参数和边界 |
| --- | --- | --- |
| category | ChangeCategory | new_category 为目标类别整数原码。核对组织类别映射、分流明细和原责任人策略，禁止以此转成 CAR 或 CAPA。此操作不修改草稿分类和子分类 |
| process | ChangeProcess | template_name 与 template_revision 指定固定活动版本。仅首次分配，不替换正在进行的流程 |
| resolve_car | ResolveCAR | resolution_code_name 和 close_description 必填。只接受类别 2 的 CAR，须核对持久记录与质量对象查询，原生 ResolutionAction 候选必须唯一包含 Close。不接受类别 5 的 CAPA |
| decision | RecordDecisionTree | tree_name、按顺序提供的 answers 和 result。每项含 question、response，限 1 至 20 项，顺序从 1 开始。记录已完成的问答，不代替用户做出决定 |
| report | CreateRegulatoryReport | agency_name、report_type_name、report_number 和 submission_required。只登记首条内部报告，阻止同机构重复编号与要求决策树的机构。不写报送人、报送时间，不对外报送 |

五种动作均调用对应服务的固定 Load。按对象与组织复核原生动作权限、责任人、角色、签名、审批和数据采集要求。启用了自动通知且存在通知条目的组织暂不开放。执行前复读并绑定同一已核实会话。确认后用 execute_quality_transaction 单次提交，使用 inspect_quality_transaction 读取当前状态和标记历史，最终效果由人工核实后按 review_quality_transaction 流程审计。当前状态相同不代表本次提交成功。

## 原生缺陷登记

沿用 prepare_production_reject，disposition 选 record，明确 variant 为 Defect。省略 variant 时保持 ContainerDefect。按原计划分别填写 reject_qty、inspected_qty、defect_count 和 reason_name。先核对 ContainerDefectReasons、原生 ServiceDetails.ReasonCode 候选、DefectHistoryDetail 字段及非执行回显。检查量与缺陷次数写入事务，不良件数作为报工核对依据，不扣库存。

确认后使用 execute_production_reject。用 verify_production_transaction 核实原标记、容器与步骤、主历史、检查数量、缺陷次数和原因。结果不明时禁止切换变体重发。

## 验收范围

六份 Swagger 的 SHA256 均与审计快照一致。站点证书未受信，本次只用匿名 GET 读取 Swagger，未调用现场业务预览、候选查询、Load 或写入。覆盖数字代表受限调用链。

离线测试使用模拟业务记录和契约摘录。隔离环境需验证 CAR 在 Event 或 CAPA 表中的唯一持久映射、角色和原生 Load 回显、类别联动、流程模板分配、决策树与 UIPageFlows 关联、法规机构配置及报告编号规则、Defect 原因候选与独立历史表。现场契约或身份不符时停止准备，执行后历史缺失时保留未知状态。
