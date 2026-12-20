"""Static task catalogs. Explicit membership prevents new tools silently widening a role."""

from functools import lru_cache


def _tools(names):
    return frozenset(names.split())


ROLE_LABELS = {
    "orders": "工单与报工", "production": "容器与生产执行", "maintenance": "设备维护",
    "quality": "质量与检验", "materials": "物料与投料", "modeling": "主数据建模",
    "engineering": "工艺工程",
}

# Avoid pointing fixed-list clients at unavailable alternatives.
ROLE_HINTS = {
    "verify_document_upload": "只读。preflight 用于独立排查上传契约或重名冲突，不上传。verify 用于提交后核验日志与下载摘要，不重发。",
    "create_document_with_file": "用户已授权正式创建且提供 filename 和 content_base64 时使用，单次提交并检查新文档和下载摘要。解码后最多 10 MiB。结果未知只核验，不重发。",
    "get_component_requirement": "按容器及需求对象名查询组件需求。产品名不能替代需求对象名。准备投料按模式使用 prepare_component_issue 或 prepare_bulk_component_issue。",
    "get_mfgorder_execution": "查前置、后置流程执行情况，未指定深度时只传 mfgorder_name，沿用默认 info_depth。",
    "get_container_trace": "查直接父子关系用默认 section=all。仅明确限定特定范围时更改 section。多层用 get_container_genealogy。",
    "get_sampling_lot_scrap_readiness": "仅判断报废条件。已有批名及损失原因且明确要求准备报废时，直接用 prepare_sampling_lot_scrap。",
    "prepare_sampling_lot_scrap": "准备整批报废直接传 lot_name 和 loss_reason_name，内含前置校验，不必先查 readiness。仅生成计划，正式执行会全量扣量，须另行确认。结果未知不重试。",
    "prepare_container_quantity_loss": "已给单容器、损失原因、数量、关闭和吞吐选项时直接准备，内含校验。loss_quantity 用十进制字符串。多容器先查 get_quantity_loss_scope。仅生成计划，不提交。",
    "prepare_component_issue": "模式 1、3、4、5 的投料计划入口，模式 2 用 prepare_bulk_component_issue。传容器、产品、版本与 qty，内含校验。模式5不传 issue_control。部分量需差异原因。仅生成计划，不提交。",
    "preview_component_issue": "只试算单项投料，不生成可提交计划。需要计划用 prepare_component_issue。",
    "execute_user_query": "按已知 User Query 名称执行，使用定义参数，不接受临时 SQL。",
    "get_container_collection_history": "查容器采集记录。按组查询用 get_grouped_collection_history。",
    "prepare_production_station_transition": "按 action 准备分步进站或出站，仅生成计划，不提交。",
    "get_spc_parameter_trend": "按历史记录 ID 查 SPC 参数趋势，不代表生产放行。",
    "get_quality_approval_history": "查既有审批记录，不能替代审批或授权。",
    "prepare_quality_event_draft_update": "只修改未提交草稿，字段放在 changes。仅准备计划。正式事件用 prepare_quality_event_update。",
    "prepare_quality_event_update": "正式事件文字字段直接传入，不代填备注。仅准备计划。草稿用 prepare_quality_event_draft_update。",
    "get_factory_modeling_object": "按实体与键取普通工厂建模对象，字段规则见 get_factory_modeling_contract。",
    "list_factory_modeling_objects": "列出普通工厂建模对象，按实体筛选。单条用 get_factory_modeling_object。",
    "get_factory_modeling_contract": "查询普通工厂建模字段和操作条件，不执行维护或变更包事务。",
    "request_factory_modeling_selection_values": "按工厂实体与选择表达式查询可选值，不修改数据。",
    "list_production_reasons": "按 kind 和 filter_expr 筛选生产原因。报废与损失原因属于不同实体。",
    "get_spec": "按实例键查规范。摘要用 view=summary，文档用 get_spec_documents。",
    "list_workflow_steps": "按 workflow_id 列出工步。完整路线用 get_workflow_structure，单步用 get_workflow_step。",
    "get_workflow_structure": "按工作流 ID 查步骤、分支、返工路径和嵌套流程。只查工步用 list_workflow_steps。",
}

