# Shopfloor Swagger 与 MCP 封装评审

2026-12-15，P6-40 后共注册 452 个 MCP 工具。249 个 Shopfloor 主事务中，198 个找到调用链，51 个没有根 POST 调用链，接入率 79.52%。接入只代表存在受限调用路径，权限、现场数据和真实执行效果需另行验收。

[51 个主事务缺口](shopfloor-primary-gaps.csv) · [全部路径与代表工具](shopfloor-operations-review.csv) · [P6-2 组件缺陷与返工](shopfloor-p6-2.md)

[P6-3 生产任务与检查表](shopfloor-p6-3.md)

[P6-4 容器重开、改名与属性维护](shopfloor-p6-4.md)

[P6-5 维修阶段推进与取消](shopfloor-p6-5.md)

[P6-6 容器及库存转移、序列化与批次开工](shopfloor-p6-6.md)

[P6-7 物料与库存](shopfloor-p6-7.md)

[P6-8 容器批量操作与生产流转](shopfloor-p6-8.md)

[P6-9 扩展开工、序列化与分切](shopfloor-p6-9.md)

[P6-10 质量事件扩展与缺陷处置](shopfloor-p6-10.md)

[P6-11 质量事件生命周期与纠正措施](shopfloor-p6-11.md)

[P6-12 质量事务与事件维护](shopfloor-p6-12.md)

[P6-13 批量重开与发运](shopfloor-p6-13.md) · [原 134 项分级](shopfloor-p6-13-priorities.csv)

[P6-14 设备零件申请与维修备件](shopfloor-p6-14.md)

[P6-15 生产活动、操作日志和容器批量改名](shopfloor-p6-15.md)

[P6-16 备件领用、完结与零件生命周期](shopfloor-p6-16.md)

[P6-17 设备上料与维护类启停](shopfloor-p6-17.md)

[P6-18 生产活动流转与业务流程执行](shopfloor-p6-18.md)

[P6-19 流程对象生命周期与任务处置](shopfloor-p6-19.md)

[P6-20 质量活动完成、调查与处置](shopfloor-p6-20.md)

[P6-21 缺口重新分级与空变更包状态维护](shopfloor-p6-21.md) · [99 项基线与优先级](shopfloor-p6-21-priorities.csv)

[P6-22 变更包批量状态管理](shopfloor-p6-22.md)

[P6-23 流程任务改派、排序与事件检查表草稿校验](shopfloor-p6-23.md)

[P6-24 变更包创建、更新与内容管理](shopfloor-p6-24.md)

[P6-25 变更包专用流转与质量活动结束协作](shopfloor-p6-25.md)
[P6-26 配方执行、称配与采集](shopfloor-p6-26.md)
[P6-27 容器维护与文档附件](shopfloor-p6-27.md)
[P6-28 缺口分级与质量事件标签](shopfloor-p6-28.md)
[P6-29 NCR 与生产事件标签](shopfloor-p6-29.md)
[P6-30 批量生产事件标签与对象挂起](shopfloor-p6-30.md)
[P6-31 变更包审批流程路由与撤销](shopfloor-p6-31.md)
[P6-32 缺口重新分级与生产准备备注](shopfloor-p6-32.md)

[P6-33 变更包目标部署跟踪与部署状态管理](shopfloor-p6-33.md)

[P6-34 剩余加工时间控制限及 SPC 自动处置风险](shopfloor-p6-34.md)

[P6-35 缺口重新分级、生产事件补印及导入导出进度](shopfloor-p6-35.md)

[P6-36 导入导出任务控制与异步队列](shopfloor-p6-36.md)

[P6-37 十一项独立业务及高风险事务](shopfloor-p6-37.md)

[P6-38 DB 服务及受限契约](shopfloor-p6-38.md)

[P6-39 全量核对与历史视图重排](shopfloor-p6-39.md) · [52 项逐项处理记录](shopfloor-p6-39.csv)

[P6-40 剩余 51 项请求校验与候选查询](shopfloor-p6-40.md) · [逐项调用清单](shopfloor-p6-40.csv)

全部 249 个分组至少有一条已封装的操作。未接入根 POST 的 51 项均有候选值入口。

## 建议的 P6 开发顺序

| 顺序 | 主事务候选 | 契约和已有能力边界 |
| --- | --- | --- |
| 2 | UpdateEventChecklist | 已接入固定 Load，根模型缺少 executeChecklist，事件保存仍待接入。 |
| 3 | ChgContainerAttribute | 根模型没有公开属性修改明细，用户属性维护使用 ContainerAttrMaint。 |

