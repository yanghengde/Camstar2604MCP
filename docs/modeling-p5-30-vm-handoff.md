# P5-30 虚拟机核查任务

请在承载 Opcenter Modeling、应用服务与安全组件的虚拟机上只读核实以下 26 条受限路径。优先查部署版本对应的 Designer 元数据、本机帮助、IIS 跟踪和历史 MES 应用事件。无需 MCP 项目。不要主动调用 Load、New、PUT、POST，不新增权限、不修改任何配置或日志设置、不重启服务。若没有历史证据，请明确记录缺少什么。

## 1. V4 安全服务共 16 条

涉及 V4_InstanceSecurity、V4_ObjectTypeSecurity、V4_Security、V4_ServiceSecurity。每个服务尚有无键 PerformEvent、带键 PerformEvent、带键 AdvancedPerformEvent、带键 PUT 各一条。

- 普通无键 PerformEvent 的 Swagger 只有 event。请查证受支持的主体选择机制、参数名和类型，是否依赖先前会话。不使用其他用户身份试探。
- 两条带键事件请确认 key 是服务实例、员工、安全组或其他标识，在哪里能够合法取得并验证该键与主体的绑定。请提供脱敏的既有成功请求字段和响应字段结构。
- PUT 请核实是否存在不改变授权的保存动作、如何读取当前权限版本、明确识别差异和核对实际生效范围。禁止试改任何权限或复制角色。不将现有无键高级 Load 的成功当作带键证据。

## 2. ProcessTimerMaint 共 3 条

查询带键 PerformEvent、AdvancedPerformEvent 和 PUT 的目标解析规则，重点核实 InstanceID、Name、Revision 和 useROR 的优先级。历史诊断时间为北京时间 2026-12-13 19:13:40 至 19:14:10，对应 UTC 11:13:40 至 11:14:10。此前已确认两笔 B 版事务，尚缺 HTTP 请求与 MES 事务的关联。若有新增的归档跟踪，请用脱敏关联号核实每次 Load 的目标和事务，不能仅凭时间邻近归因。不要再调用测试计时器。

## 3. 其余 7 条

| 服务 | 路径 | 需要的证据 |
| --- | --- | --- |
| SetSessionFilterTagMaint | 两条带键事件及 PUT | 实例键与当前用户、会话、过滤标签的绑定关系，合法读取来源、作用域及审计方式 |
| WIPMsgMaint | 两条带键事件及 PUT | 消息实例、业务父对象、消息类型与操作或标签键的关系。确认 objectWithWIPMsg、wipMsgType、detailToChange 和 objectToChange 的类型及必填条件，提供只含字段结构的脱敏样例 |
| RolePermissionsMaint | 带键 PUT | 历史 RolePermissionses 详情触发 Load 拒绝 13369354。请核实 PermissionType 与目标实例的只读绑定来源、有效权限映射和可用回读方式。不修改 R2、R3、R11 等共享角色 |

请按服务返回版本、证据来源、时间与时区、确认结论、未确认事项、允许回读的字段及建议。不要粘贴令牌、凭据、原始员工身份、权限明细或生产数据。需要本机变更时只列原值、拟改值、影响范围和回退方式，等待另行批准。

## 现场验收边界

其余 59 条已完成受限封装和模拟，不代表现场具备权限。尤其请从已有记录核实子记录能否直接作为变更包成员、关联后是否由父对象代管，以及普通集合 New 是否能在缺少上下文时初始化表单。本次仍不允许做任何提交。