ROLES = {
    "orders": _tools("""
        get_mfgorder get_mfgorder_progress get_mfgorder_production_summary get_mfgorder_execution
        get_mfgorder_tasks get_mfgorder_task_history check_mfgorder_readiness get_mfgorder_completion_readiness
        run_camstar_read_template execute_user_query get_production_reports get_production_worktime
        get_production_labor_submission get_container_history get_product_process get_spec_documents
        preview_mfgorder_task_result prepare_mfgorder_task_result get_mfgorder_task_plan execute_mfgorder_task_result
        recover_mfgorder_task_attempt resolve_mfgorder_task_outcome
    """),
    "production": _tools("""
        get_container_details get_container_history get_container_trace get_container_genealogy
        get_moveout_diagnostics get_container_collection_requirements get_container_inspection_tasks
        get_container_inspection_history get_grouped_collection_history get_container_collection_history
        preview_container_split prepare_container_split execute_container_split preview_container_combine
        prepare_container_combination execute_container_combination prepare_container_association
        execute_container_association get_container_transfer_plan reconcile_container_transfer_plan
        prepare_container_start_extension prepare_production_station_transition execute_production_station_transition
        get_mfgorder_progress check_mfgorder_readiness
    """),
    "maintenance": _tools("""
        list_resources list_resource_groups get_resource_details get_resource_operational_state
        get_resource_group_details get_resource_throughput_history get_resource_history
        get_resource_collection_history get_maintenance_class_activation prepare_resource_class_activation
        prepare_resource_maintenance_completion prepare_resource_activation prepare_resource_setup
        prepare_resource_log_entry prepare_resource_repair get_resource_part_request prepare_resource_part_request
        get_resource_change_plan execute_resource_change reconcile_resource_change review_resource_change
        get_export_import_progress list_export_import_queue
    """),
    "quality": _tools("""
        get_current_sampling_status get_sampling_lot_details get_sampling_lot_scrap_readiness
        prepare_sampling_lot_scrap prepare_sampling_lot_rework get_quality_approval_history
        list_spc_data_sources find_spc_trend generate_spc_example
        get_spc_parameter_trend get_spc_native_readiness get_spc_test_chart_display
        get_quality_event_closure_context list_approval_date_delegations get_container_inspection_tasks
        get_container_inspection_history get_container_details get_moveout_diagnostics get_quantity_loss_scope
        prepare_container_quantity_loss prepare_quality_event_draft_update prepare_quality_event_update
        inspect_quality_transaction get_quality_transaction_plan execute_quality_transaction
        reconcile_quality_execution review_quality_transaction
    """),
    "materials": _tools("""
        get_bom_details get_product_material_requirements get_component_requirement get_uom_conversion list_uoms
        preview_component_issue prepare_component_issue preview_bulk_component_issue prepare_bulk_component_issue
        get_component_issue_plan issue_components reconcile_component_issue get_component_issue_history
        recover_component_issue_attempt resolve_component_issue_outcome get_component_issue_difference_reasons
        get_bom_change_plan prepare_bom_change prepare_product_bom_binding execute_bom_change
        reconcile_bom_change review_bom_change get_container_details
    """),
    "modeling": _tools("""
        get_product list_producttypes get_products_count create_producttype get_uom_conversion list_uoms
        request_container_level_selection_values request_operation_maintenance_selection_values
        request_operation_selection_values get_operation update_operation update_operation_maintenance
        get_numbering_rules_count list_production_reasons stage_modeling_file create_document_with_file
        list_factory_modeling_objects get_factory_modeling_object get_factory_modeling_contract
        request_factory_modeling_selection_values verify_document_upload
    """),
    "engineering": _tools("""
        get_product_process get_product get_spec get_spec_usage get_spec_documents get_spec_resource_context
        get_spec_transaction_requirements list_workflow_steps get_workflow_structure get_workflow_step
        preview_workflow_import get_workflow_import_plan execute_workflow_import_plan reconcile_workflow_import_plan
        get_spec_revision_plan prepare_spec_revision execute_spec_revision review_spec_revision reconcile_spec_revision
        check_mfgorder_readiness
    """),
}


@lru_cache(maxsize=128)
def role_names(profile):
    return frozenset().union(*(ROLES[key] for key in profile[5:].split(",")))


def role_instructions(profile):
    keys = profile[5:].split(",")
    labels = "、".join(ROLE_LABELS[key] for key in keys)
    guidance = ""
    if "materials" in keys:
        guidance += "准备投料时，所需参数已明确则使用对应模式的准备入口，预览和查询不能生成投料计划。"
    if "modeling" in keys:
        guidance += "文件预检、独立暂存和正式建文档是不同操作，按用户授权的目的选择。"
    return (f"{labels}固定目录。仅使用 tools/list 列出的工具。缺少所需能力时说明范围，不得用相似写操作代替。"
            "读取 mcp.data、mcp.status 和 mcp.next_action。仅 retryable=true 可重试读取。"
            "计划准备不等于执行，写入需明确授权。结果未知只核验，不重发。达到停止条件后结束。" + guidance)

