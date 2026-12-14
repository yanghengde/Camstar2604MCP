# P6-27 容器维护与文档附件

沿用现有生产、质量事务入口，注册数保持 432。三个主事务和一个受限 Load 事件已计入[覆盖审计](shopfloor-swagger-review.md)。主事务覆盖 172/249，剩余 77 项。三份 Swagger 与审计记录的 SHA-256 一致，[离线契约](shopfloor-p6-27-contract.json)用于测试。未向现场提交业务事务。

## 容器操作

通过 prepare_container_auxiliary_action 传入原容器名、实例 ID 和下表参数。核对计划后用 execute_production_station_transition 单次提交，再用 verify_production_transaction 对账。两项均先以 execute=false 预检。

| 动作和接口 | 参数与业务范围 | 核对证据 |
| --- | --- | --- |
| update_comments · POST /api/ContainerMaint | expected_value 填原备注，无备注填空串。new_value 填不同的新备注，单行最多 255 字。仅活动、独立、未进站且未挂起的普通容器，ChildProcessingMode=0 | 原始版本、主事务标记、ContainerMaintHistory 与 ContainerMaintHistDetail 的前后备注、当前备注、数量、单位与工艺位置 |
| attach_xshare · POST /api/XShareAttachDocument | document_name、document_revision 和 xshare_urn。仅挂接 MES 已存在的活动固定版本。协作空间和目录元数据从 Document 读取，禁止同名重复挂接 | 版本、URN、空间及容器 GUID、附件变更前后集合与 AttachDocumentHistory。仅证明 MES 挂接，无法证明外部文件可访问 |

普通文档继续使用 attach_document 或 detach_document。XShare 不上传文件、不创建外部共享、不改变访问权限。结果不明时禁止改用其他入口重发。

## 质量活动附件

1. 用 get_quality_process_object_context 的 update_attachment 读取 attachments。仅支持阶段 45、由当前事件责任人处理的普通活动。最多 20 个已有附件。
2. 用 prepare_quality_process_object 的同名动作传活动身份、原阶段、操作说明、attachment_id、expected_description 和 new_description。无原说明传空串。DocAttachmentsTxn/PerformEvent 只调用 Load，核对系统推导的附件所有者、登录员工及签名要求。
3. 确认后 execute_quality_transaction 单次 POST /api/DocAttachmentsTxn。动作码 3 对应 Update，绑定原名称、版本和内容 ID，仅修改说明。未开放文件上传、下载、删除和替换。
4. inspect_quality_transaction 按活动和事务标记查询历史候选。人工核实 DocAttachmentsHistoryDetails 中的动作、名称、版本、内容 ID 和新说明。未自动判定成功，不允许重发。

## 验收

离线运行 `python -m pytest -q tests/test_shopfloor_p6_27.py`。现场需使用测试容器、已登记的 XShare 文档和在办质量活动，分别核对前后历史、固定版本挂接和附件内容不变。若站点不支持既有文档模式或 Load 缺少归属证明，保留拒绝结果并记录原生响应。
