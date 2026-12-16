# MCP-10 外部客户端原生调用与兼容性

[100 条实测记录](20-shopfloor-results.csv) · [业务任务](15-workflow-scenarios.csv) · [目录实现](../../core/mcp_directory.py)

## 接入

对于一次读取工具列表、不能按名称绑定未列出工具的制造现场客户端，可在独立服务实例设置 `MCP_TOOL_PROFILE=shopfloor`，重启并重新连接。保持现有 Streamable HTTP 地址和 Bearer 鉴权。生产默认仍为 standard。一个实例配置对所有连接生效，需要历史文本格式的客户端应继续使用原实例。

1. 初始化时将服务端返回的 instructions 提供给模型。只使用 tools/list 返回的名称、描述和 inputSchema。当前目录固定含 21 个现有工具，覆盖工单进度与开工检查、路线与规范、设备、容器、检验和拆批。
2. 调用 tools/call 时沿用标准入参。支持结构化的客户端读取 structuredContent.mcp。纯文本客户端解析 content[0].text 后读取 mcp。只传一个通道，避免重复上下文。该目录列出的工具保留 mcp.data，不再附带标准目录的重复原始 result。协议层错误仍需单独处理。
3. 保留 isError 和 mcp.status、error、retryable、next_action。未知写入只核验，不重发。冻结、版本漂移、权限不足和缺页均需遵循用户停止条件。只使用单次返回生成提示，不保存跨请求状态。
4. 目录过滤不提供权限隔离。此目录含 execute_container_split，调用前需独立校验授权。历史精确名称仍可调用，未列出的工具不适用上述双通道格式。切回原有 Profile 并刷新客户端即可回退。

## 真实模型评测

配置的 DeepSeek Flash，audit-lot 同一组 20 题，每题最多 12 轮。所有任务传同一份工具列表，不提供题型、参考调用顺序和标准答案，不动态换工具，不启用 EvidenceTrail、CompletionCheck 或重答。仅保留隔离演练和评分所需的回答格式。最后一组额外传入服务端的标准初始化说明。

|阶段|通道|初始化说明|完成步骤|业务通过|模型轮次|Token|
|---|---|---|---:|---:|---:|---:|
|initial 首版|文本|忽略|55/57|14/20|77|328477|
|hints 增加分页与停止提示|结构化|忽略|55/57|18/20|75|320887|
|text 明确独立历史查询|文本|忽略|57/57|18/20|79|340691|
|structured 同版复测|结构化|忽略|56/57|18/20|77|331669|
|init 传递服务端说明|结构化|使用|57/57|20/20|77|338306|

五轮共 88/100，累计 1,660,030 Token。init 平均每题 16,915 Token，比 MCP-09 同数据专用客户端的 285,030 总 Token 多 18.7%。固定目录会随每轮请求发送。按评测使用的函数定义数组紧凑 JSON 计算，standard 为 561,924 字节，shopfloor 为 12,644 字节，减少 97.7%。目录字节数不等于模型实际 Token。

text 第 3 和 12 题最终答案正确，但在多目标和路线不完整后追加查询。structured 第 2 题漏查历史，第 11 题版本变化后仍查文档。评分沿用原有状态机，终态后的额外业务请求也扣分。两通道正常调用提供等价 JSON，单轮差异不能归因为传输格式。题目重复使用，未独立验证新题、新模型或第三方桌面产品，不保证稳定达到 100%。

## 验证边界

真实模型使用项目 FastMCP 的工具定义和隔离业务工具，按通道读取文本或结构化结果。服务端标准说明由评测程序直接传入。业务数据模拟，未接生产 MES。参数、业务阶段和最终答案按 MCP-08 约束评分，固定路径可能低估其他有效流程。

另行通过原始 JSON-RPC 与 MCP Python SDK ClientSession 测试 Bearer 鉴权的 Streamable HTTP，使用进程内 ASGI、真实容器查询代码和模拟下游响应。覆盖初始化、列举、成功、无效参数、输出 Schema 及文本一致性。默认目录 426 个，compact 4 个，legacy/full 各 458 个。未修改默认配置。

## 复现

离线回放历史调用、验证客户端和传输契约。

```powershell
.\venv\Scripts\python.exe -m pytest -p scripts.offline_test_guard -q tests/test_mcp_shopfloor.py tests/test_mcp_transport.py tests/test_mcp_directory.py
```

以下前三条命令会产生模型用量。使用新的文件名避免覆盖旧批次。

```powershell
.\venv\Scripts\python.exe -m scripts.evaluate_mcp_workflows --seed audit-lot --parallel 6 --channel text --output tmp/next-text.jsonl
.\venv\Scripts\python.exe -m scripts.evaluate_mcp_workflows --seed audit-lot --parallel 6 --channel structured --output tmp/next-structured.jsonl
.\venv\Scripts\python.exe -m scripts.evaluate_mcp_workflows --seed audit-lot --parallel 6 --channel structured --instructions --output tmp/next-init.jsonl
.\venv\Scripts\python.exe -m scripts.report_mcp_workflows --static --runs text=tmp/next-text.jsonl structured=tmp/next-structured.jsonl init=tmp/next-init.jsonl --directory tmp/next-report
```
