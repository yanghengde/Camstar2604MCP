# MCP-05 返回契约与错误处理表

标准 HTTP 客户端应读取 `tools/call` 的 `structuredContent.mcp`。原生 `content` 与原有结构字段继续提供。客户端如果只读取文本，无法获得新增的重试建议。目录发现、连接鉴权、未知工具等协议层错误可能没有这个对象，缺失时不得推断允许重试。

## 示例

调用 `list_operations`，传入 `{"offset":2,"limit":1}`。下方仅展示 `structuredContent.mcp`。

```json
{
  "status": "partial",
  "data": {"value": [{"Name": "A"}], "@odata.count": 8},
  "complete": false,
  "pages": {
    "default": {
      "offset": 2, "limit": 1, "returned": 1, "total": 8,
      "has_more": true, "next": {"offset": 3}
    }
  },
  "error": null,
  "retryable": false,
  "next_action": "按 pages 中的 next 替换分页参数，保留筛选和来源。"
}
```

## 判断结果

| status | 含义与下一步 |
| --- | --- |
| ok | 未识别到失败或截断。仍需读取 data 中的授权、确认、执行与回读证据。 |
| partial | 已返回部分数据或原工具明确标记不完整。先检查 pages，再检查缺失字段和原始警告。 |
| error | 参数、权限、服务或业务失败。按 error.code 与 next_action 处理。 |
| unknown | 事务最终状态不明。核对原计划、原目标、事务记录或最终回读证据，禁止重复提交。 |

普通单页用 `pages.default`，多集合按原集合名区分。空对象表示未提取到分页信息。偏移量从 0 开始。缺少总量、页长、返回条数或完整性证据时，相应字段可为 null。当前页已结束不代表已取到前面的页，也不代表跨页数据来自同一快照。

- `has_more=null` 表示未知。历史服务可能提供可试的下一行，转换为零基 offset 后仍保留未知状态。容器历史续页会固定实际来源。
- `next=null` 表示没有可靠的续页参数。即使存在 OData nextLink，也不会将不透明令牌猜成 offset 或自动请求返回的 URL。
- 续页时保留身份、筛选和页长，替换旧分页字段。游标、抽样批成员与样本、追溯分段分别使用各自的 next。若结果经过裁剪，应检查原始警告，补查所需字段。

## 错误处理

| error.code | 操作 |
| --- | --- |
| INVALID_ARGUMENT | 根据字段提示与 inputSchema 修正参数，核对互斥字段和对象身份。 |
| ACCESS_DENIED | 核对会话、权限和目标范围。 |
| NOT_FOUND | 核对实例 ID、名称和版本。 |
| CONFLICT | 重新读取目标，核对并发修改和版本。 |
| TRANSIENT_READ | 仅在 retryable 为 true 时，等待后重试原只读请求一次。 |
| BUSINESS_ERROR | 检查原始错误和业务条件。写入前先核验是否已有事务。 |
| TOOL_ERROR | 核对服务状态及日志。 |
| OUTCOME_UNKNOWN | 保留计划和事务线索，不切换路径、协议或工具再次执行。 |

重试建议只允许策略明确为 read 且有暂时性故障证据的工具。业务返回的禁止重试标记优先。写入、未知策略和结果不明时不允许自动重试。成功翻到下一页属于新查询。

## 兼容和验证

标准入口将识别到的业务错误和结果不明标为 MCP 错误。只读编排在计划校验阶段返回的历史报告仍是普通 MCP 结果，其 mcp.status 为 error。框架在调用前拒绝的无效参数仍是 MCP 错误。legacy、full、隐藏旧名及内部调用保持原契约。

运行 `python -m pytest -p scripts.offline_test_guard -q tests/test_mcp_results.py tests/test_mcp_directory.py tests/test_mcp_inputs.py tests/test_mcp_transport.py`。使用鉴权后的本地 ASGI 与模拟 MES，验证目录、兼容性、错误分流、分页和请求次数。
