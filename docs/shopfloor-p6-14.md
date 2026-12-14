# P6-14 设备零件申请与维修备件管理

新增 get_resource_part_request 与 prepare_resource_part_request。两者均要求 resource_name 和 resource_instance_id。前者还要求 request_order_id，返回单行物料申请原始状态、版本、物料 ID、申请数和分配数。查询结果不授予执行权限。

## 准备计划

除新建外，提供 request_order_name 和 request_order_id。物料使用明确的 Products 名称 material_name 和固定版本 material_revision。quantity 为正整数。

| action | Shopfloor | 动作参数及含义 |
| --- | --- | --- |
| create | PartRequest | request_type 使用现场明确的整数码，不推断含义。指定 numbering_rule_name、物料版本及申请数量 |
| acknowledge | PartRequestAcknowledge | 确认原申请 |
| assign | PartRequestAssign | 指定原物料版本及首次分配数量，不超过申请数，不触发自动完结 |
| update | PartRequestUpdate | 指定原物料版本及变更后的申请总数 |
| cancel | PartRequestCancel | 在 comments 写明取消原因 |
| cancel_acknowledge | PartRequestCancelAcknowledge | 确认原取消申请 |

限独立设备、独立单行申请、未分配且未绑定实物零件。已完结、关联维修工单、冻结、已开启邮件通知或需原生签名时停止准备。未提供备件领用、实物替换、报废或完结动作。分配数量不代表实物出库。

## 执行与核实

1. 静态核对请求契约。固定 autoComplete=false、requireAcknowledgeEmail=false。使用 execute=false 核对回显，已有申请须满足 RequestStatusExpected 明确允许原状态。若站点没有提供状态清单则停止准备。复核原单与工厂邮件配置。
2. 展示设备、动作、申请号或编号规则、物料及数量、备注与计划标识。用户确认后用同一 plan_id 和 plan_digest 调用 execute_resource_change。提交前重建快照，与设备维修共用占用。仅尝试一次。
3. 使用 reconcile_resource_change 比对 HistoryMainline、A_PartTxnHistory、A_PartRequestOrder 和 A_PartRequestOrderMaterialPart。检查标记、设备、服务、冲销、集成事务、状态、申请总数和分配数。证据不足保留 unknown，不重发。已核实后返回申请单 ID 和名称，可再次查询。

## 现场验收

六份 Swagger 哈希与审计快照一致，见[请求契约摘录](shopfloor-p6-14-contract.json)。下载仅用匿名 GET，未验证站点证书。表字段对照本地 CamstarOntology 的 Database_Fields.csv，未访问业务数据库。测试使用模拟设备、申请与历史，尚未验证现场预览或写入。

在隔离环境先核对站点申请类型、产品的备件资格、编号规则回显、空分配数量表示、状态允许清单与实际通知策略。再分别确认六项动作的明细回显、版本变更、父子事务以及历史关联方式。若站点重建行 ID、未返回预检字段或历史关联有差异，按原单人工核对，不重复执行。

P6-13 原 11 项 P1 中剩余 ActivityStart、ActivityEndProcessing、ActivityComplete、RecordLogEntry 和 RenameContainers。历史分级快照保留原值。
