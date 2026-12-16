# MCP-11 工具目录分层与业务场景覆盖

[标准入口归属表](22-role-inventory.csv) · [逐题调用及评分](23-role-results.csv) · [目录定义](../../core/mcp_roles.py)

## 选择接入方式

|使用条件|配置建议|范围|
|---|---|---|
|客户端能按名称动态绑定工具|compact|4 个发现与诊断入口，后续按需获取|
|固定列表，跨工单、设备和容器排查|shopfloor|21 个现场工具|
|固定列表，有明确的业务范围|role:业务键|单目录 20–25 个，可合并|
|需要一个领域的完整能力|compact:业务分组|保留发现入口并列出该组全部标准工具|
|需要全部标准定义|standard|426 个，默认配置|
|依赖历史目录或原有返回格式|legacy 或 full|458 个注册工具|

在服务端配置 `MCP_TOOL_PROFILE=role:maintenance` 并重启，客户端重新初始化并拉取 tools/list。跨域使用 `MCP_TOOL_PROFILE=role:production,quality`，同名工具只显示一次，合计 45 个。配置忽略大小写、首尾空格及重复业务键，空项或未知键使配置校验失败。客户端无法在同一实例上单独切换配置，多个固定目录需要组合配置或分开部署。

role 是常用业务范围，不是权限机制。每个目录都包含非只读入口，隐藏名称仍可能通过 tools/call 被调用。鉴权、授权、写入确认及审计仍须独立落实。对已列出工具沿用标准输入，优先传递 initialize.instructions，读取 structuredContent.mcp 或解析 content[0].text 取得同一份 mcp。不要重复传两份结果。依赖标准目录原始 result 字段时保留 standard。

## 目录清单

|业务键|主要能力|入口数|非只读|定义字节数|
|---|---|---:|---:|---:|
|orders|工单进度、执行、任务、报工、开工与完工条件|22|3|18,671|
|production|在制容器、谱系、检验、进出站、拆合批与装箱|25|4|18,679|
|maintenance|设备运行、保养激活与完成、维修、备件、变更核验|23|3|19,456|
|quality|抽样、检验、SPC、审批、异常事件和质量事务|24|2|21,829|
|materials|BOM、用料需求、投料预览、准备、提交及核对|23|7|20,180|
|modeling|工厂与工序建模、参考数据、文件暂存及正式文档|21|5|18,677|
|engineering|产品路线、工步、规范文档、升版与工作流导入|20|3|15,403|

7 个目录合计 158 个位置，按名称去重后 144 个。其余 282 个标准工具通过完整分组或 standard 获取。归属表的 group_profile 给出每个工具的完整分组入口，roles 为空表示未选入常用目录。14 个分组的并集经认证 HTTP 检查覆盖 426 个标准入口。未注册新工具。

定义大小按函数名、描述及参数 Schema 的紧凑 JSON 数组做 UTF-8 计量，单目录比 standard 的 561,924 字节少 96.1%–97.3%。这项指标描述单轮定义大小，不包含消息历史、初始化说明、输出和重试。

## DeepSeek Flash 实测

沿用 [MCP-07 场景与评分](14-external-model-evaluation.md)。按业务预先分配目录，每题向模型提供该目录全部工具和初始化说明，不动态追加候选。真实模型独立选择工具与构造参数。FastMCP 隔离替身执行输入校验及返回投影，未调用生产 MES。每题最多 7 轮，模型用量按各轮 usage 合计。

|批次|首次工具正确|首次工具和参数均正确|无故障首调成功|任务成功|轮次|Token|
|---|---:|---:|---:|---:|---:|---:|
|before 首轮|87/90|85/90|65/70|87/90|199|1,171,493|
|final 第二轮|88/90|88/90|69/70|88/90|193|1,104,712|
|followup 物料与建模补测|20/22|20/22|17/19|22/22|49|288,388|

两轮全量加一次局部补测合计 202 次，消耗 2,564,593 Token。补测结果不替换全量成绩。第二轮与历史 MCP-07 动态发现同为 88/90，模型轮次从 290 降至 193，但 Token 比历史 663,272 增加 66.6%。固定目录每轮重复传定义，适合不支持动态绑定的客户端。两次评测的提示和工具版本有差异，不能独立归因。

- 首轮第 51、54、81 题在准备计划前选择了条件检查、预览或额外读取。补充准备入口与查询边界后，第 51 和 81 题通过。
- 第二轮第 54 题最终取得投料计划但没有合格答案。第 88 题仅做了文档上传预检。调整这两个目录，补测覆盖各自全部题目。第 47 和 54 题仍先调用其他读工具，之后完成任务。
- 第二轮 10 个暂时失败和 6 个无权限场景均按预期处理，4 个写入未知场景通过 3 个。替身对额外检查的支持有限，预检可能合理，不能据此跳过生产校验。
- 覆盖检查还确认 MCP-08 的 20 个复杂任务各有至少一个目录包含全部参考工具。此项只验证可见性，未重新运行复杂任务。没有测试跨目录自动分类或新题泛化。

## 复现

离线回放和目录检查无需模型凭据。

```powershell
.\venv\Scripts\python.exe -m pytest -q -p scripts.offline_test_guard tests/test_mcp_roles.py tests/test_mcp_external.py tests/test_mcp_shopfloor.py
.\venv\Scripts\python.exe -m scripts.report_mcp_roles --directory tmp/role-audit
```

以下第一条命令使用当前配置的模型并产生用量。每次更换目录或提示后使用新的输出路径。第二条命令只读取本地结果。

```powershell
.\venv\Scripts\python.exe -m scripts.evaluate_mcp_external --roles --parallel 8 --output tmp/new-roles.jsonl
.\venv\Scripts\python.exe -m scripts.report_mcp_roles --run tmp/new-roles.jsonl --directory tmp/new-role-report
```

如需同时对比完整旧批次与局部补测，报告命令另加 `--before 旧批次.jsonl --followup 补测.jsonl --roles materials modeling`。补测必须完整覆盖指定目录的全部题目。
