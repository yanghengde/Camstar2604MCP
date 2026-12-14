# P6-26 配方执行、称配与采集

新增一个 MCP 工具，复用生产和质量两套确认计划。主事务覆盖从 166 增至 169，剩余 80。另增加 CollectDataPoints 的固定 Load 事件。见[审计](shopfloor-swagger-review.md)与[离线契约](shopfloor-p6-26-contract.json)。

## 配方

使用 prepare_recipe_execution 绑定加工中批次和容器的名称、实例 ID、主配方、清单、任务、规范 ID 与执行说明。仅处理当前规范唯一清单的首次单项任务。预检使用 execute=false。确认前核对版本、物料与数量，确认后通过 execute_production_station_transition 提交一次。使用 verify_production_transaction 按计划 ID 和摘要核查，未知禁止重发。

| 动作 | POST 路径 | 限制与回执 |
| --- | --- | --- |
| instruction | /api/ExecuteRecipeTask | 容器即批次，显式传 passed。仅普通指令，无自动推进、培训、附加采集或签名。核对 ExecuteTaskHistory 的配方、清单、任务与通过结果。 |
| dispense | /api/RecipeDispense | 目标容器属于批次。提供 material_id、product_id、uom_id、quantity，限无追踪单单位正整数首次全量发料。禁止替代、超发、秤联动和手动覆盖。逐层核对 ComponentIssueHistory、IssueHistoryDetail 和 IssueActualsHistory。 |

标准模型 RecipeIssueItem（7928）为抽象类型，尚未在现场确认具体子类。离线测试使用模拟扩展类型。预检缺少具体类型或返回基类时拒绝，类型名称本身无法证明继承关系。部署前须核对现场类型、物料关联、单位和发料去向。该工具不读取电子秤。

## 质量活动采集

仅支持阶段 45 的质量活动首次采集。先用 get_quality_process_object_context 的 collect_points 查看 points，再用 prepare_quality_process_object 同一动作传 collection_id 和 point_values。键为原点位 ID，值为样本数组，须覆盖全表，同组等长，每点满足最低数量且最多 20 个，整表最多 200 个。

固定 POST /api/CollectDataPoints/PerformEvent 的 Load 校验员工、活动归属、采集组、点位和空样本。确认后 execute_quality_transaction 单次提交 /api/CollectDataPoints。inspect_quality_transaction 返回历史候选，需人工逐点核对，不自动确认成功、判定合格或重试。

## 验收

已核对 Swagger 并进行模拟测试，未提交现场业务事务。测试环境需分别验证指令失败结果入账、称配实际去向、样本编号和值，并核对签名、权限和重复提交拦截。
