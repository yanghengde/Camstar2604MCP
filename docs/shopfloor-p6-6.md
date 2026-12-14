# P6-6 容器转移、库存转移、序列化及批次开工

[Swagger 契约摘录](shopfloor-p6-6-contract.json) · [覆盖评审](shopfloor-swagger-review.md)

## 准备入口

- prepare_container_relocation 使用容器名和实例 ID 定位独立、单单位、正余额容器。整量转移要求目标工厂和位置发生变化，至少一项不同。transfer 对应 Transfer，指定目标工艺路线、固定版本和步骤。transfer_rework 对应 TransferRework，另填 rework_reason_name。inventory_transfer 对应 InventoryTransfer，保持原步骤，不传路线或返工原因。
- prepare_container_serialization 调用 Serialize。指定 child_level_name 和 1 至 20 个互异且未占用的 child_names，数量须等于源容器余额，每个子容器一单位。暂不支持部分拆分或自动编号。
- prepare_batch_start 一次准备一个原生 BatchStart 生产批次。显式指定批名、工单、产品和主配方的固定版本、层级、单位、所有者、开工原因和正数量。核对工单产品、已有配方、完工时间和剩余数量。仅静态检查，不调用开工接口试探，不支持循环创建多个普通容器。

## 执行和验收

准备阶段不提交业务写入。前四项检查原生预览回显和签名要求。核对请求和新建名称清单后，使用 plan_id 和 plan_digest 经确认调用 execute_production_station_transition。执行前重新校验快照，工单余量、目标或名称可用性变化时重新准备。

使用 verify_production_transaction 核对带事务标记的历史和现场状态。转移核对工厂、位置、步骤、返工状态及数量。序列化核对完整子容器集合、父子关系、产品、层级、单位和数量。批次按名称唯一定位新 ID，核对工单、产品、层级、所有者、单位和数量。主配方未独立回读，须在现场另验。

结果不明或仅部分子容器可见时，保留原计划和名称清单，核对历史及谱系，禁止自动重发。离线测试使用模拟数据，现场还需验收权限、签名、实际预览回显和历史记录。
