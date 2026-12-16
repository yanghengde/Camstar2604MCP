# Excel 与 CSV 导入说明

适用范围为 Camstar MCP 的通用导入工具和网页制造助手。外部客户端请选择包含 Excel 工具的目录，文件必须能被服务进程读取。

## 从识别到导入

1. 调用 `inspect_excel_import(file_path, intent=用户目标)`。查看各工作表 `business_plan` 中的场景依据、候选对象、字段缺口和未映射列。可选 `check_existing=true` 会发起现场只读查询。检查上限为 120 个请求，近似建议仅从每类最多 100 个名称中抽样，不能替代身份核实。多匹配或查询不完整时请停止，补充名称、版本或核实后再预览。
2. 确认分阶段范围。多表以 `sheet_order` 为建议顺序，循环及受阻依赖见 `blocked_dependencies`。名称交集只用于排顺序，实际引用仍须在预览时按现场版本和对象 ID 解析。每次预览一个工作表的一个模型，最多 200 行。请勿将同一路线或 BOM 的明细拆开。
3. 调用 `preview_excel_import`，显式指定 `sheet_name`、`entity_type` 和 `mapping_json`。沿用本轮文件及识别结果的 `source_digest`。未识别的业务字段必须向用户说明。模板仅支持原始列名占位符。支持直接列映射和已确认的常量。默认只新建。主数据启用 `reuse_existing` 时只跳过写入字段一致的已有对象，字段冲突须重新核对。
4. 完整展示返回的 `summary`。核对计划涉及的对象、来源、补全规则、字段差异及删除影响。执行入口为 `execute_excel_import_plan(plan_id, plan_digest)`。网页使用 LangGraph 确认卡片。外部客户端须把 MCP elicitation 呈现给操作人员，禁止由模型自动勾选。无法交互时停止写入。旧路线导入执行入口同样需要确认。取消或修改后应重新预览，不能用之前的确认授权新方案。
5. 每阶段回读通过后再预览下一阶段。计划一小时内有效，仅可领取一次。多次写入无法跨请求回滚。结果不确定时先调用 `reconcile_excel_import_plan`。只有已停止且未尝试的剩余项满足现场校验时，才可用原文件和 `recovery_plan_id` 单独生成新预览。遇到请求结果未知且现场未证实完成时，须人工核对。
6. `get_excel_import_plan(plan_id, export_excel=true)` 可返回 Base64 编码的 Excel 执行报告。网页通过结果表格导出，另可导出回读核对表。

## 工艺路线示例

仅有工序号、工序名称等工艺明细时，先确认是否按单条线性路线建立，确认报工层级、命名和版本。使用识别结果中 `stage_templates` 的映射分别预览 Operations、Specs 和 Workflows。若前两者已有且核实可复用，可直接预览路线。以下是路线阶段的示例映射，名称和版本均需使用实际确认值。

```json
{
  "fields": {"sequence": "工序号", "step_name": "工序名称"},
  "templates": {"spec_name": "SPEC_{工序名称}"},
  "constants": {"workflow_name": "示例路线", "workflow_revision": "1", "spec_revision": "1"}
}
```

分支、返工、汇合及跨子路线关系不能从工序号推断。设备描述、质量要求、节拍和人员需求须另行确认业务含义及专用接口。工厂层级、工艺参数和质量检验表可识别并规划，本通用入口不直接写入这三种复合结构。

## 验证

使用项目 Python 环境运行 `python -m pytest tests/test_excel_planning.py tests/test_universal_excel_import.py`。隔离评测命令为 `python -m scripts.evaluate_excel_import`。添加 `--live` 使用已配置模型和合成工作簿，限制为只读识别，记录工具选择、场景判断和 Token 消耗。评测从四个导入相关工具中选择，向模型提供目标工作表的识别结果。该评测不衡量全目录选型、现场写入成功率或人工审批可靠性。
