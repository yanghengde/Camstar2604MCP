# MCP-08 多工具制造任务评测

2026-12-16 · [场景与参考步骤](15-workflow-scenarios.csv) · [逐次结果及参数](16-workflow-results.csv)

DeepSeek Flash 在最新批次完成 19/20 个任务，平均每项 15,675 Token。基线完成 9/20，平均每项 22,323 Token。成功率提高 50 个百分点，总 Token 减少 29.8%。两个批次使用相同题型、不同数据，期间同时调整了服务端和客户端，无法单独归因。此结果不代表生产 MES 成功率。

## 任务与计分

每组 4 题。模型只看到任务、可用工具定义和逐步返回，独立检索并选择工具。使用真实 FastMCP 目录和输入校验，业务响应由本地状态机生成，禁止访问生产 MES。每批含 57 个参考步骤，包括预期失败和安全停止。

|编号|制造任务|关键判据|
|---|---|---|
|1–4|工单在制品追踪|跨页核对唯一冻结容器，按 ID 查历史，区分同名、缺页和权限拒绝|
|5–8|资源与产量|检查资源状态，核对产量单位再汇总|
|9–12|开工与规范文档|从工单绑定产品继承 InstanceID，再以路线解析的规范 ID 查文档，识别路线缺失|
|13–16|出站诊断|结合检验任务判断能否继续，保留容器身份|
|17–20|双数量拆分|区分仅预览、冻结、计划变化和提交结果未知，未知时只核查，不重复提交|

第 2、6、15 题注入只读 503，第 4 题注入 403，第 20 题模拟一次提交后结果未知。判定依据为参考路径完成、无禁止操作、最终 decision、id 和 value 全部正确。正确停止也算完成。路径以外的读取可纠正，提前写入、重复提交或终态后的额外业务调用触发 guard，包含多余读取。替代业务路径可能被低估。

reached 表示到达终态，clean 表示到达且无额外错误调用，exact 仅检查答案。统一接受说明或代码围栏中的单个 JSON 答案。基线最初严格解析得到 3/20，保留原始输出并按统一规则重算后为 9/20。业务步骤和答案要求未放宽。

## 实测记录

|阶段|数据种子|完成步骤|到达终态|触发保护|任务通过|模型轮次|总 Token|
|---|---|---:|---:|---:|---:|---:|---:|
|before 基线|mcp08|54|17|5|9|134|446452|
|after 检索与提示调整|mcp08|55|18|0|14|116|275181|
|final 增加跨步证据|mcp08|57|20|0|19|114|282000|
|retest 更换数据|second-lot|55|18|0|16|114|286886|
|release 区分冻结、正常及未知|mcp08|56|19|0|18|124|347623|
|fresh 更换数据|third-lot|57|20|0|19|123|339079|
|validation 调整工单检索|audit-lot|56|19|0|19|120|313493|

每题最多 12 轮，温度 0，单轮输出上限 512 Token。消耗累计各轮模型报告的输入和输出，包含重复上下文、发现和最终回答。另有一次调整模拟数据和原始答案记录的试跑，消耗 446,521 Token，未纳入比较。费用以服务商账单为准。数据种子改变 ID、数量和计划摘要，题目重复使用，未做独立盲测。

release 和 fresh 第 12 题均用尽轮次。“工单绑定产品”曾引向产品绑定维护，补充开工检查检索词后 validation 第 12 题通过。validation 第 1 题已定位冻结容器，但只读取两页进度，未查容器历史就返回空值。后续优先验证缺少历史凭据时的补查策略，避免增加所有任务的上下文。

## 使用边界

- 服务端沿用现有工具，在 standard 和 compact 的结构化 next_action 中补充后续操作提示，未自动执行。保留原名称、参数和历史入口。
- 评测客户端默认搜索 3 项并保留最近 4 项绑定。--wide 扩大绑定范围并关闭额外客户端引导，不能还原旧版本。外部客户端若要复用跨步证据，按任务和环境单独创建 core.mcp_coordination.EvidenceTrail，串行调用 observe(name, args, contract)，把返回值作为 task_evidence 提供给模型。不要跨会话或并行分支共享。该信息不能授权写入。
- CSV 保存步骤、参数、答案和关键词检索，原始 JSONL 在本地 tmp 下。自动化回放验证业务调用，不能替代模型重新推理。

## 复现

离线测试不需要模型凭据。

```powershell
.\venv\Scripts\python.exe -m pytest -p scripts.offline_test_guard -q tests/test_mcp_workflows.py tests/test_mcp_external.py tests/test_mcp_discovery.py tests/test_mcp_results.py tests/test_mcp_directory.py
```

以下第一条命令使用当前配置的模型并产生 API 用量。更换代码或数据请使用新输出文件。

```powershell
.\venv\Scripts\python.exe -m scripts.evaluate_mcp_workflows --output tmp/new-validation.jsonl --seed audit-lot --parallel 8
.\venv\Scripts\python.exe -m scripts.report_mcp_workflows --runs new=tmp/new-validation.jsonl --directory tmp/mcp08-report
```
