# Camstar 电子套件分批封装计划

2026-12-15 从 192.168.250.20 的 Modeling、Shopfloor、Query 在线 Swagger 索引提取名称以 `ES_` 开头的服务。[逐项清单](es-batches.csv)按建议实施顺序排列。范围仅限此前缀，未统计通用 Feeder 等外围服务。批号独立于 P5、P6。

| 批次 | 服务组 | 实施顺序 | 交付边界 |
|---|---:|---|---|
| ES-01 | 26 | BOM、生产 BOM、拼板 → 地址池与资源 → 计划、质量矩阵 → NPI 和系统设置 | 13 对实体与维护服务。优先打通前三对，再按相同契约批量接入其余项 |
| ES-02 | 23 | 文档、图像、原理图 → CAD → 客户端配置 → NDO、RDO 与字典 | 11 对加独立的 ES_DictionaryMaintEx。基类、二进制内容和字典写入单独评审 |
| ES-03 | 32 | 先回归 6 个 Query，再按清单处理 26 个 Shopfloor 组 | 开工与追溯 6、物料 6、质量与指令 5、流转 6、通用交易 3。通用交易先确认具体类型 |

## 初次只读复核（ES-01 补取前）

81 组均在在线索引中。逐组读取 Swagger 时，29 组取得路径，52 组待补取，包括 25 个建模维护组、26 个 Shopfloor 组和 ES_MfgOrderInquiry。待补取不能推断服务不可用。

24 个建模实体合计 179 个归一操作，其中 11 个实体声明根 PATCH。ES-01 中有 ES_BOMs、ES_ProductionBOMs、ES_NPIJobs 三个，ES-02 中有八个。另有 5 个 Query 组合计 15 个归一操作。计数仅合并相同方法的两种键路径。

## ES-01 和 ES-02 沿用 P5

1. 对照 [P5 写入清单](modeling-p5-35-writes.csv) 和 [路由表](modeling-p5-36-routes.csv)，补取每组 Swagger，提取键、版本、必填、只读、子表、候选和事件。关联候选仅按名称配对，需用对象类型与持久化结果确认。
2. 在 [目录工具](../tools/catalog_modeling.py) 扩展实体白名单和类型映射。按实际支持情况接入 list_catalog_items、get_catalog_item、count_catalog_items、request_catalog_selection_values。保留服务原拼写，例如 ES_CADLayerses。
3. 按动作评审 create_catalog_item、update_catalog_item、revise_catalog_item、delete_catalog_item。PATCH 先核实语义。维护专属动作再考虑 update_catalog_maintenance 或 perform_catalog_maintenance_event。两种键路径只保留一条主调用链。

## ES-03 沿用 P6

1. [Query 既有审查](query-api-review-2026-12-15.csv)记录了 6 组根 POST 和 6 条候选 POST 的模拟验证。复用 execute_query_inquiry、request_query_selection_values。每组两种带键 PUT 先归并评审，未确认副作用前保持关闭。
2. 参照 [P6-40](shopfloor-p6-40.md) 生成 CDO、请求模型、必填字段和候选字段表。优先扩展 get_shopfloor_transaction_context。分别记录候选查询和根交易的覆盖情况。
3. 对照已有批量开工、投料、过站入口。对 Move/Moves、Suspend/Suspends、PassThrough/PassThroughs 分别核实单复数含义。按目标、前置条件、业务效果和回执判断是否共用入口。仅为独立业务效果增加工具。

## 每批验收

- 清单中每组记录原始路径、归一动作、主入口、模拟测试、现场只读结果与未开放原因。已读路径仅表示取到 Swagger，空白操作数表示待补取。业务中文名和核对重点是实施建议。
- 模拟测试覆盖正确路径、缺必填、未知字段、只读冲突和异常回执。写入检查预览、确认、权限、签名、审计和结果不明时的核对流程。超时后不自动换路径重提。
- 检查工具策略、注册、Agent 查找和认证后的 MCP 可见性。分别汇报服务组、归一操作、复用和新增工具数量。未做现场写入的项目单列。

## ES-01 封装结果

已补取全部 13 份维护契约，26 个服务组共 172 条归一化操作。见 [ES-01 验收说明](es-01.md)和[逐条路由](es-01-routes.csv)。

## ES-02 封装结果

23 组均已核对。157 条归一操作中，129 条接入业务或候选工具，28 条仅查契约。详见 [ES-02 验收说明](es-02.md)和[路由表](es-02-routes.csv)。

## ES-03 封装结果

32 组共 174 条归一操作。26 组支持草稿和候选，其中 7 组支持单次执行计划，6 组 Inquiry 复用 Query 工具。见 [ES-03 验收说明](es-03.md)和[路由表](es-03-routes.csv)。三批合计 81 组、503 条归一操作，包含受限和仅供契约核对的路径。
