# P5-26 虚拟机只读核实任务

请在承载 Modeling API 的虚拟机上，仅查 Designer、已部署帮助、现有应用日志与已留存的脱敏样本。不要调用 New、Load、PUT，不保存表单，不关联或移除变更包，不调整员工、证书或角色。未确认的事项请标注证据不足。

1. 查 BillMaint、Maintenance、DataTransportMaint 的集合 PerformEvent 和 AdvancedPerformEvent 是否支持不带子类、不带实例的 New。Swagger 列出了事件，尚需确认运行时是否必须指定具体类型。记录成功回执中 ObjectChanges、ObjectToChange 的结构和字段是否为空。根层 InstanceID 属于服务上下文，单独标注。
2. 查 Maintenance PUT 的 BaseObjectRef 是否按 instanceId 和 cdoTypeName 共同解析。查 BillMaint 的 RevisionedObjectRef 是否回显指定版本及 useROR。查 ShopFloorSettingsMaint 原生 PUT 仅传变更包引用时是否保留全部全局配置。仅查既有记录，不发起验证写入。
3. 对尚未开放的 EmployeeRoleMaint、DelegationTaskMaint、UIPersonalizationMaint 和 MfgCalendarUpdateCalShiftMaint，核实集合事件是否存在无需父对象的独立语义。若必须绑定上下文，列出 beforeEventData 所需的父对象、关联键、时间窗口及回显字段。
4. 本轮 Maintenance 和 BillMaint 的 New 预查均返回 certificate_verify_failed。原工作区使用相同客户端对 Swagger 做无凭据 GET，已确认 OpenSSL verify_code=18（self-signed certificate），当前进程未指定 CAMSTAR_CONNECTION_CA_FILE。请只读核实 IIS 站点 443 绑定、证书有效期、SAN 是否覆盖 MCP 访问的 DNS 名或 IP、颁发机构及中间证书链是否完整。请确认该自签名证书是否为管理员预期部署的证书，记录公开证书 SHA-256 指纹供独立比对。请返回脱敏结论与建议修复位置，不要关闭校验、修改绑定、导出私钥或重启服务。

按服务、方法、键类型、支持动作、必填字段、回显字段、错误码、证据来源汇总。不得提供真实业务值、凭据、令牌、完整请求体或日志。
