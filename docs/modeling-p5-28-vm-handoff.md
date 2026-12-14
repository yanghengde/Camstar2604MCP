# P5-28 虚拟机只读核查单

请在隔离 MES 虚拟机上查阅本机 Designer、已部署帮助、现有维护服务日志或历史成功请求。无需运行 MCP 项目。不要提交 POST、PUT、PATCH 或维护事件，不要创建样本、切换 ROR、修改权限或配置。

## 独立采集定义

现场 Swagger 的 DataCollectionDefEntity 要求 name、revision。name 字段标注的 CdoId 6340 对应 DataCollectionDefChanges。持久对象 DataCollectionDef 的 CDODefID 是 1790，数据库元数据标为非抽象。当前可见的 12 条记录均为派生类型。请核实以下事项。

- DataCollectionDef 能否独立创建，是否还要求参数定义、表单类型或其他默认配置。核查 DataCollectionDefMaint 实际维护类型和是否存在明确的基类限制。
- 直接 POST /api/DataCollectionDefs 时，首版请求 isRevOfRcd=true 是否可用。PUT /api/DataCollectionDefs/{key} 只带名称、版本和描述或备注时，是否保留已有配置。
- PATCH /api/DataCollectionDefs 指定新版本并传 isRevOfRcd=false 时是否复制当前版、保留源 ROR 和未传字段。请记录版本冲突及锁定时的错误码。
- 若发现现有独立样本，只返回样本数、是否有可用当前版及脱敏的结构证据，不要提供业务名称、实例 ID 或字段值。

## 其他限制

请核实 SetSessionFilterTags 对应的实际对象与会话作用域。Swagger 的 CdoId 8778 对应 SetSessionFilterTagChanges。name 在 Swagger 里同时必填和只读，需查明身份由何处注入。对于 SPCControl、Bill、ProcessList、MaintenanceReq 和 RevisionedObject，请查产品是否明确支持通过基类 URL 指定具体类型，依据须包含允许的字段、类型选择规则、实际持久化对象和回显方式。没有证据时保持未确认，不做试写。

按服务、HTTP 方法、证据来源、必填字段、回读字段、限制及待核实点汇总。不要返回凭据、完整请求、完整日志或个人信息。
