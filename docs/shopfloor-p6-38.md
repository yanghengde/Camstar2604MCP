# P6-38 DB 服务与契约受限接口

在 6 个已有准备工具中开放 7 个 HPE 主事务选择，在 2 个质量查询工具中增加契约核对。注册工具仍为 451 个。主事务接入 197/249，剩余 52 个，其中包含本轮 2 个只读服务。

## 调用范围

默认 engine=standard。下表除 DBStartSimple 外均须显式传 engine=hpe_exclusive。选择 HPE 代表调用方已取得 MES 现场独占窗口。没有独占窗口时禁止使用。不会在标准事务失败后自动改用 DB 服务。

| 原生服务 | 准备工具 | 参数及边界 |
| --- | --- | --- |
| DBAssociate | prepare_container_association | 指定父容器与叶子子容器，双向层级允许，禁止嵌套模式 |
| DBDisassociate | prepare_container_disassociation | 仅解除指定直属叶子，disassociateAll=false |
| DBClose | prepare_production_station_transition | action=close，绑定容器实例 ID、关闭原因，排除层级、活动流程和抽样批 |
| DBRenameContainers | prepare_container_batch | action=rename，2 至 8 个独立容器，原名、新名按同一顺序配对 |
| DBStart | prepare_container_start_extension | action=group，显式父名和 2 至 7 个子名，使用 details.childContainers |
| DBStartSimple | prepare_container_start_extension | action=group，engine=hpe_simple_exclusive，使用根字段 containerNamesStr |
| DBRPTControlLimitsUpdate | prepare_rpt_control_limits_update | 明确允许消耗队列，仅当月 2 至 27 日全厂唯一月度项且已有控制限 |

两种开工均核对工单余量、单位、固定产品版本、所有者、原因、父子层级及编号策略，每个子容器数量为 1。装拆箱含父容器最多 8 个，检查计时器。名称列表禁止竖线、控制字符和忽略大小写后的重名。DB 开工和关闭不支持冲销。

## 提交与核实

准备和确认后重核均检查部署 Swagger 和已知全局临时表。标准装拆箱、改名和 RPT 预检仅验证对应的标准契约。DB 服务初始化可能创建或清理全局临时表，因此不对 DB 服务发 execute=false。检测到表占用、查询失败、字段变化或摘要不符时停止，禁止自动清表。要求查询端与 MES 指向同一 SQL Server 实例且能看见相关临时对象。OBJECT_ID 返回空也可能因权限不足。检查与提交之间仍有竞争窗口，本地锁无法排除其他客户端。

核对服务、对象、名称顺序与影响范围后，按原 plan_id 和 plan_digest 确认一次。装拆箱用 execute_container_association 或 execute_container_disassociation，之后 reconcile_container_transfer_plan 只能比较现状。开工、关闭、改名用 execute_production_station_transition 和 verify_production_transaction。控制限用 execute_resource_change 和 reconcile_resource_change，核对员工、月度队列、原限值、历史类型及变更计数。证据不足时保持 unknown，先核查 MES 历史，禁止自动重发。

## 两项只读契约核对

使用 include_contract_evidence=true 对照当前 Swagger 与 /api/$metadata。诊断不会生成执行计划。

- get_quality_process_object_context 的 action=modify 返回 ModifyProcessObject.ProcessObjectDetails 的字段证据。现场快照中字段 15162 是 NamedSubentityRef，缺少可提交的变更明细定义。
- get_quality_event_closure_context 返回 UpdateEventChecklist 的 ExecuteChecklist 和 ServiceDetails 证据。EDM 有导航字段 25943 和 18813，Swagger 根请求缺少 executeChecklist。保留已有 Load、检查表及答案草稿核验，未开放保存。

## 验收

依据本地 2510+ High Performance Engine 技术手册第 4 章、Designer 定义、Shopfloor Swagger 与 EDM 快照。shopfloor-p6-38-contract.json 仅保留测试所需的请求字段。模拟测试不证明部署具备 HPE 许可、身份权限或业务效果。

先在隔离环境核实许可、签名策略、查询可见性和独占窗口。对测试容器逐项核实父子关系、数量、工单累计开工量、关闭原因及每个改名 ID。RPT 使用单独的测试工厂和队列，核实限值、队列消耗、ChangeCount 及历史。如果部署未生成可唯一关联的历史，保留人工核实。质量写入需要可验证的请求模型、权限及保存回执后再开放。
