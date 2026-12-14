# P6-7 物料与库存事务

[契约字段摘录](shopfloor-p6-7-contract.json) · [覆盖统计](shopfloor-swagger-review.md)

## 组件投料与批次配料

沿用 prepare_component_issue，默认 variant 为 ComponentIssue，原调用参数保持兼容。ComponentIssueR2 和 BatchDispense 两种变体仅接受模式 5 单单位数量投料，按完整需求投料，不接受差异原因、替代料或外部来源。两者都要求固定产品版本、在制目标、工单需求行和可核实的原生预览。

BatchDispense 另填 batch_name 和 batch_instance_id。批次须与目标不同、未冻结、未完工且为活动的 7939 类型。UseMaterialFromBatch 是只读字段，只有预览明确返回 false 才能准备。执行期间目标与批次共同占用。

展示服务名、需求、目标、批次与数量，经确认后用 issue_components 单次提交。用 reconcile_component_issue 核实主历史、投料头、需求行与实际投料，要求未冲销且没有来源扣料记录。历史链证明目标投料，对所选批次的独立历史关联仍需现场验收。

## 容器清空

prepare_inventory_empty 接受 empty_material 或 empty_carrier，均须指定容器名、实例 ID 与 loss_reason_name。后者另填 carrier_name，仅支持一个绑定成员且无跟踪容器。限独立普通容器、单单位、正余额。核实操作的损失原因组，展示全部损失量及单位 ID。

此操作会全量报损并关闭容器。Swagger 将 serviceDetails 同时标为必填和只读，closeWhenZero 与 recordAllQty 也只读。请求仅传可写字段，必须由非执行预览返回唯一匹配的全量损失明细、原因及关闭标志。未返回则停止，禁止回退到 ChangeQty。执行后核实历史、余额为零、已关闭及载具解绑。

## HV 组件发料和移除

prepare_hv_component 接受 hv_issue 或 hv_remove，均须指定目标容器名和实例 ID。

- 发料提供 resource_name 和 component_id。要求目标无既有候选，设备只有一个匹配的装料明细。向用户展示配置、组件编号和产品，执行后回读唯一 HV 候选及其配置和产品。
- 移除提供 issue_detail_id 和 removal_reason_name。仅支持唯一、单单位且未退料的原 HV 候选。核对原投料明细、目标、配置、产品和数量，整笔移除后核对原候选消失。

两类库存工具均使用 execute_production_station_transition，经确认重读快照后单次提交。用 verify_production_transaction 结合唯一标记、原生主历史及业务状态核实。签名要求未满足、候选不完整或预览不匹配时停止。结果未知保留占用，不重发。

## 验收范围

六组 Swagger 的 SHA256 与审计快照一致。因站点证书未受信，使用匿名 GET 读取契约，未携带凭据。专项测试使用合成数据和契约摘录。现场需在隔离环境核对只读字段是否自动生成、HV 非执行请求能否加载完整候选、签名策略、批次关联和历史表映射。覆盖统计按调用链计算。
