# P5-31 虚拟机只读核查任务

请在承载 Opcenter Modeling 的虚拟机上，查阅现有 Designer 元数据、部署版本帮助和历史审计记录。仅核实语义与可用证据。不要执行 DELETE、维护事件、保存、解除冻结、清理引用、修改角色、启用配置或重启服务。不要在虚拟机创建 MCP 项目。

## 仍缺执行入口的 25 条路径

| 路径组 | 数量 | 核查内容 |
| --- | ---: | --- |
| Applications、Bills、DataTransports、MaintenanceReqs、NamedDataObjectEntitySubEntities、ObjectGroups、ProcessLists、ProcessObjectTemplates、RevisionedObjectEntitySubEntities、RevisionedObjectGroups、SPCControls、UIProviderComponents、UserCodeWithWMs、UserCodes、V4_SystemSecurityGroups | 15 | 对应的现场 CDO 为抽象类型。请核实基类 DELETE 能否按 ID 安全解析到具体类型，是否要求派生集合、是否存在特定鉴权及级联。只记录已有文档或历史请求，禁止试删。不要把派生接口成功当作基类路径可用 |
| SetSessionFilterTags | 1 | 仅发现相关服务和变更类型，核实对应持久对象、键归属与会话影响 |
| ActivityTmpltDisps | 1 | 核实 ActivityTemplateDisposition 的清单、活动和执行历史按名称、ID 或快照关联的规则 |
| FilterTags、UserLabels、MessageCategoryLabels | 3 | 核实 FilterTags 文本编码、LabelID 及语言资源的反向引用，区分系统内置、用户自建和共享标签 |
| ExternalPermissions、ModelingESigReqs、OperatorLogs | 3 | 核实外部授权、签名要求继承和审计留存规则。禁止变更授权或清除记录 |
| Resources、isImages | 2 | 分别核实设备退役前提和历史保留、图片版本与物理文件清理的边界 |

## 新增 15 条受限路径的验收前提

1. 对 AI 服务、目标系统、四类传输和 SignalR 配置，查证是否被外部集成、任务或配置文件按名称使用。仅报告引用类型和有无引用，不提供地址、账号或口令。
2. 对 Computations、TextVariables、UserConstants、SummaryTableDefs，核实公式、报表、计划任务和自定义脚本引用。特别核实删除汇总定义是否影响目标表、视图和保留数据。
3. 对 SampleDataPoints、SampleTests、SamplingPlans、DataCollectionDefs，核实按精确版本 ID 删除是否只删除该版本，是否触发自动切换 ROR、关联历史或级联删除。只看已有证据。
4. 核实 Modeling 与 Query 是否指向同一个测试数据库，两个 HTTPS 端点是否使用受信任证书。不要修改证书、导出私钥或设置 CAMSTAR_DELETE_TARGET。

按实体返回产品版本、证据来源、已确认规则、未确认事项及建议。不要返回真实名称、ID、凭据、完整日志或生产配置。若需要变更，请另列原值、拟改值、影响范围和回退方法，等待批准。
