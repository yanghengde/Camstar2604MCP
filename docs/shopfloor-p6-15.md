# P6-15 生产活动执行、操作日志和容器批量改名

5 个 Shopfloor 服务新增受限调用链。P6-13 分级表中的 11 个 P1 均已接入。历史分级保留原值，当前剩余 121 项见[缺口清单](shopfloor-primary-gaps.csv)。

## 生产活动

先用 get_production_activity 传入 container_name 和 container_instance_id。取返回 activity 中的 ActivityStepId 和 ActivityStatusId，分别作为 prepare_production_activity 的 activity_step_id 和 activity_status_id。每个动作单独准备与确认。

| action | 服务 | 准备所需状态 | 回读预期 |
| --- | --- | --- | --- |
| start | ActivityStart | 待开始 2，未结束加工 | 加工中 3 |
| end_processing | ActivityEndProcessing | 加工中 3，未结束加工 | 状态 3，加工结束标志为真 |
| complete | ActivityComplete | 状态 3，已结束加工 | 原节点完成 4，保留结束标志 |

首版采用三步路径，限独立、未完工、非并行、未进站及无冻结返工的容器。固定原流程状态和活动步骤，开启预校验。完成活动不自动调用 ActivityNext。若现场配置自动切换节点、释放活动状态或重置标志，核验将保留未知，需要人工核对。

## 容器批量改名

prepare_container_batch 选择 rename。containers 逐项传 name、instance_id，new_names 使用原名到新名的完整映射。仅接受 2 至 8 个独立容器，不接受互换、重复或已占用名称。RenameContainers 使用 renameContainersInfo 的嵌套 serviceDetail，关闭打印与数据库事务变体。单个和批量改名共用目标名称占用键。核验检查每个原 ID 的未冲销历史、名称唯一性、数量、单位和工艺位置。

以上两类计划展示请求与影响范围，确认后调用 execute_production_station_transition 一次，用 verify_production_transaction 核实。部分成功或回读不完整时保留占用，禁止整批和逐项补发。

## 操作日志

prepare_resource_log_entry 使用已有独立设备及日志本的名称和 ID，提供 entry_type_name 和 entry。仅接受设备直接关联的 OperatorLogs、日志类型组直接成员和非空纯文本。排除附件及其他对象关联。先核实类型组和历史表字段，再调用 RecordLogEntry 非执行预检。确认后调用 execute_resource_change 一次，使用 reconcile_resource_change 对照原日志 ID、类型、全文、主历史标记和冲销状态。

## 验证边界

[契约摘录](shopfloor-p6-15-contract.json)用于离线序列化测试。5 份 Swagger SHA256 与清单一致，缺失的契约通过未验证证书的匿名 GET 补读。未访问现场业务表、预览或执行业务写入。

隔离环境需重点核对 ActivityStatus 的版本与结束标志、CurrentStep 回显、自动推进配置、RecordLogEntryHistory 与 LogEntryTypeGroupEntries 的实际列名、设备日志关联及 RenameContainers 的嵌套展开和父子历史。日志字段未在本地资料中完整确认，现场字段不符时准备将停止。覆盖率只计代码调用链。
