# P6-30 生产事件批量标签与工单、产品挂起

新增两个 MCP 准备工具，注册总数 434。Shopfloor 主事务覆盖 179/249（71.89%），[剩余 70 项](shopfloor-primary-gaps.csv)。两项均使用原生非执行预检、绑定认证会话、确认前重建和单次提交。覆盖口径见[审计](shopfloor-swagger-review.md)。

## 批量生产事件标签

prepare_production_event_labels 接收 organization_name、label_definition、label_revision、print_queue、comments 和 events。每行包含 event_name、event_id 与 container_instance_id。一次 POST /api/PrintPELabels，每个事件一张。单项使用 prepare_quality_lifecycle_action 的 print_production_label。

- 单批限制 2 至 8 行，同一组织、责任人、角色和队列，固定模板版本。事件名、事件 ID、关联容器均不得重复。
- 每行核对已分流的活动类别 3 事件、创建历史及唯一关联容器。验证单项和批量禁用事务、签名配置和既有标签历史。计划为全部事件和容器声明冲突资源。
- inspect_quality_transaction 逐项查询原标记、事件、容器、队列、模板及数量。子事务未保留父标记时不能自动归因。部分缺失时检查各行 unique_match 和实际队列，不得切换单项工具重发。
- 通用 ReprintLabel 以 labelHistorySummary 为必填引用，未提供生产事件和容器的显式绑定。未证实其适用范围，不将其计作生产事件补印。

## 单工单或固定产品版本挂起

prepare_object_hold 使用 POST /api/HoldManagementTxn。action 取 hold 或 release，传 object_name、object_id、reason_name 和 comments。target=mfg_order 时不传 revision，target=product 时必须指定明确 revision。分别解析 HoldReasons 和 ReleaseReasons。容器挂起继续使用原入口。

- 按 Designer 的 HoldAction 1/2 和 OnHoldObjectType 2/3 构造请求。仅支持未冻结的普通工单或生效产品版本，拒绝外部控制、已完工工单和重复操作。核对 HoldStatus 的父对象、版本、原原因及时间。新对象可无挂起记录，要求父对象无状态引用且反查为空。
- 影响范围可能涵盖关联生产处理。确认前核对原状态、目标版本、原因和说明。回读分别报告 state_matches 与 unique_detail_match，不以 HTTP 成功自动认定业务完成。
- 本地数据库字段清单未收录挂起状态与历史表，查询依据标准 Base_InSite.mdb 的 DBTableDefinition、DBColumns、CDOFields。部署前需核对现场 HoldStatus、HoldManagementTxnHistory、HoldManagementTxnHistDtl 和父对象 HoldStatusId。读取失败不生成可执行计划。

## 执行与验收

两项均由 execute_quality_transaction 接收 plan_id 和 plan_digest，未知结果用 inspect_quality_transaction 取证，禁止重放。已比对部署 Swagger 哈希，保留[离线契约](shopfloor-p6-30-contract.json)。本轮未发送现场业务预检、打印或挂起事务。使用测试队列验证实际张数和部分出纸，使用隔离的工单及产品版本验证挂起、解除及生产处理影响。
