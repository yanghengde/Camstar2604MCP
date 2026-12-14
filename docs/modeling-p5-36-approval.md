# P5-36 单次审批请求与虚拟机交接

[50 条路径](modeling-p5-36-routes.csv)按 HTTP 方法、实体、是否带键和事件类型区分。部署管理员负责审核具体请求。MCP 只能按审批摘要选择本地文件，不能传 URL、路径、任意请求体或参数覆盖。未部署审批文件时不写入。原有子类工具和常规受限策略保持独立。

## 调用约定

1. 用 get_catalog_contract 传 entity、operation、approved_request="describe"。普通操作为 create、update、delete。原生操作加 maintenance=true，使用 update、perform_event 或 advanced_event。无键集合事件传 keyed=false。返回 contract 为现场操作及组件模型的 SHA-256，仅标识版本。
2. 管理员审核并部署下述文件。用同一契约入口把 describe 换成文件摘要。只有预查通过才返回 write_enabled=true。此时尚未提交。外部 MCP 客户端也应展示审批内容并确认，不应依赖工具名推断风险。
3. 下表所有提交均传 entity 和 approved_request 摘要。所有额外值必须与审批一致。不要传 typed_base、native_scope、concrete_entity、连接别名或第二事件。

| 工具 | 参数 |
| --- | --- |
| create_catalog_item | fields 仅含 name，版本对象增加 revision |
| update_catalog_item、update_catalog_maintenance | instance_id、expected_name、fields={}，需要时加 expected_revision |
| delete_catalog_item | instance_id、expected_name，版本对象加 expected_revision |
| perform_catalog_maintenance_event | event_name="Load"、expected_name，带键时传 instance_id，版本对象加 expected_revision，高级事件设 advanced=true |

## 部署端文件格式

仅受信任管理员可部署。使用受保护的绝对目录 CAMSTAR_APPROVED_REQUEST_DIR，服务进程需能读文件并独占创建使用记录。隔离审批文件写权限与客户端。摘要用于绑定内容，文件夹权限决定谁能批准。禁止把含凭据的 JSON 放入仓库、日志、对话或共享目录。凭据必须由部署端保密存放。多实例使用同一支持独占创建的持久目录。

文件为 UTF-8 JSON，只有以下键。摘要统一使用 tools.catalog_approved.digest(value)，按键排序，无空格，保留 Unicode，编码为 UTF-8 后取 SHA-256 小写十六进制。文件名为整个对象的摘要加 .json。可在隔离的部署端离线计算，禁止向 MCP 传文件路径。

| 键 | 含义 |
| --- | --- |
| ticket、evidence | 唯一审批单号、已核实业务效果和恢复方案的证据编号 |
| expires、nonce | Unix 整数秒，有效期剩余不超过 24 小时。nonce 为独立生成的 32 字节随机值的 64 位小写十六进制表示 |
| base_url、username | 当前 Modeling HTTPS 根地址，末尾无斜杠，以及实际接口登录名 |
| route、contract | CSV 的归一化操作全文，保留 {key}。contract 取 describe 返回值 |
| name、key、revision | 预期名称、原始 16 位十六进制实例 ID、版本。无键或非版本填 JSON null |
| body | 管理员逐字段审核的精确 JSON，删除为 null。仅允许当前 Swagger 支持的字段 |
| observer、projection | 可按 Name 和适用的 Revision 精确过滤的集合名，及非空的 OData 字段名数组。必须包含证明操作效果的业务字段，禁止敏感字段 |
| before、after | 前后预期数据数组的摘要。只允许零行或一行。不可使用不确定的自动生成时间或无关字段代替业务效果 |

回读自动加入 Name、InstanceID，有版本时加入 Revision。普通更新与删除加入 IsFrozen、InstanceLocked，版本对象再加 IsRevOfRcd。会话标签单独绑定当前员工。普通新增前为空数组，新增后检查实际 ID 格式但不将新 ID 纳入摘要。删除后为空数组并检查原 URL 返回 404。Load 前后必须一致，还要求回执回显目标。其他写入前后必须不同。仅确认列出的投影，不证明不存在其他副作用。

提交前重复检查观察结果和审批内容，按单号独占创建 .used 文件。出现 unknown 时保留使用记录，按单号核实服务端事务，禁止自动重发。此机制不提供跨系统事务锁。若无法独立核实对象、权限、引用、级联或回退范围，请勿签发审批。

## 可转交虚拟机 ChatGPT 的只读任务

请在当前授权内只查本机 Designer、部署帮助和历史日志，不发送写入或 Load，不修改账号、权限、证书、配置和业务数据。用脱敏样本按原始路径记录服务版本、实际目标绑定、可独立读取的集合及字段、事务归属、影响范围和恢复方案。缺少证据标记未核实。不要返回凭据、权限明细或审批文件。

- 14 条 POST 和 3 条普通 PUT 参照 [P5-35](modeling-p5-35-vm-handoff.md)。重点核对实际基类能否创建具体类型。SetSessionFilterTags 的 name 同时必填和只读，本实现仅发送 filterTagsSession，需核对服务端是否接受以及后续会话能否看到效果。
- 11 条删除按 [P5-34](modeling-p5-34-vm-handoff.md) 逐项核对保留策略、反向引用和级联边界。审批适配器不自动枚举全部依赖。
- 14 条事件仅考虑 Load。核实四个 V4 服务的无键主体来源、带键关联和回执字段。ProcessTimerMaint 需关联请求与原版本，不能凭时间相近判断成功。
- 8 条原生 PUT 核实 V4 权限差异、RolePermissionsMaint 分类和读取授权、WIPMsgMaint 父对象、ProcessTimerMaint 版本、SetSessionFilterTagMaint 当前员工。无法按 ID 和名称回读的对象不得签发。详见 [P5-33](modeling-p5-33-routes.csv)。
