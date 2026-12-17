"""Order-linked WIP evidence, kept separate from procedure-task inquiries."""
import asyncio
import json
import re
from zoneinfo import ZoneInfo

from tools import mcp
from tools.process_context import ReadContext
from tools.container_inquiry import _verified_container_ref, get_container_details, get_container_history
from tools.modeling_details import raw_json
from core.http_client import request
from core.mcp_inputs import page_default_limit, page_max_limit
from config import CAMSTAR_QUERY_BASE_URL, READ_QUERY_CONCURRENCY
from tools.workflow_steps import _read_steps

DEFAULT_LIMIT = page_default_limit("get_mfgorder_progress")
MAX_LIMIT = page_max_limit("get_mfgorder_progress")
_STATUS_NAMES = {
    1: "Active",
    2: "Closed",
    3: "InTransit",
    4: "IssuedComponent",
    5: "Deleted",
}
_DISPLAY_ZONE = ZoneInfo("Asia/Shanghai")


def _parse_int(value):
    if value in (None, "") or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (ValueError, TypeError):
        return None


def _parse_number(value):
    if value in (None, "") or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return value
    try:
        num = float(str(value))
        return int(num) if num.is_integer() else num
    except (ValueError, TypeError):
        return value


def _parse_bool(value):
    if isinstance(value, bool):
        return value
    if value in (1, "1", "true", "True"):
        return True
    if value in (0, "0", "false", "False"):
        return False
    return None


def _status_name(value):
    code = _parse_int(value)
    if code is not None:
        return _STATUS_NAMES.get(code, str(code))
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _format_gmt(value):
    if value in (None, ""):
        return None
    try:
        from tools.read_templates import display_gmt
        return display_gmt(str(value), _DISPLAY_ZONE)
    except ValueError:
        return str(value)


def _named_ref(name, instance_id=None, revision=None):
    if not name and not instance_id:
        return None
    ref = {}
    if name:
        ref["Name"] = name
    if revision:
        ref["Revision"] = revision
    if instance_id:
        ref["InstanceId"] = instance_id
    return ref


def _is_enriched_sql_row(row):
    return isinstance(row, dict) and "Status" in row and "CurrentHoldCount" in row and "MfgOrderId" in row


def _build_item_from_sql(row, identifier):
    item = {"name": row["ContainerName"], "instance_id": row["ContainerId"]}
    if row.get("MfgOrderId") != identifier:
        item["error"] = "状态中的工单引用不一致或未返回；容器可能已改绑"
        return item
    hold_count = _parse_int(row.get("CurrentHoldCount"))
    on_hold = None if hold_count is None else hold_count > 0
    in_process = _parse_bool(row.get("InProcess"))
    in_rework = _parse_bool(row.get("InRework"))
    status_name = _status_name(row.get("Status"))
    last_move_gmt = row.get("LastMoveDateGMT") or None
    last_move_display = _format_gmt(last_move_gmt)
    item["current"] = {
        "Product": _named_ref(row.get("ProductName"), row.get("ProductId"), row.get("ProductRevision")),
        "Workflow": _named_ref(row.get("WorkflowName"), row.get("WorkflowId"), row.get("WorkflowRevision")),
        "Step": _named_ref(row.get("WorkflowStepName"), row.get("WorkflowStepId")),
        "Spec": _named_ref(row.get("SpecName"), row.get("SpecId"), row.get("SpecRevision")),
        "Operation": _named_ref(row.get("OperationName"), row.get("OperationId")),
        "Qty": _parse_number(row.get("Qty")),
        "UOM": _named_ref(row.get("UOMName"), row.get("UOMId")),
        "StatusName": status_name,
        "InProcess": in_process,
        "InRework": in_rework,
        "OnHold": on_hold,
        "LastMoveDate": last_move_display,
        "LastMoveDateGMT": last_move_gmt,
    }
    item["state_evidence"] = {
        "in_process": in_process,
        "on_hold": on_hold,
        "in_rework": in_rework,
        "status_name": status_name,
        "production_completed": None,
    }
    return item


async def _query_adhoc_rows(query):
    raw = await request(
        "POST", "/api/AdHoc", base_url=CAMSTAR_QUERY_BASE_URL,
        body={"queryText": query}, response_formatter=raw_json, retry_read_only=True,
    )
    try:
        rows = json.loads(raw)
    except (ValueError, TypeError):
        raise ValueError(raw) from None
    if not isinstance(rows, list) or any(not isinstance(r, dict) for r in rows):
        raise ValueError("容器关联查询返回格式异常")
    return rows


