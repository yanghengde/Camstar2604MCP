# MCP-01 外部工具盘点与迁移决策

2026-12-15 · MCP-01 基线 bfe935e · MCP-02 本地实现进度见下文

**453 个外部工具中，标准目录已收敛 32 个名称，当前展示 421 个工具。** 只有 Excel 预览兼容函数确认直接转发。6 个 PATCH 已经禁用，21 个 OData 名称属于键路径兼容。不要按 130 条对照关系删除 130 个工具。

## MCP-02 当前进度

R001–R028 已完成默认发现调整，未改动原工具及事务实现。外部 HTTP 默认 standard。legacy 和 full 均可恢复完整发现。名称发现与授权独立，历史客户端仍能直接按原名调用。按名查旧工具元数据也保留。需要先列出旧名称的客户端请按 [README](../../README.md) 切换配置并刷新缓存。

[回归用例](../../tests/test_mcp_directory.py) 对照 04 的前两个批次验证过滤范围、其余工具 Schema、认证、辅助发现与原名调用。21 条 OData 请求均用模拟客户端核实方法、路径及单次发送，6 个 PATCH 核实固定拒绝，Excel 核实只委派预览。R029–R032 已完成视图整合。01 和 05 表保留盘点时完整注册口径。

### MCP-02E 明细视图验收

R029 工序、R030 工艺规范、R031 产品、R032 工单均已完成。新调用见 [README](../../README.md)。不传 view 或传 raw 时沿用原主工具取值路径和响应格式。旧明细工具的默认值仍为 summary。显式 summary 与其余 10 个展开选项均复用 [同一明细实现](../../tools/modeling_details.py)。四个旧名在 standard 的列表、组发现和只读编排概览中隐藏，按名调用、精确元数据查询及旧计划继续可用。

新计划调用四个主工具时须显式指定非 raw 视图，避免将缺少完整性标记的普通根对象作为可汇总结果。测试覆盖 14 组新旧视图逐项对照、字段展开与双表分页、URL 转义、缺失或空值、超页、服务端后续页、超长拒绝、参数校验和计划完整性。HTTPX 离线守卫记录 0 次外连尝试。专项及相关回归 441 项和 9 项子测试通过，包含下方第一条命令的测试集、工单、工艺规范、报工、响应、学习、性能测试及 19 个建模 HTTP 集成用例。本轮未重跑全仓库，以下全量记录为上一阶段结果。

### MCP-02 验收记录

本地使用带 Bearer 认证的 HTTP TestClient 和 HTTPX 离线守卫。standard 列表与原注册表扣除清单 28 项后的名称和输入 Schema 完全一致。legacy、full 与原注册表一致。辅助发现覆盖 get_capabilities、load_tool_group 和 search_camstar_read_tools。未启用现场 MES 写入。

