# P6-5 维修阶段推进与取消

2026-12-14。[现场契约摘录](shopfloor-p6-5-contract.json) · [维修服务适配](../tools/repair_jobs.py) · [专项测试](../tests/test_shopfloor_p6_5.py)

复用 prepare_resource_repair。JobProgress 通过阶段和序号登记进度，未公开百分比输入。JobCancel 取消已有维修单的原生任务。以下仅为准备参数示例，两个动作分别使用不同的示例工单。

~~~json
{"action":"progress","resource_name":"设备示例","job_order_name":"维修单甲","to_stage_name":"复检","to_stage_sequence":2}
~~~

~~~json
{"action":"cancel","resource_name":"设备示例","job_order_name":"维修单乙","comments":"已核对为重复开单"}
~~~

## 适用条件

- 可另传 resource_instance_id、job_order_instance_id 精确定位。须唯一匹配设备、工单及未完成未取消的任务。限独立设备，至多一名技术员，不接受运行中的计时、关联保养或当前阶段的检查表、采集及文档要求。两项仅作用于已有任务，其他六项沿用原有单阶段范围。
- 推进前用 get_catalog_item 查询 JobModels 并传 include_details=true。按原阶段的 ToStages 核对目标阶段名称及序号，限唯一、无条件、未冻结的转换。目标也须无检查表、采集和文档要求。按当前阶段的配置传 symptom_code、cause_code、repair_code。
- 取消须在 comments 中提供说明，不传目标阶段或技术员。若现场另要求原因代码或签名，停止准备。两项均将自动开始计时、停止计时和完成保养设为 false，不提交设备复机事务。
- 非执行预检核对当前阶段、状态、回显引用、签名和联动选项。JobStatusExpected 明确为 null 表示原生服务未配置状态过滤，仍核对 JobStatus 与持久记录一致。

## 提交与核实

核对计划及影响范围，经确认后用原 plan_id 与 plan_digest 调用一次 execute_resource_change。配置或任务快照变化时停止。unknown 用同一计划调用 reconcile_resource_change，核对唯一事务标记、主历史、维修历史、任务变更次数和集成事务号。推进要求当前任务指向准确的目标阶段和序号。取消要求取消时间已写入、状态变化且原阶段保留。仅 verified_success=true 可以报告核实成功。证据不足保留占用，不重发。

本次仅匿名 GET 读取 Shopfloor 与 Modeling Swagger，未验证服务端证书。两份 Shopfloor 契约摘要与原盘点一致。现场未发起预检、推进或取消。待隔离样本核对 ToStages 展开、阶段回显、取消时间、历史字段和联动效果。
