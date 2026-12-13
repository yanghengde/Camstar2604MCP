# P5-10 虚拟机只读核查任务

请在原隔离测试环境核查下列事项。沿用原接口员工，优先查本机 Designer、部署帮助、已存在的脱敏日志和只读页面。无需 MCP 项目。不要重放请求、打开保存操作、创建样本、修改权限、重启或回收服务。

## 优先核实父对象语义

2026-12-14 原工作区通过 Modeling 的 POST /api/{服务}/RequestSelectionValues 读取候选。请求参数为 selectionValuesExpression。对照空 JSON 表单与仅含 parentDataObject.instanceId 的表单，父对象在调用前已按类型和 ID 回读。

| 服务与字段 | 父对象 | 两种请求结果 | 需确认 |
| --- | --- | --- | --- |
| ResourceMaintReqMaint / MaintenanceReq | Resources | 都有候选 | 产品规则是否排除已关联或不适用的保养要求 |
| EmployeeRoleMaint / Role | Employees | 都有候选 | 是否为所有可见角色，是否受组织或已分配角色过滤 |
| TrainingRecordMaint / TrainingRequirement | Employees | 都为空 | 是否存在可见培训要求，是否依赖员工角色、状态或版本 |

请核对服务字段绑定与选择值过滤规则。两次返回相同数量不能证明父对象过滤生效或未生效。若已有可区分的案例，仅回报匿名样本 A/B 的差异及规则出处。另请确认 MaintenanceClasses 是否有可见样本、MaintClassMaintReqMaint 的父对象类型，以及 DelegationTaskMaint 的 ObjectChanges.DelegationReason 是否有可见样本。

## 仍仅有契约的 7 项

- Maintenance 的目标是 BaseObjectRef，SubentityMaintenance 是 SubentityRef。查是否有独立业务用途、具体服务映射和只读表达式。
- UIPersonalizationMaint 需确认工作区、所有者与父对象归属。只查字段语义，不能读取或导出员工个性化内容。
- V4_InstanceSecurity、V4_ObjectTypeSecurity、V4_Security、V4_ServiceSecurity 未声明 objectToChange。仅查产品文档是否有公开且可隔离的候选字段。不枚举权限条目，不进行请求探测。

## 交付与复测

逐服务返回证据来源、候选字段路径、父对象类型、必要条件、过滤规则、是否有样本、未知项。不要提供凭据、真实姓名、实例 ID、配置值或完整日志。未进行持久变更时无需回退。若核查需要改动，先停止该项并列出拟变更、影响范围和回退方案。

原工作区使用 `venv\Scripts\python.exe -X utf8 scripts/validate_modeling_p5_10.py` 复验。该脚本只验证明确开放的字段，不会提交事件或修改员工、角色和设备。
