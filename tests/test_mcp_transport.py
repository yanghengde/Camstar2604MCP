"""Integration coverage for the external MCP Streamable HTTP endpoint."""

import json

from fastapi.testclient import TestClient
from mcp.types import LATEST_PROTOCOL_VERSION
from tools.catalog_modeling import EQUIPMENT_ENTITIES, ORDER_SHIPPING_ENTITIES, PERSONNEL_ENTITIES, QUALITY_TEMPLATES, REPAIR_ENTITIES
from tools.facility_catalog import SERVICES as FACILITY_SERVICES
from tools.query_report_catalog import SERVICES as QUERY_REPORT_SERVICES

import web.app as app_module


def _headers(token: str | None = None) -> dict[str, str]:
    headers = {
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _initialize_request() -> dict[str, object]:
    return {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            # Verify backwards compatibility as well as the current SDK.
            "protocolVersion": "2025-11-25",
            "capabilities": {},
            "clientInfo": {"name": "pytest", "version": "1.0"},
        },
    }


def test_enabled_transport_requires_api_key(monkeypatch):
    monkeypatch.setattr(app_module, "ENABLE_MCP_HTTP", True)
    monkeypatch.setattr(app_module, "MCP_API_KEY", "")

    try:
        app_module.create_app()
    except RuntimeError as exc:
        assert "MCP_API_KEY" in str(exc)
    else:
        raise AssertionError("MCP HTTP must not start without authentication")


