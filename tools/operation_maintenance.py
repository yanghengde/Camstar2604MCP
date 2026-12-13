"""MCP tools for native Modeling OperationMaint routes."""
from tools import mcp
from tools import modeling_maintenance as maintenance
from tools.modeling_maintenance import KeyFormat, MaintenanceOperation


SERVICE = maintenance.MaintenanceService('OperationMaint', 'Operations', 'operation')


@mcp.tool
async def get_operation_maintenance_contract(
    operation: MaintenanceOperation, keyed: bool = True, key_format: KeyFormat = 'path',
    schema_name: str = '',
) -> str:
    """查看现场 OperationMaint 路由及其 JSON 请求契约。schema_name 可查看引用类型，如 EventToPerform。"""
    return await maintenance.get_contract(SERVICE, operation, keyed, key_format, schema_name)


@mcp.tool
async def request_operation_maintenance_selection_values(
    selection_values_expression: str | None = None, fields: dict | None = None,
) -> str:
    """查询 OperationMaint 维护表单的选择值，可传已核实的选择值表达式和部分表单字段。"""
    return await maintenance.invoke(
        SERVICE, 'selection_values', fields, selection_values_expression=selection_values_expression,
    )


@mcp.tool
async def update_operation_maintenance(
    instance_id: str, expected_name: str, fields: dict, key_format: KeyFormat = 'path',
) -> str:
    """使用原生 OperationMaint PUT 维护指定工序。仅提供明确字段，例如 objectChanges 或变更包字段。"""
    return await maintenance.update(SERVICE, instance_id, expected_name, fields, key_format)


@mcp.tool
async def perform_operation_maintenance_event(
    event_name: str, parameters: list[dict] | None = None, fields: dict | None = None,
    instance_id: str | None = None, expected_name: str | None = None, key_format: maintenance.EventKeyFormat = 'auto',
) -> str:
    """指定实例时默认使用带引号的 OData 键，自动绑定 ObjectToChange。Load 可能伴随维护审计记录，不作只读探测。单次调用明确的原生 OperationMaint PerformEvent。省略 ID 时使用集合事件路由，只发送 event。"""
    return await maintenance.perform_event(SERVICE, event_name, parameters, fields, instance_id, expected_name, key_format)


@mcp.tool
async def perform_operation_maintenance_advanced_event(
    first_event_name: str | None = None, first_parameters: list[dict] | None = None,
    second_event_name: str | None = None, second_parameters: list[dict] | None = None,
    before_event_data: dict | None = None, after_event_data: dict | None = None,
    instance_id: str | None = None, expected_name: str | None = None, key_format: maintenance.EventKeyFormat = 'auto',
) -> str:
    """指定实例时默认使用带引号的 OData 键，自动绑定 ObjectToChange。Load 可能伴随维护审计记录，不作只读探测。向原生 OperationMaint AdvancedPerformEvent 单次提交一或两个明确事件及其前后维护数据。"""
    return await maintenance.advanced_event(
        SERVICE, first_event_name, first_parameters, second_event_name, second_parameters,
        before_event_data, after_event_data, instance_id, expected_name, key_format,
    )
