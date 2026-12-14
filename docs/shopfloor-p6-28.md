# P6-28 主事务分级与质量事件标签

[77 项分级表](shopfloor-p6-28-priorities.csv)固定使用 P6-27 结束时的缺口。当前进度见[剩余 75 项](shopfloor-primary-gaps.csv)和[审计总表](shopfloor-swagger-review.md)。本轮新增两条主事务调用链，覆盖 174/249，工具总数保持 432。

## 分级依据

按名称对照 P6-21 的 Swagger 根必填字段、已有 MCP 入口和当前缺口，逐项复查标准 Base_InSite.mdb 的 CDO ID、父类与 IsAbstract。优先级由业务独立性、现有预检和回执能否复用、外部副作用共同决定。抽象及待辨明仍算入缺口，避免高估覆盖率。

| 分类 | 数量 | 处理建议 |
| --- | ---: | --- |
| 本轮已接入 | 2 | 质量事件首印、补印 |
| P1 | 3 | 先做 PrintNCRLabel 和 ReprintNCRLabel，再核对 PrintPELabel 的生产事件与关联容器 |
| P2 | 4 | PrintPELabels 需逐项回执，HoldManagementTxn 需排除已有挂起能力，RouteApproval 和 CancelApproval 需核对权限及通知 |
| P3 | 17 | 部署、导入导出、跨站、冲销、SPC、外发与权限变更，先确认各自的外部结果和恢复条件 |
| 契约受限 | 2 | UpdateEventChecklist 缺少 executeChecklist，ModifyProcessObject 的修改明细只有引用，均保留只读检查 |
| 待辨明 | 22 | 框架、内部服务、HPE 变体、弃用或潜在重复，先验证独立效果 |
| 抽象 | 27 | 通过具体子类评估，现场扩展需重新核对 |

## 质量事件标签

复用 prepare_quality_lifecycle_action。提供事件名称、实例 ID、组织、操作说明 comments、模板 label_definition、固定版本 label_revision 和打印队列 print_queue。

- print_label 调用 POST /api/PrintQualityObjectLabel。仅允许没有标签历史的活动基础事件首印一张。
- reprint_label 调用 POST /api/ReprintQualityObjectLabel。另传原 label_history_id，并在 comments 说明原因。仅允许唯一未冲销的单张首印历史，原事件、模板、版本和队列须一致。由原历史解析模板，客户端不填只读模板字段。

核对责任人、角色、禁用事务、签名、队列状态和模板，拒绝输出到文件。使用绑定会话的 execute=false 预检，确认后 execute_quality_transaction 重建并复核计划，单次发送。inspect_quality_transaction 按事件、标记和主历史查 LabelHistorySummary。MES 留痕无法证明实际出纸，未知时禁止再次提交或切换通用补印工具。

## 契约差异与验收

[离线契约](shopfloor-p6-28-contract.json)保留部署 Swagger 原始 readOnly 标记。LabelCount 在 EDM 为 Edm.Int32、Flags=None，标准 Designer 的 AllowClientToUpdate 为真。仅对首印 8174/19403 和补印 7311/10960 的已知字段允许请求单张，其他字段继续严格校验。原生回显不匹配时拒绝。补印模板的 EDM 标记为 ReadOnly。

已核对两份 Swagger 哈希和部署 EDM，未向现场发送业务预检或实际打印。离线测试见 tests/test_shopfloor_p6_28.py。现场验收时使用测试队列，分别核对首印、补印的事件归属、实际张数、模板版本、历史及队列回执。
