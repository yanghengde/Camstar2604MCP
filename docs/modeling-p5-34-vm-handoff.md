# P5-34 虚拟机只读核查任务

请在承载 Modeling API 的虚拟机上执行以下只读核查。可使用现有获准访问的 Designer、Portal、部署帮助、服务元数据和历史日志。若没有可读证据，请标记“未核实”。无需在虚拟机安装 MCP 项目。

禁止发起 DELETE、POST、PUT、PATCH 或维护事件。不要新建测试对象、调整权限、修改证书、配置日志、重启服务或改动数据库。不要输出账号、密码、令牌、连接配置、图像内容、私钥或真实对象名称。

## 先确认部署及基类路径

1. 核对站点、Modeling 和 Query 的 HTTPS 绑定、证书有效期、SAN 与客户端配置主机名是否一致、是否提供中间证书。上轮客户端出现 certificate_verify_failed。仅反馈匹配情况与证书链缺失位置，客户端根证书信任由原工作区单独判断。
2. 从部署元数据、维护服务定义或历史成功记录核实基类 /api/{实体}/{key} 是否按具体对象 InstanceID 查找、是否可按 ID 只读加载、删除作用域是单实例、单版本还是整个基对象。逐项记录证据来源，单有 Swagger 路径不足以确定执行语义。
3. 目标包括 Applications、Bills、DataTransports、MaintenanceReqs、NamedDataObjectEntitySubEntities、ObjectGroups、ProcessLists、ProcessObjectTemplates、RevisionedObjectEntitySubEntities、UIProviderComponents、UserCodes 和 UserCodeWithWMs。重点区分集合返回 2424886 与实例加载拒绝 13369354。对后两类错误保留服务名、方法、脱敏路径、时间及错误码，不尝试扩大 Read 或改用其他账号。
4. 对 ActivityTmpltDisps 核对 ActivityTemplateDisposition 的执行历史、清单、规则、组织及按名称保存的关联。对 isImages 核对文件存储、附件、共享标识和版本清理策略，确认无文件的旧版本是否可能连带删除文件或其他版本。

## 剩余 11 条各自缺少的证据

| 实体 | 请从本机只读资料核实 |
| --- | --- |
| ExternalPermissions、V4_SystemSecurityGroups | 域身份映射、继承、授权关系、删除的影响范围与可回读字段。只反馈机制，不列成员。 |
| ModelingESigReqs | 签名要求与审批、继承、在途流程及历史记录关联，是否仅允许停用。 |
| OperatorLogs | 审计保留策略、记录不可变性及受支持的归档方式。 |
| FilterTags、SetSessionFilterTags | 文本引用存储、会话范围、是否有独立持久化对象和稳定路径键。 |
| MessageCategoryLabels、UserLabels | 标签编号、语言、系统内置标记、跨语言回退和 UI 文本引用。 |
| Resources | 设备状态、在制品、派工、保养、历史和外部集成引用，是否只允许退役。 |
| RevisionedObjectGroups | 版本成员、子组、嵌套继承、默认组及反向引用的实际表和字段。 |
| SPCControls | 控制图、规则、采样、过程历史关联和删除级联策略。 |

请按实体返回结论、证据所在页面或元数据对象、关键字段、删除作用域、尚未知的风险。区分产品明确限制、部署限制和证据不足。若需修复，只列建议、影响范围及回退方法，等待单独授权。
