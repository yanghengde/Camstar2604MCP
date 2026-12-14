# P5-18 虚拟机 ChatGPT 只读核查任务

当前未确认本机存在需要修复的故障。请使用已有授权查阅本机 Portal、Designer、帮助、部署元数据或已有脱敏历史。不要修改配置、权限、电子签名、组、日志、过滤标签或会话，不执行任何维护事件、外部访问、查询调度或写入测试。无需切换账号或扩大授权。

## 优先核实的四条阻塞路径

| 实体 | 当前证据 | 需要补充的证据 |
|---|---|---|
| SetSessionFilterTags POST / PUT | Swagger 同时把 name 声明为必填和只读。FilterTagsSession 可写，但普通 GET 能读到员工身份字段，无法据此确定目标会话 | 确认是否为临时维护服务，目标键代表员工、登录会话还是临时实例。查已有成功记录的操作、路径格式、字段名、标签分隔规则及清空语义。是否会保存到员工配置，怎样在同一会话只读回查。不要收集 cookie、实际标签或人员信息 |
| SPCControls POST / PUT | 既往名称查询和计数返回 MES 2424886，当前 Swagger 未见图引用和控制限业务字段 | 确认 SPCControl 是否有独立持久实体、名称列、维护对象标识、可用的唯一键和详情回读方式。历史成功请求是否实际使用 SPCChartDefs 下的 SPCChartParams。没有独立持久化证据时保留限制 |

## 已开发路径的兼容性核对

- ExternalPermissions 与 V4_SystemSecurityGroups。创建是否自动授予权限或建立域映射，SRC 字段及域、全名如何规范化。仅更新元数据时能否保留其他字段。
- ModelingESigReqs。名称是否绑定特定维护对象，四种 Requirement 引用是否允许同时配置，Resolved...Req 和 ClearInherit 的缺省表现。不要清除继承或试改签名。
- OperatorLogs。确认资源可否通过 NamedDataObject 作为 LogObjectType=0 的日志定义目标，ObjectInstanceId 和 LogEntryTypeGroup 是否可回读。区分日志对象定义与已发生的操作记录。
- SummaryTableDefs。核实禁用定义在创建时是否仍建表、执行 SQL 或刷新。若无法证实无副作用，先保留模拟验收。不要创建或运行任何 SQL。
- isImages。核实第一个外部 HTTPS 引用版本是否支持 AuthenticationType=20、Status=1、IsRevOfRcd=true，以及后台是否自动拉取链接。不要打开外链。

## 返回内容

请逐项返回证据来源、是否支持、所需字段名及类型、身份定位和回读方法、失败码、未知项。只描述格式，不附真实名称、ID、地址、签名策略、账号、凭据、SQL、日志或请求正文。若需配置，先给出原状态、建议改动、影响范围与回退方法，不要执行。MCP 服务端配置由运行原项目的机器管理，MES 虚拟机无需安装 MCP。
