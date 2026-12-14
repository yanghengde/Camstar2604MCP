# P6-37 十一项独立业务及高风险事务

按 [P6-35 分级](shopfloor-p6-35-priorities.csv) 的 P1、P2、P3 核对 11 项。三个服务接入主事务，七个服务接入只读原生事件或候选值。ExportImportController 复用 P6-36 的执行路径并补充本地候选检查。[Swagger 清单](shopfloor-operations-review.csv) 中新增 13 条归一化路径，包括 3 个主事务、7 个普通事件及 3 个候选值。主事务覆盖 190/249，仍有 59 条未接入。

| 服务 | MCP 入口 | 处理范围 |
| --- | --- | --- |
| Export | prepare_model_transfer，export | 单个 UOM、Operation、WorkCenter 或 Factory，本地异步导出 |
| Import | prepare_model_transfer，import | 已完成的单项导入集，只允许新增 UOM |
| BroadcastMessageTxn | prepare_signalr_broadcast | 固定配置、Hub、接收组，单条普通通知 |
| ExportImportController | get_export_import_progress，include_control_context=true | 核对可选控制动作，继续使用 prepare_export_import_control 提交固定事件 |
| ContainerTxnRev | get_transaction_reversal_context，container | 读取 Container.LastRevTxnId 和 GetLastTxnHistory |
| ResourceTxnRev | get_transaction_reversal_context，resource | 读取 ProductionStatus.LastRevTxnId 和 GetLastTxnHistory |
| RemoteStart | get_remote_start_context | 本地原工厂、当前工厂、开工历史和 Load 回显 |
| InlineSPCTxn | get_inline_spc_context | 指定采集版本和容器，核对 Load 及图组各成员的副作用标志 |
| AssignPermissions | get_page_role_permissions | 门户页直接权限、模式、原生角色候选 |
| SignatureApproval | get_change_package_context，decision_source=signature | 指定 approval_entry_id 核对原生决策候选 |
| PLMApprovePackage | get_change_package_context，decision_source=plm | 使用 PLM 服务读取原生决策候选 |

## 单对象任务

调用方传 task_name、object_type、object_name、object_id、comments 和明确的 allow_external_effects=true。任务名称允许 1 至 64 位字母、数字、点和短横线，首字符须为字母或数字。准备时按固定 Load 核对 Employee、User 和请求回显。提交前重读并比较计划摘要。

- 导出要求部署端环境变量 CAMSTAR_EXPORT_LOCATION 指向 MES 主机的本地目录，例如 `D:\Camstar\Exports`。不接受调用方传入路径。GenerateExportFile 固定关闭，不产生可下载文件，不指定远程目标。核对原 ID、版本计数、冻结状态及建模锁。ExportImportItem 的五个字段仅对 Designer 7383 允许写入且 Swagger 注解 Flags 为 None 的已知字段放宽 readOnly。[契约摘录](shopfloor-p6-37-contract.json)
- 导入先用 get_export_import_progress 查询 import_set，传整数 header_id 和 include_import_item=true。CLF 2751 在执行前按名称读取导入集，底层查询使用 LIKE，故限制名称并排除通配符。提交时补充 import_set_name 和 import_set_id。要求原导入集创建人、无排队和既有导入、唯一明细、原始内容摘要稳定、GetImportContents 回显一致、本地名称和 ID 均不存在。ImportIfExists=false，ImportActionIfModified=1（Abort）。只处理已在 MES 中的导入集，不上传文件。
- 查询控制候选不代表员工已获授权。新任务和控制计划共享名称占用，导入计划同时占用原集 ID。状态未知时不允许用同名任务绕过占用。源数据仍可能在检查与异步处理之间发生变化。

## SignalR 通知

部署端必须配置 CAMSTAR_SIGNALR_TARGETS。下例是一个 JSON 数组，每项依次为配置 ID、HTTPS 地址、Hub 和组名。

```json
[["0000000000000001","https://example.invalid/notify","Hub","Ops"]]
```

调用方传 configuration_id、configuration_name、group_name、message、comments 和 allow_external_effects=true。读取未冻结的 SignalRConfiguration，逐项匹配部署允许列表。不得在消息中放入凭据或敏感信息，计划和确认摘要会保存原文。准备仅执行 Load，避免触发 3492 对外发送。发送后无法撤回。历史和服务回显最多确认请求，不能证明客户端收到消息。

## 执行及验收

核对完整计划、原对象及影响后，确认同一 plan_id 和 plan_digest，用 execute_resource_change 单次提交。reconcile_resource_change 要求原生标记、员工与任务头和明细或广播历史吻合，保留 request_only=true。get_export_import_progress 用于后续状态，不能从受理推断最终成功。缺少证据时保留 unknown，禁止自动重发。

只读入口不执行 626 冲销、757 跨站开工、3534 SPC 自动处置、RoleMaint 权限变更或 2814 签批和自动移站。冲销核对同一事务全部主历史，最多 50 条。图组仅支持非矩阵且完整解析的 1 至 10 个成员。页面权限不含继承推导。审批候选须与路由中的条目及未冻结决策列表匹配，不代表签字授权。

本轮对照 Swagger、Designer 和本地数据库字段，测试使用模拟业务数据。尚未向真实业务系统提交。现场先验证受信连接、字段大小写、Load 以及候选响应，随后在隔离环境使用测试 UOM、测试组和独立任务名称，分别核实入队、对象处理、历史写入及客户端收件。
