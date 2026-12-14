# P5-23 给虚拟机 ChatGPT 的只读核查任务

请只读核查本机部署资料、Designer 元数据和已有日志。不要触发 Load、New、PUT、Execute、关联或移除变更包，不要改权限、证书或 IIS 配置，不要重启。无需登录其他身份或寻找原 MCP 仓库。

## 证书

2026-12-14 原 MCP 连接可读取普通 Swagger 与 EDM，但受信任通道对 BillMaint 实例 Load 和 MaintenanceReqMaint PUT 的预查均返回 certificate_verify_failed。两次均停在获取契约时，没有业务事务要定位。请按 [P5-21 证书任务](modeling-p5-21-vm-handoff.md) 复核 IIS 443 绑定、SAN、证书链、受信任证书来源。如果已有结果，直接注明。MCP 进程的 CA 配置由原工作区核实，不要禁用 TLS 校验。

## 基类请求的历史证据

本轮将服务路径保留为基类，按具体集合校验身份。以下均为客户端侧约束，尚未证明服务器实际接受。请优先核查已有成功记录，未知就写未知，不发请求补样本。

| 基类 | 具体类型示例 | 关注问题 |
|---|---|---|
| BillMaint | BOM、ERPBOM、ResourceBOM | 实例 Load 的 URL 键是否为具体版本 ID，引用中是否包含 cdoTypeName、name、instanceId、revision、useROR=false |
| MaintenanceReqMaint、DataTransportMaint | DateReq、FTPTransport | 子类有读取权限时，基类 Load 是否仍需独立的服务权限。区分原 P5-4 的详情读取拒绝和本轮预查。禁止扩大授权 |
| UserCodeMaint、NamedDataObjectMaint | Owner、Customer | 普通 PerformEvent 的 data 与高级 AdvancedPerformEvent 的 beforeEventData 是否均支持 objectToChange.cdoTypeName，类型名是否为区分大小写的具体 CDO 名 |
| Maintenance | Customer、TaskList | BaseObjectRef 仅有 instanceId 和 cdoTypeName。检查是否足以定位、是否回显两项、版本对象是否会被解析到 ROR |
| 支持单包的基类 PUT | 以既有成功记录为准 | 是否允许仅传 comments、objectToChange 和 changePackageToAssign 或 changePackagesToRemove，是否还需 objectChanges，是否回显类型和目标。若有证据请核实 CPModelingInstance 的 ParentId、ObjectInstanceId 和 IsReference 含义 |

请返回脱敏的服务名、键格式、类型字段名与格式、是否有成功样本、回显一致性、权限和审计证据来源及未知项。不要回传原始请求、响应、日志、业务对象名、实例 ID、连接参数、账号、令牌或私钥。
