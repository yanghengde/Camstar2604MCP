# P6-9 容器扩展开工、序列化与分切

[Swagger 字段摘录](shopfloor-p6-9-contract.json) · [覆盖统计](shopfloor-swagger-review.md)

## 显式命名开工

prepare_container_start_extension 接受 container_name、mfgorder_name、product_name、product_revision、level_name、uom_name、owner_name、start_reason_name 和 qty。按 action 选择原生服务。

| action | 服务 | 数量和名称 |
| --- | --- | --- |
| unit | UnitStart | 创建一个单元，qty 必须为 1 |
| group | GroupStart | 指定 child_level_name 与 1 至 20 个 child_names，每个子容器一单位。qty 等于子容器数，新建对象数另加一个父容器 |
| material | MaterialContainerStart | 创建一个物料容器。qty 仅填写 plannedQty，实际 qty 只读，由 MES 生成。验收时核对计划产品、计划量和计划单位，并展示实际数量 |

只做静态预检，不调用开工服务试探。检查工单、产品固定版本、单位、完工时间、剩余数量、所有者、开工原因、层级编号配置及名称冲突。组开工还需父子层级双向允许。显式关闭自动编号，不指定编号规则。多个独立普通容器仍使用已有普通开工能力。

## 全量序列化

沿用 prepare_container_serialization。省略 variant 保留原 Serialize 行为。新变体都要求 1 至 20 个显式子名称、完整分配、未完工、层级双向允许和非执行预览。

- SerializePrimaryQty 限单单位。子容器个数等于源主数量，childQty 为只读，预览必须返回 1。
- SerializeSecondaryQty 要求主次单位与余额可核实。子容器个数等于次数量，主数量必须能整分。只提交计算出的每个子容器主数量，预览必须返回相同主数量及只读 childQty2 等于 1。

核实父容器主次余额及子容器数，逐项核对所有子名称、实例 ID、归属、状态、产品、层级、单位和数量。子清单不完整时保留占用。

## 单目标分切

prepare_container_slitting 使用 container_name、container_instance_id、to_container_name 和 expected_qty。限单单位、同产品、一个新目标、源余额仍为正。固定 slitCount 为 1，开启 reduceQty，关闭自动编号。expected_qty 仅用于验证服务端预览，不向只供系统生成的 toContainerDetails 写入数据。只有预览返回唯一匹配的目标名和数量才允许准备。核实源余额、目标数量及主历史关联的 SplitHistory 和 SplitHistoryDetails。

## 提交与现场验收

展示全部创建名称、对象总数、请求与数量影响，明确授权后用 execute_production_station_transition 重新核对快照并单次提交。使用 verify_production_transaction 核实原生历史标记和业务状态。结果未知或部分成员缺失时保留计划与名称占用，禁止整单或逐项重发。

本阶段通过未验证证书的匿名 GET 读取六组 Swagger，内容 SHA256 与审计快照一致。未调用现场事务或业务预览。离线测试使用契约摘录和模拟数据。现场还需核实权限与电子签名、层级容量、工单计量、物料容器实际数量、序列化只读回显、分切预览及历史表关联。
