# P5-20 给虚拟机 ChatGPT 的只读核查任务

请仅用现有权限查询历史日志、管理员页面和产品帮助。不要修改员工、角色、权限、记录、变更包、日志级别或配置，不要重启服务。不要新发 PUT、POST 或 Load。MCP 项目侧会负责复验。

## 优先核实两组详情授权拒绝

北京时间 2026-12-14 08:46:57（UTC 00:46:57）原 MCP 连接能从集合读取实例 ID。以下详情 GET 分别使用两种投影，均返回 HTTP 400、MES 13369354 和 not authorized。未提交原生 PUT。

| 请求起始时间（北京时间） | GET 路径 | Swagger 候选服务 |
|---|---|---|
| 08:46:57.216、08:46:57.238 | /Modeling/api/BusinessProcessSpecs/{key} | BusinessProcessSpecMaint |
| 08:46:57.298、08:46:57.324 | /Modeling/api/BusinessProcessWorkflows/{key} | BusinessProcessWorkflowMaint |

两种 $select 依次为 InstanceID,Name,Revision 和 Name,InstanceID,IsFrozen,InstanceLocked,Description,IsRevOfRcd。

1. 请核对 IIS 日志 C:\inetpub\logs\LogFiles\W3SVC1\u_ex261214.log 和 Windows 应用事件（此前来源为 .NET Runtime，ID 1000）。允许少量时钟偏差。请说明实际被拒服务、动作、业务码、请求身份是否与 P5-4 的 API-U1/MES-E1 一致，以及请求号是否存在。仅时间相近请标为推断。
2. 只读核对两个服务的角色权限显示名、组织适用范围、继承及有效 Read 模式。若服务用别名或属于特殊分类，请注明依据。不要假设 Read 一定对应 Load，也不要通过添加权限测试。
3. 另请从现有成功记录或本机帮助核对 Maintenance PUT 的键格式、objectToChange、dataVersion 取值来源以及仅提交 comments 和单个变更包字段是否受支持。若有历史变更包样本，请核实 CPModelingInstance.ParentId 是否对应 ChangePackage.ChangePackageId，IsReference=0 是否表示直接成员，以及锁定规则。没有证据就写未知。

请只回传按服务整理的脱敏结论、证据来源、可能影响的范围和待确认项。不要回传真实账号、ID、令牌、原始日志、业务值或连接信息。
