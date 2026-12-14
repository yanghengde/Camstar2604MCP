# P6-34 剩余加工时间控制限与 SPC 统计过程控制

2026-12-15。新增两个 MCP 工具，扩展一个只读入口。441 个工具，Shopfloor 主事务覆盖 186/249，剩余 63 个。[契约摘录](shopfloor-p6-34-contract.json) · [当前缺口](shopfloor-primary-gaps.csv)

## 四个服务的边界

| 服务 | 核对依据 | 本次处理 |
| --- | --- | --- |
| RPTControlLimitsUpdate | CDO 8961，Execute_User 3526、ProcessRPTControlLimits 3521、读取队列 3532 | 接入现有控制限的单项月度更新 |
| DBRPTControlLimitsUpdate | CDO 8963，3527、3528 涉及临时表、批处理、队列增删和工厂周期字段 | 不开放 DB 批量入口 |
| SPCTxn | CDO 8392，标准直接子类含 AddSPCAnnotation、RecordSPCViolation、InlineSPCTxn | 复用已有注释和违例工具，未计作新主事务 |
| InlineSPCTxn | CDO 8968，3534 处理图组、引擎结果、违例和通知，3535、3536 可能挂起容器或设置设备状态 | 在 get_spc_native_readiness 指定图后查看 inline_spc.configured 和 unknown。只读当前图，不推断整个采集定义的影响，不执行引擎 |

RPT 是剩余加工时间。普通 SPC 图定义、引擎参数、历史趋势及本地判异继续使用原有 SPC 工具。更新 RPT 不会直接编辑 SPC 图参数。

## 使用顺序

1. get_rpt_control_limits 传 factory_name 和 factory_id。可再同时提供 product_id、workflow_id、step_id 过滤控制限。队列始终覆盖全厂，周、月、季编码分别为 1、2、3。每组展示前 50 条，检查 queue_has_more 和 limits_have_more。
2. prepare_rpt_control_limits_update 传上述五项、queue_id、limit_id、month（YYYYMM）、comments 和 allow_queue_consumption=true。要求启用剩余加工时间、工厂未冻结、本月已初始化、服务日期为本月 2 至 27 日、全厂只有该月度队列项，并且组合具有唯一已有控制限。日期限制用于减少跨月重建风险。
3. 查看 before.estimate 的样本数、有效数、起止时间、样本摘要和候选值。核对原值、目标组合、队列消耗和人员后确认，使用相同的 plan_id 和 plan_digest 执行 execute_resource_change。原生主体固定为月度、一个组合、非 DB 模式，不接受手工新限值。签名、采集或额外通知要求会阻断准备。
4. 用 reconcile_resource_change 查唯一标记、服务类型、工厂、员工和非冲销历史，并核对队列已清空、原控制限 ID 未变、版本递增一次及三项值一致。缺证时保留 unknown，不重发。

## 选样与现场验收

标准模型中，首次计算和更新已有控制限使用不同查询。本次只处理已有值。SQL Server 的 RPTControlLimitsInquiry_GetFinalDetailRecord 按交易时间倒序、容器名排序取最近的工厂最大批次数，再用旧上下限筛选归一化剩余时间。对通过筛选的原始剩余时间计算均值和均值 ± 3 倍样本标准差，保留两位小数。已有值分支没有固定天数过滤，显示实际样本时间范围。工具要求最小批次数至少 2，最大不超过 500，拒绝无效归一化、重复历史、样本不足和无变化计划。

执行前复查工厂、全厂队列、样本摘要及原生 execute=false 回显。原生按工厂和周期取队列，无法按组合 ID 原子锁定。预检到提交之间仍有并发窗口，请在隔离测试工厂且无同周期调度并发时验收。先验证 AdHoc 对 CTE 和窗口函数的支持、日期与队列回显、预览不消耗记录，再确认执行一笔并对比原生历史及更新值。本阶段仅做离线模拟和 Swagger 契约核验，未写入现场 MES。
