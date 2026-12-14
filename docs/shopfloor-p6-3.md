# P6-3 生产任务和检查表（2026-12-14）

[现场契约摘录](shopfloor-p6-3-contract.json) · [执行工具](../tools/shopfloor_tasks.py) · [回归测试](../tests/test_shopfloor_p6_3.py)

## 容器生产任务

execute_container_task 接受 container_name、container_instance_id、task_list_id、task_id、passed 和可选 task_comment。passed 须为布尔值。先核对容器当前步骤及 Spec，再通过固定版本 ElectronicProcedure 的 EProcedureDetails 和 TaskLists 的 Tasks 定位原任务。仅接入 Active、已进站、原生预览返回 TaskType=3 的常规任务。前置顺序、培训及业务许可仍由 MES 判断。工单前后任务继续使用 execute_mfgorder_task_result。

## 独立检查表

execute_checklist 接受 trackable_object_id、checklist_id 和 answers。限非事件对象、首次提交、未冻结的完整检查表，最多 20 项。每项含 entry_id，可传 response_item_id、comment。单选答案须属于该条目的响应集，按原规则核实必填答案和评论。submit 固定为 true。已有回答、评论或关联事件时停止。

## 事件检查表

get_quality_event_closure_context 传 event_name、organization_name，建议同时传 event_instance_id。新增 load_event_checklist=true 读取检查表并发起 UpdateEventChecklist/PerformEvent 的固定 Load，核对原事件和组织。默认不增加调用。现场根模型没有 executeChecklist，即使定义区存在同名类型也不能据此提交。事件保存仍关闭，不回退到独立检查表。后续按[事件检查表验收步骤](quality-event-checklist.md)核实。

## 结果及验证范围

两项写入均要求 Agent 确认，外部客户端须自行确认。先检查 execute=false 回显和签名要求，再复查原对象，每次调用最多一次 execute=true。not_submitted 表示未进入执行。history_matched 仅匹配任务主历史，values_matched 仅匹配当前检查表答案和备注。unknown 表示未能核实。已进入执行时保留 receipt_marker，按原事务核实，不要重发。使用本机并发锁，无跨调用持久防重。预查与提交之间仍有并发窗口。

三份 Swagger 通过匿名 GET 获取，证书未验证，摘要匹配原盘点缓存。验证使用离线模拟，未对现场发起 Load、预览或写入。待隔离样本核对任务执行前后状态与明细、独立检查表父对象类型及历史、响应集映射、签名和原生回显。
