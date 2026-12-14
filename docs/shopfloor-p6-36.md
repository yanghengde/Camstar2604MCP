# P6-36 导入导出任务控制与异步队列

2026-12-15。新增 list_export_import_queue 和 prepare_export_import_control，复用 get_export_import_progress 及资源事务计划。共 445 个 MCP 工具。新增普通事件和带键高级事件各一条，归一化操作覆盖 239/1495。主事务仍为 187/249，剩余 62 条。[契约摘录](shopfloor-p6-36-contract.json) · [覆盖清单](shopfloor-operations-review.csv)

## 调用步骤

1. list_export_import_queue 按 task_type（export、import、import_set）和 status（pending、running、failed、cancelled）分页。每页 1 至 50 条，按头 ID 降序。下一页把 next_before_header_id 传给 before_header_id。queue_count 和 locked_count 只表示当前队列记录数和非空锁数，不能证明工作者在线。清单也包含无队列记录的任务。
2. get_export_import_progress 按 task_name、task_type 和 header_id 核对任务头、队列、对象及日志统计。只读查询可用头 ID 区分重名任务。控制事件按类型和名称选择，故写入要求同名同类唯一，不能仅凭头 ID 绕过。
3. prepare_export_import_control 传 action、task_name、task_type、header_id、expected_update_gmt（原 LastUpdateDateGMT）、comments 和 allow_async_control=true。仅允许当前会话的 Employee 和 User 都匹配原任务发起人。排除导入集、带业务对象和远程目标的任务。
4. 明确核对原任务、进度、队列和副作用。确认后只用原 plan_id 和 plan_digest 调用 execute_resource_change。重新检查原生会话、契约、任务和队列，不提交已变化的计划。
5. 用 reconcile_resource_change 核实。控制回显须同时匹配 HTTP 成功、标记、任务、身份及非空完成消息。还须看到原任务更新时间推进、对象数一致、进度没有回退，并连续两次得到相同的目标状态。verified_success 仅确认控制请求和状态变化，request_only=true。未知时保留占用，禁止自动重发。超时或证据不足时使用原生记录人工核实。

## 本期开放范围

下列条件是 MCP 对初次开放范围的限制，现场控制器是否接受相应状态需独立验收。

| 动作 | 固定事件 | 准备条件 | 核实条件 |
| --- | --- | --- | --- |
| stop | StopProcess | InProcess、唯一持锁队列项，绑定队列 ID 和完整锁摘要 | Cancelled 且队列清空 |
| resume | ResumeProcess | Cancelled，允许未完成的部分导出，导入要求零进度 | InProcess 且唯一持锁，或 Completed 且处理数等于总数、队列清空 |
| restart | RestartProcess | Failed，要求零进度 | 同 resume |

恢复和重启均要求无现存队列、无文件生成和关联文档、1 至 100 条明细与任务头一致。导入还须无已导入对象或成功日志。停止不回滚已处理对象。控制请求不会直接修改数据库队列或清除锁。读取、确认和原生处理之间仍有并发窗口，无法按头 ID 或锁原子提交。

## 契约与验收

Designer 的 1301、1302、1303 分别设置 StopProcess、ResumeProcess 和 RestartProcess，并生成消息。BeforeExecute 1297 调用函数 1880 将动作交给处理器。控制枚举值不作为队列 RequestAction 的解释依据。准备只发送普通 PerformEvent 的固定 Load。根据 OCEXCR REST API 2510 的 AdvancedPerformEvent 说明，提交使用 /api/ExportImportController/Execute/AdvancedPerformEvent，固定 beforeEventData 和 firstEvent。Execute 对应 Swagger 的字符串路径键。禁止调用方指定路径、第二事件、文件位置或内容删除。ExportImportType 的 Swagger 标记为只读，部署 EDM 7392/11597 为 Required，Designer 允许客户端更新。仅对此字段放宽请求校验并要求 Load 精确回显。

已完成离线模拟与 Swagger 对照。没有对真实任务执行控制。现场先以隔离任务核对 ExportImportUserId、Load 回显、时间格式、锁与队列保留行为。再逐个确认停止、恢复和重启的权限、状态、明细处理及日志。若现场队列在取消后保留，或任务已处理部分导入对象，应保持拒绝并核对原生处理器行为。
