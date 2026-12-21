# 两项目版 Camstar 任务上下文设计

适用范围为 CamstarModelingMCP 与 ManufacturingAgents。本文取代四项目方案中的实施路线，旧稿保留供参考。以下增量均为设计建议。

## 1. 验收目标

操作员连续提问“PACK-A 的装配步骤用哪个规范？”“它过站要采集什么？”“别的产品也用这个版本吗？”系统能沿用确认过的产品、步骤、Spec 和版本，遇到工序或事务歧义时只询问缺失项。回答显示取证时间、引用、范围和下一步。切换环境或岗位后不会沿用越权数据。

首版只读。无需 Designer、Ontology、Neo4j、独立知识库或第三个服务。不导入旧项目数据。只承诺解释已暴露的接口、可见建模配置和实际取得的生产证据。API 可见字段不能证明 MDB 继承、客户扩展来源、CLF 调用链或某次失败的内部原因。

## 2. 现有代码与责任边界

|位置|可复用的实际能力|增量|
|---|---|---|
|ModelingMCP · tools/read_orchestration.py|search_camstar_read_tools 发现工具；get_camstar_read_metadata 提供 overview、dataset、entity、tool。元数据按环境缓存 6 小时，可刷新|首批用现有接口录制脱敏契约样本。API 实体和 SQL 数据集保留独立命名空间。工具可发现不代表岗位可调用|
|同文件|run_camstar_read_template 已有工单日期、步骤执行历史、活动工单进度、产品在制进度。execute_camstar_read_plan 支持受控 DAG、聚合、投影和关联|优先领域工具或模板。只有模板不足且受控计划已获授权时才用计划。逐项核实内部操作的数据域，不能靠外层工具名授权|
|ModelingMCP · tools/process_context.py、tools/spec_context.py、tools/container_inquiry.py|工艺链、静态配置、版本反查、批次状态与历史|保持现有返回兼容。先在消费端适配，确实缺少身份、分页或时间信息时再补可选字段|
|Agents · manufacturing_agents/process_structure.py、capabilities/process.py|inspect 已完成产品消歧、步骤引用、Spec 版本核对、requirements 和 usage 分支，返回 objects、scope、complete|从同一次 read_process 获取结构化投影。保留原有文本、scope 及返回签名，不再次扫描|
|Agents · entity_registry.py、configured_task_capabilities.py|实体类型、按环境维护的 crosswalk、声明式能力和固化微流程|核实已有映射，补少量术语与歧义规则。固定流程用已有执行器，有条件分支的工艺分析沿用 process 能力|
|Agents · mcp_pool.py、evidence_envelope.py、harness/context_pipeline.py|回合缓存、证据编号和分页、提示组装|新增任务状态投影、追问解析、按结论判断充分性。同步 Contributor 只读取摘要，不发网络请求|

## 3. 新增的最小代码

建议先在 ManufacturingAgents/manufacturing_agents/task_context/ 下增加四个文件，无新数据库服务。

|文件|入口|职责|
|---|---|---|
|state.py|reduce(previous, event, trusted_scope)|按会话、任务及授权范围管理当前焦点、已确认引用、待确认项和证据 ID。显式换题清理下游引用|
|process.py|project(tool, payload, envelope)|在摘要裁剪前从脱敏结构化响应提取产品、流程、步骤、Spec、引用路径、覆盖度，保留证据字段路径|
|rules.py|evaluate(question, state)|输出已支持结论、缺口和下一步动作 answer、ask、read、stop。只返回已注册能力，不接受模型构造任意工具名|
|render.py|summarize(state, budget)|生成短摘要，优先保留主体、版本、时点、范围、限制和证据 ID。原始表格通过现有证据面板展开|

建议在已有会话状态中添加带 schema_version 的可选 task_context 字段，先核对实际持久化和并发机制。旧会话缺此字段时按空状态处理。以 turn_id 和状态版本防止旧请求晚返回覆盖新焦点。只保存最小引用与必要事实，原始结果沿用证据访问控制。

### 一轮后的状态示例（合成数据）

```json
{
  "schema_version": 1,
  "task": "process_inspection",
  "focus": "spec",
  "refs": {
    "product": {"id":"product-1","name":"PACK-A","revision":"A"},
    "workflow": {"id":"wf-1","name":"Route-W","revision":"C"},
    "step": {"id":"step-1","name":"装配","workflow_id":"wf-1"},
    "spec": {"id":"spec-1","name":"TorqueSpec","revision":"B"}
  },
  "evidence": [{"id":"E1","tool":"get_product_process","observed_at":"2026-12-20T10:00:00+08:00"}],
  "coverage": {"process":"complete","requirements":"not_read","usage":"not_read"},
  "pending": ["transaction_name"]
}
```

