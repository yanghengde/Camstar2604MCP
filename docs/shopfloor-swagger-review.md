# Shopfloor Swagger 与 MCP 封装评审

2026-12-14，P6-2 后共注册 400 个 MCP 工具。249 个 Shopfloor 主事务中，75 个找到调用链，174 个未发现封装，接入率 30.12%。接入只代表存在受限调用路径，权限、现场数据和真实执行效果需另行验收。

[174 个主事务缺口](shopfloor-primary-gaps.csv) · [全部路径与代表工具](shopfloor-operations-review.csv) · [P6-2 组件缺陷与返工](shopfloor-p6-2.md)

## 建议的 P6 开发顺序

| 顺序 | 主事务候选 | 契约和已有能力边界 |
| --- | --- | --- |
| 2 | ExecuteTask、ExecuteChecklist、UpdateEventChecklist | ExecuteTask 必填 container、task、taskList。现有 ExecuteMfgOrdertask 面向工单任务。ExecuteChecklist 必填 trackableObject。现有事件关闭诊断仅读取检查表与保存契约，需核实条目响应和保存状态。 |
| 3 | Open、ContainerRename、ChgContainerAttribute、ContainerAttrMaint | 四个根模型均要求 container。先验证关闭后重开条件、旧新名称唯一性和历史关联。两种属性维护路径需核实字段及持久化差异后决定是否共用入口。 |
| 4 | JobProgress、JobCancel | 复用设备维修计划和执行入口评估。JobCreate、JobAssign、JobAcknowledge、JobClockOn、JobClockOff、JobComplete 已通过 action 分派。 |
| 5 | Transfer、TransferRework、InventoryTransfer、Serialize、BatchStart | 前四项要求 container，TransferRework 还要求 reworkReason，BatchStart 要求 details。先核实转移对象、单位和序列号关系，分别检查源、目标和谱系。 |

剩余 14 条主事务候选。排序按现有能力可复用程度与业务闭环判断。另核对了 JobClockOn、JobClockOff 的 jobOrder、resource 必填项。未发现封装的分组也包含基类、批量变体和可能等效的服务，需逐项判断业务效果，不能据此直接安排 174 个新工具。

## 操作口径

| 归一化操作 | 总数 | 已有入口或限定调用 | 未发现封装 |
| --- | ---: | ---: | ---: |
| POST 主事务 | 249 | 75 | 174 |
| RequestSelectionValues | 249 | 3 | 246 |
| PerformEvent | 249 | 7 | 242 |
| AdvancedPerformEvent 无键 | 249 | 0 | 249 |
| AdvancedPerformEvent 带键 | 249 | 0 | 249 |
| PUT 带键 | 249 | 0 | 249 |
| DocAttachmentsTxn/Download | 1 | 0 | 1 |
| 合计 | 1,495 | 85 | 1,410 |

原始操作 1,993 条。按方法及路径合并 249 对 PUT 和 249 对带键高级事件的括号键与斜杠键，检查请求模型一致性。无键和带键操作分别统计。候选值仅 Start、ComponentIssue、CloseQualityObject 有入口。普通事件仅计实际调用的 Load 或 LoadESigDetails，不能任意指定事件。Modeling 文档下载不计入 Shopfloor 附件下载。

## 主事务缺口初筛

按服务名初筛，便于分工。完整名称请筛选主事务缺口表。

| 领域 | 数量 | 示例 |
| --- | ---: | --- |
| 容器与生产 | 41 | Open、Transfer、Serialize、BatchStart |
| 作业与流程 | 30 | ExecuteTask、ExecuteRecipeTask、ExecuteProductionProcess |
| 设备与维修 | 20 | JobProgress、JobCancel、PartRequest、PartScrap |
| 变更管理 | 19 | StartChangePkg、DeployChangePkg |
| 质量与事件 | 17 | UpdateEventFailures、UpdateEventLots、ResolveCAR |
| 打印与文档 | 11 | PrintNCRLabel、ReprintQualityObjectLabel |
| 物料与库存 | 7 | InventoryTransfer、HVComponentIssue |
| 审批与权限 | 5 | RouteApproval、CancelApproval、SignatureApproval |
| SPC | 4 | InlineSPCTxn、RPTControlLimitsUpdate |
| 其他或需辨明语义 | 20 | GenericTxn、ShopFloor、CompoundTxn |

## 证据与复核方法

- 客户端对配置的 HTTPS 站点校验证书失败。本次只对 Swagger 索引和分组定义使用未验证证书的匿名 GET，未携带凭据、未调用业务接口或预览。站点身份仍待可信证书核实。CSV 的 SHA256 记录所读契约内容，不能代替站点身份验证。
- 对照工具源码、动态分派、计划与执行链、注册参数及函数查找。以 tools/quality_plans.py、tools/repair_jobs.py、tools/container_auxiliary.py、tools/production_reporting.py 等的服务分派为依据。只有查询历史、列出服务、读取 Swagger 或引用同名字段的情况不计为执行。未发现封装是本次代码审查的结论，未排除等效业务路径。
- scripts/audit_shopfloor_swagger.py 内的映射由人工审查维护。新增工具后须更新映射。运行 python scripts/audit_shopfloor_swagger.py --refresh 默认验证 TLS，仅读取 Swagger。直接运行脚本可复用本地 tmp/shopfloor-review.json。刷新会重新生成两张 CSV，报告数字需随之复核。
- 离线运行 python -m pytest -q tests/test_shopfloor_swagger_review.py tests/test_mcp_transport.py 复核快照、键合并、注册、分派及认证后 MCP 工具列表。
