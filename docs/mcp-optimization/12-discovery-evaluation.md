# MCP-06 外部工具发现与选择评测

## 如何接入

服务端沿用 `MCP_TOOL_PROFILE=standard`。标准目录与精简目录使用相同的输入和返回契约。切换配置后重启服务并让客户端重新获取工具列表。

- **支持按名称调用的客户端**可用 `compact`。初始只列出 `get_capabilities`、`search_camstar_read_tools`、`load_tool_group` 和 `get_mcp_server_status`。客户端可将精确查询返回的名称、描述和输入 Schema 提供给模型，再由现有 MCP 会话发送 `tools/call`。
- **只能调用首屏工具的客户端**可用 `compact:product,workflow` 等业务组合，或保持 `standard`。发现结果不会把新工具自动加入客户端列表。跨组场景应同时展示相应组，特别是准备、执行及核验分属不同组时。
- **依赖旧定义的客户端**可继续用 `legacy` 或 `full`。已知旧名可直接调用。目录范围不构成权限控制，也不更改 Agent 默认可见性。

分组键为 `quality`、`collection`、`material`、`resource`、`workflow`、`spec`、`operation`、`product`、`mfgorder`、`container`、`reference`、`query`、`excel`、`system`。配置中拼错分组会在启动时报错。

## 发现流程

以下均为 `get_capabilities` 的参数。精简模式默认为简表，标准模式不传新增参数时沿用原能力报告。

| 目的 | 参数 |
| --- | --- |
| 查看各组读写数量 | `{"brief":true}` |
| 看某组中的只读候选 | `{"group":"resource","brief":true,"limit":5,"offset":0}` |
| 直接按业务意图搜索 | `{"query":"查看设备运行状态和累计吞吐","limit":3}` |
| 区分工序普通修改与原生维护 | `{"query":"修改工序原生维护字段","group":"operation","include_writes":true}` |
| 查看完整定义与现场限制 | `{"tool_name":"update_operation_maintenance"}` |
| 查看原始分组能力报告 | `{"brief":false,"group":"operation"}` |

每页默认 5 条，最多 10 条。用上页的 `next_offset` 替换 `offset`，其他筛选保持不变。候选提供业务标题、读写类型、选择提示、必填项及适用的定位组合与执行入口。执行前应查完整参数，尤其是版本、引用身份、互斥条件和计划摘要。只读工具需要同时查看真实输入定义与可编排性时可直接使用 `search_camstar_read_tools`。

搜索只使用本地注册表、策略、MCP-03 标题和选择说明、业务同义词及动作词。通过词项在目录中的出现频率调整权重，限制长短词重叠带来的重复加分。读写筛选先于排序，明确的否定动作会限制写候选。规则只能识别部分措辞，所有候选都需结合用户意图和实际权限判断。没有自动执行、重试或代理转发入口。

## 上下文测量

统计工具数组以紧凑 JSON 序列化后的 UTF-8 字节数，不含传输头。最后一列仅保留 name、description 和 inputSchema。实际 token 数和客户端缓存策略有关。

| 目录 | 数量 | 完整定义字节 | 仅名称、描述及输入字节 |
| --- | ---: | ---: | ---: |
| full | 453 | 618,418 | 529,461 |
| standard | 421 | 1,075,077 | 540,483 |
| compact | 4 | 8,609 | 3,567 |
| compact:product,workflow | 31 | 69,308 | 30,102 |

统一输出 Schema 会增加完整目录体积。精简模式相对标准首屏减少约 99.2%，产品与工作流组合减少约 93.6%。按需搜索和精确查询会产生额外往返与响应开销。以上数字只衡量首屏。

## 选型评测

[90 个用例](10-selection-scenarios.csv) 取自项目记录的制造业务流程和易混动作，由人工指定单个期望入口。它们没有使用线上用户日志。前 75 个用于开发，另 15 个在首次评测前未用于调整排序。后续针对留出集暴露的文件暂存问题加入了否定动作过滤，因此修复后的成绩属于回归结果。

| 范围 | 方法 | 首选命中 | 前三命中 |
| --- | --- | ---: | ---: |
| 相同 83 个只读用例 | MCP-01 盘点描述与原关键词算法 | 11 | 17 |
| 相同 83 个只读用例 | 当前标准目录描述与原关键词算法 | 18 | 28 |
| 相同 83 个只读用例 | MCP-06 检索 | 82 | 83 |
| 15 个留出用例 | 首次评测 | 13 | 15 |
| 15 个留出用例 | 修复后回归 | 14 | 15 |
| 全部 90 个用例 | 修复后回归 | 89 | 90 |

[逐项结果](11-selection-results.csv) 的 inventory、standard_old、current 是期望工具的排名，0 表示未召回。原搜索仅支持只读，7 个写操作用例的旧排名留空。两个基线复用原检索算法进行对照，不能据此分别归因每个阶段。没有调用外部大模型，排名不衡量模型最终选型、参数生成或实际 MES 执行成功率。

剩余歧义为“想核对质量事务计划的提交情况”。期望的 `inspect_quality_transaction` 排第三。先区分所需证据，只有计划编号时用 `get_quality_transaction_plan` 查本地快照和响应，结果未知且有摘要时用 `inspect_quality_transaction` 查现场证据，需要比对候选事务时再核对 `reconcile_quality_execution` 的适用范围。不得据此重发事务。

## 复现

```powershell
.\venv\Scripts\python.exe -m scripts.evaluate_mcp_discovery
.\venv\Scripts\python.exe -m pytest -p scripts.offline_test_guard -q tests/test_mcp_discovery.py tests/test_mcp_directory.py tests/test_mcp_descriptions.py tests/test_mcp_inputs.py tests/test_mcp_results.py tests/test_mcp_transport.py
```

第一条命令重建排名 CSV。第二条命令通过鉴权 ASGI 核对实际候选与快照，覆盖 MCP-01/02 名称与兼容关系、MCP-03 选择提示、MCP-04 实例身份及分页和结构化输入、MCP-05 输出与错误契约。端到端用例使用模拟 MES 检查查询映射、续页、暂时性只读失败和写入超时不重发。
