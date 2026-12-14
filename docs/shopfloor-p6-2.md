# P6-2 组件缺陷登记与返工修复

2026-12-14。原有 rework 被抽样批报废模块引入的同名模块遮蔽。现已改用 lot_rework，查找时跳过非函数属性，Agent 注册时验证可调用性。保留原有容器返工参数和 POST /api/Rework。

## component_defect

[Swagger 字段摘录](shopfloor-p6-2-contract.json) · [工具实现](../tools/component_defects.py) · [离线测试](../tests/test_shopfloor_p6_2.py)

登记一个已投料组件的一条缺陷。Agent 须确认，外部 MCP 客户端须自行实施同等确认。示例只说明参数，ID 为虚构值。

~~~json
{
  "container_name": "Parent",
  "container_instance_id": "1111111111111111",
  "issue_actual_history_id": "2222222222222222",
  "product_name": "Chip",
  "product_revision": "A",
  "reason_code_name": "Crack",
  "defect_count": 3,
  "qty_inspected": 1.5,
  "detail_comment": "边角裂纹"
}
~~~

- 用 get_component_issue_history 找到接收容器的 IssueActualsHistoryId 和 ProductId，按实际组件固定版本核对。不可使用容器状态视图行 ID。通过 list_production_reasons(kind="component_defect") 选取组件缺陷原因。
- 首版限 Active 接收容器、有效正数量投料、无移除记录。缺陷次数为正 int32，检查量可省略，两者独立。未接入多明细、电子签名和任意请求体覆盖。
- 以 actualComponentIssue.instanceId 绑定投料，使用 execute=false 检查原生明细、签名状态和返回的投料候选。再次读取容器和投料状态后，最多一次 execute=true。查询和提交之间仍有并发窗口。
- not_submitted 表示未进入执行。unknown 表示已尝试执行但主历史未核实。history_matched 表示按 MCP-CDEF 标记、容器、服务和未冲销状态匹配唯一主历史。后两种状态都不要重发。工具不持久化跨调用防重记录，重复调用会产生新标记。
- 现场验收须用授权隔离样本检查 actualComponentIssue 与投料历史的实际绑定、预览字段与签名回显、主历史和明细的事务关联、原因及次数、登记前后容器数量和组件用量。仅主历史匹配无法证明上述明细或数量效果。结果不明时保留 receipt_marker，按原事务核实。

本次使用匿名 GET 读取 Swagger，因现场证书校验失败未验证服务端身份。契约摘要与盘点缓存一致。业务调用均为离线模拟，未向现场发送预览或登记。
