# P6-10 质量事件扩展与缺陷处置

[Swagger 契约摘录](shopfloor-p6-10-contract.json) · [覆盖评审](shopfloor-swagger-review.md)

## 范围与入口

对已提交、活动、未冻结的 Category 1 基础 Event，先调用 get_quality_event_extension_context，再使用 prepare_quality_event_extension。两个工具都要求 event_name、organization_name、action，可传 event_instance_id 核对身份。准备时另填 comments。原事件必须已有标准 EventData，且当前员工是原责任人并具有对应角色和组织授权。

| action | 原生服务 | 准备参数及效果 |
| --- | --- | --- |
| failure | UpdateEventFailures | code_name 指定失效模式，description 描述首条失效 |
| cause | UpdateEventFailureCauses | parent_id 指向唯一原失效，code_name 指定原因，is_root_cause 明确是否根因 |
| action | UpdateEventFailureActions | code_name 指定措施类型，登记首条事件级措施，不设置完成日期或代他人完成 |
| lot | UpdateEventLots | lot_name、qty、defective_qty 登记全检外部批次，抽样量等于批量，不绑定或冻结容器 |
| disposition | UpdateEventDispositions | parent_id 指向唯一外部批次，code_name 指定处置，qty 等于全部待处置量。仅限待处置量等于不良数且没有已有处置的情形 |
| cross_reference | UpdateEventCrossRefs | related_event_name 和 related_event_id 指定同组织的另一已提交活动事件 |

数量限正整数。原因与处置的 parent_id 从上下文工具取得，不能使用临时视图行 ID。四种 code_name 分别查询 FailureModes、NCRCauseCodes、FailureActionTypes、Dispositions。原因字段在 Swagger 中仅声明 NamedObjectRef，现场仍须确认实际原因目录及候选范围。

## 防止覆盖已有清单

每次只向空目标清单添加一条记录。已有目标记录、额外父记录、未知父字段、分页、关联表不一致或原值变化均停止准备。原因和处置会保留唯一父明细的业务字段。事件级措施只允许没有失效明细的事件。各入口沿用原有复杂关联限制，已有日志、无关批次、失效、动作、审批、法规报告、NCR、检查表、自定义资料或流程可能阻止保存。六项能力不能串成任意多明细的连续编辑流程。

准备阶段使用服务各自的 PerformEvent 固定 Load，不调用普通事务做假预览。复核原始 ID、数据版本、禁用事务、组织签名策略、原生 Edit 权限、当前员工及授权。签名要求不为空则停止。

## 执行与审计

展示 request_preview、before 和 server_context，确认后用 plan_id 和 plan_digest 调用 execute_quality_transaction。执行前复读并绑定同一已核实会话。单次提交后保留 unknown，禁止按新计划或替代服务重发。

用 inspect_quality_transaction 读取原 ID 下的 current_rows、matching_ids 和 history_candidates。即使当前值吻合，也要核对原生最终事务、唯一标记和冲销状态，再按原质量流程使用 review_quality_transaction 人工审计。不会自动宣告成功或解锁。

## 保留缺口与验证

- UpdateEventDetails 根模型缺少独立事件明细字段。文字和已有扩展资料分别沿用 prepare_quality_event_update 和 prepare_quality_event_data_update。
- UpdateEventChecklist 缺少 executeChecklist，仅保留 get_quality_event_closure_context 的固定 Load 和检查表明细读取。

通过未验证证书的匿名 GET 获取八份 Swagger，其 SHA256 均与覆盖快照一致。专项测试使用契约摘录及模拟现场数据。未执行现场 Load 或写入。上线前需验证每个 Load 的返回结构、原生角色、原因目录、处置数量口径、交叉引用方向、明细表字段及历史关联。

回归使用的 tests/fixtures/table-columns.json 和 tests/fixtures/capa-preview-echo.json 来自仓库提交 ff8c57a 的父版本，内容未改动。转派测试使用已有 ChangeOwner 契约。
