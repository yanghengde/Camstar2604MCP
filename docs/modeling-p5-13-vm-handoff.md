# P5-13 虚拟机端只读核查

请在原隔离测试环境核对已有样本和产品元数据。原 MCP 工作区已完成开发和只读预查，虚拟机无需安装项目。当前没有确认需要修改的本机配置。

## 待核实内容

1. 原连接能看到 NamedObjectGroups 的两个样本，已检查的详情指向 SPCChartDef。请只查通用组定义和现有组的 EntryType 是否可持久化，是否必须在特定派生类创建。不要调整 SPC 配置。请分别说明 NamedObjectGroups、UserCodeGroups、RevisionedObjectGroups 的 Entries、Groups 和 ResolvedEntries 的业务含义，以及固定版本成员是否可用实例 ID 作移除键。
2. 当前员工查询 EmailGroups、EMailDistributions、RevisionedObjectGroups 和 UserCodeGroups 均无可见样本。请在现有授予的权限内核实是否存在可见测试组。没有样本时记录未知，不新增记录或申请扩大权限。EmailGroups 仅核对成员是否为员工、是否允许同类子组，以及新建时是否必须配置 emailTransport。不要查看任何传输凭据。
3. 从部署帮助或已有脱敏请求结构确认 externalRecipients-Expanded 删除单项的 index 是否从零起算、是否还需要 value，以及人员或角色移除能否使用 key.instanceId。勿发送邮件或调用维护事件。
4. 如遇异常，仅提供服务名、字段路径、错误码、时间和脱敏原因。返回每项的证据来源、已确认语义、是否存在可见样本与未确定项。不要回传地址、真实组名、员工、角色、实例 ID、邮件正文或完整日志。

本轮禁止提交表单、重放请求、调整角色、改配置或重启服务。无需回退。若定位到本机故障，先列出旧值、建议改动、影响范围和回退方案，不直接执行。原工作区使用 `venv\Scripts\python.exe -X utf8 scripts/validate_modeling_p5_13.py` 复验。
