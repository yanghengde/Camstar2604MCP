# 给虚拟机内 ChatGPT 的 P5-7 只读核实单

请协助确认两项详情的适用范围和 13 项数据样本。当前接口可读，尚无证据表明必须修改配置。仅查看已获授权的 Portal、Designer、产品帮助或历史记录。无需 MCP 工程。不要创建样本、修改字段、调整角色、切换接口身份或保存表单。

## 两项详情

- Resources 的列表和实例 ID、名称一致，详情中的 Availability、ParentResource、CurrentSetup 为空或未返回。请通过现场版本元数据核实它们是否可空、哪些设备类型适用、是否需要显式展开。若有已配置对应字段的可见测试设备，请仅报告其是否存在和非敏感筛选条件。不要为了满足验收给设备补父级或修改状态。
- DataCollectionDefs 基类已核实身份。两个具体类型 UserDataCollectionDefs 和 DataPointCollectionDefs 各有成功样本。请查是否有受支持的类型标记，可将基类记录唯一对应到具体类型，以及是否有基类独有实例。若无法可靠判定，请明确保留未知，不按名称猜测。

## 13 项无可见样本

质量参考包括 ContainerAutoHoldReqs、DelegationReasonCodes、Dispositions、FailureActionTypes、FailureModes、FailureSeverities、NCRCauseCodes、NCRFailureCodes、NCRFailureTypes、NCRResolutionCodes、QualityResolutionCodes。另有 DocumentSets 和 MfgOrderTaskLists。

请核实哪些实体在目标测试环境已有数据，哪些仅在特定组织或启用特定业务后可见。若 Portal 与原接口身份或组织不同，请标记不可直接对比。不要将空列表直接判为权限问题。

## 回传

每项列出实体、证据来源、字段适用性或样本可见性、是否能与原连接比较、仍需核实的问题。仅回传脱敏摘要，不提供凭据、真实员工信息、原始日志或配置内容。无需修改或回退。后续由原 MCP 工作区复验。
