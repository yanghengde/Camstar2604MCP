# P5-22 给虚拟机 ChatGPT 的只读任务

请用已有权限核实历史记录和产品元数据。不要创建测试记录、发送 New、Load、Execute、PUT 或其他事件，不要改权限、角色、员工、审批、班次、证书、配置、日志级别或重启服务。无需在虚拟机寻找原 MCP 项目。

## 先核实 HTTPS 信任

原 MCP 工作区在 2026-12-14 使用受信任客户端预查 TrainingRecordMaint 和 MfgCalendarUpdateCalShiftMaint，均在读取 Swagger 时停在 tls，错误 certificate_verify_failed，未发出业务事件。此前 FactoryMaint 报自签名证书。请按 [P5-21 核查步骤](modeling-p5-21-vm-handoff.md) 核实 IIS HTTPS 443 绑定、证书链、SAN 匹配、有效期和受信任公开 CA 的来源。没有业务请求要追踪。原工作区的信任配置应在 MCP 运行机器上核对。

## 再核实历史成功样本

按下表优先级检查本机帮助、Designer 元数据和已有脱敏审计证据。若无成功样本请写未知。每个服务需区分 Swagger 声明和实际成功请求，分别说明普通实例 PerformEvent、实例 AdvancedPerformEvent、集合 AdvancedPerformEvent 的支持情况。请核实实例 URL 使用子记录 ID、父 ID 或其他键，是否需要引号，数据在 data 或 beforeEventData 的哪个字段，回执是否回显父对象、子记录和关联引用，是否产生持久化或审计事务。

| 服务 | 待核实事项 |
|---|---|
| AssignedMaintReqMaint、ResourceMaintReqMaint、MaintClassMaintReqMaint | 当前 AssignedMaintReq 查询无样本。ParentId 是否分别对应 ResourceDef.ResourceId 或 MaintenanceClass.MaintenanceClassId。MaintenanceReqId 是否固定版本，通用服务是否必须传 cdoTypeName。集合 New 是否接受 parentDataObject 与 maintenanceReq。不要执行启停、解绑或保存。 |
| TrainingRecordMaint | 当前无培训记录样本。核对 EmployeeId、TrainingRequirementId、TrainingRecordId 及培训版本绑定，New 初始化与 ExecuteAdd 的区别，Load 与 GetTrainingRecord 的差别。不要更改培训状态或签名。 |
| EmployeeRoleMaint | 核对 EmployeeRoleId、EmployeeId、RoleId 与组织范围是否还要求其他引用。不要增删角色或保存权限。 |
| DelegationTaskMaint | 当前无委托样本。核实 ApplicationType=1 时子记录键、AssignedEmployeeId 和 TargetEmployeeId，是否需要额外父对象。不要发起委托或转派。 |
| UIPersonalizationMaint | 709 条记录中 630 条能关联页面，OwnerId 均为空。核对 UIVirtualPageId、WorkspaceId 与 parentDataObject 映射，开发者和工作区个性化是否共用键。不要返回 Content。 |
| MfgCalendarUpdateCalShiftMaint | 核对 shiftStart、shiftEnd 的时区、左闭右开范围以及 MfgCalendarShifts 的字段名、时间表示和分页。不要更新班次。 |
| WIPMsgMaint、SubentityMaintenance | 未开放。核对 WIPMsgDefMgr 与消息实体、操作键的关系，以及通用子实体服务是否需要具体 CDO 类型和父子身份。 |

请只返回服务名、证据来源、是否有成功样本、已核实字段名、键的含义、回显和审计行为、未知项。禁止提供员工姓名、业务对象名、真实 ID、消息内容、证书私钥、账号、口令、令牌或原始请求响应。
