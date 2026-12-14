# P5-19 交给虚拟机 ChatGPT 的只读任务

本轮未在 MES 发起任何事件，没有新请求需要追踪，也没有确认本机存在故障。请用已有权限检查历史资料或本机产品帮助。不要新发 POST、Load、New 或其他事件，不要修改配置、记录、角色、日志级别或重启服务。

1. 如有历史成功样本，优先查看 CustomerMaint、PriorityCodeMaint、TaskListMaint 或 DateReqMaint。分别核实 PerformEvent、AdvancedPerformEvent 的集合 New 和按实例 Load。请区分 Swagger 的事件声明、应用历史请求和服务端事务证据。没有真实样本时返回未知。
2. 集合 New 是否可单独调用，是否产生持久化或审计记录，返回对象的 ObjectChanges 是否包含初始化字段。高级事件只传 firstEvent 是否有独立处理或隐式提交行为。
3. 实例 Load 的 URL 键是对象实例 ID、对象名称还是其他服务键。历史样本使用路径键或括号键，是否带单引号。检查 data.objectToChange 或 beforeEventData.objectToChange 内身份字段，以及响应中 ObjectToChange 是否含 name、instanceId，版本对象是否还有 revision 和 useROR。只需要字段名与是否一致，不要返回字段值。
4. 如有请求与事务关联证据，请说明可用的关联字段和来源。尤其核实 ProcessTimerMaint 历史异常。若历史日志没有请求关联号，不要仅凭时间接近判定同一事务。

请按服务、事件、路径格式、是否有成功样本、是否回显目标、是否产生事务或持久化、未知项给出脱敏结论。不要回传原始请求或响应、业务字段、真实 ID、账号或凭据。