上表为早期候选中的两项。P6-13 分级表中 11 个 P1 均已有受限调用链，P6-16 已接入 5 项设备备件 P2 服务。排序按现有能力可复用程度与业务闭环判断。另核对了 JobClockOn、JobClockOff 的 jobOrder、resource 必填项。未发现封装的分组也包含基类、批量变体和可能等效的服务，需逐项判断业务效果，不能据此直接安排 51 个新工具。

## 操作口径

| 归一化操作 | 总数 | 已有入口或限定调用 | 未发现封装 |
| --- | ---: | ---: | ---: |
| POST 主事务 | 249 | 198 | 51 |
| RequestSelectionValues | 249 | 56 | 193 |
| PerformEvent | 249 | 48 | 201 |
| AdvancedPerformEvent 无键 | 249 | 0 | 249 |
| AdvancedPerformEvent 带键 | 249 | 1 | 248 |
| PUT 带键 | 249 | 0 | 249 |
| DocAttachmentsTxn/Download | 1 | 0 | 1 |
| 合计 | 1,495 | 303 | 1,192 |

原始操作 1,993 条。按方法及路径合并 249 对 PUT 和 249 对带键高级事件的括号键与斜杠键，检查请求模型一致性。无键和带键操作分别统计。候选值覆盖 Start、ComponentIssue、CloseQualityObject、ResolveCAR、Defect、P6-12 的 5 个质量服务以及 AssignPermissions、SignatureApproval、PLMApprovePackage，以及 P6-40 的 43 项固定字段查询。普通事件仅计实际调用的 Load、LoadESigDetails、GetImportContents、GetLastTxnHistory 或 GetAttributes，不能任意指定事件。带键高级事件仅计 ExportImportController 的固定 Execute 路径及三种控制动作。Modeling 文档下载不计入 Shopfloor 附件下载。

## 主事务缺口初筛

按服务名初筛，便于分工。完整名称请筛选主事务缺口表。

| 领域 | 数量 | 示例 |
| --- | ---: | --- |
| 容器与生产 | 13 | AutoHold、ChgContainerAttribute |
| 作业与流程 | 7 | ActivityTxn、BPMoveTxn |
| 设备与维修 | 5 | JobTxn、MaintenanceReqTxn、PartTxn、ResourceTxn、ResourceTxnRev |
| 变更管理 | 3 | ChangeMgtTxn、ChangeMgtTxns、PLMApprovePackage |
| 质量与事件 | 5 | UpdateEventDetails、UpdateEventChecklist、QualityTxn |
| 打印与文档 | 2 | PrintLabelTxn、PrintLabelsTxn |
| 物料与库存 | 0 | 已接入受限调用路径，待现场验收 |
| 审批与权限 | 3 | ApprovalTxn、AssignPermissions、SignatureApproval |
| SPC | 2 | InlineSPCTxn、SPCTxn |
| 其他或需辨明语义 | 11 | GenericTxn、ShopFloor、CompoundTxn |

## 证据与复核方法

- 客户端对配置的 HTTPS 站点校验证书失败。初始盘点只对 Swagger 索引和分组定义使用未验证证书的匿名 GET，未携带凭据、未调用业务接口或预览。P6-40 另行联调了只读候选接口，未执行写入。站点身份仍待可信证书核实。CSV 的 SHA256 记录所读契约内容，不能代替站点身份验证。
- 对照工具源码、动态分派、计划与执行链、注册参数及函数查找。以 tools/quality_plans.py、tools/repair_jobs.py、tools/container_auxiliary.py、tools/production_reporting.py 等的服务分派为依据。只有查询历史、列出服务、读取 Swagger 或引用同名字段的情况不计为执行。未发现封装是本次代码审查的结论，未排除等效业务路径。
- scripts/audit_shopfloor_swagger.py 内的映射由人工审查维护。新增工具后须更新映射。运行 python scripts/audit_shopfloor_swagger.py --refresh 默认验证 TLS，仅读取 Swagger。直接运行脚本可复用本地 tmp/shopfloor-review.json。刷新会重新生成两张 CSV，报告数字需随之复核。
- 离线运行 python -m pytest -q tests/test_shopfloor_swagger_review.py tests/test_mcp_transport.py 复核快照、键合并、注册、分派及认证后 MCP 工具列表。
