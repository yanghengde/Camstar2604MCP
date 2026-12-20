"""Fast foreign-key ID resolution for Modeling/Query read results and chat tables.

Uses two-tier lookup to avoid N+1 overhead:
1. Small static dictionaries (OrderStatus, UOM, ProductType) cached in memory per
   environment with TTL (0ms on cache hit).
2. Business entity references (Product, Workflow, WorkflowStep, Spec, Operation,
   MfgOrder, Container, Resource, BOM) resolved in parallel with one deduplicated
   SQL IN query per referenced entity type (typically 20-50ms total).
"""
from __future__ import annotations

import asyncio
import re
import time
from typing import Any

from core import read_catalog as catalog
from core import read_plan
from core import schema_cognition

STATIC_CACHE_TTL = 600.0
MAX_DISTINCT_IDS = 200
RESOLVE_TIMEOUT_SECONDS = 1.5
ZERO_ID = "0000000000000000"
_HEX_ID = re.compile(r"^[0-9a-f]{16}$", re.I)

# In-memory per-environment TTL cache for small static lookup tables.
_static_cache: dict[tuple[str, str], tuple[float, dict[str, str]]] = {}

# Static dictionary definitions: kind -> (sql, id_col, name_col)
_STATIC_DICTS: dict[str, tuple[str, str, str]] = {
    "order_status": ("SELECT TOP 500 OrderStatusId, OrderStatusName FROM OrderStatus", "OrderStatusId", "OrderStatusName"),
    "uom": ("SELECT TOP 500 UOMId, UOMName FROM UOM", "UOMId", "UOMName"),
    "product_type": ("SELECT TOP 500 ProductTypeId, ProductTypeName FROM ProductType", "ProductTypeId", "ProductTypeName"),
}

# Field name (canonical suffix after optional join prefix) -> resolver kind
FIELD_TO_KIND: dict[str, str] = {
    "OrderStatusId": "order_status",
    "UOMId": "uom",
    "UOM2Id": "uom",
    "ProductTypeId": "product_type",
    "ProductId": "product",
    "ProductBaseId": "product_base",
    "WorkflowId": "workflow",
    "WorkflowBaseId": "workflow_base",
    "WorkflowStepId": "workflow_step",
    "SpecId": "spec",
    "SpecBaseId": "spec_base",
    "OperationId": "operation",
    "MfgOrderId": "mfg_order",
    "ContainerId": "container",
    "ParentContainerId": "container",
    "ResourceId": "resource",
    "CarrierId": "resource",
    "BOMId": "bom",
    "BOMBaseId": "bom_base",
    "OwnerId": "employee",
    "AuthorId": "employee",
}

