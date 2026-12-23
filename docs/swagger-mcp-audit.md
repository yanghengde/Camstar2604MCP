# Electronics 2604 公开 Swagger 与 MCP 覆盖审计

2026-12-23，分支 OpcenterEXEL2604。现场读取三个 Swagger 目录，用仓库契约快照和补取的现场契约对照当前注册表。逐操作结论见 [覆盖表](swagger-mcp-audit.csv)，补取的路径、请求模型和摘要见 [契约索引](swagger-supplement.json)。

## 范围与证据

| 模块 | 归一化操作 | 已映射 | 审批适配 | 仅契约 | 仅草稿 | 未映射 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Modeling | 5,112 | 4,497 | 50 | 28 | 0 | 537 |
| Shopfloor | 1,837 | 407 | 0 | 0 | 29 | 1,401 |
| Query | 221 | 148 | 73 | 0 | 0 | 0 |
| 合计 | 7,170 | 5,052 | 123 | 28 | 29 | 1,938 |

本轮复用原工具补齐 46 条 Modeling 写入和 5 条 Shopfloor 主事务，注册工具仍为 463 个。306 个根 POST 中 226 个有受限执行链，另有 29 个仅草稿、51 个未映射。详见 [80 个待处理主事务](swagger-shopfloor-pending.csv)。其中含抽象父类和框架服务。

- 现场目录有 Modeling 780 组、Shopfloor 306 组、Query 75 组。Modeling 使用 P5 的 586 组、ES-01/02 的 49 组快照及 145 组新契约。Shopfloor 使用 P6 的 249 组、ES-03 的 26 组及 31 组新契约，另复核 P6 中 24 组。Query 全部取自现场。合计 275 份现场契约、886 组快照。匿名 Swagger GET 沿用项目现场配置，未校验服务器证书。快照行未逐一向现场重新请求。
- 同一模块、分组、HTTP 方法与路径为一项，普通键和 OData 括号键合并。原始 Query 294 条路径归并后是 221 项。工具数量不能直接换算覆盖率。已映射指有受限调用链，不代表所有事件、字段、权限或业务结果均已验证。审批适配、仅契约和仅草稿单列。
- 注册检查核对 FastMCP 名称、显式策略、Agent 函数和关键参数。463 个注册工具，标准外部目录排除 32 个兼容入口。CSV 的默认隐藏列指 Agent 策略。静态映射依赖既有逐项评审及服务分派表，不能证明现场执行成功。
- 上一轮现场业务抽查读取 Feeders、CIOBindings、isDevices、FeederPlans 的列表和计数。列表均为空，详情、候选值和 PUT 使用模拟验证。未向现场提交业务事务、候选 POST 或写入。

## 第二轮写入与主事务

### Modeling

[23 个实体白名单](../tools/catalog_supplement_writes.py)涵盖 Feeder、设备、库存库位、物料队列和维修措施等。使用 get_catalog_contract 查看 create 或 update 的允许字段。create_catalog_item 接受 name 以及可选的 description、notes，先按完整名称查重。update_catalog_item 要求 instance_id、expected_name，fields 仅支持非空 description 或 notes，禁止改名、换版本或修改成员。仅创建基础定义，不配置生产关联或启用设备。

沿用原工具确认策略。提交后按名称与实例 ID 核对并逐字段回读。更新前检查冻结和锁定状态。回执或回读不完整时保留 unknown，先查原目标，禁止切换路径重发。

### Shopfloor

沿用 get_shopfloor_transaction_context 查看 plan_fields，prepare_electronics_transaction 生成计划，确认后用 execute_production_station_transition 提交一次，最后由 verify_production_transaction 核对。容器引用必须同时包含 name 和 instanceId，其他引用只传 name，由计划解析并固定实例 ID。提交前重新读取参与对象和数据库基线。仅支持单容器，禁止传入任意事件、绕过校验标志或额外字段。

