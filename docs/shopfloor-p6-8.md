# P6-8 容器批量操作与生产流转

[契约摘录](shopfloor-p6-8-contract.json) · [覆盖统计](shopfloor-swagger-review.md)

## 接口边界

部署索引未列出 BPMoveIn，对应 Swagger 地址返回 404。BPMoveStd、BPMoveNonStd、BPStartTxn 以及额外核对的 BPMoveTxn 都要求单个 trackableObject，类型为 BaseObjectRef，没有 containers 集合。其跟踪对象类型和实际生命周期待单独评审。本阶段未将它们计入批量容器能力，也没有调用 Start 探测或循环提交单容器操作。

## 使用 prepare_container_batch

每次显式传入 2 至 8 个容器。每项包含 name 和真实 16 位十六进制 instance_id。只接受独立、活动、单单位正余额的普通容器，不含载具、父子关联、在站、返工、质量控制或活动流程。预检与执行前都检查整份清单。

| action | 原生服务 | 附加参数及约束 |
| --- | --- | --- |
| hold | Holds | reason_name 指定冻结原因，原冻结数为零 |
| release | Releases | reason_name 指定解冻原因，每个容器只有一条冻结且原原因可识别 |
| close | Closes | reason_name 指定状态变更原因，目标状态为 2 |
| nonstandard_move | MoveNonStds | workflow_name、workflow_revision、step_name 指定目标，须同一源步骤、未完工、层级允许移动 |

不使用搜索过滤器扩展清单。非执行预览须回显全部名称、ID、参数及逐项签名处理开关。出现签名要求或回显不一致时停止。

## 执行与核实

展示原生请求、逐项数量、单位 ID 和原冻结原因 ID。确认后将 plan_id、plan_digest 交给 execute_production_station_transition。执行前重读快照，任一成员变化均停止提交。一次写请求涵盖全部成员，不假定服务端一定整批回滚。

使用 verify_production_transaction 逐项核对唯一评论标记、容器名与 ID、事务类型、冲销状态、变更计数、数量、单位、步骤、冻结数与关闭状态。每个成员须有独立主历史 ID，全部证据经两次一致读取才解除占用。部分记录缺失时查看 receipt.members，保留整批占用，按原计划继续只读核实，禁止整批或逐项重发。

## 现场验收

八份现存 Swagger 契约的 SHA256 均与审计快照一致。使用未校验证书的匿名 GET 读取契约。离线测试使用模拟数据，未对现场调用业务预览或写入。隔离环境需核实签名处理、批量事务向子历史传递评论的方式、父子事务名和 ID，以及部分失败时的实际提交范围。如果只有汇总历史或子历史缺少标记，工具保留未知状态。
