# MCP 工具索引

[业务能力与验收边界](capabilities.md) · [返回 README](../README.md)

当前源码注册 474 个工具，`get_capabilities()` 默认列出 441 个。另有 27 个未默认展示的入口和 6 个已禁用的兼容入口。数量按工具名统计，不能用于推算业务覆盖率或现场验收率。

按名称搜索本页，再用 `get_capabilities(tool_name="prepare_object_hold")` 查询参数与限制。下表按工具策略分类，准备计划可能归入读取，实际提交需要另查执行工具。

| 分组 | 范围 | 读取 | 创建 | 更新 | 删除 | 默认展示 |
|---|---|---:|---:|---:|---:|---:|
| [quality](#quality) | 质量、NCR、CAPA、检验与抽样/SPC | 101 | 1 | 9 | 0 | 111 |
| [collection](#collection) | 数据采集定义、参数维护与采集执行 | 13 | 0 | 7 | 0 | 20 |
| [material](#material) | BOM 与用料 | 26 | 2 | 11 | 1 | 40 |
| [resource](#resource) | 工厂建模、设备资源与工序资源配置 | 53 | 2 | 5 | 1 | 61 |
| [workflow](#workflow) | 工艺路线 | 11 | 1 | 5 | 2 | 19 |
| [spec](#spec) | 规格与工序配置 | 15 | 1 | 6 | 1 | 23 |
| [operation](#operation) | 操作定义 | 7 | 1 | 4 | 1 | 13 |
| [product](#product) | 产品 | 6 | 1 | 1 | 1 | 9 |
| [mfgorder](#mfgorder) | 工单及现场进度 | 17 | 4 | 4 | 1 | 26 |
| [container](#container) | 容器与生产事务 | 38 | 2 | 19 | 0 | 59 |
| [reference](#reference) | 基础资料与原因码 | 20 | 4 | 4 | 4 | 32 |
| [query](#query) | 查询服务 | 11 | 0 | 1 | 0 | 12 |
| [excel](#excel) | 表格导入 | 8 | 0 | 3 | 0 | 11 |
| [system](#system) | 系统与能力发现 | 4 | 0 | 1 | 0 | 5 |

## quality

质量、NCR、CAPA、检验与抽样/SPC

**读取（101）**

`analyze_spc_attributes`、`analyze_spc_history`、`analyze_spc_series`、`check_sampling_plan_configuration`、`find_quality_execution_candidates`、`find_spc_trend`、`generate_spc_example`、`get_container_inspection_history`、`get_container_inspection_tasks`、`get_container_quality_context`、`get_current_sampling_status`、`get_inspection_result_history`、`get_inspection_test_definition`、`get_ncr_escalation_options`、`get_nonconformance_report`、`get_production_event_label_context`、`get_quality_api_inventory`、`get_quality_approval_context`、`get_quality_approval_history`、`get_quality_approval_template`、`get_quality_closure_options`、`get_quality_event_closure_context`、`get_quality_event_data_context`、`get_quality_event_extension_context`、`get_quality_event_log_context`、`get_quality_event_triage_context`、`get_quality_event_update_context`、`get_quality_history`、`get_quality_object_details`、`get_quality_process_object_context`、`get_quality_reference_details`、`get_quality_transaction_candidates`、`get_quality_transaction_plan`、`get_quantity_loss_scope`、`get_sampling_lot_details`、`get_sampling_lot_history`、`get_sampling_lot_maintenance_history`、`get_sampling_lot_readiness`、`get_sampling_lot_scrap_readiness`、`get_sampling_reference_definition`、`get_spc_annotation_context`、`get_spc_native_readiness`、`get_spc_parameter_trend`、`get_spc_test_chart_display`、`get_spc_violation_context`、`inspect_quality_transaction`、`inspect_spc_modeling_test`、`list_approval_date_delegations`、`list_nonconformance_reports`、`list_quality_issues`、`list_quality_objects`、`list_quality_references`、`list_spc_data_sources`、`prepare_capa`、`prepare_capa_approval_revision`、`prepare_capa_closure`、`prepare_container_inspection`、`prepare_container_quantity_loss`、`prepare_current_sampling_status_update`、`prepare_inspection_definition`、`prepare_inspection_quality_event`、`prepare_lot_inspection`、`prepare_ncr_escalation`、`prepare_nonconformance_report`、`prepare_object_hold`、`prepare_product_sampling_plan`、`prepare_production_event_labels`、`prepare_quality_approval_action`、`prepare_quality_approval_assignment`、`prepare_quality_approval_decision`、`prepare_quality_approval_delegation`、`prepare_quality_approval_delegation_batch`、`prepare_quality_event_checklist_assignment`、`prepare_quality_event_closure`、`prepare_quality_event_creation`、`prepare_quality_event_data_update`、`prepare_quality_event_draft_deletion`、`prepare_quality_event_draft_update`、`prepare_quality_event_extension`、`prepare_quality_event_log_append`、`prepare_quality_event_open`、`prepare_quality_event_reassignment`、`prepare_quality_event_submission`、`prepare_quality_event_triage`、`prepare_quality_event_update`、`prepare_quality_lifecycle_action`、`prepare_quality_ncr_closure`、`prepare_quality_process_object`、`prepare_related_container_quantity_loss`、`prepare_sampling_lot_completion`、`prepare_sampling_lot_create`、`prepare_sampling_lot_rework`、`prepare_sampling_lot_scrap`、`prepare_sampling_lot_update`、`prepare_sampling_reference_definition`、`prepare_spc_annotation`、`prepare_spc_modeling_test`、`prepare_spc_violation`、`preview_sampling_table_lookup`、`reconcile_quality_execution`、`validate_quality_event_creation`

**创建（1）**

`execute_spc_modeling_test`

**更新（9）**

`component_defect`、`container_defect`、`execute_checklist`、`execute_quality_transaction`、`hold_container`、`release_container`、`review_quality_transaction`、`rework`、`update_spc_test_chart_display`

## collection

数据采集定义、参数维护与采集执行

**读取（13）**

`get_collection_submission_plan`、`get_container_collection_history`、`get_container_collection_requirements`、`get_data_collection_change_plan`、`get_data_collection_details`、`get_grouped_collection_history`、`list_data_collections`、`prepare_data_collection_binding`、`prepare_data_collection_definition`、`preview_container_data_collection`、`reconcile_collection_submission`、`validate_collection_values`、`validate_grouped_collection_values`

**更新（7）**

`collect_container_data`、`execute_data_collection_change`、`reconcile_data_collection_change`、`recover_collection_submission_attempt`、`resolve_collection_submission_outcome`、`review_data_collection_change`、`verify_collection_submission`

## material

BOM 与用料

**读取（26）**

`compare_bom_versions`、`count_catalog_items`、`get_bom_change_plan`、`get_bom_details`、`get_bulk_modeling_create_plan`、`get_catalog_contract`、`get_catalog_item`、`get_component_issue_difference_reasons`、`get_component_issue_history`、`get_component_issue_plan`、`get_component_requirement`、`get_product_material_requirements`、`list_catalog_items`、`prepare_bom_change`、`prepare_bulk_component_issue`、`prepare_bulk_modeling_create`、`prepare_component_correction`、`prepare_component_issue`、`prepare_hv_component`、`prepare_inventory_empty`、`prepare_product_bom_binding`、`preview_bulk_component_issue`、`preview_component_distribution`、`preview_component_issue`、`reconcile_bulk_modeling_create_plan`、`request_catalog_selection_values`

**创建（2）**

`create_catalog_item`、`execute_bulk_modeling_create`

**更新（11）**

`execute_bom_change`、`issue_components`、`perform_catalog_maintenance_event`、`reconcile_bom_change`、`reconcile_component_issue`、`recover_component_issue_attempt`、`resolve_component_issue_outcome`、`review_bom_change`、`revise_catalog_item`、`update_catalog_item`、`update_catalog_maintenance`

**删除（1）**

`delete_catalog_item`

## resource

工厂建模、设备资源与工序资源配置

**读取（53）**

`count_factory_modeling_objects`、`get_change_package_context`、`get_change_package_deployment`、`get_employee_training_records`、`get_export_import_progress`、`get_factory_modeling_contract`、`get_factory_modeling_object`、`get_inline_spc_context`、`get_maintenance_class_activation`、`get_mfg_operation_comments`、`get_page_role_permissions`、`get_remote_start_context`、`get_resource_change_plan`、`get_resource_collection_history`、`get_resource_details`、`get_resource_group_details`、`get_resource_history`、`get_resource_operational_state`、`get_resource_part_request`、`get_resource_throughput_history`、`get_rpt_control_limits`、`get_spec_resource_context`、`get_transaction_reversal_context`、`list_export_import_queue`、`list_factory_hierarchy`、`list_factory_modeling_objects`、`list_resource_groups`、`list_resources`、`prepare_activity_checklist`、`prepare_business_process_move`、`prepare_change_package`、`prepare_change_package_approval`、`prepare_change_package_deployment`、`prepare_change_package_status`、`prepare_change_package_status_batch`、`prepare_export_import_control`、`prepare_mfg_operation_comment`、`prepare_model_transfer`、`prepare_part_lifecycle`、`prepare_resource_activation`、`prepare_resource_change`、`prepare_resource_class_activation`、`prepare_resource_collection`、`prepare_resource_hv_setup`、`prepare_resource_log_entry`、`prepare_resource_maintenance_completion`、`prepare_resource_part_request`、`prepare_resource_repair`、`prepare_resource_setup`、`prepare_resource_throughput`、`prepare_rpt_control_limits_update`、`prepare_signalr_broadcast`、`request_factory_modeling_selection_values`

**创建（2）**

`create_factory_hierarchy_node`、`create_factory_modeling_object`

**更新（5）**

`execute_resource_change`、`reconcile_resource_change`、`review_resource_change`、`update_factory_hierarchy_node`、`update_factory_modeling_object`

**删除（1）**

`delete_factory_modeling_object`

## workflow

工艺路线

**读取（11）**

`check_modeling_integrity`、`compare_modeling_versions`、`get_workflow`、`get_workflow_step`、`get_workflow_structure`、`get_workflows_count`、`list_workflow_steps`、`list_workflows`、`prepare_workflow_route_change`、`preview_workflow_copy`、`request_workflow_selection_values`

**创建（1）**

`create_workflow`

**更新（5）**

`add_spec_step_to_workflow`、`connect_workflow_steps`、`rebuild_workflow_route`、`update_workflow`、`update_workflow_step`

**删除（2）**

`delete_workflow`、`delete_workflow_steps`

## spec

规格与工序配置

**读取（15）**

`download_document_file`、`get_spec`、`get_spec_details`、`get_spec_documents`、`get_spec_maintenance_contract`、`get_spec_revision_plan`、`get_spec_transaction_requirements`、`get_spec_usage`、`get_specs_count`、`list_specs`、`prepare_spec_revision`、`reconcile_spec_revision`、`request_selection_values`、`request_spec_maintenance_selection_values`、`verify_document_upload`

**创建（1）**

`create_spec`

**更新（6）**

`execute_spec_revision`、`perform_spec_maintenance_advanced_event`、`perform_spec_maintenance_event`、`review_spec_revision`、`update_spec`、`update_spec_maintenance`

**删除（1）**

`delete_spec`

## operation

操作定义

**读取（7）**

`get_operation`、`get_operation_details`、`get_operation_maintenance_contract`、`get_operations_count`、`list_operations`、`request_operation_maintenance_selection_values`、`request_operation_selection_values`

**创建（1）**

`create_operation`

**更新（4）**

`perform_operation_maintenance_advanced_event`、`perform_operation_maintenance_event`、`update_operation`、`update_operation_maintenance`

**删除（1）**

`delete_operation`

## product

产品

**读取（6）**

`get_product`、`get_product_details`、`get_product_process`、`get_products_count`、`list_products`、`request_product_selection_values`

**创建（1）**

`create_product`

**更新（1）**

`update_product`

**删除（1）**

`delete_product`

## mfgorder

工单及现场进度

**读取（17）**

`check_mfgorder_readiness`、`get_mfgorder`、`get_mfgorder_completion_readiness`、`get_mfgorder_details`、`get_mfgorder_execution`、`get_mfgorder_production_summary`、`get_mfgorder_progress`、`get_mfgorder_task_history`、`get_mfgorder_task_plan`、`get_mfgorder_tasks`、`get_mfgorders_count`、`get_production_reports`、`get_production_worktime`、`list_mfgorders`、`prepare_mfgorder_task_result`、`preview_mfgorder_task_result`、`request_mfgorder_selection_values`

**创建（4）**

`create_mfgorder`、`record_mfgorder_completion`、`record_production_labor`、`record_production_report`

**更新（4）**

`execute_mfgorder_task_result`、`recover_mfgorder_task_attempt`、`resolve_mfgorder_task_outcome`、`update_mfgorder`

**删除（1）**

`delete_mfgorder`

## container

容器与生产事务

**读取（38）**

`get_bulk_container_start_plan`、`get_container_auxiliary_history`、`get_container_details`、`get_container_genealogy`、`get_container_history`、`get_container_throughput_history`、`get_container_throughput_plan`、`get_container_trace`、`get_container_transfer_plan`、`get_moveout_diagnostics`、`get_production_activity`、`get_production_labor_submission`、`prepare_batch_start`、`prepare_bulk_container_start`、`prepare_container_association`、`prepare_container_auxiliary_action`、`prepare_container_batch`、`prepare_container_combination`、`prepare_container_disassociation`、`prepare_container_relocation`、`prepare_container_serialization`、`prepare_container_slitting`、`prepare_container_split`、`prepare_container_start_extension`、`prepare_container_throughput`、`prepare_electronics_transaction`、`prepare_production_activity`、`prepare_production_labor_submission`、`prepare_production_reject`、`prepare_production_station_transition`、`prepare_recipe_execution`、`preview_container_associate`、`preview_container_combine`、`preview_container_disassociate`、`preview_container_split`、`reconcile_bulk_container_start_plan`、`reconcile_container_transfer_plan`、`request_container_start_selection_values`

**创建（2）**

`container_start`、`execute_bulk_container_start`

**更新（19）**

`change_container_quantity`、`container_move`、`container_move_in`、`container_move_out`、`execute_container_association`、`execute_container_combination`、`execute_container_disassociation`、`execute_container_split`、`execute_container_task`、`execute_container_throughput`、`execute_production_labor_submission`、`execute_production_reject`、`execute_production_station_transition`、`recover_container_throughput_attempt`、`recover_container_transfer_attempt`、`resolve_container_transfer_outcome`、`review_container_throughput`、`verify_production_labor_submission`、`verify_production_transaction`

## reference

基础资料与原因码

**读取（20）**

`get_container_level`、`get_container_level_schema`、`get_container_levels_count`、`get_mfgline`、`get_mfglines_count`、`get_numbering_rule`、`get_numbering_rules_count`、`get_producttype`、`get_producttypes_count`、`get_uom`、`get_uom_conversion`、`list_container_levels`、`list_mfglines`、`list_numbering_rules`、`list_production_reasons`、`list_producttypes`、`list_uoms`、`request_container_level_selection_values`、`request_mfgline_selection_values`、`request_producttype_selection_values`

**创建（4）**

`create_container_level`、`create_mfgline`、`create_producttype`、`create_uom`

**更新（4）**

`update_container_level`、`update_mfgline`、`update_producttype`、`update_uom`

**删除（4）**

`delete_container_level`、`delete_mfgline`、`delete_producttype`、`delete_uom`

## query

查询服务

**读取（11）**

`execute_adhoc_query`、`execute_advanced_query`、`execute_camstar_read_plan`、`execute_query_inquiry`、`execute_user_query`、`get_camstar_read_metadata`、`get_query_service_schema`、`list_query_services`、`request_query_selection_values`、`run_camstar_read_template`、`search_camstar_read_tools`

**更新（1）**

`execute_query_inquiry_event`

## excel

表格导入

**读取（8）**

`get_excel_import_plan`、`get_workflow_import_plan`、`inspect_excel_import`、`parse_excel_schema`、`preview_excel_import`、`preview_workflow_import`、`reconcile_excel_import_plan`、`reconcile_workflow_import_plan`

**更新（3）**

`execute_excel_import_plan`、`execute_workflow_import_plan`、`import_workflows_from_excel`

## system

系统与能力发现

**读取（4）**

`get_capabilities`、`get_mcp_server_status`、`get_shopfloor_transaction_context`、`load_tool_group`

**更新（1）**

`reconcile_transaction_batch`

## 未默认展示的入口

这些名称可单独查询。调用前需核对具体用途及限制。

`create_document_with_file`、`delete_mfgline_by_odata_key`、`delete_mfgorder_by_odata_key`、`delete_operation_by_odata_key`、`delete_product_by_odata_key`、`delete_producttype_by_odata_key`、`delete_spec_by_odata_key`、`delete_workflow_by_odata_key`、`execute_approved_shopfloor_transaction`、`get_mfgline_by_odata_key`、`get_mfgorder_by_odata_key`、`get_operation_by_odata_key`、`get_product_by_odata_key`、`get_producttype_by_odata_key`、`get_spec_by_odata_key`、`get_workflow_by_odata_key`、`inspect_shopfloor_form`、`stage_modeling_file`、`update_mfgline_by_odata_key`、`update_mfgorder_by_odata_key`、`update_operation_by_odata_key`、`update_product_by_odata_key`、`update_producttype_by_odata_key`、`update_query_inquiry`、`update_shopfloor_instance`、`update_spec_by_odata_key`、`update_workflow_by_odata_key`

## 已禁用的兼容入口

集合 PATCH 可能创建对象或升版。普通字段更新请查询对应的 `update_*` 工具，核实实例 ID 并在提交后回读。

`patch_mfgline`、`patch_mfgorder`、`patch_product`、`patch_producttype`、`patch_spec`、`patch_workflow`