| 服务 | fields | 边界 |
| --- | --- | --- |
| ContainerFeeder | container、newFeeder | 双方须空闲，不替换其他容器，不另开 FeederContainer 反向入口 |
| isTransferInventory | isContainer、isInventoryLocation、isToInventoryLocation | 电子库存源、目标库位不同，核实原库存明细。普通跨工厂或位置转移仍用 prepare_container_relocation |
| isRemoveInventory | isContainer、isInventoryLocation | 核实唯一原库存明细及移除后状态 |
| isLoadMaterialQueue | isContainer、isMaterialQueue | 启用的非套件队列，容器尚无队列明细 |
| isUnloadMaterialQueue | isContainer、isMaterialQueue | 唯一目标队列明细，未冻结且消耗量为零 |

现场仅通过 Query 只读核对表结构和字段。新增业务写入使用模拟验证，未取得真实提交回执。历史核对要求唯一事务标记、容器 ID、目标关联历史与当前状态全部一致，连续两次证据一致后才释放占用。若部署未在主历史记录容器 ID，或后续交易已改变关联，结果保持待核实。数量、成本、实际库存业务规则及现场权限仍需验收。

## 首轮查询与审批适配

- 71 个新增实体复用 list_catalog_items、get_catalog_item 和 count_catalog_items。只投影名称、实例 ID 和适用版本，不支持扩展视图。写入仅限上述白名单。MfgLines 继续使用原专用工具。144 个实体或维护服务复用 request_catalog_selection_values，固定 ObjectToChange 与空表单。维护服务用实际服务名和 maintenance=true。例如 FeederMaint。范围见 [建模白名单](../core/catalog_supplement.json)。
- get_shopfloor_transaction_context 增加 31 组扩展服务的离线草稿校验及固定候选查询。另 24 组旧契约的路径一致、摘要变化，其中 5 组沿用既有候选入口。扩展摘要仅用于候选查询，不能解锁根事务。使用 offline=true 核对草稿，或单独用 include_candidates=true 查候选。候选字段由契约限定。不能将草稿通过视为可提交。
- Query 的 73 个带键 PUT 复用一个新增入口 update_query_inquiry。原有只读查询、事件 POST、AdHoc 和 AdvancedQuery 继续使用各自工具。两种键写法只调用普通路径一次。

## Query 的部署审批

默认调用 update_query_inquiry(cdo_name="ContainerInquiry", inquiry_key="A1") 只返回本地契约摘要。示例键仅作格式说明。服务范围见 [Query 清单](../core/query_put_contracts.json)。本机直连 Query 的 TLS 证书验证未通过。需要部署可信链或通过 CAMSTAR_CONNECTION_CA_FILE 指定可信 CA。审批提交始终验证证书，不回退到不校验的连接。

审批人须先确认该服务的 PUT 语义、目标、请求字段与事后核对方法。在权限隔离的 CAMSTAR_APPROVED_REQUEST_DIR 绝对目录中放置 UTF-8 JSON。字段为 ticket、expires、base_url、username、route、key、contract、body。ticket 为唯一审批号，expires 为 24 小时内的 Unix 秒，base_url 为不带尾斜线的 Query 地址，username 必须匹配部署身份。route 采用字面值 `PUT /api/ContainerInquiry/{key}`，key 与 inquiry_key 必须一致，contract 为已审核的摘要，body 为审批的 JSON 对象。文件名为 tools.catalog_approved.digest 对整个对象计算的摘要加 .json。不要将审批文件、凭据或业务数据提交到仓库。

传 approved_request=摘要 先核对部署身份、有效期、现场契约和请求。确认后以同一参数加 confirm=true 提交。目录中的 .used 文件在发送前排他创建，审批号不可重用。HTTP 200 只标记 http_200_unverified。无论是否收到回执均须按目标核实实际效果，超时不切换协议或路径重发。

## 复核与剩余工作

运行 `python -m scripts.audit_full_swagger` 离线重算覆盖表。加 `--refresh` 读取三套目录及补充契约，`--resume` 仅用于同一次采集中断后复用缓存。审批摘要和业务白名单不会随刷新自动扩展。新契约与已审范围发生冲突时须单独评审。

优先核对未映射的主事务是否已有 WCF 或专用计划支持，再按目标、业务效果、确认、签名与回读逐项接入。通用 PerformEvent、AdvancedPerformEvent 和带键更新不按路径自动开放。仅契约行需要补充实际业务入口。审批适配行仍需隔离样本与真实验收。
