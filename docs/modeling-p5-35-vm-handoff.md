# P5-35 虚拟机只读核查任务

请在现有授权内使用 Designer、部署帮助、Swagger 和已有脱敏请求或应用日志核实以下事项。不要主动发送写请求或维护事件，不修改权限、证书、配置或业务数据，不重启服务。缺少证据时标明未核实。

## 17 条仍缺直接入口

1. 对 Applications、Bills、DataTransports、MaintenanceReqs、NamedDataObjectEntitySubEntities、ObjectGroups、ProcessLists、ProcessObjectTemplates、RevisionedObjectEntitySubEntities、UIProviderComponents、UserCodeWithWMs、UserCodes 的集合 POST，查找支持创建具体子类的正式字段及成功历史样本。记录请求根类型、类型选择字段所在层级、响应中实际 CDO 和查重路径。区分引用中的 cdoTypeName 与新对象的类型选择。不要用子类 URL 冒充基类。
2. 对 DataTransports 的 PUT，核实 password、userName、transportType 必填时能否安全保留原凭据，是否有受支持的凭据引用机制。不要读取或提供凭据值。
3. 对 SPCControls 的 POST 和 PUT，核实是否存在可持久化的具体类型、主键、读回路径，以及抽象类型能否作为写入入口。
4. 对 SetSessionFilterTags 的 POST 和 PUT，核实只读且必填的 name 由谁提供、如何绑定会话、如何回读和判断影响范围。

## 新增三条封装的现场前提

- ProcessLists 的 PUT 和 PATCH 是否允许空 TaskLists 同时传空 tasks 和 tasks-Expanded，Tasks 是否可以按实例读取，ExecutionMode 是否保持不变。
- MaintenanceReqs 的 PATCH 能否从 DateReqs 单版本源复制日期、时区、预警期和容差，是否保留原维护原因。记录 13369354 是否仍影响实际读写身份。
- 两类 PATCH 是否保留原当前版，能否用原 ID 和版本回读。只查历史，不创建新版本。

请按路径返回证据来源、版本、脱敏字段结构、支持或拒绝结论和未知项。若需本机修复，列出原值、拟改值、影响和回退方案，等待单独授权。