状态存储键至少包含环境、连接器、站点或数据域、用户、岗位、会话、任务和授权版本，由服务端解析。上例省略存储键。process_structure 返回的 scope 是配置指纹，不是授权范围，也不能证明配置仍然有效。旧证据 ID 若仅在一轮内有效，要连同原 turn_id 定位，找不到就重新取证。

## 4. 对话执行规则

1. 现有路由先判岗位、任务和显式实体。明确指定的对象优先于旧焦点。只在对象类型唯一、版本明确且当前仍授权时解析“它”“刚才那个版本”。多个候选只追问歧义项。
2. 进入现有能力执行路径。第一轮按产品及版本读取工艺，沿 resolved_spec_id 获取实际 Spec。不能以步骤名称猜 Spec。相同名称出现在不同子流程时展示流程路径供选择。
3. 第二轮询问“过站”时，若无法唯一确定事务，询问 MoveIn、MoveOut 或现场使用的其他服务。确认后按 Spec 名称、版本和实际事务读取 get_spec_transaction_requirements。保留各映射完整性，静态配置不能证明事务一定被阻止。
4. 第三轮按已确认版本调用 get_spec_usage。分别解释 fixed 和 use_ror，按产品版本去重并保留每条路径。现有 inspect 的反查限制为 limit=6、max_workflows=120、max_products=200。读取六条不代表总共六条。必须区分扫描范围、各列表分页和显示裁剪。
5. 如果继续追问“现在有多少批次受影响”，先定义影响口径。产品在制数只能回答候选规模，必须另有批次实际路径和版本证据才可声称直接影响。没有授权或缺少可关联字段时说明缺口。

## 5. 最容易出错的地方

|情形|判定|
|---|---|
|工艺 complete=true，Spec 反查失败|工艺可答，引用范围未知。不得复用工艺 complete 作为整题结果|
|只问是否存在且已有明确路径|可以回答存在，即使扫描未完成。不能给全量数字|
|询问全部或是否零引用|相关扫描完整、必要分页取全、身份一致且无影响结论的异常才允许下结论，仍要限定可见范围|
|证据展示层只取前若干行|从原始分页字段计算本页数和范围内总数。核查 evidence_envelope.py 中反查列表按 len(arr) 写“共”的展示逻辑|
|跟随 ROR、换了产品版本或用户要求最新|重读当前解析关系，失效依赖旧引用的结论。历史时点问题不可用今天的配置代替|
|权限撤销、环境切换或并发换题|撤销旧摘要和可访问引用，丢弃过期响应。不得降级为任意 SQL 或更宽权限工具|
|生产状态、缓存和术语|运行数据按任务重新获取；只复用有来源和时间的静态事实。术语仅用于候选召回，不能替代实体 ID|

## 6. 提交顺序与发布门槛

1. **基线**。先把现有工艺测试独立运行的循环导入问题修复并加回归。固定两仓库脱敏样本，覆盖分页、超时、空结果、同名步骤、ROR 和不支持字段。锁定实际岗位工具绑定。
2. **第一份功能提交**。仅改 Agents，在 capabilities/process.py 受控读取链路旁增加结构化投影和结论级覆盖度。测试同一问题不增加重复 MCP 调用。纠正分页展示文案。
3. **第二份功能提交**。接入任务状态与追问解析，在同一岗位试点。旧入口保持可用，以默认关闭的开关控制摘要注入和追问复用。关闭时忽略新增状态。
4. **第三份功能提交**。用工单进度与在制模板验证第二个领域。只有真实契约差距阻碍回答时才改 ModelingMCP，并给两端增加兼容测试。
5. **发布**。用固定问题对比旧版和新版的对象命中率、已知事实召回、重复调用量、摘要 token 与 P95 时延。硬性回归要求为零跨域复用、零写调用、零把局部当全量、所有肯定结论能回到证据，同时正常样本必须给出正确答案。先在一个岗位、一个测试环境运行，再按评测结果扩展。

## 7. 本轮核验

ModelingMCP 的 test_read_orchestration.py 与 test_spec_p1.py 共 58 项通过。ManufacturingAgents 的 test_process_structure.py 单独 discovery 出现 routing.recall 和 harness.tool_window 循环导入，预加载 manufacturing_agents.camstar 后 4 项通过。此处记录现状，未修复代码。未核验现场连接、岗位实际授权或跨轮持久化。本文件是设计方案。
