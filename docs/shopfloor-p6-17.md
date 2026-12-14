# P6-17 设备资源扩展与维护激活

7 个设备领域 Swagger 分组的 SHA256 与审计快照一致。2 个服务增加受限主事务调用链，另 5 个保留在[主事务缺口](shopfloor-primary-gaps.csv)。[请求契约摘录](shopfloor-p6-17-contract.json)用于离线测试。

## HVResourceSetup

prepare_resource_hv_setup 面向高用量组件发料前的机台上料。指定 resource_name、resource_instance_id、device_id、mc_id、slot、sub_slot、component_id、component_name、lot_no、product_name 和固定 product_revision。编号与槽位必须显式提供，组件产品须为有效版本。

只接受已启用 UseHVTraceability、没有当前 HVSetupId 的独立设备，首次仅一条槽位明细。预检核对设备、机台、组件和批号，拒绝已有配置及产品联动变更。执行后比对未冲销 HistoryMainline、HVResourceSetupHistory、HVSetupHistoryDetail 和 ResourceDef.HVSetupId。该动作不向容器发料，不覆盖或卸除已有配置。已有 prepare_hv_component 继续负责发料和移除。

## MaintClassActivation

1. get_maintenance_class_activation 读取维护类名称和 ID、保养要求及固定版本。maintenance_req_kind 支持 date、recurring_date 和 throughput。返回成员、当前关联和逐设备状态。
2. 明确整类影响后，prepare_resource_class_activation 使用同一组参数、activated 和完整 resource_ids。仅接受 1 至 50 台独立设备。成员重复、冻结、存在层级或同一要求的直接关联、维护状态缺失或关联维修单都会阻止准备。预检复核原状态、目标、非批处理标志和设备总数。
3. 计划同时占用维护类与各成员设备。单台设备请用 prepare_resource_activation。维护要求启停不改变设备可用性。成员 ID 只在客户端核对，原生请求按类提交，最后一次读取至提交之间的并发变化仍需现场控制。
4. 核验要求原始成功响应和相同设备集合。启用后要求唯一类关联且状态覆盖全部成员，停用后原关联及其状态均须消失。原响应丢失时，即使状态符合预期也保留未知。

两条写入路径均先准备，展示请求、影响范围、计划 ID 与摘要。用户确认后调用 execute_resource_change 一次，随后 reconcile_resource_change 核实。未知状态不得重放。

## 其余 5 项复核

| 服务 | 根必填字段 | 结论 |
| --- | --- | --- |
| JobTxn | jobOrder、resource | 与维修事务共用工单、状态、人员和阶段字段。未核实独立状态变化，继续用 prepare_resource_repair。 |
| MaintenanceReqTxn | maintenanceReq | 仅明确维护要求引用，缺少独立目标动作证据。按场景选择设备启停、整类启停或保养完成。 |
| PartTxn | requestOrder、resource | 申请和设备为公共输入，尚未确认独立库存效果。沿用具体备件申请及生命周期服务。 |
| ResourceTxn | resource | 未确定目标是设置、吞吐还是采集，保留各自专用操作。 |
| ResourceTxnRev | resource | 相对 ResourceTxn 仅新增 historyCDOs。未证实指定原事务、冲销权限及反向效果，不能据名称提供冲销。 |

## 隔离环境验收

本次使用未验证证书的匿名 GET 核对 Swagger，数据库字段参考本地 CamstarOntology 的 Database_Fields.csv。未调用现场业务读取、预览或写入。离线测试采用模拟记录。现场需核对 HV 编号与槽位含义、首次配置回显、历史归属和当前指针，维护类的成员数量回显、是否逐成员生成 MaintenanceStatus、停用残留和原生成功响应文本。响应或持久结构不同需按现场证据调整适配器。
