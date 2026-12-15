# MCP-09 复杂制造任务结束检查

2026-12-16 · [MCP-08 对照](17-workflow-evaluation.md) · [任务清单](15-workflow-scenarios.csv) · [100 条实测记录](18-completion-results.csv)

## 结果

DeepSeek Flash 最终两批均完成 20/20，必要步骤 114/114，共 570,181 Token，平均每项 14,255。audit-lot 与 MCP-08 同数据相比多完成一项，Token 减少 28,463（9.1%）。lot-nine 使用另一组 ID 和数量，没有对应的 MCP-08 对照。

|阶段|种子|任务通过|必要步骤|模型轮次|Token|
|---|---|---:|---:|---:|---:|
|MCP-08 validation|audit-lot|19/20|56/57|120|313493|
|check 增加检查与唯一目标提示|audit-lot|20/20|57/57|123|328596|
|trim 终态移除工具定义|audit-lot|18/20|57/57|121|281672|
|fresh 同版换数据|lot-nine|20/20|57/57|122|294725|
|release 增加历史字段提示|audit-lot|20/20|57/57|121|285030|
|validation 同版换数据|lot-nine|20/20|57/57|121|285151|

MCP-09 五批合计 98/100，消耗 1,475,174 Token。按服务端每轮 usage 统计，包括发现、纠正和最终回答，未折算账单。trim 第 1、2 题都已取得历史，但两次回答均未通过核对。该批只记录了不匹配原因，无法追溯具体错误字段。最终版对最新一条历史明确标注 ContainerId 和 TxnId 的用途，拒绝的原始回答仅保存在本地 JSONL。

最终两批的首次最终答案均通过，未用二次纠正。实际纠正成功率无法从这两批推断。离线测试专门注入提前作答、错误答案、越权调用和重复失败。first_pass 表示首次提交最终答案即通过，区别于第一次选工具成功。正确地报告受阻、证据不足或提交状态未知也计入任务成功。

## 检查内容

|客户端目标|必要证据与结束条件|
|---|---|
|held_history|连续分页确认唯一冻结容器后仍须单查最新历史。核对名称、持久 ID、首行与流水号。多目标澄清，权限不足停止。|
|throughput_pair|核对设备、运行状态和保养信息。停机阻塞，最近两条记录同设备同单位才求和。|
|required_documents|沿绑定产品核对名称、版本、完整路线及指定步骤规范，按关联记录数判断缺失。|
|inspection_total|冻结或层级禁止时停止。按持久 ID 和连续页汇总必检余量，缺页复核。|
|split|核对准备计划来源。仅准备不代表提交，超时后只核对原计划，即使数量吻合也保持未知。|

## 接入和限制

[CompletionCheck](../../core/mcp_completion.py) 是可选客户端组件。每个串行任务创建独立实例，传入明确目标，文档场景用 operation 指定步骤。每次业务调用把工具名、实参和 MCP-05 的 mcp 结构传给 observe，将返回的提示附在 task_evidence。pending 为空时移除工具定义，调用 problem 核对最终答案。纠正时只允许发现和缺失的只读步骤，最多一次，仍不通过则判失败。reconcile 参数仅描述需要核验的演练流程，不授予执行权限。检查器不执行工具，也不能替代服务端权限、审批和写入幂等控制。

沿用 MCP-08 业务模拟、输入校验、评分器、12 轮上限和原始任务。模型真实推理，未连接生产 MES。评测客户端按已知业务类别和用户请求配置检查目标，未将参考步骤、答案或评分结果提供给检查器或模型。它只支持上述五类约定，拆分执行仅覆盖结果未知分支。未评估自由文本意图分类、任意替代路径、并发任务或真实写入。相同题型重复使用，模型输出存在波动，不能据此推断生产成功率或单项优化的独立作用。

## 复现

默认不开启检查，保留 MCP-08 行为。离线回放不需要 API 凭据。

```powershell
.\venv\Scripts\python.exe -m pytest -p scripts.offline_test_guard -q tests/test_mcp_completion.py tests/test_mcp_workflows.py
```

下方第一条命令消耗模型用量。第二条在单独目录生成结果表，避免覆盖历史记录。

```powershell
.\venv\Scripts\python.exe -m scripts.evaluate_mcp_workflows --check --seed audit-lot --parallel 8 --output tmp/new09.jsonl
.\venv\Scripts\python.exe -m scripts.report_mcp_workflows --completion --runs new=tmp/new09.jsonl --directory tmp/new09-report
```
