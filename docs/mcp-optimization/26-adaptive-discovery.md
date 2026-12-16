# MCP-12 自适应发现与跨业务目录选择

[逐轮候选和调用记录](25-adaptive-results.csv) · [客户端实现](../../core/mcp_adaptive.py) · [组合场景](../../scripts/mcp12_cases.py)

## 接入

动态绑定客户端可继续使用 standard 或 compact。服务端在已有 get_capabilities 上增加可选参数 adaptive，默认关闭。用户不必指定业务分组。以下请求只查询注册目录。

```json
{"query":"先核对设备运行状态，然后查开工条件与产品工艺路线，再查规范文档","adaptive":true,"limit":3}
```

从 structuredContent.mcp.data.tools 取 name、description、inputSchema 绑定函数。group 是原业务分组，roles 是 MCP-11 常用目录归属列表，列表为空的标准工具也能被检索。响应含 has_more 和 next_offset。默认只读，若明确需要查看写工具，传 include_writes=true。名称或定义的可见性均不能授权业务调用。

客户端也可缓存同一实例、身份和版本下的标准目录，在本地使用相同的选择逻辑。以下示例中 catalog 为已获准使用的工具名到定义的映射。

```python
from core.mcp_adaptive import AdaptiveWindow

window = AdaptiveWindow(catalog, user_text, limit=3)
visible = [catalog[name] for name in window.visible()]
# 用户请求和实际调用均经宿主校验。接收业务结果后更新。
result = window.consume(name, arguments, structured_content["mcp"])
visible = [catalog[name] for name in window.visible()]
```

- 每个串行任务创建独立实例。发现返回后可用 window.discover(names) 优先绑定新候选，仍受原目录和只读状态限制。客户端须自行检查本轮工具是否已列出。固定列表客户端可继续使用 shopfloor 或 role 目录。
- 查询首段最多 200 字符。按任务子句、业务概念及原有排序选取候选。默认每轮最多 3 个业务工具，另保留 get_capabilities。临时只读失败优先保留原工具，可续页时保留分页入口。后续可使用服务端 next_action 引用的已注册读取工具。
- 用户要求追溯唯一冻结容器时，跨页证据可提示补查历史。示例评测客户端只允许一次缺失历史的只读纠正。其他业务沿用模型判断，不提供通用完成保证。
- 客户端默认不展示非只读工具。评测隔离环境统一允许展示写定义，未使用每题预设写入标记。准备计划完成后，明确要求确认执行时可提供执行候选，仍需宿主独立核实用户授权、计划和目标。权限拒绝后停止。发生写入尝试后切为只读，结果未知时清除旧候选并排除准备和预览。含多个独立写入的任务应按授权范围拆分。

## 真实模型评测

使用现有 DeepSeek Flash、真实工具定义、参数校验和隔离 FastMCP 业务响应。模型从自然语言和已返回的证据选择工具。自适应客户端不读取题号、预设目录、标准调用序列或期望答案。评分器和业务替身仍使用预设路径。评测使用本地标准目录和候选更新逻辑，另用认证 HTTP 测试服务端发现接口。未连接生产 MES。

|90 个单项任务|首次选型|首次选型及参数匹配|最终通过|模型轮次|Token|
|---|---:|---:|---:|---:|---:|
|MCP-11 固定目录第二轮|88|88|88|193|1,104,712|
|MCP-07 动态发现最后一轮|89|89|88|290|663,272|
|MCP-12 自适应首轮|90|89|89|191|329,029|
|MCP-12 自适应复测|90|90|90|191|328,890|

复测比两种历史模式分别少 70.2% 和 50.4% Token。每任务平均 3,654 Token。70 个无故障任务首次调用均成功，其余为 10 次暂时性失败、6 次拒绝访问和 4 次写入结果未知。后两种情况正确停止或核验也计为任务成功。首轮第 17 题选择了仅当前父子关系的 current_family，未满足包含历史的默认范围，已补充描述，未放宽评分。

|多步骤任务|通过|必要步骤|模型轮次|Token|
|---|---:|---:|---:|---:|
|MCP-10 固定目录含初始化说明|20/20|57/57|77|338,306|
|MCP-09 动态发现加专用检查|20/20|57/57|121|285,030|
|MCP-12 初版|14/20|55/57|78|138,812|
|加入跨步证据|17/20|53/57|77|147,032|
|完善历史补查和准备后选型|20/20|57/57|79|150,647|
|独立统计的跨目录组合题|6/6|33/33|39|86,077|

20 题沿用 audit-lot 数据。初版把单页不完整误解为缺页，另有单位和版本错误。中间版本在条件性禁止执行的语句和后续授权之间漏掉了拆批执行候选，模拟器拦截未列出操作。最后一轮两道工单历史题各触发了一次补查。未使用 MCP-09 按题型配置的 CompletionCheck。

6 道组合题先查设备主数据、运行状态和保养激活，再分别检查工单路线文档、容器出站欠检或冻结容器事务。覆盖暂时性失败、文档缺失、检验分页不完整和权限拒绝。每题的参考工具均无法由单个 MCP-11 常用目录覆盖。题目由已有任务重组，任务间使用相同设备前置结构，未盲测自由表达。

六批共 246 次任务，消耗 1,180,487 Token。用量按模型各轮 usage 合计，不计本地计算和网络字节。历史比较使用已归档的相同题目，工具版本、客户端策略和提示有差异。业务规则在这些样本上调优过，不能将成功率外推到所有 426 个工具。实测后又收紧写入未知状态的候选过滤，该项通过离线测试验证，未重复计费跑全套模型。

## 复现

离线测试使用归档，不消耗模型用量。

```powershell
.\venv\Scripts\python.exe -m pytest -p scripts.offline_test_guard -q tests/test_mcp_adaptive.py tests/test_mcp_discovery.py tests/test_mcp_external.py tests/test_mcp_workflows.py
```

以下前三条命令产生模型用量。使用新的输出文件，报告单独写入 tmp。

```powershell
.\venv\Scripts\python.exe -m scripts.evaluate_mcp_external --adaptive --parallel 8 --output tmp/new12-single.jsonl
.\venv\Scripts\python.exe -m scripts.evaluate_mcp_workflows --adaptive --seed audit-lot --parallel 6 --output tmp/new12-flow.jsonl
.\venv\Scripts\python.exe -m scripts.evaluate_mcp_workflows --adaptive --cross --seed audit-lot --parallel 6 --output tmp/new12-cross.jsonl
.\venv\Scripts\python.exe -m scripts.report_mcp_adaptive --runs single:single=tmp/new12-single.jsonl final:workflow=tmp/new12-flow.jsonl cross:cross=tmp/new12-cross.jsonl --directory tmp/new12-report
```
