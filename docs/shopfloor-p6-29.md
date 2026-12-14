# P6-29 NCR 与生产事件标签

[P6-28 分级表](shopfloor-p6-28-priorities.csv)中的 3 个 P1 已接入。沿用两个准备工具，MCP 工具总数保持 432，Shopfloor 主事务覆盖 177/249（71.08%），[剩余 72 项](shopfloor-primary-gaps.csv)。覆盖表示已有受限调用链，现场打印仍需验收。

## 操作入口

三个动作都需要固定模板名 label_definition、版本 label_revision 和打印队列 print_queue。限定单张，不支持文件输出。预检使用绑定会话和 execute=false。确认摘要列出原对象、模板、目标队列和物理打印影响。

| 服务 | 工具与动作 | 关键输入 |
| --- | --- | --- |
| PrintNCRLabel | prepare_nonconformance_report 的 print_label | report_name、report_id、container_name、container_instance_id、print_reason |
| ReprintNCRLabel | prepare_nonconformance_report 的 reprint_label | 同上，另需 label_history_id。print_reason 明确补印原因 |
| PrintPELabel | prepare_quality_lifecycle_action 的 print_production_label | object_name、object_id、organization_name、container_instance_id 和 comments |

确认后使用 execute_quality_transaction 重新核对对象、关联容器、模板、队列、登录员工及标签历史。每个计划仅提交一次。inspect_quality_transaction 返回标签历史候选，须对照 MES 记录、实际队列和出纸结果。未知时不得重发、切换通用补印或改走批量接口。

## 约束与验收

- NCR 必须处于开放状态，未升级、未关闭，且绑定原活动容器。打印参数与报告修改、签名参数互斥。首印要求没有历史。补印只接受同一报告唯一、未冲销的单张首印记录，核实模板和原队列，有后续补印则拒绝。
- NCR 首印的 LabelCount 和 PrinterLabelDefinition 在部署 EDM 中均只读。工具不写入这两个字段，指定值用于核对服务端默认结果。预检若未明确回显一张及固定版本即拒绝。NCR 补印从原历史推导模板。
- 生产事件必须是已提交并完成分流的活动类别 3 事件，具备唯一未冲销的 CreateProductionEvent 历史及唯一 EventLot 容器。核对容器 ID、原名称及活动状态。未发现专用生产事件补印服务。PrintPELabels 为批量服务，ReprintLabel 的生产事件适用范围尚未证实，二者均未开放。
- PrintPELabel 的份数字段为 8345/21195，ReprintNCRLabel 为 7311/10960。Swagger 标记只读，部署 EDM 为 Flags=None，Designer 允许客户端写入。仅对已知字段使用单张，且预检必须回显一致。
- 本轮核对[离线契约](shopfloor-p6-29-contract.json)、部署 EDM 和 Designer 元数据，仅运行模拟业务测试。现场应在测试队列核实默认模板和份数、原历史归属、单张首印和一次补印的实际输出。无真实打印回执时不自动判定成功。

## 后续

优先检查 PrintPELabels 的逐行对象、批量锁和部分失败证据。已有单项打印能力不能直接证明批量调用可安全重试。
