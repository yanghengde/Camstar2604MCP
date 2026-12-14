# P5-24 给虚拟机 ChatGPT 的只读核查任务

请只读检查本机产品帮助、Designer 元数据、管理页面和已有脱敏日志。不要新增或修改员工、角色、权限行、授权、组成员、应用绑定或证书，不执行 New、Load、LoadPermissionsUser、LoadPermissionsGroup、Save、Copy、PUT 等服务请求，不更换认证身份，不重启服务。管理页面如出现未保存状态，请放弃临时筛选。无需在虚拟机寻找 MCP 项目。

## 现场阻塞

2026-12-14 原 MCP 工作区执行 EmployeeMaint、RolePermissionsMaint 和 V4_ServiceSecurity 的受信任预查，均在读取 Swagger 时得到 certificate_verify_failed，未发送安全服务事件。请参照 [P5-21 证书核查](modeling-p5-21-vm-handoff.md) 核实 IIS 443 绑定、证书链、SAN 和可信公开 CA 来源。若已检查，沿用现有结果。MCP 运行机的信任配置由原工作区另行处理。

P5-4 的 RolePermissionses 详情曾出现 HTTP 400 / MES 13369354。员工登录名与显示名已核实属于同一员工。请区分这次证书问题与历史 Load 授权拒绝，勿用扩大共享角色权限的方法试探。

## 请核实的业务契约

1. RolePermissionsMaint 的 objectToChange 是哪个对象的引用，是否对应 RolePermissionses 集合的实例 ID 和名称。请从本机版本帮助、枚举或成功历史记录核实 permissionType 的数值和分类对照，特别是 Modeling、Modeling Advanced、Security Administration。若无证据请写未知，不要推测或枚举试探。确认 permissionMode 是否只读。
2. EmployeeMaint 与 RoleMaint 的集合 New 是否只初始化草稿，实例 Load 使用普通路径键还是带引号的 OData 键，是否回显 ObjectToChange.Name、InstanceId。只需字段名、是否一致和审计影响。
3. V4_Security、V4_InstanceSecurity、V4_ObjectTypeSecurity 的 AdvancedPerformEvent 集合 Load 是否允许仅提供 beforeEventData.maintenanceLevel 和 userName 或 groupName。是否还需对象类型、实例范围或其他系统上下文。请说明哪些服务只能由框架内部调用。
4. V4_ServiceSecurity 的 LoadPermissionsUser 和 LoadPermissionsGroup 是否接受 serviceName 的维护服务内部名。核实 userName 使用 Employee.Name 还是其他登录标识，groupName 是否为 V4_SystemSecurityGroups.Name。确认维护级别 1、2 的实际语义，回显字段及返回权限列表是否分页。不要执行复制或保存。

请只返回服务名、证据来源、字段映射、支持状态、历史回显一致性、已知限制和待核实项。不要回传实际权限明细、账号、组名、业务 ID、口令、令牌、证书私钥、原始请求或日志。