def test_streamable_http_auth_initialize_list_and_call(monkeypatch):
    async def no_register() -> None:
        return None

    monkeypatch.setattr(app_module, "ENABLE_MCP_HTTP", True)
    monkeypatch.setattr(app_module, "MCP_API_KEY", "integration-secret")
    monkeypatch.setattr(app_module, "MCP_ALLOWED_HOSTS", ["testserver:*"])
    monkeypatch.setattr(app_module, "MCP_ALLOWED_ORIGINS", [])
    monkeypatch.setattr(app_module, "AGENT_ENGINE", "legacy")
    monkeypatch.setattr(app_module, "register_tools", no_register)
    monkeypatch.setattr(app_module, "init_memory", lambda: None)

    app = app_module.create_app()
    with TestClient(app) as client:
        unauthorized = client.post(
            "/mcp/", json=_initialize_request(), headers=_headers()
        )
        assert unauthorized.status_code == 401

        initialized = client.post(
            "/mcp/",
            json=_initialize_request(),
            headers=_headers("integration-secret"),
        )
        assert initialized.status_code == 200
        init_result = initialized.json()["result"]
        assert init_result["protocolVersion"] == "2025-11-25"
        assert init_result["serverInfo"]["name"] == "CamstarModeling"
        assert "run_camstar_read_template" in init_result["instructions"]
        assert "execute_adhoc_query是兜底" in init_result["instructions"]

        listed = client.post(
            "/mcp/",
            json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            headers=_headers("integration-secret"),
        )
        assert listed.status_code == 200
        listed_tools = {tool["name"]: tool["inputSchema"] for tool in listed.json()["result"]["tools"]}
        context_name = 'get_shopfloor_transaction_context'
        assert {'request_draft','offline','include_candidates','selection_context'} <= set(
            listed_tools[context_name]['properties'])
        offline = client.post(
            '/mcp/', headers=_headers('integration-secret'),
            json={'jsonrpc':'2.0','id':40,'method':'tools/call',
                  'params':{'name':context_name,'arguments':{'service':'MoveTxn','offline':True,
                            'request_draft':{'container':{'instanceId':'1'*16}}}}},
        ).json()['result']
        assert not offline['isError']
        result = json.loads(offline['content'][0]['text'])
        assert result['contract']['draft']['shape_checked'] and not result['submitted']
        assert {'prepare_container_relocation', 'prepare_container_serialization', 'prepare_batch_start'} <= set(listed_tools)
        assert {'prepare_inventory_empty','prepare_hv_component'} <= set(listed_tools)
        assert {'get_rpt_control_limits','prepare_rpt_control_limits_update','get_change_package_deployment','prepare_change_package_deployment','prepare_change_package_approval','prepare_activity_checklist','prepare_business_process_move','prepare_change_package_status','prepare_change_package_status_batch','prepare_change_package','get_change_package_context'} <= listed_tools.keys()
        assert {'next','set_pending'} <= set(listed_tools['prepare_production_activity']['properties']['action']['enum'])
        assert {'get_production_activity','prepare_production_activity','prepare_recipe_execution','get_mfg_operation_comments','prepare_mfg_operation_comment','prepare_resource_log_entry','prepare_object_hold','prepare_production_event_labels'} <= listed_tools.keys()
        assert 'prepare_container_batch' in listed_tools
        assert {'prepare_container_start_extension','prepare_container_slitting'} <= set(listed_tools)
        assert {'get_quality_event_extension_context','prepare_quality_event_extension'} <= set(listed_tools)
        assert 'get_quality_transaction_candidates' in listed_tools
        assert 'get_quality_process_object_context' in listed_tools
        assert 'prepare_quality_process_object' in listed_tools
        assert 'get_quality_event_closure_context' in listed_tools
        assert {'prepare_model_transfer', 'prepare_signalr_broadcast', 'get_inline_spc_context', 'get_transaction_reversal_context', 'get_remote_start_context', 'get_page_role_permissions'} <= listed_tools.keys()
        assert 'list_export_import_queue' in listed_tools
        assert 'prepare_export_import_control' in listed_tools
        assert 'get_export_import_progress' in listed_tools
        assert 'get_production_event_label_context' in listed_tools
        assert 'prepare_quality_lifecycle_action' in listed_tools
        assert 'rework' in listed_tools
        assert 'get_resource_part_request' in listed_tools
        assert {'get_maintenance_class_activation','prepare_resource_class_activation','prepare_resource_hv_setup'} <= listed_tools.keys()
        assert 'prepare_part_lifecycle' in listed_tools
        assert {'issue','complete'} <= set(listed_tools['prepare_resource_part_request']['properties']['action']['enum'])
        assert 'prepare_resource_part_request' in listed_tools
        repair = listed_tools['prepare_resource_repair']['properties']
        assert {'progress', 'cancel'} <= set(repair['action']['enum'])
        assert {'to_stage_name', 'to_stage_sequence'} <= repair.keys()
        assert set(listed_tools['component_defect']['required']) == {
            'container_name', 'container_instance_id', 'issue_actual_history_id', 'product_name',
            'product_revision', 'reason_code_name', 'defect_count'}
        from core.catalog_reads import READ_ENTITIES, REFERENCE_READS, PROJECTED, FORM_PROJECTIONS, REASON_MAINTENANCE
        from tools.catalog_changes import CREATABLE, UPDATABLE
        from tools.catalog_dispatch import BASES
        from tools.catalog_deletion import ENABLED as DELETABLE, guarded
        from scripts.audit_modeling_p3 import choices
        from tools.electronics_catalog import SERVICES as electronics
        for tool in ('list_catalog_items', 'get_catalog_item', 'create_catalog_item', 'update_catalog_item',
                     'delete_catalog_item', 'count_catalog_items', 'request_catalog_selection_values',
                     'get_catalog_contract', 'update_catalog_maintenance', 'perform_catalog_maintenance_event'):
            assert electronics.keys() <= choices(listed_tools[tool]['properties']['entity'])
        assert {'ES_BOMs', 'ES_ProductionBOMs', 'ES_NPIJobs'} <= choices(
            listed_tools['revise_catalog_item']['properties']['entity'])
        for tool in ('list_catalog_items', 'get_catalog_item', 'create_catalog_item', 'update_catalog_item',
                     'revise_catalog_item', 'delete_catalog_item', 'count_catalog_items', 'request_catalog_selection_values'):
            allowed = choices(listed_tools[tool]['properties']['entity'])
            if tool in ('list_catalog_items', 'get_catalog_item', 'count_catalog_items', 'request_catalog_selection_values'):
                if tool in ('list_catalog_items', 'get_catalog_item'):
                    impact = REASON_MAINTENANCE if tool == 'get_catalog_item' else set()
                    assert PROJECTED & allowed == READ_ENTITIES | REFERENCE_READS | impact
                else:
                    assert FORM_PROJECTIONS <= allowed
            else:
                if tool in ('create_catalog_item', 'update_catalog_item'):
                    assert BASES <= allowed and 'concrete_entity' in listed_tools[tool]['properties']
                from tools import catalog_approved as approved
                expected = {'create_catalog_item': CREATABLE | ((BASES | approved.CREATE) & PROJECTED),
                            'update_catalog_item': UPDATABLE | ((BASES | approved.UPDATE) & PROJECTED),
                            'delete_catalog_item': (DELETABLE | guarded.ENTITIES | guarded.typed.ROUTES | approved.DELETE) & PROJECTED, 'revise_catalog_item': {'isImages', 'Bills', 'ProcessLists', 'MaintenanceReqs', 'RevisionedObjectEntitySubEntities'}}
                assert PROJECTED.intersection(allowed) == expected.get(tool, set())
        assert 'deletion_impact' in listed_tools['get_catalog_item']['properties']['view']['enum']
        assert PROJECTED <= choices(listed_tools['get_catalog_contract']['properties']['entity'])
        tool_names = listed_tools.keys()
        assert "container_start" in tool_names
        assert "get_mcp_server_status" in tool_names
        entities = {"ElectronicProcedures", "TaskLists", "MfgOrderProcedures", "MfgOrderTaskLists",
                    "SchedulingRoutes", "ERPRoutes", "BillOfProcesses", "ProductionProcesses",
                    "Setups", "DateReqs", "RecurringDateReqs", "ThruputReqs",
                    "ChecklistTemplates", "ProcessModelTemplates", "PrinterLabelDefinitions"}
        for name in ("list_catalog_items", "get_catalog_item", "create_catalog_item", "update_catalog_item",
                     "revise_catalog_item", "delete_catalog_item"):
            entity_schema = str(listed_tools[name]["properties"]["entity"])
            supported = entities
            if name != "revise_catalog_item":
                supported = entities | EQUIPMENT_ENTITIES | QUALITY_TEMPLATES | PERSONNEL_ENTITIES | ORDER_SHIPPING_ENTITIES | {
                    "SetupAccesses", "MaintenanceClasses", "MaintenanceReasons", "TrainingReqGroups",
                    "ShopFloorSettingses", "StartReasons",
                }
                supported |= REPAIR_ENTITIES
                if name != "list_catalog_items":
                    supported.add("ReleaseReasons")
                if name in ("create_catalog_item", "update_catalog_item", "delete_catalog_item"):
                    supported.discard("ProcessObjectTemplates")
            assert all(f"'{entity}'" in entity_schema for entity in supported)
        resource_view = listed_tools['get_resource_details']['properties']['view']
        assert resource_view['default'] == 'details' and 'deletion_impact' in resource_view['enum']
        collection_view = listed_tools['get_data_collection_details']['properties']['view']
        assert collection_view['default'] == 'details' and 'change_impact' in collection_view['enum']
        for name in ('get_factory_modeling_object', 'get_resource_group_details', 'get_catalog_item',
                     'get_quality_reference_details'):
            usage_view = listed_tools[name]['properties']['view']
            assert usage_view['default'] == 'details' and 'where_used' in usage_view['enum']
        assert 'copy_preview' in listed_tools['get_catalog_item']['properties']['view']['enum']
        for name in ('get_catalog_item', 'get_factory_modeling_object'):
            assert 'change_package_impact' in listed_tools[name]['properties']['view']['enum']
        assert 'copy_from' in listed_tools['create_catalog_item']['properties']
        assert 'copy_from' not in listed_tools['create_catalog_item'].get('required', [])
        calendar_view = listed_tools['get_factory_modeling_object']['properties']['view']
        assert calendar_view['default'] == 'details' and 'shift_window' in calendar_view['enum']
        assert "'ReleaseReasons'" in str(listed_tools["count_catalog_items"]["properties"]["entity"])
        for entity in ('Resources', 'UOMs', 'DataCollectionDefs', 'UserDataCollectionDefs', 'DataPointCollectionDefs'):
            for name in ('count_catalog_items', 'request_catalog_selection_values'):
                assert repr(entity) in str(listed_tools[name]['properties']['entity'])
            for name in ('create_catalog_item', 'update_catalog_item', 'delete_catalog_item', 'revise_catalog_item'):
                via_plan = entity == 'DataCollectionDefs' or (entity=='Resources' and name=='delete_catalog_item')
                assert (entity in choices(listed_tools[name]['properties']['entity'])) == via_plan
        assert 'base' in listed_tools['list_data_collections']['properties']['kind']['enum']
        assert 'base' not in listed_tools['prepare_data_collection_definition']['properties']['kind']['enum']
        for name in ('component_defect', 'local_rework', 'remove_difference', 'rework', 'container_defect'):
            assert name in listed_tools['list_production_reasons']['properties']['kind']['enum']
        for entity in ('ComponentDefectReasons', 'CompDefectReasonGroups', 'LocalReworkReasons', 'LocalReworkReasonGroups',
                       'ContDefectReasonGroups', 'ReworkReasonGroups', 'RemoveDifferenceReasons'):
            for name in ('get_catalog_item', 'count_catalog_items', 'get_catalog_contract',
                         'request_catalog_selection_values', 'create_catalog_item', 'update_catalog_item'):
                assert repr(entity) in str(listed_tools[name]['properties']['entity'])
            assert entity in choices(listed_tools['delete_catalog_item']['properties']['entity'])
            listed = str(listed_tools['list_catalog_items']['properties']['entity'])
            assert (repr(entity) in listed) == entity.endswith('Groups')
        for name in ("list_catalog_items", "count_catalog_items", "get_catalog_item", "get_catalog_contract",
                     "request_catalog_selection_values", "create_catalog_item", "update_catalog_item", "delete_catalog_item"):
            entity_schema = str(listed_tools[name]["properties"]["entity"])
            assert all(f"'{entity}'" in entity_schema for entity in QUERY_REPORT_SERVICES.keys() | FACILITY_SERVICES.keys())
        revisions = str(listed_tools["revise_catalog_item"]["properties"]["entity"])
        assert "'ReportTemplates'" in revisions and "'ReportMappingConfigs'" not in revisions
        assert "execute_user_query" in tool_names

        called = client.post(
            "/mcp/",
            json={
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "get_mcp_server_status", "arguments": {}},
            },
            headers=_headers("integration-secret"),
        )
        assert called.status_code == 200
        call_result = called.json()["result"]
        assert call_result["isError"] is False
        assert call_result["structuredContent"]["server"] == "CamstarModeling"
        assert (
            call_result["structuredContent"]["protocol_version"]
            == LATEST_PROTOCOL_VERSION
        )
