# P6-12 质量事务与事件维护

2026-12-14。5 份匿名 GET Swagger 的 SHA256 与审计清单一致，见[契约摘录](shopfloor-p6-12-contract.json)。本次下载关闭了证书验证，未携带业务凭据。未向现场发送业务请求。

## 原生候选

新增 get_quality_transaction_candidates。仅调用对应服务的 RequestSelectionValues，表达式固定。候选只输出名称与 ID。明细超过 100 行、分页、总数不符、标识重复或冲突时返回 complete=false。空候选仅表示本次响应没有行，不表示对象不存在。

| service | 查询字段 | 输入 | 业务边界 |
| --- | --- | --- | --- |
| QualityTxn | QualityObject | 无 | 未识别独立写入效果，继续按具体质量动作准备计划 |
| NCRTxn | NonconformanceReport | 原 NCR 的 object_name 和 object_id | 根模型要求报告引用。关闭、升级沿用 prepare_quality_ncr_closure 和 prepare_ncr_escalation |
| SamplingLotTxn | SamplingLot | 无 | 数量、频率维护用 prepare_sampling_lot_update，完工用 prepare_sampling_lot_completion |
| UpdateEventDetails | Classification | 原事件的 object_name 和 object_id | 仅查询分类，无法证明分类可以保存 |
| UpdateEventChecklist | QualityObject | 无 | 根模型缺少 executeChecklist，继续由 get_quality_event_closure_context 读取条目和响应 |

输入引用用于限定请求上下文，不构成对象身份验证。未开放任意表达式、事件名、原始请求体或通用写入。5 项主事务继续列入缺口清单。

## 草稿双重核验

调用 get_quality_event_update_context，指定 purpose=verify_pending_details、event_name、organization_name，建议绑定 event_instance_id。沿用待提交草稿权限、组织映射和前后快照校验。同一会话分别读取 UpdateEvent 与 UpdateEventDetails 固定 Load，核对原事件、组织和两级分类。可同时提供 classification_name 和 subclassification_name 做只读组合比较。拟选值不发送到 Load，不修改分类、不生成计划。原 classify_pending_draft 不增加请求。

## 隔离环境验收

1. 在受信连接中核对五种候选字段是否有原生选择器，验证上下文、行数、ID 列和权限过滤。Swagger 只声明表达式参数，未保证具体字段有候选。
2. 用已知草稿核对两次 Load 的实体和空分类回显。对比执行前后的 ChangeCount 与持久分类，确认无副作用。
3. 主事务写入须补齐具体动作、权限、签名、保存映射与历史证据。检查表还需公开嵌套执行明细，验证已有响应保持、保存和提交的区别。
