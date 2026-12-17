# MCP-17 业务对象读取与关联证据

适用于 Opcenter Execution Electronics 2604。清单见 [只读工具逐项盘点](../mcp17-reads.csv)。盘点按工具注册策略统计，包含历史名称、查询计划、能力发现及本地只读入口。单一工具可支持多种实体。工具数不能用作已验证的实体数或字段数。

## 客户端使用

沿用原调用时省略 view。已有 summary、raw、details、status 及专项参数的原始含义保持不变。工具定义列出 full 时可以读取当前对象的直接详情，related 增加引用路径与身份索引，deep 尝试调用已绑定的关联读取。客户端须按实际参数定义传参。用真实实例 ID 或原工具明确支持的名称、版本定位。产品版本和工单不明确时，先追问，不能依据工序名称猜测用料。

| 对象 | 入口 | 读取范围及限制 |
|---|---|---|
| 工单 | get_mfgorder | 基础字段、物料、属性、执行任务。deep 联查进度、生产汇总及已识别产品的用料和路线 |
| 产品 | get_product | 属性、产品引用。deep 联查标准 BOM 和产品工艺链 |
| BOM | get_bom_details | 直接物料分页。deep 最多取本页前 10 行的下一级产品和 BOM，每个子清单最多 20 行，共用 20 次读取额度。不能据此计算净库存或无限层级总需求 |
| 工艺路线 | get_workflow | 直接步骤按 offset、limit 分页。deep 另查嵌套结构，max_depth 为 2 |
| 工艺规范 | get_spec | 主属性及 16 组展开字段。deep 核查关联工序、引用与资源 |
| 工序 | get_operation | 主属性及 6 组展开字段。deep 按实际工序 ID 反查前 50 个直接规范，超限标记不完整 |
| 容器 | get_container_details | 状态和信息。使用持久容器身份查询历史、追溯、质量、投料及采集。各历史页独立续查 |
| 设备 | get_resource_details | 配置、PMStatus、运行状态、历史、吞吐、采集。可用状态不能证明保养已完成 |
| 设备组及工厂 | get_resource_group_details、get_factory_modeling_object | 读取配置。仅支持反查的类型调用 where_used |
| 质量 | get_quality_object_details、get_nonconformance_report、get_sampling_lot_details | 当前记录和相应历史。抽样批成员和样本独立分页。无放行结论 |
| 质量配置及采集 | get_quality_reference_details、get_data_collection_details | 原生明细，支持时执行引用反查或变更影响查询 |
| 人员、维护类别及物料基础资料 | get_catalog_item | 仅查询目录允许公开的字段和集合。支持时反查。培训记录另需明确员工、培训要求及版本，用 get_employee_training_records |
| 其余详情 | get_producttype、get_mfgline、get_uom、get_container_level、get_sampling_reference_definition、get_inspection_test_definition、get_component_requirement | 按原查询范围读取并列出可识别引用。单位可查 usage，物料需求可查退料余额。没有绑定自动关联时 deep 返回 unsupported |

## 完整性

标准 HTTP 只读结果在 structuredContent.mcp.coverage 中提供本次响应状态。原始业务结果保留在 data。未确定 complete 时不得宣称全量。专项工具和兼容入口保留各自的原生结构。组合视图的 coverage.sections 表示直接分组，coverage.relations 表示关联执行状态，related 保留调用参数和独立结果。关联页应调用对应专项工具续读。operation_specs 和 component_boms 为内部步骤，不能作为独立工具调用。

- returned 表示有返回，empty 表示明确空列表，null 表示接口空值。
- partial 表示存在分页或不完整证据。not_returned 表示没有返回预期字段，not_requested 表示未请求。
- unsupported 表示尚未绑定自动读取路径。failed 和 identity_mismatch 分别表示读取失败和身份不符。
- 关联阶段共享 55 秒时限，引用索引上限 80 条，组合结果限制 80,000 字符。超限后按提示缩小分页或单查。主对象和子表是多次读取，无法保证数据库事务级一致性。
- 网页表格采用原有搜索、页签和 Excel/CSV 导出。最多存储 2,000 行，超限和缺页按不完整处理。导出只包含已获取的快照。

## 验证与复现

从仓库根目录执行以下命令。前一条只更新目录文件，后两条需要已配置的服务。最后一条调用已配置模型并消耗 Token。

```powershell
.\venv\Scripts\python.exe -m scripts.mcp17_audit
.\venv\Scripts\python.exe -m scripts.mcp17_audit --live
.\venv\Scripts\python.exe -m scripts.mcp17_eval
```

现场抽样每类取一条。主字段验证仅检查原接口非空顶层字段是否保留。未逐字段比对全部 Portal 页面。所有工具的登记盘点、自动化测试和现场抽查分开统计。

Flash 评测在 23 个候选详情工具中选择，使用真实 ID、标准 FastMCP 定义和只读调用。每类有本体与跨对象两个目标。结果理解仅检查模型能否从完整性证据判断本次取数是否完整。正确识别部分结果可以通过该检查。此项不覆盖自由问答业务结论、开放目录发现、长会话和所有失败恢复情形。

| 轮次 | 通过 | Token | 说明 |
|---|---:|---:|---|
| 1 | 8/14 | 162547 | 初始选型和完成判断 |
| 2 | 13/14 | 178339 | 明确视图语义与判题范围，和首轮不可直接对比 |
| 3 | 13/14 | 180311 | 路线深度查询选型仍有波动 |
| 4 | 14/14 | 180588 | 加强工艺路线与 Workflow 的对应说明 |

第 4 轮后补充了设备采集历史读取、部分类型的反查限制和结果大小检查。以最终代码重跑时结果可能变化。质量对象、NCR、维护类别和设备物料未取得现场样本，须在有样本的部署重新验证。
