# P5-9 虚拟机只读核查任务

可将本页直接交给虚拟机内的 ChatGPT。请沿用当前隔离测试环境、原接口员工和现有管理界面，只查 Designer、部署元数据、已有业务样本及历史日志。无需在虚拟机安装 MCP 项目。

## 核查目标

1. 优先核实保养与培训上下文。AssignedMaintReqMaint、ResourceMaintReqMaint、MaintClassMaintReqMaint 的 objectToChange 是 SubentityRef，表单要求 maintenanceReq。TrainingRecordMaint 要求 parentDataObject、trainingRequirement。请从已有页面帮助或脱敏历史请求确认父对象类型、父键与子键的区别、允许查询的候选字段、是否要求版本及上下文形状。能否仅凭已授权父对象查询？只给字段名、引用类型和脱敏结构。
2. EmployeeRoleMaint 需要 parentDataObject、role。DelegationTaskMaint、SubentityMaintenance、UIPersonalizationMaint、WIPMsgMaint 同样引用 SubentityRef。逐项核对能否独立选择子记录。Maintenance 使用 BaseObjectRef，核实实际具体类型。MfgCalendarUpdateCalShiftMaint 的 shiftStart、shiftEnd 需核实日历归属、时区与时间边界。V4_InstanceSecurity、V4_ObjectTypeSecurity、V4_Security、V4_ServiceSecurity 均未声明 objectToChange，仅查产品帮助是否支持公开的只读候选，禁止探测权限。
3. RolePermissionsMaint 要求 objectToChange、permissionType。既往 RolePermissionses 详情 Load 在北京时间 2026-12-13 20:18:13 附近拒绝，MES 13369354，事件 31753、31754。已核实 API-U1 与 MES-E1 对应同一员工。请核实服务的权限对象标识、分类、Load 对应模式、组织适用范围和 permissionType 的公开取值来源。Role Maint 的 Read、Grant、Revoke 不能单独证明该服务授权。两条候选路径本轮没有提交，不能记作候选授权拒绝。
4. SPCControls 的最小列表和计数本轮均返回 HTTP 400、MES 2424886。请查有无受支持的持久化具体类型或引擎侧只读接口。分别说明列表、按键详情、计数及普通和原生候选的适用性。不要把 SPCChartDefs 数量或图参数当作实际控制项或控制限。
5. 如已有可见样本，只回报以下普通实体是否存在以及当前员工可见性。ESigMeanings、ESigRequirements、ESigRoleGroups、SPCConnections、SetupAccesses 的两种候选及 SiteMaint 的原生候选均为空。不创建样本。

## 约束与交付

不提交或重放请求，不新增权限行，不更改角色、组织、连接、口令、配置或服务状态。不读取或回传凭据、员工姓名、实例 ID、角色明细、连接参数和完整日志。若出现变更提示，放弃临时筛选，不保存。无需回退持久化配置。

请按服务返回证据来源、支持的查询字段、必填上下文及类型、权限边界、是否存在可见样本、仍待确认项。无法核实时明确标为未知。原工作区将据此补充适配并运行 `venv\Scripts\python.exe -X utf8 scripts\validate_modeling_p5_9.py`，只对已开放路径验收。
