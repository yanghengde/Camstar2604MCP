# P6-19 流程对象生命周期与任务处置

本期接入 5 个主事务和 6 个固定 Load。对象为质量事件下的 Activity，与生产活动和变更包流转分开处理。

| action | 服务 | CDO | 权限位 | 本入口允许的原阶段与行为 |
|---|---|---:|---:|---|
| open | OpenProcessObject | 8045 | 64 | 已完成 50 或已作废 5，子项不变 |
| designate | DesignateProcessObject | 8043 | 4 | 待处理 20，未指定，沿用受派人 |
| route | RouteProcessObject | 7742 | 8 | 待处理 20，路由给当前受派员工 |
| complete | CompleteProcessObject | 7851 | 32 | 处理中 45，同步写入完成说明 |
| void | VoidProcessObject | 8048 | 128 | 20 或 45，仅非必做活动 |
| modify | ModifyProcessObject | 8046 | 256 | 仅 Load，ProcessObjectDetails 是引用，未发现可提交的修改明细 |

阶段限制为本入口的保守范围，仍须满足现场 AvailableActions。权限及阶段取自标准 Base_InSite.mdb 的 ActionMask、ProcessObjectActionsEnum 8067 和 StageEnum 7663。表字段对照 CamstarOntology 的 Database_Fields.csv。

## 调用与核验

1. 用 get_quality_process_object_context 传入 action、event_name、event_id、organization_name 和 activity_id。校验 Activity → ActivityPlan → Phase → ProcessModel → Event 的逐级 ID、当前流程和员工角色。查询成功只表示获取了该动作的上下文。
2. 用 prepare_quality_process_object 补充 activity_name、expected_stage 与 comments。当前仅处理类别 1、已提交且已分流的活动事件，受派人与事件所有者、当前员工一致，角色匹配，上级均处理中。冻结、自动执行、附加采集、审批、签名及通知等不支持的上下文会阻断准备。
3. 核对原对象、阶段、请求与影响后，确认并通过 execute_quality_transaction 单次提交。状态 unknown 时用 inspect_quality_transaction 查原任务及对应服务最近 10 条历史候选。路由查 RoutingHistory。历史可能早于本请求，须结合事务号、员工、时间、标记和实际阶段人工复核，禁止重发。

## 现场验收

[请求字段摘录](shopfloor-p6-19-contract.json)来自匿名 GET 获取的 Swagger，未验证 TLS 证书，六份摘要与审计清单一致。离线测试使用模拟数据库和 HTTP。未查询现场业务数据或执行事务。隔离环境需核实站点层级、Load 的 ProcessObjectDetails 回显、指定与路由差异、重开范围、完成或作废后的自动联动及历史关联。字段不全或权限不符时保持阻断。
