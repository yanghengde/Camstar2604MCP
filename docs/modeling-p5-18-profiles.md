# P5-18 特殊定义配置

## 调用约定

这 10 条操作要求服务端事先配置 `CAMSTAR_SPECIAL_PROFILE_<别名>`，别名由 1 至 64 位大写字母、数字和下划线组成。配置为单个 JSON 对象。仅把已审阅、隔离环境允许操作的目标配置给运行 MCP 的服务进程。不要把真实配置、域、内部地址或实例 ID 发到聊天或提交到仓库。请求使用验证证书的 Modeling HTTPS 客户端，私有 CA 可用 `CAMSTAR_CONNECTION_CA_FILE` 指定。

创建配置包含 entity、name 和 settings，图像另需 revision。修改配置仅包含 entity、name 和 instance_id，以另一别名绑定已有实例。修改接口只接受 description、notes 中的至少一项。创建接口的 fields 必须提供 name，图像还需 revision，均可选 description、notes。不能通过基类、copy_from、password_secret、connection_profile 或内联业务配置绕过绑定。

## 创建配置中 settings 的精确字段

| 实体 | 配置及限制 |
|---|---|
| ExternalPermissions | srcApplication、srcModule、srcLevel 为非空文本。创建时固定 required=false，不设为系统必需对象，不编辑角色。 |
| V4_SystemSecurityGroups | domainName、fullName 为非空文本。只提交组定义，不设置员工、成员或角色。域关联的实际权限影响需管理员确认。 |
| ModelingESigReqs | createRequirement、updateRequirement、deleteRequirement、freezeRequirement 必须全部提供，每项为现有 ESigRequirements 的引用。回读核对直接和解析后的要求，ClearInherit 必须为 false。工具不代替签名或审批。 |
| OperatorLogs | resource 引用已有 Resources，logEntryTypeGroup 引用已有 LogEntryTypeGroups。仅创建关联资源的日志定义，LogObjectType=0，不创建生产操作历史。 |
| SummaryTableDefs | sourceSchema、sourceTable、columns、targetSchema、targetTableName。仅生成单表列投影，列名数组 1 至 64 项，不重复。标识符限 ASCII 字母、数字、下划线，不能数字开头。目标表名须不同于来源。不接收 SQL，不主动执行或刷新。禁用定义仍可能在 MES 产生建表等副作用，须先核实部署行为。 |
| isImages | identifier 为外部 HTTPS 引用，不含用户信息、查询串或片段。仅支持新名称的首个现行版本。AuthenticationType=20、Status=1，不上传、不附加、不下载文件。工具仅验证引用字段，后台行为和文件内容未验证。 |

引用格式为 `{"name":"示例名称","instanceId":"1111111111111111"}`。必须同时满足名称查询及按 ID 读取身份一致。环境变量中的字段名区分大小写，未列出的字段会阻断提交。

## 只读预查示例

假设服务进程中 `CAMSTAR_SPECIAL_PROFILE_DEMO_IMAGE` 的值为以下示例。域名仅作说明。

```json
{"entity":"isImages","name":"P518-DEMO","revision":"A","settings":{"identifier":"https://example.invalid/demo.png"}}
```

调用 `get_catalog_contract`，传入以下参数。

```json
{
  "entity":"isImages",
  "operation":"create",
  "preflight":{
    "special_profile":"DEMO_IMAGE",
    "fields":{"name":"P518-DEMO","revision":"A","description":"示例"}
  }
}
```

修改时使用单独的配置，例如 `{"entity":"ExternalPermissions","name":"P518-DEMO","instance_id":"1111111111111111"}`。对应预查如下。

```json
{
  "entity":"ExternalPermissions",
  "operation":"update",
  "preflight":{
    "special_profile":"DEMO_PERMISSION_UPDATE",
    "instance_id":"1111111111111111",
    "expected_name":"P518-DEMO",
    "fields":{"notes":"示例"}
  }
}
```

实际调用 create_catalog_item 或 update_catalog_item 时，保留 entity，将 preflight 内部各项提升为同层参数，去掉 operation 和 preflight。预查不提交，写入工具会重新检查。配置别名只是目标约束，不能替代权限审批。如需操作，请按部署的业务审批要求审核别名绑定内容及实际影响。

## 异常处理

- not_submitted 表示尚未提交。按 stage 核对契约、别名和目标、TLS、引用、保护状态及稳定性。
- unknown 表示已进入提交阶段，回执或结果不能确认。只读复查原目标与审计信息，不自动重发或切换路径。
- acknowledged 表示回执和指定字段核对通过。不能由此推断域、角色、电子签名运行效果、SQL 运行结果或文件内容已验证。
