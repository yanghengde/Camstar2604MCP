# P6-16 维修备件领用、完结与零件生命周期

[契约摘录](shopfloor-p6-16-contract.json)涵盖五个原生服务的请求字段。本阶段共用设备事务计划库、确认和单次执行入口。

## 按申请单领用及完结

用 get_resource_part_request 指定设备名、设备 ID 和申请单 ID。include_physical=true 可回读原物料行对应的单条实物关联，默认查询保持原限制。

prepare_resource_part_request 增加以下动作。两者都须明确原设备、申请单名称及 ID、part_name、part_id、material_name、material_revision 和 quantity。使用原申请类型，不重新编号。

| 动作 | 服务 | 边界与后验 |
| --- | --- | --- |
| issue | PartRequestIssue | 限同厂、独立设备、单行全量分配，零件原余额与申请数和分配数一致。检查原生允许状态、未关联其他设备和未完结申请，核对领用历史实物、申请绑定、设备零件关联及数量。关闭自动完结。 |
| complete | PartRequestComplete | 原实物已绑定该申请及设备。验证同一申请版本推进、原生历史和 IsDone，复核实物与设备关联。 |

两项分别确认。领用时不处理替换旧件、报废、位置迁移或邮件联动。关联维修单、部分分配、多行和多件拆分场景暂不支持。核验只证明 MES 事务记录，不证明现场安装或实物交接。

## 零件资源事务

prepare_part_lifecycle 要求 part_name、material_name、material_revision 和正整数 quantity。产品须指定活动版本。

| 动作 | 服务 | 数量含义 |
| --- | --- | --- |
| create | PartCreate | 传新名称及 factory_name，不传 part_id。使用 partDetails 创建指定工厂及产品的初始余额。按名称核实唯一新 ID、类型、数量与事务历史。 |
| setup | PartSetup | 传已有 part_id。设置同产品的新总量。保留可用性和位置，不更新参数和工具。核对 ResourceStatusHistory 原值与新值。 |
| scrap | PartScrap | 传已有 part_id 和 comments 报废原因。quantity 为扣减数，须保留正余额。核对实际报废数、未停用状态和结余。 |

设置与报废限未挂接、未被申请占用、无有效期管理及无生产工单的独立零件。Shopfloor 创建使用设备计划和事务历史。已有 Modeling 的 Parts 主数据维护仍保留原含义。

## 确认和验收

展示计划的设备、零件、申请、数量、目标余额和原因。确认后以 plan_id 和 plan_digest 调用一次 execute_resource_change，再用 reconcile_resource_change 核实。提交前重建快照，领用与完结同时占用原设备、零件和申请单。历史、冲销或余额不符时保留 unknown，禁止重发或换入口补做。

五份 Swagger SHA256 与仓库审计一致，缺失契约通过未验证证书的匿名 GET 补读。持久字段对照本地 CamstarOntology 的 Database_Fields.csv。测试用模拟数据，未调用现场业务查询、预览或写入。

隔离环境应优先核实 Parts 读取权限、实际请求允许状态、领用后 A_ResourcePart 与 A_PartRequestOrderPart 的关联及余额表示、完结后的明细保留方式、创建历史资源归属及 PartSetup 的状态历史。现场返回不同形状时停止准备或保留未知，不能跳过证据检查。
