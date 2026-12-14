# P6-4 容器重开、改名与属性维护

2026-12-14。复用已有生产计划和执行入口。[契约摘录](shopfloor-p6-4-contract.json) · [实现](../tools/container_changes.py) · [回归用例](../tests/test_shopfloor_p6_4.py)

## 调用范围

用 prepare_container_auxiliary_action 创建计划。三个动作均须原始 container_name 和真实 container_instance_id。仅支持独立普通容器，排除载具、父子关联、进站、返工、冻结、已投料关联、抽样批和活动流程。还要通过本机未核实事务检查。

| action | 服务 | 入参及限制 |
| --- | --- | --- |
| reopen | Open | 限 Closed（2）。可选 change_status_reason 按 ChangeStatusReasons 定位。includeChildren 固定 false，不直接改写状态。 |
| rename | ContainerRename | 限 Active（1）。new_name 不能为空或仅改变大小写，检查同名容器，写入 serviceDetail.newName。 |
| update_attribute | ContainerAttrMaint | 限 Active（1）。按 attribute_name 定位已有直属属性，expected_value 精确匹配旧值，new_value 为不同的非空字符串。不执行表达式，不新增或删除属性。 |

使用 get_container_auxiliary_history(kind="current_attribute", attribute_name="Color", container_name="示例容器") 可查单个属性当前值。固定 GetAttributes 事件只接受目标容器，核对属性的父对象、ID、名称、类型 4 和非表达式标志。新旧值会出现在计划、确认和本地记录中，不用于口令等敏感信息。

ChgContainerAttribute 根模型未公开 serviceDetail、serviceDetails 或属性名值字段。即使声明 GetAttributes 也不能据此确定写入方式。该主事务保留在缺口表，不通过替换服务名重发。

## 执行与验收

1. 准备时校验现场 Swagger、持久身份和状态。execute=false 核对回显、签名和作用范围。核对计划中的目标、原值、新值和评论。Agent 需确认，外部 MCP 客户端须执行同等确认。
2. 用 execute_production_station_transition 传 plan_id 和 plan_digest。提交前重建快照并校验摘要，单次领取。核对和提交之间仍有并发窗口。状态 unknown 不得重发。
3. 以同一计划调用 verify_production_transaction。两次核对原容器 ID、唯一标记、服务、未冲销主历史和持久状态。重开要求 Active，改名要求新名称唯一指向原 ID，属性修改要求原属性 ID 和新值匹配。数量、单位、步骤、Spec 须保持一致，ChangeCount 须增加。证据不足保留占用并核查原事务。
4. 本轮仅读取匿名 Swagger GET，未验证现场 TLS 身份，摘要匹配此前缓存。未在现场调用 GetAttributes、预览或执行。隔离样本仍须验证关闭后状态字段、原因、改名历史名称、属性引用与原值回显、变更次数、签名和权限。现场结构不符时可能拒绝准备或保持 unknown。
