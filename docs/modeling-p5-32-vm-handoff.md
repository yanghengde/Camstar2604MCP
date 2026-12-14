# P5-32 虚拟机只读核查任务

请在承载 Opcenter Modeling 的虚拟机上查看当前版本的 Designer 元数据、本地产品帮助、已有脱敏请求和 MES 事务记录。不要主动发送 POST、PUT、PATCH、DELETE、New 或 Load。不要保存表单、修改权限、调整配置或重启服务。缺少历史证据时请标记未确认。

## 20 条仍缺直接执行入口的路径

1. **14 条 POST**。涉及 Applications、Bills、DataTransports、MaintenanceReqs、NamedDataObjectEntitySubEntities、ObjectGroups、ProcessLists、ProcessObjectTemplates、RevisionedObjectEntitySubEntities、SPCControls、SetSessionFilterTags、UIProviderComponents、UserCodes、UserCodeWithWMs。请查证基类集合是否允许创建具体类型。若支持，请给出产品明确支持的类型选择字段、所在位置、允许值来源及脱敏历史成功请求的字段结构。引用对象的 cdoTypeName 不能单独证明新对象会按该类型创建。请区分实际基类路径与子类路径。
2. **4 条 PUT**。DataTransports 的基类要求口令、用户名及传输类型，请确认是否有不读回口令且保留原凭据的官方修改方式。ProcessLists 要求 executionMode、tasks 和 tasks-Expanded，请确认是否允许仅修改描述并完整保留任务和顺序。SPCControls 需确认真实持久化来源。SetSessionFilterTags 的 name 必填且只读，请核实它是否为会话操作，如何确定目标与回读。
3. **2 条 PATCH**。请核实 MaintenanceReqs 与 ProcessLists 的升版如何绑定源 ID、版本及具体类型，保养原因、周期、清单和任务行如何继承，是否会自动切换 ROR 或更改旧版。

## 新增受限入口的现场验收准备

- 对已封装 PUT，请查证服务器如何处理 URL 中的实例键和 objectToChange 的 instanceId、name、cdoTypeName，是否保留未提交的属性。仅有 HTTP 200 不足以确认效果。
- 对 Bills 和 RevisionedObjectEntitySubEntities 的 PATCH，请查证能否将 objectToChange 绑定到当前 ERPBOM 源版并通过根 revision 指定非当前新版本。请确认空物料行的存储位置、外部控制标记、版本继承及 ROR 行为。
- 按实体返回版本、证据来源、请求路径、字段名称及类型、实际事务类别、未确认项和建议。不要提供真实名称、实例 ID、凭据、连接地址或完整日志。若需本机改动，请列原值、拟改值、影响范围和回退步骤，等待批准。
