# P5-27 虚拟机只读核查任务

请在 MES 虚拟机上查阅 Designer、现有元数据和脱敏历史日志。不要删除、创建、解锁、移除组成员、修改权限、发起维护事件或调整服务。若没有样本，记录无样本。

1. NamedObjectGroups 列表返回派生对象，现场 NamedObjectGroup 表的两个记录均为 SPCChartDefGroup。请核实当前版本是否允许独立持久化 NamedObjectGroup 和 UserCodeGroup，成员、子组、默认对象类型是否有其他存储表。RevisionedObjectGroup 在当前元数据中为抽象类型，确认派生组应从哪些独立实体维护。
2. ActivityTmpltDisps 对应 ActivityTemplateDisposition，使用 ActivityTemplate 表。现有列能识别组织和执行规则，尚缺清单、活动及历史与原模板的对应关系。请核实模板引用按 ID、名称还是复制快照保存，是否有删除级联和明确的删除条件。
3. 需要核实 UserLabels 与 MessageCategoryLabels 的共享表 UserLabel。请列出通过 LabelID 或资源编号引用标签的表和字段，说明内置、语言包和自定义标签如何区分。
4. 对 WebParts，请核实布局 XML、已发布页面、个性化设置或脚本是否按文本名称引用组件。现有预查涵盖数据采集定义、工作区关联和开发者个性化标记，不能排除自定义文本引用。
5. 对 SampleDataPoints、SampleTests、SamplingPlans，请核实版本基表、ROR、检验批、历史记录和多版本删除约束。不要通过真实删除探测。

按实体、物理表、字段、引用语义、级联规则、证据位置、仍待确认事项汇总。无需提供真实对象名称、ID、密码、令牌、连接配置或完整日志。