1. 全量离线初跑收集 9,285 项，8,854 通过、26 跳过、23 失败、382 初始化错误。另有 9 项子测试通过。
2. 其中 19 个建模集成用例共用的 [P5-7 验收脚本](../../scripts/validate_modeling_p5_7.py#L149) 原先要求外部目录与 Agent 全表相同。改为逐名对照配置筛选后的集合，仍校验重复名称。修复后这 19 项及 148 项相关回归全部通过。复测集合与初跑有交集，不能直接累加通过数。
3. 对余下 386 项用改动前 bfe935e 的独立源码快照复跑，失败用例集合一致。385 项缺少本地归档文件（含 formal-execution-D.json、bulk-derived-verified-F.json 等），另 1 项为 test_response_performance.py 的能力概览列长断言，实际 266，阈值 65。没有放宽断言或补造样本。全量与专项复测的 HTTPX 守卫均记录 0 次外连尝试。

可在项目根目录运行下列命令。第二条为全量回归，需要现场回放样本。

```powershell
.\venv\Scripts\python.exe -m pytest -p scripts.offline_test_guard tests/test_mcp_directory.py tests/test_mcp_transport.py tests/test_capability_discovery.py tests/test_capability_refresh.py tests/test_import_plans_progress.py tests/test_modeling_updates.py tests/test_read_orchestration.py tests/test_tool_enhancements.py -q
.\venv\Scripts\python.exe -m pytest -p scripts.offline_test_guard tests -q
```

## 从哪里开始

| 文件 | 粒度 | 用途 |
|---|---:|---|
| [04 逐项迁移清单](04-tool-migration.csv) | 453 个名称 | 按 batch 排序，先看 01、02。primary_after_migration 为拟议入口，state 标记实施进度 |
| [02 重复与边界](02-duplicate-analysis.csv) | 130 条对照，涉及 160 个名称 | 以 R 编号查对象、动作、依据、两端源码和验收条件。D6 的 counterpart 只供对照，不能替换 |
| [01 外部工具资产](01-tool-inventory.csv) | 453 个名称 | 原始描述折叠空白，参数星号表示 Schema 必填，附函数入口和静态引用文件 |
| [03 歧义复核](03-ambiguity-analysis.csv) | 279 个名称 | 53 个高优先级、226 个中优先级。包含预防性复核，不能据此推算错误率 |
| [05 能力矩阵](05-capability-matrix.csv) | 453 个名称 | 按策略域、对象提示及动作检索。摘要截取首句，实际边界见 01 原描述及 02 |
| [06 枚举分支](06-selector-values.csv) | 171 个工具参数组合 | 展开顶层 enum、const 和 anyOf 中选项，辅助核对 entity、kind、action、service、view 等分支 |

例如搜索 `update_mfgorder_by_odata_key`，从 04 的 relations 跳到 02 查同对象的键格式差别，再用 01 的 required、parameters、reference_files 判断旧调用是否要改。对 `get_catalog_item` 这类入口，必须继续按 scope 筛选，不能全局替换。

## 建议执行顺序

| 顺序 | 数量 | 默认目录推演 | 操作与退出条件 |
|---|---:|---:|---|
| 01a · R002–R007 | 6 | 447 | 禁用 PATCH 不再参与标准发现。保留原错误信息，不将 PATCH 自动转 PUT，创建或升版需另走明确契约 |
| 01b · R001 | 1 | 446 | Excel 兼容名转入旧目录。首次使用展示预览，执行仍需计划和摘要 |
| 02a · R008–R014 | 7 | 439 | 先处理 GET。用同一 ID、不同版本及带引号名称验证路径转义、响应和错误 |
| 02b · R015–R028 | 14 | 425 | PUT、DELETE 只调整推荐和默认发现。保留旧实现，验证权限、确认、签名、审计、回执、同目标回读后再决定能否归并 |
| 03 · R029–R032 | 4 | 421 | 已扩展主工具 view，保留旧明细调用和返回结构，旧名退出标准目录 |
| 04 | 128 | 不再预扣 | 126 个保留并按分支核查，2 个文件工具单独复核外部发布范围 |
| 05 | 293 | 不再预扣 | 暂未找到足够的合并证据，保持兼容，按歧义表改说明或补测试 |

数字按其余工具不变且旧接口继续可用推演。MCP-02E 已在本地完成 01a 至 03，标准 HTTP 目录 421，完整注册仍为 453。线上部署状态未核对。外部调用方清单未知，发布前需核对调用日志、客户端固定工具名、工具列表缓存和旧 profile。保留可回退的目录配置，任何可能已提交的写入都不能通过切换 profile 或切换协议重发。

### 哪些细节会改变合并决定

- **Excel**。[兼容函数](../../tools/excel_importer.py#L92) 原样委派给预览，策略却标成 update，主工具为 read。先统一“生成计划、不提交”的说明，再验证旧调用方确认流程。不要把它映射到 execute_workflow_import_plan。
- **键路径**。逐项对照七份仓库 Swagger 的 GET、PUT、DELETE 双路径。21 对中 19 对输入 Schema 相同。普通 update_spec 多 electronic_procedure，普通 update_mfgorder 多 pre_production_procedure 和 post_production_procedure。即使参数相同也未证明现场事务等价。
- **明细视图**。[共用实现](../../tools/modeling_details.py#L86) 只有 Spec、Product、Operation、MfgOrder 四种。get_workflow_structure 会递归读取步骤与路径，应保留。此前设想的 get_workflow_details 未注册。
- **工厂建模**。R033–R046 为 ResStatusCodeGroups 和 ResStatusReasonGroups 各七个动作。列表复用 _list_configuration，写入需逐项核实是否真正开放。R047–R062 为 16 个契约交集，专用建模与维护服务的返回范围需分别保留。
- **原因查询**。R063–R066 共用 ContainerDefectReasons、HoldReasons、ReleaseReasons、ReworkReasons。[生产入口](../../tools/production_basics.py#L25) 支持表达式过滤，[质量入口](../../tools/quality.py#L268) 支持名称筛选、选列、排序和后页检查。先统一文档和对象映射，保留两种查询契约。R067–R077 进一步按质量详情、候选值逐项核对。
- **抽样批**。R078–R079 的 [完成分派](../../tools/quality_lot_execution.py#L237) 在批已通过时可能生成 OK 计划。只在失败超阈值时委派返工或报废。必须保留条件式完成与明确处置的差别，提交前显示实际计划类型。
- **高风险误解**。rebuild_workflow_route 会清空重建，局部调整先查 prepare_workflow_route_change。record_mfgorder_completion 只记本应用收尾，不关闭 MES 工单。load_tool_group 返回名称，外部客户端不能据此假设 tools/list 已改变。
- **参数覆盖属于兼容行为**。[既有测试](../../tests/test_modeling_updates.py#L113) 明确断言 JSON 覆盖显式同名字段。后续若拒绝冲突，应先提供迁移说明和严格模式测试，避免直接破坏历史调用。

## 口径与证据

按策略分组，quality 107、resource 61、container 55、reference 40、material 36、mfgorder 30、spec 29、workflow 23、collection 20、operation 16、product 13、query 12、excel 6、system 5。策略标记 read 323、update 92、create 19、delete 19。准备计划、核验本地记录、提交 MES 的效果须另查描述和实现。Agent 默认可见 424，隐藏 29，包括 21 个兼容键、6 个禁用 PATCH、stage_modeling_file 和 create_document_with_file。旧版[工具索引](../mcp-tool-index.md)记录 434 个，不用作本次分母。

| 分类 | 关系数 | 证据和决策强度 |
|---|---:|---|
| D1 直接兼容委派 | 1 | 函数体直接转发 |
| D2 键格式兼容 | 21 | Swagger 与函数路径。写入仅列候选 |
| D3 同源视图 | 4 | 共享 GET，返回契约不同 |
| D4 通用与专用交集 | 25 | 枚举或对象映射相交，未证明执行等价 |
| D5 部分重叠 | 12 | 条件、过滤或维护上下文不同 |
| D6 保留消歧 | 61 | 不同阶段、对象、统计范围或权限 |
| D7 禁用 | 6 | 固定禁用响应，无自动替代 |

D0 代表本轮未识别成对关系。分类可叠加，04 每个名称只占一个批次。03 对兼容、禁用、待合并视图、非只读 key 和重点易误解工具优先复核，其余按关联、计划阶段、大枚举和恢复语义等规则筛查。未列入 03 不表示没有歧义。

### 可复核范围

1. 用 [认证 HTTP 测试](../../tests/test_mcp_transport.py#L50) 的本地 TestClient 抓取 tools/list，校验没有后续游标。比对 register_tools()、TOOL_POLICIES、get_tool_func，核对名称集合、唯一性和可调用性。两次提取的目录及静态元数据快照一致。
2. object_hint、action 是从工具名整理的检索提示，identity_candidates 按参数名提取，不能替代业务主键校验。source 对应仓库相对路径和装饰器行号。直接路径、说明路径及 await 表达式按来源分列标记。285 个委派入口保留调用表达式，33 个本地或同步入口保留函数线索，未把动态分支猜成固定协议。reference_files 是 tools、core、agent、web、scripts、tests 下 Python 名称命中，排除定义行和策略表，可能含说明或测试，不代表线上流量。
3. 运行 `venv/Scripts/python.exe -m pytest -q tests/test_modeling_updates.py tests/test_tool_enhancements.py tests/test_mcp_transport.py`，68 项通过。未调用现场写入，未对所有分支执行生产验收或外部模型选型测试。结果属于目录与源码盘点，未更改运行时行为。