# Friendly Chinese column labels for common Camstar physical columns
COLUMN_LABELS: dict[str, str] = {
    "MfgOrderName": "工单号",
    "MfgOrderId": "工单",
    "OrderStatusId": "工单状态",
    "ProductId": "产品",
    "ProductBaseId": "产品",
    "ProductName": "产品",
    "ProductRevision": "产品版本",
    "ProductTypeId": "产品类型",
    "Qty": "数量",
    "Qty2": "第二数量",
    "QtyStarted": "已开工数量",
    "UOMId": "单位",
    "UOM2Id": "第二单位",
    "WorkflowId": "工艺路线",
    "WorkflowBaseId": "工艺路线",
    "WorkflowName": "工艺路线",
    "WorkflowRevision": "路线版本",
    "WorkflowStepId": "工步",
    "WorkflowStepName": "工步",
    "SpecId": "规格",
    "SpecBaseId": "规格",
    "OperationId": "工序",
    "ContainerName": "容器号",
    "ContainerId": "容器",
    "ParentContainerId": "父容器",
    "ChildCount": "子容器数",
    "ResourceId": "设备",
    "CarrierId": "载具",
    "BOMId": "BOM",
    "BOMBaseId": "BOM",
    "Status": "状态",
    "CurrentStepPass": "工步次序",
    "StepPass": "工步次序",
    "InProcess": "加工中",
    "InRework": "返工中",
    "ProductionComplete": "生产完成",
    "IsFrozen": "已冻结",
    "IsLastStep": "末工步",
    "OnDefaultRoute": "默认路径",
    "Sequence": "顺序",
    "PlannedStartDate": "计划开工",
    "PlannedStartDateGMT": "计划开工(GMT)",
    "PlannedCompletionDateGMT": "计划完工(GMT)",
    "ProductionStartDateGMT": "生产开工(GMT)",
    "ProductionCompleteDateGMT": "生产完成(GMT)",
    "PostProductionCompleteDateGMT": "后置完成(GMT)",
    "FactoryStartDate": "首箱开工",
    "FactoryStartDateGMT": "首箱开工(GMT)",
    "OriginalStartDate": "原始开工",
    "MoveInDateGMT": "进站时间(GMT)",
    "LastMoveDateGMT": "最近移站(GMT)",
    "TxnDateGMT": "事务时间(GMT)",
    "TxnTypeName": "事务类型",
    "TxnServiceName": "服务名称",
    "ReversalStatus": "冲销状态",
    "CurrentThruputQty": "当前吞吐量",
    "ThruputAdjustmentQty": "吞吐调整量",
    "Comments": "备注",
    "Description": "描述",
    "ChangePackageId": "变更包ID",
    "Name": "名称",
    "ECOECN": "ECO/ECN",
    "OwnerId": "责任人",
    "OwnerName": "责任人",
    "OwnerRoleName": "责任角色",
    "AuthorId": "创建人",
    "AuthorName": "创建人",
    "PackageTypeName": "包类型",
    "PriorityName": "优先级",
    "ReasonName": "原因",
    "CreationDateGMT": "创建时间(GMT)",
    "LastUpdatedDateGMT": "更新时间(GMT)",
    "LastActivityDateGMT": "最近活动(GMT)",
    "RecommendedDeploymentDate": "建议部署时间",
    "CPExportStatus": "导出状态",
    "CPImportStatus": "导入状态",
    "ExportCount": "导出次数",
    "SourceSystemName": "源系统",
}

# Pure internal primary-key columns hidden when a sibling human name column exists
_REDUNDANT_PK_WHEN_NAME_PRESENT: dict[str, tuple[str, ...]] = {
    "MfgOrderId": ("MfgOrderName",),
    "ContainerId": ("ContainerName",),
    "ProductId": ("ProductName",),
    "ProductBaseId": ("ProductName",),
    "WorkflowId": ("WorkflowName",),
    "WorkflowBaseId": ("WorkflowName",),
    "WorkflowStepId": ("WorkflowStepName",),
    "ChangePackageId": ("Name",),
}
_ALWAYS_HIDDEN_INTERNAL_KEYS = frozenset({
    "CurrentStatusId", "HistoryMainlineId", "StepEntryTxnId", "TxnId",
    "TrackableObjectCurrentStatusId",
})
_BOOL_FIELDS = frozenset({"InProcess", "InRework", "ProductionComplete", "IsFrozen", "IsLastStep", "OnDefaultRoute"})
_CONTAINER_STATUS_MAP = {
    "1": "活动(1)",
    "2": "已关闭(2)",
    "3": "在途(3)",
    "4": "已发料组件(4)",
    "5": "已删除(5)",
}


def clear_cache() -> None:
    _static_cache.clear()


def _base_column(col: str) -> str:
    """Strip common JoinStep prefixes like related_ or actual_ for lookup matching."""
    for prefix in ("related_", "actual_", "order_", "product_", "workflow_", "step_"):
        if col.startswith(prefix) and col[len(prefix):] in FIELD_TO_KIND:
            return col[len(prefix):]
    return col


