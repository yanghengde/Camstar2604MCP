# P6-23 流程任务改派、流程对象排序与事件检查表

P6-21 基线的 6 项 P1 中，P6-22 已接入 3 个批量服务。本期接入 Assignment、ReorderProcessObject 两个主事务和两个固定 Load。UpdateEventChecklist 保留主事务缺口。工具数保持 429。

## 改派与排序

先调用 get_quality_process_object_context，提供 action、event_name、event_id、organization_name、activity_id。使用 prepare_quality_process_object 时补充原 activity_name、expected_stage、comments 和下表参数。两个动作沿用 P6-19 的基础事件、流程归属、受派角色、冻结状态、签名及通知限制。

| action | 目标 | 额外参数 |
|---|---|---|
| reassign | 允许改派的普通活动，阶段 20 或 45 | new_assignee_name、new_assignee_id |
| reorder | 原活动所在的 ActivityPlan | activity_plan_id、ordered_activity_ids |

Assignment 的 CDO 为 7689，要求 Reassign 权限位 16。当前活动受派人须为事件所有者，Load 回显的 CurrentAssignee 和 CurrentRole 须与活动一致。新员工必须不同，保持原角色，用原组织、角色和原生授权函数校验新员工身份。写入 assignee 和 assigneeRole。原 route 仍只路由给现受派人。

ReorderProcessObject 的 CDO 为 8075，要求 Edit 权限位 2。activity_id 用于定位原活动和父计划。请求根 processObject 指向该计划，serviceDetails 是全部子活动的引用及目标序号。查询返回 siblings，按原序号排列。原序号为 10、20 时，交换两个 ID 将重新分配 10、20，保留原有序号间距。必须明确列出所有 ID，拒绝缺项、重复、跨计划和顺序未变。首版限定同责任人和角色的 2 至 20 个普通待处理活动，不允许已有路由、前置依赖、冻结或自动动作。执行前重读所有同级版本及原生顺序。

核对预览后通过 execute_quality_transaction 单次提交。unknown 时用 inspect_quality_transaction 查询原活动或父计划的历史候选和当前状态。改派核对新员工和角色，排序逐项核对 siblings。候选历史不单独证明成功，不自动重发。

## 事件检查表的可用范围

get_quality_event_closure_context 新增可选参数 draft_checklist_id 和 draft_answers。须同时传 event_instance_id，绑定原事件及其未保存检查表。每个答案含 entry_id、适用的 response_item_id 和 comment。支持首次完整单选草稿，核对原始条目、响应集成员、必填评论和冻结状态，复读检查表确认未变化。结果位于 checklist_context.draft_check，不生成执行计划，不更改 ChecklistSaved。

标准库 UpdateEventChecklist（8762）包含 ExecuteChecklist 子服务，但本次 Swagger 的根请求没有 executeChecklist 属性。单独存在的 ExecuteChecklist 模型不能证明父事务接受答案。保留原固定 Load 与候选查询，不向父事务注入未公开字段，也不调用独立 execute_checklist 绕过事件历史。后续须取得可验证的父事务填答契约及事件保存历史。

## 验收边界

[请求契约摘录](shopfloor-p6-23-contract.json)来自匿名 GET，未验证 TLS 证书，三个 Swagger 的 SHA256 均与审计清单相符。元数据依据本地 Base_InSite.mdb 和 CamstarOntology 的 Database_Fields.csv。离线测试模拟数据库和 HTTP，未查询现场业务数据或提交事务。隔离环境需核实改派授权、通知、排序父对象类型、Load 明细回显以及历史关联，字段或权限不符时保持阻断。
