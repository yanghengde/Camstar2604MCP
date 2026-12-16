# MCP-15  外部客户端长会话稳定性

2026-12-16 · deepseek-flash · [脚本](33-long-blind.json) · [归档](34-long-results.jsonl)

## 结论

固定 21 个工具时，主要失败来自模型没有重新调用。最终方案在已见题两次 10 轮会话均通过，20 和 30 轮各两次都至少失败一轮。需要逐步完成的长任务仍应由使用方核验，不能依据末轮回答推断整段完成。

|指标|原配置 base|冻结盲测 blind|已见复测 post|
|---|---:|---:|---:|
|整段全部正确|0/6|0/6|2/6|
|逐轮任务成功|101/120 (84.2%)|106/120 (88.3%)|115/120 (95.8%)|
|应查时正确调用并返回本轮回执|93/112|98/112|107/112|
|缺项主动澄清|8/8|8/8|8/8|
|挂起后恢复，属于查询子集|8/8|8/8|8/8|
|两次均成功的轮次|50/60|51/60|56/60|
|两次成败一致，含两次都失败|59/60|56/60|57/60|
|两次都整段通过的脚本|0/3|0/3|1/3|
|Token 总数|1,143,598|1,204,059|1,269,741|
|相对基线|—|+5.3%|+11.0%|

冻结版相较基线多通过 5 轮，成败一致率反而下降。最终方案仍有 3 次多余确认，另有 2 次未调用却返回旧回执。第二次 30 轮的第 23、28 轮都复用了相同回执。不能将未调用视为对象继承正确。三个阶段分别有 19、14、5 次漏调，已执行的查询中未发现错工具、错对象或非等价分页参数。实验没有证明模型在其他任务上不会串用参数。

|所在轮次|基线|盲测|已见复测|已见复测平均 Token/轮|
|---|---:|---:|---:|---:|
|1–10|52/60|55/60|58/60|8,513|
|11–20|35/40|36/40|39/40|11,961|
|21–30|14/20|15/20|18/20|14,026|

每轮发送完整历史和相同目录。更长历史与成功调用后的第二次模型请求都会增加成本。不同深度包含的题目不同，不能将差异全部归因于遗忘。

## 外部接入与评测边界

使用现有 MCP_TOOL_PROFILE=shopfloor。服务端仅补充 initialize.instructions，说明同类对象顺序、轮次、纠正、挂起和分页继承。无新增入口、服务器会话存储或参数改写。曾试验把名称写进返回值，开发集收益不足，已撤回。客户端需传递标准初始化说明并保留聊天及工具历史。忽略说明或自行截断历史的宿主没有同等保证。

评测通过 FastMCP 取得固定 tools/list，转换成模型支持的函数定义，一次绑定，完整保留工具调用和响应。没有用 MCP-14 Conversation、动态发现、客户端摘要或答案提示。模型真实调用，业务后端采用本地隔离回执，回执仅由轮次、工具名和实际参数产生，评分不会影响后续回答。仅允许已列出的只读调用。另以认证 HTTP 和 MCP SDK 回归验证初始化及目录。未连接生产 MES 或逐个实测第三方客户端。未测试工具不在固定目录时的扩展发现、断线重连或写入。

开发集为独立 10 轮脚本。盲测集人工编制，覆盖同号跨类型、插单、两项挂起、纠正、历史范围恢复。三组新脚本在盲测前冻结，原始 CRLF 文件 SHA-256 为 90ad5429ff2ad83e03276d31e23ed76e20732530c5cdca5c1660e4db07759d84，测试按 LF 规范化。出题与优化同一开发方，未由第三方独立出题。冻结版在查看盲测得分前确定，后续版本单列。每个版本对三组脚本各开两个独立对话，温度为 0。样本很小，不能据此估算线上成功率。

评分要求工具、参数、执行成功及本轮回执同时匹配。澄清轮要求不调用且问题包含目标主题。按脚本继续提供下轮输入，不因上轮失败跳题。回放发现容器历史 offset=0 和 start_row=1 由现有中间件等价处理，统一修正各阶段评分，保留原始调用。曾经启动失败的调试请求未纳入。归档共 30 段 480 轮，含 6 组开发实验各两次，合计 4,516,874 Token，取每次模型请求的 usage.total_tokens。

## 复核

前三条命令调用模型并产生用量。归档可直接用最后两条命令离线核验。已公开脚本仅供回归。

```powershell
.\venv\Scripts\python.exe -m scripts.evaluate_mcp_long --split blind --output tmp/long-base.jsonl
.\venv\Scripts\python.exe -m scripts.evaluate_mcp_long --split blind --frozen --output tmp/long-blind.jsonl
.\venv\Scripts\python.exe -m scripts.evaluate_mcp_long --split blind --tuned --output tmp/long-post.jsonl
.\venv\Scripts\python.exe -m scripts.archive_mcp_long base=tmp/long-base.jsonl blind=tmp/long-blind.jsonl post=tmp/long-post.jsonl --output tmp/long-all.jsonl
.\venv\Scripts\python.exe -m scripts.report_mcp_long docs/mcp-optimization/34-long-results.jsonl
.\venv\Scripts\python.exe -m pytest -p scripts.offline_test_guard -q tests/test_mcp_long.py tests/test_mcp_shopfloor.py
```
