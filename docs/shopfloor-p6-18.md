# P6-18 生产活动流转与业务流程执行

本阶段为五个 Shopfloor 主事务增加受限调用链，新增两个工具。容器活动和流程 Activity 是不同的持久对象，不能交叉使用 ID。

## 容器生产活动

用 get_production_activity 读取当前状态。沿用 prepare_production_activity 的容器名、容器 ID、原活动步骤 ID 和状态实例 ID。每个动作单独确认。

| action | 原生事务 | 范围 |
| --- | --- | --- |
| set_pending | ActivitySetStatus | 仅原状态 1、无完成任务且未结束加工时设置为待开始 2。不提供任意改状态、跳过或回退。 |
| next | ActivityNext | 仅已完成 4 且加工结束的节点。传 next_step_id，同一流程内必须唯一且未执行，不允许末步骤或自动并行。 |

next 固定 completeActivity=false。第一次非执行预检不指定目标，核对原生派生的下一步与用户目标、状态实例一致。第二次将两项引用固定在请求中再核对。确认摘要包含目标和状态变化。execute_production_station_transition 执行一次，verify_production_transaction 检查未冲销历史、当前节点、流程版本、余额与目标待开始状态。现场若在完成时已自动切换，不再调用 next。

## 流程活动的检查表

prepare_activity_checklist 使用 Activity 名称、ID 和父对象 ID，及 ChecklistTemplate 名称、固定版本和 ID。要求已路由给当前员工、未完成、无自动执行配置及未挂接检查表。按原模板保留说明、顺序、必填、评论、响应设置和原文，限 1 至 20 项。通过 AssignChecklistHistory、原活动版本、Checklist 归属和全部条目核验。不填答，不替换已有表。质量事件沿用 prepare_quality_event_checklist_assignment。

## 业务流程移站

prepare_business_process_move 仅支持当前责任人名下的空变更包。按名称、包 ID、工作流 ID 和版本、原步骤 ID、目标步骤 ID、路径 ID 核对。两个步骤必须在同一有效流程内、保持包状态且存在唯一向前的直接路径。

- standard 使用 BPMoveStd，指定默认路径，核实预检派生的目标。
- nonstandard 使用 BPMoveNonStd，须明确其他已配置相邻路径并用 comments 说明原因。禁止任意跳步或返工。

存在内容、前置包、审批、锁、通知、部署、子流程栈、路径选择器、规则或附加验证时停止准备。执行后对照 HistoryMainline、ChangePackageMoveHistory、原包和 TrackableObjectCurrentStatus。仅在主历史、路径、版本及新规范一致时确认。

流程活动检查表和业务流程移站共用资源计划库，按 trackableObject 原 ID 占用。核对责任人和请求后，使用 execute_resource_change 单次提交，reconcile_resource_change 回读。原计划结果未知时先核查证据，不重发。

## 现场验收

五份 Swagger SHA256 与原清单一致，缺失契约用未验证证书的匿名 GET 补读。[请求契约摘录](shopfloor-p6-18-contract.json)用于离线测试。表字段参考本地 CamstarOntology 的 Database_Fields.csv 与既有活动读取实现。未执行现场业务查询、预检或写入。

在隔离环境先确认 ActivityNext 的下一步回显、状态实例创建时机及原节点完成标志，再确认通用 AssignChecklist 是否接受流程 Activity、模板行及当前员工回显。业务流程重点核实 BPMoveStd 和 BPMoveNonStd 是否支持空变更包及是否产生带路径的 ChangePackageMoveHistory，避免与变更包专用事务混用。若站点未提供所需字段、拒绝对象类型或无法关联历史，保持阻断或未知状态，不能据覆盖率判定可上线。
