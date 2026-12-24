"""Verified production primitives. Contracts: production-api-audit-evidence.json."""
import math
from typing import Literal
from tools import mcp
from core.http_client import request, request_shopfloor

REASONS = {
    'hold': 'HoldReasons', 'release': 'ReleaseReasons', 'scrap': 'ScrapReasons',
    'quantity_adjust': 'QtyAdjustReasons', 'rework': 'ReworkReasons',
    'container_defect': 'ContainerDefectReasons',
    'component_defect': 'ComponentDefectReasons', 'local_rework': 'LocalReworkReasons',
    'remove_difference': 'RemoveDifferenceReasons',
    'issue_condition': 'IssueConditions', 'issue': 'IssueReasons', 'issue_difference': 'IssueDifferenceReasons',
    'removal': 'RemovalReasons', 'replace': 'ReplaceReasons', 'pause': 'PauseReasons',
    'reprint': 'ReprintReasons', 'shipping': 'ShippingReasons',
}
ReasonKind = Literal[
    'hold', 'release', 'scrap', 'quantity_adjust', 'rework', 'container_defect', 'issue_condition', 'issue',
    'issue_difference', 'removal', 'replace', 'pause', 'reprint', 'shipping', 'component_defect', 'local_rework',
    'remove_difference',
]


@mcp.tool
async def list_production_reasons(kind: ReasonKind,
                                  top: int = 30, skip: int = 0, filter_expr: str | None = None) -> str:
    """Read verified Modeling reason entities. Pagination is not a full list.
    component_defect 查询组件缺陷原因，local_rework 查询局部返工原因。原因组用 list_catalog_items。
    remove_difference 查询移除差异原因，removal 查询移除原因，issue_difference 查询发料差异原因。
    Transaction eligibility is checked by each production plan. Use the quality reference tool for LossReasons.
    """
    if kind not in REASONS or not 1 <= top <= 100 or skip < 0:
        if kind in ('loss', 'loss_reason', 'loss_reasons'):
            return 'Error: LossReasons 请使用 list_quality_references(kind="loss_reason") 查询；本工具支持的 kind 见参数枚举。'
        return 'Error: invalid reason kind or pagination (top=1..100, skip>=0).'
    params = {'$top': top, '$skip': skip}
    if filter_expr:
        params['$filter'] = filter_expr
    return await request('GET', '/api/' + REASONS[kind], params=params)


def _container(name, instance_id):
    if not name.strip():
        raise ValueError('container_name must not be empty')
    ref = {'name': name.strip()}
    if instance_id is not None:
        if not instance_id.strip():
            raise ValueError('container_instance_id must not be empty')
        ref['instanceId'] = instance_id.strip()
    return ref


async def _hold_release(service, field, container_name, reason_name, instance_id, comments):
    try:
        ref = _container(container_name, instance_id)
        if not reason_name.strip():
            raise ValueError('reason_name must not be empty')
    except ValueError as exc:
        return f'Error: {exc}'
    body = {'container': ref, field: {'name': reason_name.strip()}}
    if comments is not None:
        body['comments'] = comments
    return await request_shopfloor('POST', '/api/' + service, body=body)


@mcp.tool
async def hold_container(container_name: str, reason_name: str, container_instance_id: str | None = None,
                         comments: str | None = None) -> str:
    """POST Shopfloor /api/Hold: place a Container on hold. Select a real HoldReason.
    Provide instance ID for ambiguous names. Server validates state/permissions.
    Reason is required by this wrapper; Swagger itself requires container only.
    """
    return await _hold_release('Hold', 'holdReason', container_name, reason_name, container_instance_id, comments)


@mcp.tool
async def release_container(container_name: str, reason_name: str, container_instance_id: str | None = None,
                            comments: str | None = None) -> str:
    """POST Shopfloor /api/Release: release a Container hold, NOT release a manufacturing order.
    Select a real ReleaseReason. Reason is required by this wrapper.
    """
    return await _hold_release('Release', 'releaseReason', container_name, reason_name, container_instance_id, comments)


@mcp.tool
async def change_container_quantity(container_name: str, change_qty_type: Literal[1, 2, 3, 4, 5, 6],
                                    reason_name: str, qty: float, container_instance_id: str | None = None,
                                    qty2: float | None = None, comments: str | None = None) -> str:
    """POST Shopfloor /api/ChangeQty with one ChangeQtyDetails entry.
    Product enum: 1=defect, 2=loss, 3=sell, 4=adjust, 5=bonus, 6=buy.
    Loss type 2 is blocked here: use prepare_container_quantity_loss and the
    confirmed quality plan so an untyped detail cannot change the loss direction.
    qty is the transaction quantity, NOT a target balance. No inferred scrap,
    completion, throughput adjustment or full-container loss. Server validates
    reason compatibility and quantity semantics; do not retry blindly.
    """
    try:
        ref = _container(container_name, container_instance_id)
        if type(change_qty_type) is not int or change_qty_type not in range(1, 7):
            raise ValueError('change_qty_type must be 1..6')
        if change_qty_type == 2:
            raise ValueError('Loss type 2 requires prepare_container_quantity_loss and confirmed execute_quality_transaction; no direct request sent')
        if not reason_name.strip():
            raise ValueError('reason_name must not be empty')
        if not math.isfinite(qty) or (qty2 is not None and not math.isfinite(qty2)):
            raise ValueError('quantity must be finite')
    except ValueError as exc:
        return f'Error: {exc}'
    detail = {'changeQtyType': change_qty_type, 'reasonCode': {'name': reason_name.strip()}, 'qty': qty}
    if qty2 is not None:
        detail['qty2'] = qty2
    if comments is not None:
        detail['comments'] = comments
    return await request_shopfloor('POST', '/api/ChangeQty', body={'container': ref, 'serviceDetails': [detail]})
