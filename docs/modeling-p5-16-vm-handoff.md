# P5-16 连接配置部署与虚拟机只读核查

## 给虚拟机 ChatGPT 的任务

当前仅需核查，无已确认的虚拟机故障。不要保存配置、创建记录、变更证书或授权、发送消息、重启服务或测试对外连通性。若本机只有 MES，配置别名应留在运行 MCP 的机器上。

1. 在已授权的 Portal 或 Designer 确认 FTPTransports、SMTPTransports、MSMQTransports、WebServiceTransports、SignalRConfigurations、AIServers、TargetSystems 是否有隔离样本，是否允许读取 Name、InstanceID、InstanceLocked、IsFrozen、Description、Notes 和下表列出的非密码字段。无需打开或导出密码字段。
2. 查阅部署说明或已有维护记录，核对每种传输的 transportType 取值规则、URL 格式、服务端是否规范化大小写及端口。重点确认 WebService 是否接受完整 HTTPS 地址，SMTP 是否分开保存 URL 与 Port，MSMQ 是否使用 Direct 格式，以及 AIServers 是否还要求数据库参数。
3. 如有已授权的历史记录，核实省略 password 的 PUT 是否保留已有口令、PUT 是否保留未提交的其他设置。只返回判断依据和结论，不返回请求体。若资料不足请写未知。
4. 仅当本机运行 MCP 时，检查服务进程是否有对应配置来源及受信任的 Modeling HTTPS 证书链。不要打印环境变量、证书内容、内部地址、账号、对象名、ID 或口令。不要关闭证书校验。

请按实体返回样本是否可见、字段是否存在、地址格式类型、保护状态、历史行为证据、未知项。无样本时不创建。

## MCP 运行端配置说明

以下是部署参考，不是本次授权的变更。管理员应在运行 MCP 的服务进程中提供配置。别名限 1 至 64 位大写字母、数字及下划线。不得将真实配置或口令提交到仓库、聊天或 MCP 参数中。

- `CAMSTAR_CONNECTION_PROFILE_<别名>` 为单个 JSON 对象。创建配置只含 entity、name、settings、use_password。修改配置还必须有匹配目标的 instance_id。工具按字段精确匹配，不允许混用。
- `CAMSTAR_CONNECTION_PASSWORD_<别名>` 仅在 use_password 为 true 时读取。MSMQ 与 WebService 必须为 true，SignalR 必须为 false。其他类型可选。false 表示不提交 password，不承诺服务器保留已有口令。未确认部署行为前，不在已有重要对象上试验。
- `CAMSTAR_BASE_URL` 必须是 Modeling HTTPS 根地址。支持系统信任链，私有 CA 可由 `CAMSTAR_CONNECTION_CA_FILE` 指定 PEM 文件。连接预查及保存客户端不使用环境代理、不跟随重定向。
- 以下 settings 每行字段均须明确配置，拼写区分大小写。范围比部分 Swagger 的最小必填项更窄，以便绑定目标。不要填入任意默认值。transportType 由部署方核实，工具不自行推断。

| entity | settings 字段 | 约束 |
|---|---|---|
| FTPTransports | transportType、url、userName | 主机名或 IPv4，可附 :端口 |
| SMTPTransports | transportType、url、userName、port、useSSL | 主机名或 IPv4，端口独立，useSSL 必须为 true |
| MSMQTransports | transportType、url、userName | FormatName:Direct=OS: 或 TCP: 格式，支持普通队列和 private$ |
| WebServiceTransports | transportType、url、userName | HTTPS，禁止内嵌凭据、查询串和片段 |
| SignalRConfigurations | serverURL、hubName、enableLog | HTTPS，日志开关为布尔值 |
| AIServers、TargetSystems | ipAddress、port、userName、camstarVersion、mdbVersion | IP 地址和整数端口，不配置数据库连接 |

创建配置示例使用保留域名，不可用于实际投递。假设变量名为 `CAMSTAR_CONNECTION_PROFILE_DEMO_SIGNAL`。

```json
{
  "entity": "SignalRConfigurations",
  "name": "P516-DEMO",
  "settings": {
    "serverURL": "https://signal.example.invalid/hub",
    "hubName": "DemoHub",
    "enableLog": false
  },
  "use_password": false
}
```

仅预查时使用 `get_catalog_contract`，参数如下。

```json
{
  "entity": "SignalRConfigurations",
  "operation": "create",
  "preflight": {
    "connection_profile": "DEMO_SIGNAL",
    "fields": {"name": "P516-DEMO", "description": "隔离配置"}
  }
}
```

修改预查使用 operation=update，preflight 内提供 connection_profile、instance_id、expected_name 和 fields。fields 可为空字典或仅传 description、notes。修改配置须单独绑定原实例 ID。修改前比对原地址、账号、传输类型、端口或 Hub，不能改绑。别名代表一次完整配置意图，即使 fields 为空，仍会提交 settings，且 use_password 为 true 时会提交口令。

## 结果判断

- contract 表示契约变化。profile 表示别名、目标绑定、字段、格式或密码来源需要核对。tls、identity 分别检查 HTTPS 客户端配置以及名称查询与证书握手。target、binding、stability 分别检查详情和锁定、原配置一致性、二次读取稳定性。
- submission、readback 出现 unknown 时，保留结果并仅按原目标查证。不要重发、切换键或使用其他工具重试。
- acknowledged 只表示收到回执且核对了非密码字段。工具不读取密码，不验证实际投递、外部服务或密码是否可用。
