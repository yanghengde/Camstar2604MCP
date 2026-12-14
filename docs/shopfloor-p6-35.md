# P6-35 缺口重新分级、生产事件补印及导入导出进度

2026-12-15。以 P6-34 结束时的 63 项为基线，按 Swagger SHA256、Designer 标准模型的类型、继承及直接事件映射核对。[63 项分级明细](shopfloor-p6-35-priorities.csv) 保留阶段基线，[当前缺口](shopfloor-primary-gaps.csv) 随后续开发更新。

新增两个只读 MCP 工具，扩展一个准备工具。注册 443 个工具，接入 187/249 个主事务，剩余 62 个。普通事件覆盖 40 项，候选值覆盖 10 项。仅实际接入的 ReprintLabel 计入本轮新增主事务。

| 分类 | 数量 | 后续处理 |
| --- | ---: | --- |
| 本轮接入 | 1 | ReprintLabel 限原生产事件单张补印 |
| P1 | 1 | ExportImportController，核实暂停、恢复和重启事件的队列锁、权限、状态迁移及回执 |
| P2 | 3 | Export、Import、InlineSPCTxn，分别限定文件边界、冲突处理和引擎副作用 |
| P3 | 7 | 权限、广播、冲销、跨站、外部审批及签名等专项验收 |
| 契约受限 | 2 | ModifyProcessObject、UpdateEventChecklist 缺少目标写入字段 |
| 复用现有入口 | 1 | HistoryViewTxn 的历史查询需求 |
| 数据库变体 | 7 | 对照对应标准事务，不重复注册 |
| 内部或弃用 | 3 | AutoHold、RemoteReceive、V4_ChangeAttribute |
| 框架父类 | 11 | 未确认独立提交效果，优先使用业务子类 |
| 抽象 | 27 | 按具体类型开发 |

## 生产事件补印

Designer 的 ReprintLabel（7311）通过 SelectedHistoryMainline.HistoryId 推导原对象。CLF 1170 使用模板、份数和队列，1171 从 LabelHistorySummary.HistoryDetails 复制标签值。[契约摘录](shopfloor-p6-35-contract.json) 中 labelCount 标记只读，但标准字段 7311/10960 的 Flags 为 None，Designer 允许客户端更新。沿用单张限制和预检回显检查。

1. get_production_event_label_context 传 object_name、object_id、organization_name、container_instance_id。要求已提交分流的活动类别 3 事件、唯一创建历史和原活动容器、唯一未冲销的单张 PrintPELabel 首印。读取原 label_history_id、模板版本、队列及 1 至 100 条标签明细摘要。不会返回标签值或发起打印。
2. prepare_quality_lifecycle_action 选择 reprint_production_label，补充 label_definition、label_revision、print_queue、label_history_id 和 comments 补印原因。工厂要求专用补印原因码、模板或队列冻结、输出到文件、签名或禁用配置均拒绝。原生 execute=false 须回显原事件、历史、工厂、单张、模板和队列。请求不允许手工设置历史对象或替换标签内容。
3. 确认后执行 execute_quality_transaction。提交前核对会话、责任人、角色、原历史及标签摘要，占用事件和容器。结果未知时只使用 inspect_quality_transaction 并核对实际队列及出纸，不重发。质量事件和 NCR 继续使用各自的 reprint_label。

## 导入导出进度

get_export_import_progress 传 task_name、task_type（export、import 或 import_set）。同名同类须传整数 header_id。读取两次本地任务头、队列锁存在标记、明细与日志的分组计数，不一致时停止。任务头状态与明细、日志各自的原码分开解释。日志可能包含多次记录，不能用日志条数计算完成率。查询不返回文件、锁标识、凭据、日志正文或对象内容。

ExportImportController 的 StopProcess、ResumeProcess、RestartProcess 分别对应 1301、1302、1303。未开放控制事件、文件生成删除、导入覆盖或自动重试。任务头完成不证明远端交付或激活。

## 验收范围

已核对本地 Swagger、标准 Designer 模型和模拟调用。现场需先用测试队列检查通用 ReprintLabel 是否接受生产事件历史并正确回显 HistoryId，再确认单张实际输出。另用已知导入导出任务核对本地状态码和队列。未向真实打印机发送标签，未操作真实任务。
