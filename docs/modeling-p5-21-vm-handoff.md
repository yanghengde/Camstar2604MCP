# P5-21 交给虚拟机 ChatGPT 的 HTTPS 核查任务

请先按以下范围只读核实，给出修复方案和回退步骤。不要安装证书、修改 IIS 绑定、切换身份、改变系统信任库、重启服务、提交维护事件或测试 PUT。不要发送私钥、PFX、口令、令牌、内网地址、真实对象 ID 或原始日志。

## 现场现象

2026-12-14，原 MCP 工作区使用项目的受信任 HTTPS 客户端读取 `GET /Modeling/swagger/FactoryMaint/swagger.json`，TLS 握手报 `CERTIFICATE_VERIFY_FAILED`，错误含 self-signed。该进程未配置 `CAMSTAR_CONNECTION_CA_FILE`。此前普通客户端可读取 Swagger，但其读取成功不能证明证书受信任。未在 MES 触发 New、Load、PUT 或变更包操作。证书验证失败可能发生在进入 IIS 请求处理之前。

## 虚拟机端

1. 先确认目标还是承载 Modeling 的主机。只读查看 IIS 的实际站点与 HTTPS 443 绑定，核对主机名、SNI、证书存储区、是否存在多个绑定以及 HTTP.sys 使用的证书是否一致。此前记录为 Default Web Site，需以当前部署为准。
2. 在本机证书管理器核实服务端证书有效期、颁发者、SAN、服务器身份验证用途和链状态。区分自签名叶证书、不受信任的私有根、链中缺少中间证书、访问名不匹配与证书过期。若不知道 MCP 实际使用的访问名，匹配结果请标为未知。
3. 如由企业 CA 签发，请确认可从哪里取得管理员认可的公开 CA 证书链及核验其 SHA-256 指纹的独立渠道。若是自签名叶证书，请给出换用受信任证书的可行方案、影响范围和恢复原绑定的方法。不要直接信任从网络获取的未知证书。
4. 若有历史成功请求样本，可另核实 FactoryMaint 和 isImageMaint 下 PUT 与 Load 所用键格式，是否回显 ObjectToChange、维护备注如何审计，以及仅描述或备注修改是否保留其他字段。无需制造新请求。

请按“绑定一致性、链状态、SAN 匹配、有效期、可信公开证书获取途径、建议改动、回退、未知项”返回脱敏结果。若 MCP 不在本机运行，以下内容仅供部署人员参考。

## MCP 运行端

- 工程位置为 `D:\Deepseek\camstar\CamstarModelingMCP`。确认 MCP 实际进程使用的 Modeling HTTPS 地址与证书 SAN 匹配。项目使用系统信任或 `CAMSTAR_CONNECTION_CA_FILE` 指向的 PEM 信任文件，不使用环境代理，不跟随重定向。
- 经管理员核实证书来源且获批准后，由 MCP 部署端配置受信任的公开 CA 链，必要时重新加载 MCP 进程配置。保存原设置用于回退。不要关闭证书检查，不需要把业务口令或证书私钥放入项目。
- 原工作区复验只调用 `get_catalog_contract`，参数如下。该预查只获取契约并在本地组装请求，不调用实际事件。期望 preflight.status 为 checks_passed，submission_state 为 not_submitted。若仍为 tls，继续排查证书链和名称匹配，不转用其他客户端提交。

```json
{
  "entity": "Factories",
  "operation": "perform_event",
  "maintenance": true,
  "keyed": false,
  "preflight": {"event_name": "New"}
}
```