async def _batch_mainline_history(items):
    """Fetch latest 3 HistoryMainline rows per container in one SQL query."""
    valid = [it for it in items if not it.get("error") and re.fullmatch(r"[0-9a-fA-F]{16}", str(it.get("instance_id") or ""))]
    if not valid:
        return {}
    in_clause = ",".join(f"'{it['instance_id']}'" for it in valid)
    query = (
        "SELECT HistoryMainlineId, ContainerId, TxnDate, TxnTypeName, ContainerName, SpecId, OperationId, Qty, Comments "
        "FROM ("
        "SELECT HistoryMainlineId, ContainerId, TxnDate, TxnTypeName, ContainerName, SpecId, OperationId, Qty, Comments, "
        "ROW_NUMBER() OVER (PARTITION BY ContainerId ORDER BY TxnDate DESC, HistoryMainlineId DESC) AS rn "
        f"FROM HistoryMainline WHERE ContainerId IN ({in_clause})"
        ") t WHERE rn <= 3 ORDER BY ContainerId, rn"
    )
    rows = await _query_adhoc_rows(query)
    grouped = {}
    for row in rows:
        cid = row.get("ContainerId")
        if cid:
            grouped.setdefault(cid, []).append(row)
    return grouped


async def _query_order_step_distribution(identifier):
    query = (
        "SELECT wb.WorkflowName, w.WorkflowRevision, ws.WorkflowStepName, COUNT(*) AS ContainerCount "
        "FROM Container c "
        "LEFT JOIN CurrentStatus cs ON cs.CurrentStatusId = c.CurrentStatusId "
        "LEFT JOIN WorkflowStep ws ON ws.WorkflowStepId = cs.WorkflowStepId "
        "LEFT JOIN Workflow w ON w.WorkflowId = ws.WorkflowId "
        "LEFT JOIN WorkflowBase wb ON wb.WorkflowBaseId = w.WorkflowBaseId "
        f"WHERE c.MfgOrderId = '{identifier}' "
        "GROUP BY wb.WorkflowName, w.WorkflowRevision, ws.WorkflowStepName"
    )
    rows = await _query_adhoc_rows(query)
    distribution = []
    for row in rows:
        count = _parse_int(row.get("ContainerCount"))
        if count is None or count <= 0:
            raise ValueError("全工单工序分布计数异常")
        distribution.append({
            "workflow": row.get("WorkflowName") or None,
            "revision": row.get("WorkflowRevision") or None,
            "step": row.get("WorkflowStepName") or None,
            "container_count": count,
        })
    return distribution


async def _sort_distribution(distribution, warnings, routes=None):
    """Order each exact workflow revision by verified default-route position."""
    context = ReadContext()
    if routes is None:
        routes = {}
    for row in distribution:
        key = (row['workflow'], row['revision'])
        if key not in routes:
            routes[key] = ({}, {})
            try:
                workflow = await context.resolve('Workflows', {'Name': key[0], 'Revision': key[1]})
                data = await _read_steps(workflow['InstanceID'])
                if data.get('error'):
                    raise ValueError(data['error'])
                if data.get('workflow', {}).get('name') != key[0] or data.get('workflow', {}).get('revision') != key[1]:
                    raise ValueError('路线名称或版本不一致')
                warnings.extend(data.get('warnings', []))
                if data.get('standard_route_complete'):
                    routes[key] = ({name: i for i, name in enumerate(data['standard_route'], 1)},
                                   {s['name']: s.get('sequence') for s in data.get('steps', [])})
                else:
                    warnings.append(f'{key}: 标准路线不完整，未推断工序顺序。')
            except (ValueError, KeyError, TypeError) as exc:
                warnings.append(f'{key}: 工序排序不可用：{exc}')
        positions, sequences = routes[key]
        row['sequence'] = sequences.get(row['step'])
        row['route_position'] = positions.get(row['step'])
        row['sort_source'] = 'standard_route' if row['route_position'] is not None else 'unknown'
        if row['route_position'] is None:
            warnings.append(f'{key} / {row["step"]}: 未确认标准路线位置，排在该路线已知步骤之后。')
    distribution.sort(key=lambda r: (r['workflow'] or '', r['revision'] or '',
                                    r['route_position'] is None, r['route_position'] or 0, r['step'] or ''))


