# P5-33 虚拟机只读核查任务

请在部署 Opcenter Modeling 和 Query 的虚拟机上只读核实下列事项。不要修改 IIS 绑定、证书、信任库、角色或配置，不要重启或回收服务，不要调用维护事件、PUT、保存、变更包或权限操作。虚拟机不需要原 MCP 项目。

## 优先核查 HTTPS

原工作区普通 GET 成功，但 SetSessionFilterTagMaint 的可信通道预查返回 stage=tls、error_code=certificate_verify_failed、submission_state=not_submitted。尚未确定具体原因。

1. 在 IIS 的 HTTPS 绑定中分别确认 Modeling 和 Query 所用站点、端口、SNI 主机名、当前绑定证书是否一致。核实两个应用是否共用一个 TLS 终结点。
2. 从绑定证书的公开属性核实有效期、服务器身份验证用途、签发者、证书链状态及 SAN 的 DNS/IP 类型。特别确认按 IP 和按 DNS 访问时是否分别匹配。若经反向代理，请区分代理与 IIS 实际对外提供的证书。
3. 判断是否存在自签名、缺少中间证书、证书过期或名称不匹配。若需要提供 CA，请仅给出可由管理员核实的公有证书来源、SHA256 指纹核对方法和完整链顺序，不导出私钥、不发 PFX、不调整客户端验证。
4. 将需要处理的位置区分为虚拟机服务端和原 MCP 客户端。原项目使用 CAMSTAR_CONNECTION_CA_FILE 显式配置 CA，虚拟机本机信任成功不能证明原客户端已信任。不要关闭证书验证。若需要变更，请列出现值、建议值、影响范围与回退方法，等待批准。

## 现场证据及待核实事项

- WIPMsgDefMgr 现场有 339 行。按具体父类型、双向关联、无冻结或锁、WIPMsgEntityId 和 WIPMsgType 为空筛选，工序 48、工厂 2、设备 14、容器层级 11。请从既有记录核实 WIPMsgMaint 的键是否为管理记录 ID、objectWithWIPMsg 是否为父对象，管理级 Load 是否会填充默认类型。核实 PUT 需要的消息明细键、消息类型及变更包归属。禁止读取消息正文、密码或通知目标。
- Employees 与 SetSessionFilterTags 按原连接登录名查询得到相同 ID。请确认 SetSessionFilterTagMaint 的 Load 是否绑定员工实例、是否影响会话，PUT 修改是否持久化、如何核对原值和恢复。无需提供实际账号、标签或会话值。
- 四个 V4 安全服务仍有 16 条受限路径。请从现有文档或历史日志核实带键事件的键来源及主体绑定、普通无键 PerformEvent 的主体参数、权限 PUT 的变更范围、回读及回退。不要推断员工 ID 等于安全服务实例键。
- ProcessTimerMaint 的两条带键事件及 PUT 仍需历史 HTTP 请求与事务关联，范围为北京时间 2026-12-13 19:13:40–19:14:10。没有新增跟踪请直接标为未确认，不重新测试。
- RolePermissionsMaint PUT 需核实权限分类与目标的只读回查方式，历史 Load 曾返回 13369354。不要扩权。

请按服务提供版本、证据来源、时间和时区、已确认结论、缺失证据。仅返回脱敏字段结构，不提供原始业务数据、账号、令牌或密钥。