def _label_for_column(col: str) -> str:
    if col in COLUMN_LABELS:
        return COLUMN_LABELS[col]
    for prefix, zh in (("related_", "关联"), ("actual_", "实际")):
        if col.startswith(prefix):
            rest = col[len(prefix):]
            if rest in COLUMN_LABELS:
                return zh + COLUMN_LABELS[rest]
    return col


def _valid_id(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    s = value.strip()
    if not s or s == ZERO_ID or not _HEX_ID.fullmatch(s):
        return None
    return s


def _fmt_rev(name: Any, rev: Any) -> str:
    n = str(name or "").strip()
    r = str(rev or "").strip()
    if n and r:
        return f"{n} ({r})"
    return n


async def _load_static_dict(kind: str) -> dict[str, str]:
    env = catalog.environment()
    key = (env, kind)
    now = time.monotonic()
    cached = _static_cache.get(key)
    if cached and now - cached[0] < STATIC_CACHE_TTL:
        return cached[1]
    sql, id_col, name_col = _STATIC_DICTS[kind]
    rows = await catalog.sql_rows(sql)
    mapping = {
        str(r[id_col]).strip().lower(): str(r[name_col]).strip()
        for r in rows
        if r.get(id_col) and r.get(name_col)
    }
    _static_cache[key] = (now, mapping)
    return mapping


async def _batch_lookup(kind: str, ids: list[str]) -> dict[str, str]:
    unique = list(dict.fromkeys(ids))[:MAX_DISTINCT_IDS]
    if not unique:
        return {}
    if kind in _STATIC_DICTS:
        full = await _load_static_dict(kind)
        return {i.lower(): full[i.lower()] for i in unique if i.lower() in full}

    in_clause = ",".join(read_plan.literal(i) for i in unique)
    if kind == "product":
        rows = await catalog.sql_rows(
            "SELECT p.ProductId, pb.ProductName, p.ProductRevision "
            "FROM Product p LEFT JOIN ProductBase pb ON pb.ProductBaseId=p.ProductBaseId "
            f"WHERE p.ProductId IN ({in_clause})"
        )
        return {str(r["ProductId"]).strip().lower(): _fmt_rev(r.get("ProductName"), r.get("ProductRevision"))
                for r in rows if r.get("ProductId") and r.get("ProductName")}
    if kind == "product_base":
        rows = await catalog.sql_rows(
            f"SELECT ProductBaseId, ProductName FROM ProductBase WHERE ProductBaseId IN ({in_clause})"
        )
        return {str(r["ProductBaseId"]).strip().lower(): str(r["ProductName"]).strip()
                for r in rows if r.get("ProductBaseId") and r.get("ProductName")}
    if kind == "workflow":
        rows = await catalog.sql_rows(
            "SELECT w.WorkflowId, wb.WorkflowName, w.WorkflowRevision "
            "FROM Workflow w LEFT JOIN WorkflowBase wb ON wb.WorkflowBaseId=w.WorkflowBaseId "
            f"WHERE w.WorkflowId IN ({in_clause})"
        )
        return {str(r["WorkflowId"]).strip().lower(): _fmt_rev(r.get("WorkflowName"), r.get("WorkflowRevision"))
                for r in rows if r.get("WorkflowId") and r.get("WorkflowName")}
    if kind == "workflow_base":
        rows = await catalog.sql_rows(
            f"SELECT WorkflowBaseId, WorkflowName FROM WorkflowBase WHERE WorkflowBaseId IN ({in_clause})"
        )
        return {str(r["WorkflowBaseId"]).strip().lower(): str(r["WorkflowName"]).strip()
                for r in rows if r.get("WorkflowBaseId") and r.get("WorkflowName")}
    if kind == "workflow_step":
        rows = await catalog.sql_rows(
            f"SELECT WorkflowStepId, WorkflowStepName FROM WorkflowStep WHERE WorkflowStepId IN ({in_clause})"
        )
        return {str(r["WorkflowStepId"]).strip().lower(): str(r["WorkflowStepName"]).strip()
                for r in rows if r.get("WorkflowStepId") and r.get("WorkflowStepName")}
    if kind == "spec":
        rows = await catalog.sql_rows(
            "SELECT s.SpecId, sb.SpecName, s.SpecRevision "
            "FROM Spec s LEFT JOIN SpecBase sb ON sb.SpecBaseId=s.SpecBaseId "
            f"WHERE s.SpecId IN ({in_clause})"
        )
        return {str(r["SpecId"]).strip().lower(): _fmt_rev(r.get("SpecName"), r.get("SpecRevision"))
                for r in rows if r.get("SpecId") and r.get("SpecName")}
    if kind == "spec_base":
        rows = await catalog.sql_rows(
            f"SELECT SpecBaseId, SpecName FROM SpecBase WHERE SpecBaseId IN ({in_clause})"
        )
        return {str(r["SpecBaseId"]).strip().lower(): str(r["SpecName"]).strip()
                for r in rows if r.get("SpecBaseId") and r.get("SpecName")}
    if kind == "operation":
        rows = await catalog.sql_rows(
            f"SELECT OperationId, OperationName FROM Operation WHERE OperationId IN ({in_clause})"
        )
        return {str(r["OperationId"]).strip().lower(): str(r["OperationName"]).strip()
                for r in rows if r.get("OperationId") and r.get("OperationName")}
    if kind == "mfg_order":
        rows = await catalog.sql_rows(
            f"SELECT MfgOrderId, MfgOrderName FROM MfgOrder WHERE MfgOrderId IN ({in_clause})"
        )
        return {str(r["MfgOrderId"]).strip().lower(): str(r["MfgOrderName"]).strip()
                for r in rows if r.get("MfgOrderId") and r.get("MfgOrderName")}
    if kind == "container":
        rows = await catalog.sql_rows(
            f"SELECT ContainerId, ContainerName FROM Container WHERE ContainerId IN ({in_clause})"
        )
        return {str(r["ContainerId"]).strip().lower(): str(r["ContainerName"]).strip()
                for r in rows if r.get("ContainerId") and r.get("ContainerName")}
    if kind == "resource":
        rows = await catalog.sql_rows(
            f"SELECT ResourceId, ResourceName FROM ResourceDef WHERE ResourceId IN ({in_clause})"
        )
        return {str(r["ResourceId"]).strip().lower(): str(r["ResourceName"]).strip()
                for r in rows if r.get("ResourceId") and r.get("ResourceName")}
    if kind == "bom":
        rows = await catalog.sql_rows(
            "SELECT b.BOMId, bb.BOMName, b.BOMRevision "
            "FROM BOM b LEFT JOIN BOMBase bb ON bb.BOMBaseId=b.BOMBaseId "
            f"WHERE b.BOMId IN ({in_clause})"
        )
        return {str(r["BOMId"]).strip().lower(): _fmt_rev(r.get("BOMName"), r.get("BOMRevision"))
                for r in rows if r.get("BOMId") and r.get("BOMName")}
    if kind == "bom_base":
        rows = await catalog.sql_rows(
            f"SELECT BOMBaseId, BOMName FROM BOMBase WHERE BOMBaseId IN ({in_clause})"
        )
        return {str(r["BOMBaseId"]).strip().lower(): str(r["BOMName"]).strip()
                for r in rows if r.get("BOMBaseId") and r.get("BOMName")}
    if kind == "employee":
        rows = await catalog.sql_rows(
            f"SELECT EmployeeId, EmployeeName, FullName FROM Employee WHERE EmployeeId IN ({in_clause})"
        )
        return {
            str(r["EmployeeId"]).strip().lower(): (
                str(r.get("FullName") or r.get("EmployeeName") or "").strip()
            )
            for r in rows
            if r.get("EmployeeId") and (r.get("FullName") or r.get("EmployeeName"))
        }
    return {}


async def _batch_lookup_dynamic(spec: dict[str, str], ids: list[str]) -> dict[str, str]:
    """Batch resolve a Designer-indexed FK column not covered by static FIELD_TO_KIND."""
    unique = list(dict.fromkeys(ids))[:MAX_DISTINCT_IDS]
    if not unique:
        return {}
    in_clause = ",".join(read_plan.literal(i) for i in unique)
    t_tbl = spec["target_table"]
    pk_col = spec["pk_column"]
    name_col = spec.get("name_column") or ""
    base_tbl = spec.get("base_table") or ""
    base_pk = spec.get("base_pk_column") or ""
    base_name = spec.get("base_name_column") or ""
    rev_col = spec.get("revision_column") or ""

    if base_tbl and base_pk and base_name:
        rev_select = f", t.{read_plan.bracket(rev_col)}" if rev_col else ""
        sql = (
            f"SELECT t.{read_plan.bracket(pk_col)}, b.{read_plan.bracket(base_name)}{rev_select} "
            f"FROM {read_plan.bracket(t_tbl)} t "
            f"LEFT JOIN {read_plan.bracket(base_tbl)} b "
            f"ON b.{read_plan.bracket(base_pk)} = t.{read_plan.bracket(base_pk)} "
            f"WHERE t.{read_plan.bracket(pk_col)} IN ({in_clause})"
        )
        rows = await catalog.sql_rows(sql)
        return {
            str(r[pk_col]).strip().lower(): _fmt_rev(r.get(base_name), r.get(rev_col) if rev_col else "")
            for r in rows
            if r.get(pk_col) and r.get(base_name)
        }
    if name_col:
        sql = (
            f"SELECT {read_plan.bracket(pk_col)}, {read_plan.bracket(name_col)} "
            f"FROM {read_plan.bracket(t_tbl)} "
            f"WHERE {read_plan.bracket(pk_col)} IN ({in_clause})"
        )
        rows = await catalog.sql_rows(sql)
        return {
            str(r[pk_col]).strip().lower(): str(r[name_col]).strip()
            for r in rows
            if r.get(pk_col) and r.get(name_col)
        }
    return {}


async def resolve_for_rows(rows: list[dict[str, Any]], timeout: float = RESOLVE_TIMEOUT_SECONDS) -> dict[str, dict[str, str]]:
    """Return {column_name: {raw_id_lower: display_name}} for all known FK columns in *rows*."""
    if not rows or not isinstance(rows, list):
        return {}
    by_kind: dict[str, set[str]] = {}
    col_kinds: dict[str, str] = {}
    dynamic_specs: dict[str, dict[str, str]] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        for col, val in row.items():
            base = _base_column(col)
            kind = FIELD_TO_KIND.get(base)
            valid = _valid_id(val)
            if not kind:
                if not valid or col in _ALWAYS_HIDDEN_INTERNAL_KEYS:
                    continue
                dyn = schema_cognition.resolve_dynamic_fk(base)
                if not dyn:
                    continue
                kind = "dyn:" + dyn["target_table"]
                dynamic_specs[kind] = dyn
            col_kinds[col] = kind
            if valid:
                by_kind.setdefault(kind, set()).add(valid)
    if not by_kind:
        return {}

    kinds = list(by_kind.keys())

    async def safe_lookup(k: str) -> tuple[str, dict[str, str]]:
        try:
            if k in dynamic_specs:
                return k, await _batch_lookup_dynamic(dynamic_specs[k], sorted(by_kind[k]))
            return k, await _batch_lookup(k, sorted(by_kind[k]))
        except Exception:
            return k, {}

    try:
        pairs = await asyncio.wait_for(
            asyncio.gather(*(safe_lookup(k) for k in kinds)),
            timeout=timeout,
        )
    except (asyncio.TimeoutError, Exception):
        return {}

    kind_maps = dict(pairs)
    result: dict[str, dict[str, str]] = {}
    for col, kind in col_kinds.items():
        if kind_maps.get(kind):
            result[col] = kind_maps[kind]
    return result


def _format_cell(col: str, val: Any, is_container_table: bool, col_map: dict[str, str] | None) -> Any:
    if val is None or val == "":
        return ""
    if isinstance(val, str) and val.strip() == ZERO_ID:
        return ""
    if col_map and isinstance(val, str):
        resolved = col_map.get(val.strip().lower())
        if resolved:
            return resolved
    base = _base_column(col)
    if base in _BOOL_FIELDS:
        if val in (True, 1, "1", "true", "True"):
            return "是"
        if val in (False, 0, "0", "false", "False"):
            return "否"
    if base == "ReversalStatus":
        s = str(val).strip()
        return "未冲销" if s == "1" else f"已冲销({s})"
    if base == "Status" and is_container_table:
        s = str(val).strip()
        return _CONTAINER_STATUS_MAP.get(s, s)
    return val


async def enrich_table_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Translate FK IDs, localize column headers, and hide redundant internal PK columns."""
    if not isinstance(payload, dict) or not payload.get("rows") or not payload.get("columns"):
        return payload
    rows = payload["rows"]
    raw_cols = payload["columns"]
    col_keys = [c["key"] for c in raw_cols]
    col_set = set(col_keys)

    # Determine which columns to keep (hide pure internal PKs when a human name column exists)
    keep_cols = []
    for col in raw_cols:
        k = col["key"]
        if k in _ALWAYS_HIDDEN_INTERNAL_KEYS and len(col_keys) > 2:
            continue
        siblings = _REDUNDANT_PK_WHEN_NAME_PRESENT.get(k)
        if siblings and any(s in col_set for s in siblings):
            continue
        # Only override label if caller left it as raw physical column name
        label = col["label"]
        if label == k:
            label = _label_for_column(k)
        keep_cols.append({"key": k, "label": label})

    if not keep_cols:
        keep_cols = list(raw_cols)

    # Only resolve FKs for columns that will actually be displayed
    kept_keys = {c["key"] for c in keep_cols}
    proj_rows = [{k: r.get(k) for k in kept_keys if k in r} for r in rows]
    resolved = await resolve_for_rows(proj_rows)

    is_container_table = bool({"ContainerName", "ContainerId", "FactoryStartDateGMT"} & col_set)
    enriched_rows = []
    for row in rows:
        new_row = {}
        for col in keep_cols:
            k = col["key"]
            new_row[k] = _format_cell(k, row.get(k), is_container_table, resolved.get(k))
        enriched_rows.append(new_row)

    return {
        **payload,
        "columns": keep_cols,
        "rows": enriched_rows,
    }


def _collect_rows_from_output(output: Any) -> list[dict[str, Any]]:
    collected: list[dict[str, Any]] = []
    if isinstance(output, list):
        collected.extend(r for r in output if isinstance(r, dict))
    elif isinstance(output, dict):
        for v in output.values():
            if isinstance(v, list):
                collected.extend(r for r in v if isinstance(r, dict))
    return collected[:500]


async def attach_resolved_refs_to_read_plan_json(raw_json_text: str) -> str:
    """Attach a compact `resolved_refs` map to execute_camstar_read_plan output for LLM readability."""
    import json
    if not isinstance(raw_json_text, str) or len(raw_json_text) > 120000:
        return raw_json_text
    try:
        data = json.loads(raw_json_text)
    except (ValueError, TypeError):
        return raw_json_text
    if not isinstance(data, dict) or data.get("error") or data.get("output") is None:
        return raw_json_text
    rows = _collect_rows_from_output(data["output"])
    if not rows:
        return raw_json_text
    resolved = await resolve_for_rows(rows, timeout=1.0)
    if not resolved:
        return raw_json_text
    # Keep compact: map field -> {id: name}, capping to avoid bloating LLM context
    compact = {col: dict(list(mp.items())[:80]) for col, mp in resolved.items()}
    data["resolved_refs"] = compact
    return json.dumps(data, ensure_ascii=False)
