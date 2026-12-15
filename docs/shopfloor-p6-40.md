# P6-40 剩余 51 项 Shopfloor 服务

本轮覆盖 [51 个服务](shopfloor-p6-40.csv)的请求结构核对和原生候选查询。新增 43 个固定字段的 RequestSelectionValues 调用，另 8 个服务分派到已有的专用查询。复用 get_shopfloor_transaction_context，注册总数仍为 452。

按服务分组，249/249 至少具备一条业务或候选调用。按操作统计，303/1495 有调用链，包括 198 条根 POST、56 条候选查询、48 条普通事件和 1 条带键高级事件。其余 51 条根 POST 未开放独立执行。

## 请求草稿

```json
{"service":"MoveTxn","request_draft":{"container":{"instanceId":"0000000000000001"}}}
```

默认按白名单读取该服务的 Swagger，校验请求模型和 SHA-256 后在本地检查字段、必填值、类型、引用及数组。返回字段名和检查结果，不回传草稿原值。不要传入密码或签名。ExportImportController 按 Designer 7392/11597 的既有事件契约处理 exportImportType 的 readOnly 差异。结构通过不表示对象存在、业务规则通过或账号具备权限。契约变化时停止，不使用旧快照发起现场查询。

显式指定 offline=true 时，从 [本地请求契约](shopfloor-p6-40-contract.json) 读取 51 个根模型及其引用。仅用于请求草稿及字段核对，不能与历史、live_contract 或 include_candidates 同时使用。输出 source=snapshot、live_verified=false 和原 Swagger 摘要。快照由 scripts/build_shopfloor_request_snapshot.py 从与审核摘要一致的原始文件生成，省略字段说明、示例和默认值，保留控制器字段识别所需说明。现场超时不会自动改用快照。

## 候选查询

```json
{"service":"HoldStatusTxn","include_candidates":true}
```

43 个入口的服务、字段、Designer SelValMode 与引用类型见 [固定字段清单](shopfloor-p6-40-selections.json)。模式 1、2、3 分别对应静态类型、查询和 SelectValuesEx 事件。只允许固定路径及字段。请求草稿不会作为候选请求体发送。ActivityTxn 必须给 selection_container_id，仅读取指定容器上下文。其他新增入口发送空表单。

每次重查，至多核对 500 条完整记录，核对 RecordCount、RowCount、名称和实例 ID，拒绝分页缺失、重复 ID 或歧义行。客户端每次展示最多 50 条，candidate_offset 使用上页 next_offset。跨次结果可能变化，返回的名称及 ID 不能替代版本确认。

另 8 个服务复用以下入口及原校验。先用 service 查询 selection_context_fields，按返回的字段传入 selection_context。

| 服务 | 专用入口 | 上下文 |
| --- | --- | --- |
| NCRTxn、UpdateEventDetails | get_quality_transaction_candidates | object_name、object_id |
| QualityTxn、SamplingLotTxn、UpdateEventChecklist | get_quality_transaction_candidates | 无 |
| AssignPermissions | get_page_role_permissions | page_id、page_name、role_id、role_name |
| SignatureApproval、PLMApprovePackage | get_change_package_context | package_name、package_id、approval_entry_id，决策来源按服务固定 |

## 父类分派与写入范围

```json
{"service":"ActivityTxn","concrete_service":"ActivityComplete"}
```

27 个抽象类和 11 个框架父类返回有调用链的后代。选定具体后代后，entry 返回注册入口、可绑定的固定参数、仍须提供的必填字段、策略和后续工具。调用方须按原入口准备和确认。只读工具不会调用写入工具。

ExportImportController 保留停止、恢复和重启固定事件。7 个高风险服务继续使用既有权限、角色、冲销、跨站及 SPC 预检。ModifyProcessObject 和 UpdateEventChecklist 缺少可验证的修改明细或保存契约。AutoHold、RemoteReceive、V4_ChangeAttribute 分别属于系统触发、跨站从属和已弃用服务。未对这些服务构造通用写入或自动重放。

## 验证

对照本地 Designer 和原始 Swagger 的 SHA-256。测试夹具只保留必要字段。现场联调仅查询 Swagger 和固定候选，未提交根事务、授权、签名、冲销、跨站或生产修改。对照现场响应验证了 Container、MfgOrder 两种名称列、ActivityTxn 上下文及大于 100 条的容器结果。空候选仅代表本次查询未返回可选行。

43 条新增候选路径使用哈希核对过的契约和现场只读候选响应完成联调。另 8 条验证了专用工具分派，未使用实际审批、角色或事件实例逐条复验。后续串联现场 Swagger 与候选查询时，多次读取 Swagger 超时，未完成全部端到端复测。
