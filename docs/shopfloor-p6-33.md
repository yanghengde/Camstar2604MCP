# P6-33 变更包目标部署跟踪与部署状态管理

2026-12-15。新增两个 MCP 工具，接入三个主事务和 ActivateChangePkg 的固定 Load 事件。共 439 个工具，主事务覆盖 185/249，剩余 64 个。P6-32 分级 CSV 保留原始基线。[当前缺口](shopfloor-primary-gaps.csv) · [Swagger 契约摘录](shopfloor-p6-33-contract.json)

## 先核对本地证据

调用 get_change_package_deployment，传 package_name 和 package_id。核对包责任人、来源、目标、CPDeployment、TargetDeploymentHeader、TargetDeployment、CPActivation。按原 ID 关联，每组上限 20 条，超限停止。查询不调用领取任务事件，不读取目标系统凭据，不跨站连接。

delivery_status 仅用于目标交付状态。1 表示锁定，2 完成，3 错误，4 等待重新处理，5 待处理。导出、导入和包本身有独立的状态枚举。源端导出完成不能证明目标端激活。

## 准备与确认

prepare_change_package_deployment 需要 action、package_name、package_id、comments 和明确的 allow_async_effects=true。仅开放包责任人，拒绝审批、协作、额外签名和采集要求。各操作参数互斥。

| 操作 | 额外参数 | 范围和副作用 |
| --- | --- | --- |
| deploy · DeployChangePkg | target_system_id、workflow_id、workflow_revision、step_id、path_id、to_step_id | 仅打开的原包首次部署，单一非源目标，已有可核验成员，唯一前向默认路径。CLF 2750、2692 涉及选定目标、导出包与建模成员、自动移站，可能触发异步交付 |
| reprocess · TrackTargetDeployment | target_system_id、deployment_id、header_id、detail_ids | 仅已部署包的唯一全失败头，要求全部明细、相同目标、无其他持有人和对应的已完成导出。CLF 2714 按导出头和目标键定位，2749 按首条明细更新整头。只允许请求状态 4，不代填完成、失败或锁定，不自动重发 |
| activate · ActivateChangePkg | source_system_name、package_import_name、import_name、import_set_name | 在目标站点核对原包导入成功及待激活状态。固定 Load 按 CLF 2695、3079 取得本机文件和前置结果，计划仅绑定目录与文件的摘要并显示文件名。新请求名和导入集名不得冲突，ImportAction 固定 Abort，不覆盖。CLF 2754、2755 创建异步激活请求 |

展示完整计划并确认后，使用同一 plan_id 和 plan_digest 调用 execute_resource_change。重新核对来源、目标、版本及会话，仅提交一次。结果未知时用 reconcile_resource_change 查唯一标记、员工、事务历史和本地状态。deploy 还核对双导出名、目标和落站，reprocess 核对明细历史与整头状态，activate 核对请求名、导入集和冲突策略。

verified_success 只表示请求已核实，request_only=true。继续在对应站点只读查询实际交付和激活进度。证据缺失或异步过程已越过可验证状态时保留 unknown，人工核对后再处理，不重试原计划。

## 现场验收

本阶段只做离线契约和模拟测试。隔离环境先核对本地表关联、布尔值和原生预检回显，尤其是目标部署头 ParentId、导出键、Load 返回的本机 XML 文件以及历史 ParentId。经业务确认后使用测试包和隔离目标，逐步验证双导出及落站、全失败头的处理请求、目标站点激活和最终导入结果。禁止用生产包试写。