@mcp.tool
async def get_mfgorder_progress(mfgorder_name: str, offset: int = 0, limit: int = DEFAULT_LIMIT, include_history: bool = False) -> str:
    """Read actual order-linked Containers, current workflow/step/status and optional latest 3 direct history rows each. Returns page.total_count and full order_step_distribution when SQL batch read succeeds. page_step_distribution is current-page-only, grouped by exact workflow/revision and sorted by verified standard_route position; route_position is 1-based, sequence is the raw source field. Unknown/branch positions are null and sorted last with warnings. Container pagination remains by ContainerId. offset>=0, limit=1..200 (default 50; include_history defaults to false for speed). Closed/last step is NOT proof of completed production. No inferred completion percentage. Fixed SQL Server Container lookup; errors explicitly reported if deployment/schema/permissions do not support it."""
    if (not mfgorder_name.strip() or isinstance(offset, bool) or isinstance(limit, bool)
            or offset < 0 or not 1 <= limit <= MAX_LIMIT):
        return raw_json({"error": f"工单名必填；offset>=0，limit=1..{MAX_LIMIT}"})
    result = {"complete": False, "containers": [], "warnings": [], "production_completed_qty": None,
              "completion_percentage": None,
              "note": "只展示关联容器及现场证据；不把 Closed、末步骤或前后置任务状态等同于生产完成。"}
    try:
        order = await ReadContext().resolve("MfgOrders", {"Name": mfgorder_name.strip()}, revisioned=False)
        identifier = order["InstanceID"]
        if not re.fullmatch(r"[0-9a-fA-F]{16}", identifier):
            raise ValueError("工单 ID 无法校验，未查询容器")
        result["order"] = {k: order.get(k) for k in ("Name", "InstanceID", "Product", "Qty", "Status", "UOM")}
        enriched_query = (
            "SELECT c.ContainerId, c.ContainerName, c.MfgOrderId, c.Status, c.Qty, "
            "COALESCE(c.CurrentHoldCount, 0) AS CurrentHoldCount, "
            "c.ProductId, pb.ProductName, p.ProductRevision, "
            "c.UOMId, u.UOMName, "
            "cs.WorkflowStepId, ws.WorkflowStepName, "
            "ws.WorkflowId, wb.WorkflowName, w.WorkflowRevision, "
            "cs.SpecId, spb.SpecName, sp.SpecRevision, "
            "sp.OperationId, op.OperationName, "
            "cs.InProcess, cs.InRework, cs.LastMoveDateGMT, "
            "COUNT(*) OVER() AS TotalCount "
            "FROM Container c "
            "LEFT JOIN CurrentStatus cs ON cs.CurrentStatusId = c.CurrentStatusId "
            "LEFT JOIN WorkflowStep ws ON ws.WorkflowStepId = cs.WorkflowStepId "
            "LEFT JOIN Workflow w ON w.WorkflowId = ws.WorkflowId "
            "LEFT JOIN WorkflowBase wb ON wb.WorkflowBaseId = w.WorkflowBaseId "
            "LEFT JOIN Spec sp ON sp.SpecId = cs.SpecId "
            "LEFT JOIN SpecBase spb ON spb.SpecBaseId = sp.SpecBaseId "
            "LEFT JOIN Operation op ON op.OperationId = sp.OperationId "
            "LEFT JOIN Product p ON p.ProductId = c.ProductId "
            "LEFT JOIN ProductBase pb ON pb.ProductBaseId = p.ProductBaseId "
            "LEFT JOIN UOM u ON u.UOMId = c.UOMId "
            f"WHERE c.MfgOrderId = '{identifier}' "
            f"ORDER BY c.ContainerId OFFSET {offset} ROWS FETCH NEXT {limit + 1} ROWS ONLY"
        )
        fallback_query = (
            "SELECT ContainerId, ContainerName FROM Container "
            f"WHERE MfgOrderId = '{identifier}' ORDER BY ContainerId OFFSET {offset} ROWS FETCH NEXT {limit + 1} ROWS ONLY"
        )
        try:
            rows = await _query_adhoc_rows(enriched_query)
        except ValueError:
            rows = await _query_adhoc_rows(fallback_query)
        if any(not r.get("ContainerId") or not r.get("ContainerName") for r in rows):
            raise ValueError("容器关联查询返回格式异常")
        total_count = _parse_int(rows[0].get("TotalCount")) if rows else (0 if offset == 0 else None)
        has_more = len(rows) > limit
        result["page"] = {"offset": offset, "limit": limit, "has_more": has_more,
                          "next_offset": offset + limit if has_more else None, "total_count": total_count}
        page_rows = rows[:limit]
        used_sql_fast_path = bool(page_rows) and all(_is_enriched_sql_row(r) for r in page_rows)

        if used_sql_fast_path:
            containers = [_build_item_from_sql(row, identifier) for row in page_rows]
            if include_history:
                try:
                    grouped_history = await _batch_mainline_history(containers)
                    for item in containers:
                        if not item.get("error"):
                            hist_rows = grouped_history.get(item["instance_id"], [])
                            item["recent_history"] = {
                                "source": "HistoryMainline via Query/AdHoc",
                                "complete": False,
                                "history_scope": "direct_container_only",
                                "data": {
                                    "Container": {"Name": item["name"], "InstanceId": item["instance_id"]},
                                    "Histories": hist_rows,
                                },
                            }
                except ValueError:
                    semaphore = asyncio.Semaphore(READ_QUERY_CONCURRENCY)

                    async def fetch_history(item):
                        if item.get("error"):
                            return
                        async with semaphore:
                            token = _verified_container_ref.set({"Name": item["name"], "InstanceId": item["instance_id"]})
                            try:
                                item["recent_history"] = json.loads(
                                    await get_container_history(item["name"], item["instance_id"], limit=3, history_source="mainline")
                                )
                            except (ValueError, TypeError) as exc:
                                item["history_error"] = str(exc)
                            finally:
                                _verified_container_ref.reset(token)

                    await asyncio.gather(*(fetch_history(item) for item in containers))
            result["containers"] = containers
        else:
            semaphore = asyncio.Semaphore(READ_QUERY_CONCURRENCY)

            async def enrich(row):
                async with semaphore:
                    return await read_container(row)

            async def read_container(row):
                item = {"name": row["ContainerName"], "instance_id": row["ContainerId"]}
                try:
                    status = json.loads(await get_container_details(item["name"], item["instance_id"]))
                    details = status.get("data", {}).get("ContainerStatusDetails")
                    if not isinstance(details, dict) or not details:
                        raise ValueError(str(status.get("error") or "容器状态未返回"))
                    ref = details.get("MfgOrder") or {}
                    if ref.get("InstanceId") != identifier:
                        raise ValueError("状态中的工单引用不一致或未返回；容器可能已改绑")
                    item["current"] = {k: details.get(k) for k in ("Product", "Workflow", "Step", "Spec", "Operation", "Qty", "UOM", "StatusName", "InProcess", "InRework", "OnHold", "LastMoveDate")}
                    item["state_evidence"] = {
                        "in_process": details.get("InProcess"), "on_hold": details.get("OnHold"),
                        "in_rework": details.get("InRework"), "status_name": details.get("StatusName"),
                        "production_completed": None}
                    if include_history:
                        container_ref = details.get("Container") if isinstance(details.get("Container"), dict) else None
                        token = _verified_container_ref.set(container_ref)
                        try:
                            item["recent_history"] = json.loads(await get_container_history(item["name"], item["instance_id"], limit=3, history_source="mainline"))
                        finally:
                            _verified_container_ref.reset(token)
                except (ValueError, TypeError) as exc:
                    item["error"] = str(exc)
                return item
            result['containers'] = list(await asyncio.gather(*(enrich(row) for row in page_rows)))

        result["returned_container_count"] = len(result["containers"])
        steps = {}
        for item in result["containers"]:
            current = item.get("current", {})
            workflow = current.get("Workflow") or {}
            step = current.get("Step") or {}
            key = (workflow.get("Name"), workflow.get("Revision"), step.get("Name"))
            steps[key] = steps.get(key, 0) + 1
        result["page_step_distribution"] = [{"workflow": k[0], "revision": k[1], "step": k[2], "container_count": count}
                                            for k, count in steps.items()]
        routes_cache = {}
        await _sort_distribution(result['page_step_distribution'], result['warnings'], routes_cache)
        result['distribution_scope'] = 'current_page_only'
        result["container_list_complete"] = offset == 0 and not has_more
        if result["container_list_complete"]:
            result["order_step_distribution"] = list(result["page_step_distribution"])
        elif used_sql_fast_path:
            try:
                order_dist = await _query_order_step_distribution(identifier)
                await _sort_distribution(order_dist, result["warnings"], routes_cache)
                result["order_step_distribution"] = order_dist
            except ValueError as exc:
                result["warnings"].append(f"全工单工序分布汇总不可用：{exc}")
        if not rows:
            result["warnings"].append("本页无关联容器，不等于工单未开工或已完成。")
        result["warnings"].append("OnHold 等未返回字段为未知；容器数量不能直接等同工单产量。跨请求结果不是事务快照。")
    except (ValueError, KeyError) as exc:
        result["error"] = str(exc)
    return raw_json(result)
