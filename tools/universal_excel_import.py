"""Universal Excel/CSV import with automatic model detection, column matching,
immutable preview plans, single-use execution, and read-only reconciliation.
"""
from __future__ import annotations

import asyncio
from contextlib import closing, contextmanager
from datetime import datetime
from decimal import Decimal, InvalidOperation
import hashlib
import json
import math
from pathlib import Path
import re
import sqlite3
import time
from typing import Any, Literal, Optional
import uuid

import pandas as pd

from config import CAMSTAR_BASE_URL, EXCEL_MAX_SHEETS, UPLOAD_MAX_BYTES
from core.excel_import_models import (
    FieldSpec,
    ImportModelSpec,
    choose_best_header_row,
    detect_sheet_models,
    list_supported_models,
    resolve_model_spec,
)
from core import excel_planning as planning
from core.http_client import request
from core.import_lock import entity_locks
from core.modeling_payload import SCHEMAS as SWAGGER_SCHEMAS, _schema as get_swagger_schema, normalize_modeling_payload
from tools import mcp
from tools.import_plans import (
    _actions as workflow_actions,
    _existing as workflow_existing,
)
from tools.modeling_details import _has_next_link, raw_json
from tools.process_context import ReadContext

PLAN_DB = Path(__file__).resolve().parents[1] / "data" / "universal_import_plans.sqlite3"
MAX_IMPORT_ROWS = 200
PLAN_TTL_SECONDS = 3600

_BOOL_TRUE = frozenset({"true", "1", "yes", "y", "是", "启用", "开启", "对"})
_BOOL_FALSE = frozenset({"false", "0", "no", "n", "否", "停用", "关闭", "错"})
_STATUS_MAP = {
    "1": 1, "active": 1, "启用": 1, "活动": 1, "有效": 1,
    "2": 2, "inactive": 2, "停用": 2, "禁用": 2, "无效": 2,
}
_ISSUE_CONTROL_MAP = {
    "1": 1, "serialized": 1, "serial": 1, "序列号": 1, "单件": 1, "序列号控制": 1,
    "2": 2, "bulk": 2, "批量": 2, "批次容器": 2, "散装": 2,
    "3": 3, "lotandstockpoint": 3, "lot_and_stock_point": 3, "lot": 3, "批次和库位": 3, "批号和库位": 3, "批次库位": 3,
    "4": 4, "stockpointonly": 4, "stock_point_only": 4, "stockpoint": 4, "仅库位": 4, "库位": 4,
    "5": 5, "quantityonly": 5, "quantity_only": 5, "qtyonly": 5, "仅数量": 5, "数量": 5,
    "6": 6, "displayonly": 6, "display_only": 6, "display": 6, "仅显示": 6, "展示": 6,
}
_IGNORED_STABLE_KEYS = frozenset({
    "InstanceID", "InstanceId", "instance_id", "DisplayName", "ChangeHistory",
    "ObjectToChange", "ListItemToChange", "Base", "UseRor", "UseRORProxy",
    "AttachAsRORProxy", "CanChangeRevOfRcd", "ReplaceDetails",
    "ReplaceDetailsSubentityListNames", "SkipSubentityListsToSequence",
})


@contextmanager
def _db():
    PLAN_DB.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(PLAN_DB)) as db, db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS plans ("
            "id TEXT PRIMARY KEY, digest TEXT, payload TEXT, state TEXT, created REAL, outcome TEXT)"
        )
        yield db


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def _environment_id() -> str:
    return hashlib.sha256(CAMSTAR_BASE_URL.strip().rstrip("/").encode("utf-8")).hexdigest()


def _stable(value: Any) -> Any:
    if isinstance(value, dict):
        if "Name" in value and set(value) <= {
            "Name", "Revision", "UseROR", "InstanceId", "InstanceID", "CDOTypeName", "CdoTypeName"
        }:
            out = {k: value[k] for k in ("Name", "Revision", "UseROR") if k in value}
            if out.get("Revision") and out.get("UseROR") is not True:
                out["UseROR"] = False
            return out
        return {
            k: _stable(v)
            for k, v in value.items()
            if k not in _IGNORED_STABLE_KEYS and not k.startswith("@") and not k.endswith("-Expanded")
        }
    if isinstance(value, list):
        return [_stable(v) for v in value]
    return value


def _escape_odata(text: str) -> str:
    return str(text).replace("'", "''")


# ---------------------------------------------------------------------------
# File Reading Helpers
# ---------------------------------------------------------------------------

def _csv_frame(path):
    import csv
    import io
    import itertools

    data = Path(path).read_bytes()
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("gb18030")
    try:
        dialect = csv.Sniffer().sniff(text[:8192], delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    reader = csv.reader(io.StringIO(text, newline=""), dialect=dialect, strict=True)
    return pd.DataFrame(itertools.islice(reader, MAX_IMPORT_ROWS + 32)).fillna("")


def _inspect_file_sync(file_path: str, sheet_name: str = "", header_row: int | None = None, intent: str = "") -> dict[str, Any]:
    path = Path(file_path)
    if not path.is_file():
        raise FileNotFoundError(f"文件不存在：{file_path}")
    if path.stat().st_size > UPLOAD_MAX_BYTES:
        raise ValueError("文件超过大小限制")
    if header_row is not None and (not isinstance(header_row, int) or not 0 <= header_row <= 30):
        raise ValueError("header_row 必须为 0..30 的整数")

    digest = planning.source_digest(path)
    suffix = path.suffix.lower()
    sheets_out: dict[str, Any] = {}

    def _process_sheet(name: str, raw_frame: pd.DataFrame, merges=()) -> None:
        raw_rows = raw_frame.fillna("").astype(str).values.tolist()
        planning.combine_headers(raw_rows, merges)
        if header_row is None:
            chosen_header, cols, sample_rows, detection = choose_best_header_row(raw_rows, name)
        else:
            if header_row >= len(raw_rows):
                chosen_header, cols, sample_rows = header_row, [], []
                detection = {"status": "unrecognized", "best_match": None, "candidates": []}
            else:
                header_cells = [str(c).strip() for c in raw_rows[header_row]]
                cols = []
                seen: dict[str, int] = {}
                for i, cell in enumerate(header_cells):
                    base = cell or f"Unnamed: {i}"
                    cnt = seen.get(base, 0)
                    seen[base] = cnt + 1
                    cols.append(base if cnt == 0 else f"{base}.{cnt}")
                sample_rows = []
                for row in raw_rows[header_row + 1 : header_row + 9]:
                    vals = [str(v).strip() for v in row]
                    if any(vals):
                        padded = vals + [""] * max(0, len(cols) - len(vals))
                        sample_rows.append(dict(zip(cols, padded)))
                detection = detect_sheet_models(name, cols, sample_rows)
        data_rows = max(0, len(raw_rows) - chosen_header - 1)
        rows = [dict(zip(cols, row)) for row in raw_rows[chosen_header+1:chosen_header+1+MAX_IMPORT_ROWS] if any(row)]
        business = planning.business_plan(name, cols, rows, detection, intent, path.stem)
        sheets_out[name] = {
            "business_plan": business,
            "merged_ranges": len(merges),
            "over_row_limit": data_rows > MAX_IMPORT_ROWS,
            "suggested_header_row": chosen_header,
            "columns": cols,
            "row_count_estimate": data_rows,
            "row_count_is_lower_bound": len(raw_rows) >= MAX_IMPORT_ROWS + chosen_header + 2,
            "sample_rows": sample_rows[:5],
            "detection": detection,
        }

    if suffix == ".csv":
        if sheet_name and sheet_name != "CSV":
            raise ValueError("CSV 文件的工作表名称应为 CSV")
        raw_df = _csv_frame(path)
        _process_sheet("CSV", raw_df)
    else:
        with pd.ExcelFile(path) as xl:
            if len(xl.sheet_names) > EXCEL_MAX_SHEETS:
                raise ValueError(f"工作表数量超过上限 {EXCEL_MAX_SHEETS}")
            available_sheets = list(xl.sheet_names)
            targets = [sheet_name] if sheet_name else available_sheets
            for target in targets:
                if target not in xl.sheet_names:
                    raise ValueError(f"工作表不存在：{target}（可用工作表：{xl.sheet_names}）")
                raw_df = pd.read_excel(
                    xl, sheet_name=target, header=None, dtype=str,
                    keep_default_na=False, nrows=MAX_IMPORT_ROWS + 32,
                )
                merges = planning.expand_merges(xl.book, target, raw_df) if suffix == ".xlsx" else []
                _process_sheet(target, raw_df, merges)

    if digest != planning.source_digest(path):
        raise ValueError("读取期间源文件发生变化，请重新识别")
    # Recommend topological import order across detected sheets
    order_entries = []
    for s_name, info in sheets_out.items():
        best = info["detection"].get("best_match")
        if best:
            order_entries.append({
                "sheet_name": s_name,
                "entity_type": best["entity_type"],
                "display_name": best["display_name"],
                "status": info["detection"]["status"],
                "confidence": best["confidence"],
                "dependency_level": best["dependency_level"],
            })
    ordered, blocked = planning.dependency_order(sheets_out)
    order_entries.sort(key=lambda x: (ordered + blocked).index(x["sheet_name"]))

    return {
        "success": True,
        "file_path": file_path,
        "sheet_count": len(sheets_out),
        "available_sheets": ["CSV"] if suffix == ".csv" else available_sheets,
        "source_digest": digest,
        "sheet_order": ordered,
        "blocked_dependencies": blocked,
        "next_step": "核对业务范围、候选对象和未映射列。按依赖逐阶段预览，每次展示 summary 并取得用户确认后方可执行。",
        "sheets": sheets_out,
        "recommended_import_order": order_entries,
        "supported_models": list_supported_models(),
    }


def _read_sheet_frame_sync(file_path: str, sheet_name: str, header_row: int) -> pd.DataFrame:
    path = Path(file_path)
    if path.is_file() and path.stat().st_size > UPLOAD_MAX_BYTES:
        raise ValueError("文件超过大小限制")
    options = dict(header=header_row, dtype=str, keep_default_na=False, nrows=MAX_IMPORT_ROWS + 1)
    if path.suffix.lower() == ".csv":
        return _csv_frame(path).iloc[header_row+1:].reset_index(drop=True)
    if path.is_file():
        with pd.ExcelFile(file_path) as wb:
            if len(wb.sheet_names) > EXCEL_MAX_SHEETS:
                raise ValueError(f"工作表数量超过上限 {EXCEL_MAX_SHEETS}")
            target = sheet_name or wb.sheet_names[0]
            if target not in wb.sheet_names:
                raise ValueError(f"工作表不存在：{target}")
            if path.suffix.lower() == ".xlsx":
                raw = pd.read_excel(wb, sheet_name=target, header=None, dtype=str,
                                    keep_default_na=False, nrows=header_row + MAX_IMPORT_ROWS + 2)
                planning.expand_merges(wb.book, target, raw)
                return raw.iloc[header_row+1:].reset_index(drop=True)
            return pd.read_excel(wb, sheet_name=target, **options)
    return pd.read_excel(file_path, sheet_name=sheet_name or 0, **options)


# ---------------------------------------------------------------------------
# Strict Value Parsing Helpers
# ---------------------------------------------------------------------------

def _parse_bool(raw: str, label: str) -> bool:
    low = raw.strip().casefold()
    if low in _BOOL_TRUE:
        return True
    if low in _BOOL_FALSE:
        return False
    raise ValueError(f"{label} 须为布尔值（是/否/true/false/1/0），当前值：{raw}")


def _parse_int(raw: str, label: str, *, min_value: int | None = None, max_value: int | None = None) -> int:
    text = raw.strip()
    try:
        dec = Decimal(text)
    except InvalidOperation:
        raise ValueError(f"{label} 须为整数，当前值：{raw}") from None
    if not dec.is_finite() or dec != dec.to_integral_value():
        raise ValueError(f"{label} 须为整数，当前值：{raw}")
    val = int(dec)
    if min_value is not None and val < min_value:
        raise ValueError(f"{label} 不能小于 {min_value}，当前值：{raw}")
    if max_value is not None and val > max_value:
        raise ValueError(f"{label} 不能大于 {max_value}，当前值：{raw}")
    return val


def _parse_number(raw: str, label: str, *, positive: bool = False, non_negative: bool = False, max_value: float | None = None) -> float:
    text = raw.strip()
    try:
        dec = Decimal(text)
    except InvalidOperation:
        raise ValueError(f"{label} 须为有效数字，当前值：{raw}") from None
    if not dec.is_finite():
        raise ValueError(f"{label} 须为有限数字")
    if positive and dec <= 0:
        raise ValueError(f"{label} 须为正数，当前值：{raw}")
    if non_negative and dec < 0:
        raise ValueError(f"{label} 不能为负数，当前值：{raw}")
    if max_value is not None and dec > Decimal(str(max_value)):
        raise ValueError(f"{label} 不能大于 {max_value}，当前值：{raw}")
    val = float(dec)
    if not math.isfinite(val) or Decimal(str(val)) != dec:
        raise ValueError(f"{label} 超出接口无损精度范围：{raw}")
    return val


def _parse_status(raw: str, label: str) -> int:
    key = re.sub(r"\s+", "", raw.strip()).casefold()
    if key in _STATUS_MAP:
        return _STATUS_MAP[key]
    raise ValueError(f"{label} 须为 Active(1) 或 Inactive(2)，当前值：{raw}")


def _parse_issue_control(raw: str, label: str) -> int:
    key = re.sub(r"[\s\-]+", "", raw.strip()).casefold()
    if key in _ISSUE_CONTROL_MAP:
        return _ISSUE_CONTROL_MAP[key]
    raise ValueError(
        f"{label} 须为 1..6 或对应名称（1=序列号/Serialized, 2=批量/Bulk, "
        f"3=批次和库位/LotAndStockPoint, 4=仅库位/StockPointOnly, "
        f"5=仅数量/QuantityOnly, 6=仅显示/DisplayOnly），当前值：{raw}"
    )


def _parse_date(raw: str, label: str) -> str:
    text = raw.strip()
    # Keep already valid ISO-8601 datetime with timezone/offset as-is
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})?", text):
        return text
    normalized = text.replace("/", "-")
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(normalized, fmt)
            return dt.strftime("%Y-%m-%dT%H:%M:%S")
        except ValueError:
            continue
    raise ValueError(f"{label} 日期格式无效（支持 YYYY-MM-DD 或 ISO-8601），当前值：{raw}")


# ---------------------------------------------------------------------------
# Live MES Lookup & Reference Helpers
# ---------------------------------------------------------------------------

async def _lookup_target(
    ctx: ReadContext,
    entity_type: str,
    name: str,
    revision: str = "",
    revisioned: bool = False,
    expand: str | None = None,
) -> tuple[str | None, dict[str, Any] | None]:
    expr = f"Name eq '{_escape_odata(name)}'"
    if revisioned:
        expr += f" and Revision eq '{_escape_odata(revision)}'"
    found = await ctx.get(entity_type, params={"$filter": expr, "$top": 2})
    rows = found.get("value")
    if not isinstance(rows, list) or len(rows) > 1 or _has_next_link(found):
        raise ValueError(f"{entity_type} 查询不完整或存在歧义：{name}" + (f"/{revision}" if revisioned else ""))
    if not rows:
        return None, None
    identifier = rows[0].get("InstanceID")
    if not identifier:
        raise ValueError(f"{entity_type} 匹配对象缺少 InstanceID")
    params = {"$expand": expand} if expand else None
    detail = await ctx.get(entity_type, identifier, params=params)
    return identifier, detail


def _check_editable(entity_type: str, detail: dict[str, Any]) -> None:
    if detail.get("IsFrozen") is True or detail.get("InstanceLocked") is True:
        raise ValueError(f"{entity_type} 已冻结或被变更管理锁定，禁止覆盖修改")


async def _resolve_named_ref(ctx: ReadContext, ref_entity: str, ref_name: str, dependencies: list[dict[str, Any]]) -> dict[str, Any]:
    obj = await ctx.resolve(ref_entity, {"Name": ref_name}, revisioned=False)
    dep = {"entity": ref_entity, "name": obj["Name"], "revision": None, "instance_id": obj["InstanceID"], "revisioned": False}
    if dep not in dependencies:
        dependencies.append(dep)
    return {"name": obj["Name"], "instanceId": obj["InstanceID"]}


async def _resolve_revisioned_ref(
    ctx: ReadContext,
    ref_entity: str,
    ref_name: str,
    ref_rev: str,
    dependencies: list[dict[str, Any]],
) -> dict[str, Any]:
    ref_query = {"Name": ref_name, "Revision": ref_rev or None, "UseROR": not bool(ref_rev)}
    obj = await ctx.resolve(ref_entity, ref_query, revisioned=True)
    dep = {
        "entity": ref_entity,
        "name": obj["Name"],
        "revision": obj["Revision"],
        "instance_id": obj["InstanceID"],
        "revisioned": True,
    }
    if dep not in dependencies:
        dependencies.append(dep)
    return {
        "name": obj["Name"],
        "revision": obj["Revision"],
        "instanceId": obj["InstanceID"],
        "useROR": False,
    }


def _extract_before_value(before: dict[str, Any], wire_name: str) -> Any:
    for k, v in before.items():
        if k.casefold() == wire_name.casefold():
            return _stable(v)
    return None


def _normalize_compare_value(value: Any) -> Any:
    if isinstance(value, dict) and ("name" in value or "Name" in value):
        name_val = value.get("Name") if "Name" in value else value.get("name")
        rev_val = value.get("Revision") if "Revision" in value else value.get("revision")
        out: dict[str, Any] = {"Name": name_val}
        if rev_val is not None:
            out["Revision"] = rev_val
        return out
    return value


def _compute_flat_diff(before: dict[str, Any], payload: dict[str, Any]) -> list[dict[str, Any]]:
    diffs = []
    for wire_key, new_val in payload.items():
        if wire_key in {"name", "revision"}:
            continue
        old_val = _extract_before_value(before, wire_key)
        if _normalize_compare_value(old_val) != _normalize_compare_value(new_val):
            diffs.append({"field": wire_key, "before": old_val, "after": _normalize_compare_value(new_val)})
    return diffs


# ---------------------------------------------------------------------------
# Plan Builders (Flat, Workflow, BOM)
# ---------------------------------------------------------------------------

async def _build_flat_plan(
    spec: ImportModelSpec,
    frame: pd.DataFrame,
    fields: dict[str, str],
    header_row: int,
    conflict_mode: str,
    reuse_existing: bool = False,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    if conflict_mode == "replace_children":
        raise ValueError(f"{spec.entity_type} 为扁平主数据模型，不支持 replace_children，请使用 create_only 或 upsert_fields")

    field_map = spec.field_map
    swagger_schema = swagger_schemas = None
    if spec.has_swagger_schema and spec.entity_type in SWAGGER_SCHEMAS:
        swagger_schema, swagger_schemas = get_swagger_schema(spec.entity_type)

    # Identify any extra mapped fields (allowed if valid in Swagger or generic catalog entity)
    known_keys = set(field_map.keys())
    extra_keys = [k for k in fields if k not in known_keys]
    if extra_keys and swagger_schema is not None:
        props_ci = {p.casefold(): p for p in swagger_schema.get("properties", {})}
        for ek in extra_keys:
            if ek.casefold() not in props_ci:
                raise ValueError(f"字段 '{ek}' 不在 {spec.entity_type} 的写入契约中")

    ctx = ReadContext(600)
    items: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    seen_keys: dict[tuple[str, str], int] = {}

    for index, source in frame.iterrows():
        excel_row = int(index) + header_row + 2
        raw_row = {k: str(source[col]).strip() for k, col in fields.items()}
        if not any(raw_row.values()):
            errors.append({"row": excel_row, "error": "存在完全空行，不会静默跳过，请清理空行后重试"})
            continue

        row_errors: list[str] = []
        for req_key in spec.required_keys:
            if not raw_row.get(req_key):
                row_errors.append(f"必填字段 {field_map[req_key].label}({req_key}) 为空")
        if row_errors:
            errors.append({"row": excel_row, "error": "；".join(row_errors)})
            continue

        name_val = raw_row["name"]
        rev_val = raw_row.get("revision", "") if spec.revisioned else ""
        identity_key = (name_val.casefold(), rev_val.casefold())
        if identity_key in seen_keys:
            errors.append({
                "row": excel_row,
                "error": f"文件内主键重复：{name_val}" + (f"/{rev_val}" if spec.revisioned else "") + f"（与第 {seen_keys[identity_key]} 行重复）",
            })
            continue
        seen_keys[identity_key] = excel_row

        try:
            payload: dict[str, Any] = {"name": name_val}
            if spec.revisioned:
                payload["revision"] = rev_val
            dependencies: list[dict[str, Any]] = []

            # Group revisioned reference pairs
            handled_rev_groups: set[str] = set()
            for f in spec.fields:
                if f.key in {"name", "revision"}:
                    continue
                if f.kind == "revisioned_ref_rev":
                    continue
                if f.kind == "revisioned_ref_name":
                    val = raw_row.get(f.key, "")
                    rev_field = next(
                        (rf for rf in spec.fields if rf.kind == "revisioned_ref_rev" and rf.ref_group == f.ref_group),
                        None,
                    )
                    ref_rev_val = raw_row.get(rev_field.key, "") if rev_field else ""
                    if not val:
                        if ref_rev_val:
                            raise ValueError(f"填写了 {rev_field.label} 但未填写 {f.label}")
                        continue
                    payload[f.wire_name] = await _resolve_revisioned_ref(ctx, f.ref_entity, val, ref_rev_val, dependencies)
                    handled_rev_groups.add(f.ref_group)
                    continue

                if f.key not in raw_row or not raw_row[f.key]:
                    continue
                val = raw_row[f.key]
                if f.kind == "string":
                    payload[f.wire_name] = val
                elif f.kind == "boolean":
                    payload[f.wire_name] = _parse_bool(val, f.label)
                elif f.kind == "integer":
                    payload[f.wire_name] = _parse_int(val, f.label)
                elif f.kind == "number":
                    positive = (spec.entity_type == "MfgOrders" and f.key == "qty")
                    payload[f.wire_name] = _parse_number(val, f.label, positive=positive, non_negative=True)
                elif f.kind == "status":
                    payload[f.wire_name] = _parse_status(val, f.label)
                elif f.kind == "date":
                    payload[f.wire_name] = _parse_date(val, f.label)
                elif f.kind == "named_ref":
                    payload[f.wire_name] = await _resolve_named_ref(ctx, f.ref_entity, val, dependencies)

            # Pass through extra mapped fields
            for ek in extra_keys:
                val = raw_row.get(ek, "")
                if val:
                    payload[ek] = val

            # Normalize against bundled Swagger schema when available
            if swagger_schema is not None and swagger_schemas is not None:
                payload = normalize_modeling_payload(spec.entity_type, payload, swagger_schema, swagger_schemas)

            target_id, before_raw = await _lookup_target(ctx, spec.entity_type, name_val, rev_val, spec.revisioned)
            if target_id:
                if conflict_mode == "create_only" and not reuse_existing:
                    raise ValueError(
                        f"{spec.display_name} 已存在：{name_val}" + (f"/{rev_val}" if spec.revisioned else "")
                        + "（当前冲突策略为 create_only；如需更新现有对象请设置 conflict_mode='upsert_fields'）"
                    )
                _check_editable(spec.entity_type, before_raw or {})
                update_body = {k: v for k, v in payload.items() if k not in {"name", "revision"}}
                diffs = _compute_flat_diff(before_raw or {}, payload)
                if reuse_existing and diffs:
                    raise ValueError("已有对象字段冲突，不能直接复用：" + raw_json(diffs))
                if not diffs:
                    action = "noop"
                    method = None
                    path = None
                    write_body = {}
                else:
                    # Only send changed fields in minimal sparse PUT
                    changed_keys = {d["field"] for d in diffs}
                    write_body = {k: v for k, v in update_body.items() if k in changed_keys}
                    action = "update"
                    method = "PUT"
                    path = f"/api/{spec.entity_type}/{target_id}"
                before_stable = _stable(before_raw)
            else:
                action = "create"
                method = "POST"
                path = f"/api/{spec.entity_type}"
                write_body = payload
                diffs = []
                before_stable = None

            items.append({
                "entity_type": spec.entity_type,
                "revisioned": spec.revisioned,
                "name": name_val,
                "revision": rev_val,
                "target_id": target_id,
                "excel_rows": [excel_row],
                "action": action,
                "method": method,
                "path": path,
                "body": write_body,
                "expected_fields": payload,
                "before": before_stable,
                "diffs": diffs,
                "dependencies": dependencies,
            })
        except (ValueError, KeyError, TypeError) as exc:
            errors.append({"row": excel_row, "name": name_val, "revision": rev_val, "error": str(exc)})

    return items, errors


async def _build_workflow_plan(
    frame: pd.DataFrame,
    fields: dict[str, str],
    header_row: int,
    conflict_mode: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    required = {"workflow_name", "workflow_revision", "step_name", "spec_name"}
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    errors: list[dict[str, Any]] = []

    for index, source in frame.iterrows():
        excel_row = int(index) + header_row + 2
        row: dict[str, Any] = {field: str(source[col]).strip() for field, col in fields.items()}
        row["excel_row"] = excel_row
        if any(not row.get(k) for k in required):
            errors.append({"row": excel_row, "error": "必要字段为空，不会跳过此行"})
            continue
        if "sequence" in fields and row.get("sequence"):
            try:
                row["sequence"] = _parse_int(row["sequence"], "步骤序号", min_value=1)
            except ValueError as exc:
                errors.append({"row": excel_row, "error": str(exc)})
                continue
        elif "sequence" in fields:
            errors.append({"row": excel_row, "error": "序号列已映射但当前行为空"})
            continue
        groups.setdefault((row["workflow_name"], row["workflow_revision"]), []).append(row)

    ctx = ReadContext(600)
    items: list[dict[str, Any]] = []
    for (name_val, rev_val), rows in groups.items():
        try:
            if len({r["step_name"] for r in rows}) != len(rows):
                raise ValueError("步骤名称重复")
            if "sequence" in fields:
                if len({r["sequence"] for r in rows}) != len(rows):
                    raise ValueError("步骤序号重复")
                rows.sort(key=lambda r: r["sequence"])
            if len({r.get("workflow_description", "") for r in rows}) > 1:
                raise ValueError("同一路线描述不一致")
            dependencies: list[dict[str, Any]] = []
            for row in rows:
                ref = {"Name": row["spec_name"], "Revision": row.get("spec_revision") or None, "UseROR": not bool(row.get("spec_revision"))}
                spec_obj = await ctx.resolve("Specs", ref, revisioned=True)
                row["spec_revision"] = spec_obj["Revision"]
                row["spec_id"] = spec_obj["InstanceID"]
                dep = {"entity": "Specs", "name": spec_obj["Name"], "revision": spec_obj["Revision"], "instance_id": spec_obj["InstanceID"], "revisioned": True}
                if dep not in dependencies:
                    dependencies.append(dep)
            identifier, before = await workflow_existing(ctx, name_val, rev_val)
            if identifier and conflict_mode != "replace_children":
                raise ValueError(
                    f"工艺路线已存在：{name_val}/{rev_val}（替换现有步骤需显式设置 conflict_mode='replace_children'）"
                )
            payloads = workflow_actions(name_val, rev_val, rows, before)
            items.append({
                "entity_type": "Workflows",
                "revisioned": True,
                "name": name_val,
                "revision": rev_val,
                "target_id": identifier,
                "excel_rows": [r["excel_row"] for r in rows],
                "action": "replace_route" if identifier else "create",
                "description": rows[0].get("workflow_description", ""),
                "before": before,
                "after_rows": rows,
                "payloads": payloads,
                "dependencies": dependencies,
            })
        except (ValueError, KeyError) as exc:
            errors.append({"workflow": name_val, "revision": rev_val, "error": str(exc)})
    return items, errors


async def _build_bom_plan(
    frame: pd.DataFrame,
    fields: dict[str, str],
    header_row: int,
    conflict_mode: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    required = {"bom_name", "bom_revision", "product_name", "quantity", "issue_control"}
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    errors: list[dict[str, Any]] = []

    for index, source in frame.iterrows():
        excel_row = int(index) + header_row + 2
        row: dict[str, Any] = {field: str(source[col]).strip() for field, col in fields.items()}
        row["excel_row"] = excel_row
        missing = [k for k in required if not row.get(k)]
        if missing:
            errors.append({"row": excel_row, "error": f"必填字段为空：{', '.join(sorted(missing))}"})
            continue
        groups.setdefault((row["bom_name"], row["bom_revision"]), []).append(row)

    ctx = ReadContext(600)
    items: list[dict[str, Any]] = []
    for (bom_name, bom_rev), rows in groups.items():
        try:
            # Verify root-level header consistency across rows of the same BOM
            header_fields = ("description", "notes", "eco", "status", "bill_type", "default_product_type")
            root_vals: dict[str, str] = {}
            for hf in header_fields:
                if hf in fields:
                    distinct = {r.get(hf, "") for r in rows if r.get(hf, "")}
                    if len(distinct) > 1:
                        raise ValueError(f"同一 BOM 的头字段 {hf} 在不同行不一致：{sorted(distinct)}")
                    if distinct:
                        root_vals[hf] = next(iter(distinct))

            dependencies: list[dict[str, Any]] = []
            target_id, before_raw = await _lookup_target(ctx, "BOMs", bom_name, bom_rev, revisioned=True, expand="MaterialList")
            if target_id:
                if conflict_mode == "create_only":
                    raise ValueError(
                        f"BOM 已存在：{bom_name}/{bom_rev}（当前冲突策略为 create_only；如需增量维护明细请用 upsert_fields，整份替换明细请用 replace_children）"
                    )
                _check_editable("BOMs", before_raw or {})
            before_lines = list((before_raw or {}).get("MaterialList") or [])
            before_by_name = {str(line.get("Name", "")).casefold(): line for line in before_lines}

            # Build normalized BOM line items
            parsed_lines: list[dict[str, Any]] = []
            seen_line_names: set[str] = set()
            for idx, r in enumerate(rows, 1):
                line_name = r.get("line_name", "").strip()
                if not line_name:
                    line_name = f"{r['product_name']}_{idx}"
                key_cf = line_name.casefold()
                if key_cf in seen_line_names:
                    raise ValueError(f"第 {r['excel_row']} 行 BOM 明细行名称重复：{line_name}")
                seen_line_names.add(key_cf)

                qty = _parse_number(r["quantity"], "需求用量", positive=True)
                ic = _parse_issue_control(r["issue_control"], "发料控制")
                prod_ref = await _resolve_revisioned_ref(ctx, "Products", r["product_name"], r.get("product_revision", ""), dependencies)

                line_wire: dict[str, Any] = {
                    "name": line_name,
                    "product": prod_ref,
                    "qtyRequired": qty,
                    "issueControl": ic,
                }
                if r.get("unit"):
                    line_wire["uom"] = await _resolve_named_ref(ctx, "UOMs", r["unit"], dependencies)
                if r.get("unit2"):
                    line_wire["uoM2"] = await _resolve_named_ref(ctx, "UOMs", r["unit2"], dependencies)
                if r.get("quantity2"):
                    line_wire["qty2Required"] = _parse_number(r["quantity2"], "第二用量", non_negative=True)
                if r.get("spec_name"):
                    line_wire["spec"] = await _resolve_revisioned_ref(ctx, "Specs", r["spec_name"], r.get("spec_revision", ""), dependencies)
                elif r.get("spec_revision"):
                    raise ValueError(f"第 {r['excel_row']} 行填写了装配规范版本但未填写装配规范名称")
                if r.get("phantom_bill_name"):
                    pb = await _resolve_revisioned_ref(ctx, "BOMs", r["phantom_bill_name"], r.get("phantom_bill_revision", ""), dependencies)
                    if pb["name"] == bom_name and pb["revision"] == bom_rev:
                        raise ValueError("虚拟 BOM 引用不能指向当前 BOM 版本自身")
                    line_wire["phantomBill"] = pb
                elif r.get("phantom_bill_revision"):
                    raise ValueError(f"第 {r['excel_row']} 行填写了虚拟BOM版本但未填写虚拟BOM名称")
                if r.get("reference_designator"):
                    line_wire["referenceDesignator"] = r["reference_designator"]
                if r.get("assembly_sequence"):
                    line_wire["assemblySequence"] = _parse_int(r["assembly_sequence"], "装配顺序", min_value=0)
                if r.get("scrap_percent"):
                    line_wire["scrapPercent"] = _parse_number(r["scrap_percent"], "损耗率", non_negative=True, max_value=100.0)
                if r.get("setup_quantity"):
                    line_wire["setupQty"] = _parse_number(r["setup_quantity"], "备料数量", non_negative=True)
                for b_key, wire_k, lbl in (
                    ("allow_over_consumption", "allowOverConsumption", "允许超领"),
                    ("allow_under_consumption", "allowUnderConsumption", "允许欠领"),
                    ("allow_substitution", "allowSubstitution", "允许替代"),
                ):
                    if r.get(b_key):
                        line_wire[wire_k] = _parse_bool(r[b_key], lbl)

                parsed_lines.append({
                    "excel_row": r["excel_row"],
                    "line_name": line_name,
                    "product_name": prod_ref["name"],
                    "product_revision": prod_ref["revision"],
                    "qty_required": qty,
                    "issue_control": ic,
                    "unit": line_wire.get("uom", {}).get("name") if isinstance(line_wire.get("uom"), dict) else None,
                    "wire": line_wire,
                })

            # Construct header payload
            body: dict[str, Any] = {} if target_id else {"name": bom_name, "revision": bom_rev, "isRevOfRcd": True}
            if "description" in root_vals:
                body["description"] = root_vals["description"]
            if "notes" in root_vals:
                body["notes"] = root_vals["notes"]
            if "eco" in root_vals:
                body["eco"] = root_vals["eco"]
            if "status" in root_vals:
                body["status"] = _parse_status(root_vals["status"], "状态")
            if "bill_type" in root_vals:
                body["billType"] = await _resolve_named_ref(ctx, "BillTypes", root_vals["bill_type"], dependencies)
            if "default_product_type" in root_vals:
                body["defaultProductType"] = await _resolve_named_ref(ctx, "ProductTypes", root_vals["default_product_type"], dependencies)

            if not target_id:
                body["materialList"] = [ln["wire"] for ln in parsed_lines]
                action = "create"
                method = "POST"
                path = "/api/BOMs"
                removed_lines: list[str] = []
            else:
                wrappers: list[dict[str, Any]] = []
                removed_lines = []
                if conflict_mode == "replace_children":
                    for old in before_lines:
                        old_name = old.get("Name")
                        if old_name and old_name.casefold() not in seen_line_names:
                            wrappers.append({"key": {"name": old_name}, "value": {}})
                            removed_lines.append(old_name)
                for ln in parsed_lines:
                    old = before_by_name.get(ln["line_name"].casefold())
                    if old:
                        wrappers.append({"key": {"name": old["Name"]}, "value": ln["wire"]})
                    else:
                        wrappers.append({"listItemAction": "add", "value": ln["wire"]})
                body["materialList-Expanded"] = wrappers
                action = "replace_children" if conflict_mode == "replace_children" else "update"
                method = "PUT"
                path = f"/api/BOMs/{target_id}"

            items.append({
                "entity_type": "BOMs",
                "revisioned": True,
                "name": bom_name,
                "revision": bom_rev,
                "target_id": target_id,
                "excel_rows": [r["excel_row"] for r in rows],
                "action": action,
                "method": method,
                "path": path,
                "body": body,
                "before": _stable(before_raw) if before_raw else None,
                "after_lines": [
                    {k: v for k, v in ln.items() if k != "wire"} for ln in parsed_lines
                ],
                "removed_lines": removed_lines,
                "dependencies": dependencies,
            })
        except (ValueError, KeyError, TypeError) as exc:
            errors.append({"bom": bom_name, "revision": bom_rev, "error": str(exc)})

    return items, errors


# ---------------------------------------------------------------------------
# Confirmation Summary for Safety / Approval UI
# ---------------------------------------------------------------------------

def confirmation_summary(plan_id: str | None, digest: str | None) -> str:
    if not plan_id or not digest:
        return "计划参数不完整，请重新预览。"
    with _db() as db:
        row = db.execute("SELECT digest,payload,state,created FROM plans WHERE id=?", (plan_id,)).fetchone()
    if not row or row[0] != digest or row[2] != "ready":
        return "计划无效、已执行或不可执行，请重新预览。"
    if time.time() - row[3] > PLAN_TTL_SECONDS:
        return "计划已过期（超过 1 小时），请重新预览。"
    plan = json.loads(row[1])
    lines = [
        f"导入模型：{plan['display_name']}（{plan['entity_type']}）｜冲突策略：{plan['conflict_mode']}｜共 {len(plan['items'])} 个目标对象（来源 {plan['row_count']} 行）",
        plan["warning"],
    ]
    lines.append(f"工作表：{plan['sheet_name']}；表头第 {plan['header_row'] + 1} 行")
    lines.append("列映射：" + "、".join(f"{v} → {k}" for k, v in plan["used_mapping"].items()
                                      if k not in plan.get("rules", {})))
    if plan.get("mode") == "workflow":
        lines.append("按线性顺序串联。不包含分支、返工或并行路线。")
    if plan.get("source_filename"):
        lines.append("文件：" + plan["source_filename"])
    if plan.get("rules"):
        lines.append("补全规则：" + raw_json(plan["rules"]))
    if plan.get("excluded_columns"):
        lines.append("本次不导入：" + "、".join(plan["excluded_columns"]))
    if plan.get("source_digest"):
        lines.append("文件校验：" + plan["source_digest"][:12])
    if plan.get("recovery_of"):
        lines.append("恢复预览：仅包含未发出写请求且仍匹配原状态的对象。原计划：" + plan["recovery_of"])
    if plan.get("other_sheets"):
        lines.append("其他工作表未包含：" + "、".join(plan["other_sheets"]))
    action_labels = {
        "create": "新建",
        "update": "增量更新",
        "replace_route": "替换路线步骤",
        "replace_children": "替换子件明细",
        "noop": "无变更（跳过写入）",
    }
    lines.insert(1, "；".join(f"{text} {sum(i['action'] == key for i in plan['items'])} 个"
                          for key, text in action_labels.items() if any(i["action"] == key for i in plan["items"])))
    lines.append("仅确认以上范围及下列对象后方可执行；取消不会写入。")
    for item in plan["items"]:
        ident = f"{item['name']}/{item['revision']}" if item.get("revisioned") else item["name"]
        act = action_labels.get(item["action"], item["action"])
        row_desc = f"第 {item['excel_rows'][0]} 行" if len(item["excel_rows"]) == 1 else f"第 {min(item['excel_rows'])}~{max(item['excel_rows'])} 行（共 {len(item['excel_rows'])} 行）"
        lines.append(f"- {ident}：{act}（{row_desc}）")
        if item["entity_type"] == "Workflows":
            old_steps = []
            if item.get("before"):
                old_steps = next(iter(item["before"]["workflows"].values()))["steps"]
            if old_steps:
                lines.append("  删除原步骤：" + "、".join(s["name"] for s in old_steps))
            for step in item.get("after_rows", []):
                lines.append(f"  Excel 第 {step['excel_row']} 行 → {step['step_name']} → Spec {step['spec_name']}/{step['spec_revision']}")
        elif item["entity_type"] == "BOMs":
            if item.get("removed_lines"):
                lines.append("  移除明细：" + "、".join(item["removed_lines"]))
            for ln in item.get("after_lines", []):
                unit_txt = f" {ln['unit']}" if ln.get("unit") else ""
                lines.append(
                    f"  Excel 第 {ln['excel_row']} 行 → 明细 {ln['line_name']} → 子件 {ln['product_name']}/{ln['product_revision']} × {ln['qty_required']}{unit_txt}（发料控制 {ln['issue_control']}）"
                )
        else:
            if item["action"] == "update" and item.get("diffs"):
                for d in item["diffs"]:
                    lines.append(f"  字段 {d['field']}：{d['before']} → {d['after']}")
            elif item["action"] == "create":
                summary_fields = {k: v for k, v in (item.get("body") or {}).items() if k not in {"name", "revision"}}
                if summary_fields:
                    lines.append("  写入字段：" + json.dumps(summary_fields, ensure_ascii=False))
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Write Journal & Execution Helpers
# ---------------------------------------------------------------------------

def _save_progress(plan_id: str | None, outcomes: list[dict[str, Any]]) -> None:
    if plan_id:
        with _db() as db:
            db.execute(
                "UPDATE plans SET outcome=? WHERE id=?",
                (raw_json({"status": "running", "actions": outcomes}), plan_id),
            )


async def _write_request(
    method: str,
    path: str,
    payload: dict[str, Any],
    outcomes: list[dict[str, Any]],
    plan_id: str | None = None,
    target_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    outcome: dict[str, Any] = {
        "method": method,
        "path": path,
        "success": None,
        "note": "请求已准备发送，最终结果尚未确认",
    }
    if target_meta:
        outcome["target"] = target_meta
    outcomes.append(outcome)
    _save_progress(plan_id, outcomes)

    raw = await request(method, path, body=payload, response_formatter=raw_json)
    try:
        data = json.loads(raw)
    except ValueError:
        data = None
    failed = (
        (data is None and not raw.startswith("✅"))
        or raw.startswith(("❌", "Error"))
        or (isinstance(data, dict) and bool(data.get("error") or data.get("ErrorCode")))
    )
    uncertain = any(
        text in raw
        for text in ("Request timed out", "Request failed", "HTTP 500", "HTTP 502", "HTTP 503", "HTTP 504")
    )
    outcome.update({
        "success": None if uncertain else not failed,
        "response": raw,
        "note": "通信失败，服务端可能已执行；需核对现场，禁止自动重试" if uncertain else "请求返回；不代表整个计划已完成",
    })
    _save_progress(plan_id, outcomes)
    if failed:
        raise ValueError(f"写请求失败（{method} {path}），已停止后续动作")
    return outcome


async def _reverify_before_write(plan: dict[str, Any]) -> None:
    """Re-read all target objects and frozen dependencies before issuing any write."""
    ctx = ReadContext(600)
    for item in plan["items"]:
        # Verify frozen dependencies still exist with exact InstanceID & Revision
        for dep in item.get("dependencies", []):
            ref: dict[str, Any] = {"Name": dep["name"], "InstanceId": dep["instance_id"]}
            if dep.get("revisioned"):
                ref["Revision"] = dep["revision"]
            await ctx.resolve(dep["entity"], ref, revisioned=bool(dep.get("revisioned")))

        # Verify target state has not drifted since preview
        if item["entity_type"] == "Workflows":
            cur_id, cur_before = await workflow_existing(ctx, item["name"], item["revision"])
            if cur_id != item["target_id"] or cur_before != item["before"]:
                raise ValueError(f"工艺路线 {item['name']}/{item['revision']} 在预览后发生变化，请重新预览")
        elif item["entity_type"] == "BOMs":
            cur_id, cur_raw = await _lookup_target(ctx, "BOMs", item["name"], item["revision"], revisioned=True, expand="MaterialList")
            cur_before = _stable(cur_raw) if cur_raw else None
            if cur_id != item["target_id"] or cur_before != item["before"]:
                raise ValueError(f"BOM {item['name']}/{item['revision']} 在预览后发生变化，请重新预览")
        else:
            cur_id, cur_raw = await _lookup_target(ctx, item["entity_type"], item["name"], item.get("revision", ""), bool(item.get("revisioned")))
            cur_before = _stable(cur_raw) if cur_raw else None
            if cur_id != item["target_id"] or cur_before != item["before"]:
                ident = f"{item['name']}/{item['revision']}" if item.get("revisioned") else item["name"]
                raise ValueError(f"{item['entity_type']} {ident} 在预览后发生变化，请重新预览")


async def _verify_written_item(ctx: ReadContext, item: dict[str, Any], identifier: str | None = None) -> None:
    if item["entity_type"] == "Workflows":
        from tools.workflow_steps import _read_steps
        actual = await _read_steps(identifier)
        expected = [r["step_name"] for r in item["after_rows"]]
        if not actual.get("standard_route_complete") or actual.get("standard_route") != expected:
            raise ValueError(f"写入后工艺路线 {item['name']}/{item['revision']} 步骤顺序验证未通过")
        actual_specs = {s["name"]: s.get("spec") for s in actual["steps"]}
        if len(actual_specs) != len(expected) or any(
            (actual_specs.get(r["step_name"]) or {}).get("Name") != r["spec_name"]
            or (actual_specs.get(r["step_name"]) or {}).get("Revision") != r["spec_revision"]
            for r in item["after_rows"]
        ):
            raise ValueError(f"写入后工艺路线 {item['name']}/{item['revision']} Spec 引用验证未通过")
        return

    if item["entity_type"] == "BOMs":
        cur_id, cur_raw = await _lookup_target(ctx, "BOMs", item["name"], item["revision"], revisioned=True, expand="MaterialList")
        if not cur_id or not cur_raw:
            raise ValueError(f"写入后未能读回 BOM {item['name']}/{item['revision']}")
        actual_lines = {str(ln.get("Name", "")).casefold(): ln for ln in (cur_raw.get("MaterialList") or [])}
        for ln in item["after_lines"]:
            found = actual_lines.get(ln["line_name"].casefold())
            if not found:
                raise ValueError(f"写入后 BOM {item['name']}/{item['revision']} 缺少明细 {ln['line_name']}")
            prod = found.get("Product") or {}
            if prod.get("Name") != ln["product_name"] or prod.get("Revision") != ln["product_revision"]:
                raise ValueError(f"写入后 BOM 明细 {ln['line_name']} 子件引用核对未通过")
        for removed in item.get("removed_lines", []):
            if removed.casefold() in actual_lines:
                raise ValueError(f"写入后 BOM 应移除的明细 {removed} 仍存在")
        return

    # Flat entity verification
    cur_id, cur_raw = await _lookup_target(ctx, item["entity_type"], item["name"], item.get("revision", ""), bool(item.get("revisioned")))
    if not cur_id or not cur_raw:
        ident = f"{item['name']}/{item['revision']}" if item.get("revisioned") else item["name"]
        raise ValueError(f"写入后未能读回 {item['entity_type']} {ident}")
    for wire_key, expected_val in (item.get("body") or {}).items():
        if wire_key in {"name", "revision"}:
            continue
        actual_val = _extract_before_value(cur_raw, wire_key)
        if _normalize_compare_value(actual_val) != _normalize_compare_value(expected_val):
            raise ValueError(f"写入后字段 {wire_key} 核对不一致：期望 {expected_val}，实际 {actual_val}")


async def _execute_plan_items(plan: dict[str, Any], outcomes: list[dict[str, Any]], plan_id: str) -> None:
    await _reverify_before_write(plan)
    ctx = ReadContext(600)

    for item in plan["items"]:
        if item["action"] == "noop":
            continue
        target_meta = {
            "entity_type": item["entity_type"],
            "name": item["name"],
            "revision": item.get("revision", ""),
            "action": item["action"],
        }
        if item["entity_type"] == "Workflows":
            identifier = item["target_id"]
            if not identifier:
                await _write_request(
                    "POST",
                    "/api/Workflows",
                    {"name": item["name"], "revision": item["revision"], "description": item.get("description", "")},
                    outcomes, plan_id, target_meta,
                )
                found_id, _ = await _lookup_target(ctx, "Workflows", item["name"], item["revision"], revisioned=True)
                if not found_id:
                    raise ValueError("创建工艺路线后无法唯一定位对象，停止执行")
                identifier = found_id
            for payload in item["payloads"]:
                await _write_request("PUT", f"/api/Workflows/{identifier}", payload, outcomes, plan_id, target_meta)
            await _verify_written_item(ctx, item, identifier)
        else:
            await _write_request(item["method"], item["path"], item["body"], outcomes, plan_id, target_meta)
            await _verify_written_item(ctx, item)


# ---------------------------------------------------------------------------
# MCP Tools
# ---------------------------------------------------------------------------

async def _check_candidates(file_path, result):
    """Only query known entity sets. A missing name is not authorization to create."""
    ctx = ReadContext(120)
    cache, directories = {}, {}
    for sheet, info in result["sheets"].items():
        business = info["business_plan"]
        if info["over_row_limit"] or business["confidence"] == "low" or business["readiness"] == "review_only":
            business["lookup_status"] = "未查询：行数超限、无通用写入契约或场景有歧义"
            continue
        frame = await asyncio.to_thread(_read_sheet_frame_sync, file_path, sheet, info["suggested_header_row"])
        frame.columns = info["columns"]
        candidates = {}
        spec = resolve_model_spec(business["scenario"]) if business["scenario"] else None
        if not spec:
            continue
        fields = business["suggested_mapping"]
        def collect(entity, col, revision_col=None, prefix=""):
            if col not in frame.columns:
                return
            for idx, row in frame.iterrows():
                value = str(row[col]).strip()
                if value:
                    key = (entity, prefix + value, str(row.get(revision_col, "")).strip())
                    candidates.setdefault(key, []).append(int(idx) + info["suggested_header_row"] + 2)
        base = {"Workflows": "workflow_", "BOMs": "bom_"}.get(spec.entity_type, "")
        collect(spec.entity_type, fields.get(base + "name"), fields.get(base + "revision"))
        for field in spec.fields:
            if field.key in fields and field.ref_entity and not field.key.endswith("revision"):
                collect(field.ref_entity, fields[field.key], fields.get(field.key.removesuffix("_name") + "_revision"))
        defaults = business["suggested_defaults"]
        if defaults.get("workflow_name") and defaults.get("workflow_revision"):
            candidates[("Workflows", defaults["workflow_name"], defaults["workflow_revision"])] = []
        if business["stage_templates"]:
            collect("Operations", fields["step_name"])
            collect("Specs", fields["step_name"], fields.get("spec_revision"), "SPEC_")
        if "工作中心" in frame.columns:
            collect("WorkCenters", "工作中心")
        checks = []
        for key, numbers in candidates.items():
            entity, name, revision = key
            if key not in cache:
                expr = f"Name eq '{_escape_odata(name)}'"
                if revision:
                    expr += f" and Revision eq '{_escape_odata(revision)}'"
                try:
                    page = await ctx.get(entity, params={"$filter": expr, "$top": 5})
                    rows = page.get("value")
                    if not isinstance(rows, list) or _has_next_link(page) or any(
                        not isinstance(r, dict) or r.get("Name") != name or not r.get("InstanceID")
                        or (revision and r.get("Revision") != revision) for r in rows
                    ):
                        raise ValueError("结果不完整或身份不一致")
                    state = "missing" if not rows else "multiple" if len(rows) > 1 else "exact"
                    cache[key] = dict(status=state, matches=[
                        {k: r.get(k) for k in ("Name", "Revision", "InstanceID", "IsFrozen")} for r in rows])
                except Exception as exc:
                    cache[key] = dict(status="unknown", reason=str(exc)[:180])
            if cache[key]["status"] == "missing" and entity not in directories:
                try:
                    page = await ctx.get(entity, params={"$select": "Name", "$top": 100})
                    directories[entity] = [x["Name"] for x in page["value"] if isinstance(x.get("Name"), str)][:100]
                except (ValueError, KeyError, TypeError, TimeoutError, AttributeError):
                    directories[entity] = []
            if cache[key]["status"] == "missing":
                from difflib import get_close_matches
                cache[key]["similar_sample_only"] = get_close_matches(name.removeprefix("SPEC_"),
                    directories[entity], n=3, cutoff=0.65)
            checks.append(dict(entity=entity, name=name, revision=revision, rows=numbers, **cache[key]))
        business["identity_checks"] = checks
        business["lookup_summary"] = {s: sum(r["status"] == s for r in checks)
                                      for s in ("exact", "missing", "multiple", "unknown")}
    if planning.source_digest(file_path) != result["source_digest"]:
        raise ValueError("现场查询期间源文件变化，需重新识别")


def _stage_report(title, records):
    from core import chat_tables
    if records:
        rows = [{"对象": r["entity_type"], "名称": r["name"], "版本": r.get("revision", ""),
                 "来源行": ",".join(map(str, r.get("excel_rows", []))),
                 "动作": r.get("action", r.get("planned_action")),
                 "结果": r.get("state", r.get("comparison")), "建议": r.get("recovery", ""), "差异或错误": r.get("error") or r.get("diffs") or ""}
                for r in records]
        payload = {"title": title, "columns": [{"key": k, "label": k} for k in rows[0]],
                           "rows": rows, "complete": True, "total_rows": len(rows)}
        chat_tables.stage(payload)
        return rows
    return []



@mcp.tool
async def inspect_excel_import(
    file_path: str,
    sheet_name: str = "",
    header_row: Optional[int] = None,
    intent: str = "",
    check_existing: bool = False,
) -> str:
    """通用 Excel/CSV 导入识别（纯只读）。自动解析工作表与样本数据，识别匹配的 MES 模型（工艺路线、BOM、产品、工单、工艺规范、工序、计量单位、产品类型、产线、容器层级、设备、客户、供应商、员工等）、推荐字段映射及多表依赖导入顺序。不修改任何 MES 数据。

    参数：
      - file_path: Excel（.xlsx/.xls）或 CSV 文件路径。
      - sheet_name: 可选，仅分析指定工作表；留空则分析全部工作表。
      - header_row: 可选，0-based 表头行号（0..30）；留空则自动探测前 31 行。
      - intent: 用户的原始业务目标。business_plan 是建议，不能视为已确认。
      - check_existing: 显式设 true 才只读查询现场候选身份。未知或多匹配时不得创建。
    """
    try:
        result = await asyncio.to_thread(_inspect_file_sync, file_path, sheet_name, header_row, intent)
        if check_existing:
            await _check_candidates(file_path, result)
        return raw_json(result)
    except Exception as exc:
        return raw_json({"success": False, "error": str(exc)})


def _store_preview(plan):
    plan_id = uuid.uuid4().hex
    digest = _digest(plan)
    with _db() as db:
        db.execute(
            "INSERT INTO plans VALUES (?,?,?,?,?,NULL)",
            (plan_id, digest, raw_json(plan), "ready", time.time()),
        )
    return raw_json({
        "executable": True,
        "requires_user_confirmation": True,
        "plan_id": plan_id,
        "plan_digest": digest,
        "expires_in_seconds": PLAN_TTL_SECONDS,
        "entity_type": plan["entity_type"],
        "display_name": plan["display_name"],
        "conflict_mode": plan["conflict_mode"],
        "auto_detected": plan["auto_detected"],
        "summary": confirmation_summary(plan_id, digest),
        "plan": plan,
    })


async def _recover_preview(file_path, old_id):
    with _db() as db:
        row = db.execute("SELECT digest,payload,state,outcome FROM plans WHERE id=?", (old_id,)).fetchone()
    if not row or row[2] != "stopped" or not row[3]:
        raise ValueError("仅已停止且有执行日志的计划可以生成恢复预览")
    plan = json.loads(row[1])
    if _digest(plan) != row[0] or plan["environment_id"] != _environment_id():
        raise ValueError("计划内容或环境已变化")
    if Path(file_path).stat().st_size > UPLOAD_MAX_BYTES or plan.get("source_digest") != planning.source_digest(file_path):
        raise ValueError("必须使用原计划同一文件恢复")
    actions = json.loads(row[3])["actions"]
    attempted = {(a["target"]["name"], a["target"].get("revision", "")) for a in actions}
    report = json.loads(await reconcile_excel_import_plan(old_id))
    pending = []
    for item, check in zip(plan["items"], report["items"], strict=True):
        if check["comparison"] == "matches_planned":
            continue
        if ((item["name"], item.get("revision", "")) in attempted
                or check["comparison"] not in {"matches_before", "matches_before_absent"}):
            raise ValueError(f"{item['name']} 写入结果不确定或现场存在差异，必须人工核对，不允许重放")
        pending.append(item)
    if not pending:
        return raw_json({"executable": False, "message": "现场已符合计划，无需重复写入", "report": report})
    plan.update(items=pending, recovery_of=old_id, row_count=sum(len(x["excel_rows"]) for x in pending))
    await _reverify_before_write(plan)
    return _store_preview(plan)


@mcp.tool
async def preview_excel_import(
    file_path: str,
    entity_type: str = "",
    mapping_json: str = "",
    sheet_name: str = "",
    header_row: Optional[int] = None,
    conflict_mode: Literal["create_only", "upsert_fields", "replace_children"] = "create_only",
    recovery_plan_id: str = "",
) -> str:
    """通用 Excel/CSV 批量导入预览（纯只读，不写入 MES）。支持自动或显式指定模型与列映射，逐行校验最多 200 行数据，解析并锁定所有外键固定版本，生成 1 小时有效的不可变计划与摘要。确认后调用 execute_excel_import_plan(plan_id, plan_digest) 单次执行。

    参数：
      - file_path: Excel/CSV 文件路径。
      - entity_type: 可选，目标模型（如 Workflows/BOMs/Products/MfgOrders/Specs/Operations/UOMs/ProductTypes/MfgLines/ContainerLevels/Resources/Customers 等，或中文别名如 工单/产品/BOM/工艺路线，也支持 catalog_modeling 可写目录实体）；留空则自动识别，仅高置信度无歧义时自动采用。
      - mapping_json: 可选 JSON，格式 {"sheet_name": "...", "header_row": 0, "fields": {"逻辑字段": "Excel列名"}} 或直接 {"逻辑字段": "Excel列名"}；留空则按自动匹配列生成。
      - mapping_json 还支持 source_digest（绑定识别文件）、constants（已确认常量）、templates（如 {"name":"SPEC_{工序名称}"}）、reuse_existing（仅同字段复用）。按 business_plan.stage_templates 分阶段填写缺值，依次预览工序、规范、路线。每阶段必须反馈 summary，经用户确认并回读成功后再预览下一阶段。
      - sheet_name: 可选工作表名（若 mapping_json 未指定）。
      - header_row: 可选 0-based 表头行号（若 mapping_json 未指定则自动探测）。
      - recovery_plan_id: 停止后用原文件及此 ID 单独恢复预览。只纳入未尝试、状态未变化的对象，仍需重新确认。
      - conflict_mode: 冲突策略。create_only（默认，对象已存在则拒绝）、upsert_fields（仅更新显式映射字段，不覆盖冻结对象）、replace_children（仅用于 Workflows/BOMs 显式替换子步骤/子件）。
    """
    try:
        if recovery_plan_id:
            if entity_type or mapping_json or sheet_name or header_row is not None or conflict_mode != "create_only":
                raise ValueError("恢复预览不允许同时更改原计划的参数")
            return await _recover_preview(file_path, recovery_plan_id)
        parsed_map: dict[str, Any] = {}
        if mapping_json and mapping_json.strip():
            raw_parsed = json.loads(mapping_json)
            if not isinstance(raw_parsed, dict):
                raise ValueError("mapping_json 必须为 JSON 对象")
            parsed_map = raw_parsed
            if "fields" in parsed_map:
                if not isinstance(parsed_map["fields"], dict):
                    raise ValueError("fields 必须为列映射对象")
                unknown = set(parsed_map) - {"sheet_name", "header_row", "fields", "entity_type", "conflict_mode",
                                             "constants", "templates", "source_digest", "reuse_existing"}
                if unknown:
                    raise ValueError("存在未识别的映射选项：" + ", ".join(sorted(unknown)))

        for key, supplied in (("sheet_name", sheet_name), ("header_row", header_row), ("entity_type", entity_type)):
            if key in parsed_map and supplied not in ("", None) and parsed_map[key] != supplied:
                raise ValueError(f"{key} 与 mapping_json 中的值冲突")
        if parsed_map.get("conflict_mode", conflict_mode) != conflict_mode:
            raise ValueError("请通过 conflict_mode 显式指定一致的冲突策略")
        reuse = parsed_map.get("reuse_existing", False)
        if type(reuse) is not bool or reuse and conflict_mode != "create_only":
            raise ValueError("reuse_existing 必须为布尔值且仅与 create_only 配合使用")
        effective_sheet = str(parsed_map.get("sheet_name") or sheet_name or "").strip()
        effective_header = parsed_map.get("header_row") if "header_row" in parsed_map else header_row
        explicit_fields = parsed_map.get("fields") if "fields" in parsed_map else (
            {k: v for k, v in parsed_map.items() if k not in {"sheet_name", "header_row", "entity_type", "conflict_mode", "constants", "templates", "source_digest", "reuse_existing"}}
            if parsed_map else {}
        )
        effective_entity = str(entity_type or parsed_map.get("entity_type") or "").strip()

        # Run inspection to resolve sheet / header_row / auto model / auto column mapping as needed
        inspected = await asyncio.to_thread(_inspect_file_sync, file_path, effective_sheet, effective_header)
        if not inspected["sheets"]:
            raise ValueError("文件中未找到任何工作表")
        if "source_digest" in parsed_map and parsed_map["source_digest"] != inspected["source_digest"]:
            raise ValueError("文件已变化，请重新识别并确认映射")
        if not effective_sheet and len(inspected["sheets"]) > 1:
            return raw_json({"executable": False, "needs_confirmation": True,
                             "error": "多工作表须明确本阶段 sheet_name，按引用顺序分别预览。",
                             "sheet_order": inspected["sheet_order"], "blocked_dependencies": inspected["blocked_dependencies"]})
        target_sheet = effective_sheet or next(iter(inspected["sheets"].keys()))
        sheet_info = inspected["sheets"][target_sheet]
        detection = sheet_info["detection"]

        if sheet_info["over_row_limit"]:
            raise ValueError(f"工作表超过 {MAX_IMPORT_ROWS} 行，请按完整对象分批，禁止拆散同一路线或 BOM")
        if effective_header is None:
            effective_header = sheet_info["suggested_header_row"]
        if not isinstance(effective_header, int) or not 0 <= effective_header <= 30:
            raise ValueError("header_row 必须为 0..30 的整数")

        auto_detected = False
        if not effective_entity:
            if detection["status"] != "matched" or not detection.get("best_match"):
                return raw_json({
                    "executable": False,
                    "needs_confirmation": True,
                    "sheet_name": target_sheet,
                    "suggested_header_row": effective_header,
                    "detection": detection,
                    "business_plan": sheet_info["business_plan"],
                    "error": "无法高置信度唯一识别导入模型，请明确指定 entity_type（以及必要时的 mapping_json）后重新预览。",
                })
            effective_entity = detection["best_match"]["entity_type"]
            auto_detected = True

        spec = resolve_model_spec(effective_entity)
        if spec is None:
            return raw_json({
                "executable": False,
                "error": f"不支持的导入模型：{effective_entity}",
                "supported_models": list_supported_models(),
            })

        # Resolve column mapping (explicit or auto-matched for the chosen model)
        if explicit_fields:
            fields = {str(k): str(v) for k, v in explicit_fields.items() if str(v).strip()}
        else:
            from core.excel_import_models import _match_columns
            fields, _ = _match_columns(sheet_info["columns"], spec)

        if reuse and spec.mode in {"workflow", "bom"}:
            raise ValueError("路线和 BOM 不允许仅按名称跳过子表差异")
        frame = await asyncio.to_thread(_read_sheet_frame_sync, file_path, target_sheet, effective_header)
        if planning.source_digest(file_path) != inspected["source_digest"]:
            raise ValueError("文件在预览期间变化，需重新识别")
        if len(frame.columns) != len(sheet_info["columns"]):
            raise ValueError("表头列数不一致，请重新确认")
        frame.columns = sheet_info["columns"]
        if any(col not in frame.columns for col in fields.values()):
            raise ValueError("映射列在源表中不存在")
        if spec.mode in {"workflow", "bom"}:
            extras = set(fields) - spec.field_map.keys()
            if extras:
                raise ValueError("不支持的明细映射：" + ", ".join(sorted(extras)))
        rules, used = planning.apply_rules(frame, spec, fields, parsed_map)
        excluded = [c for c in sheet_info["columns"] if c not in fields.values() and c not in used]
        missing_req = sorted(spec.required_keys - set(fields.keys()))
        if missing_req:
            return raw_json({
                "executable": False,
                "entity_type": spec.entity_type,
                "display_name": spec.display_name,
                "sheet_name": target_sheet,
                "header_row": effective_header,
                "suggested_mapping": fields,
                "missing_required": missing_req,
                "columns": sheet_info["columns"],
                "error": f"缺少必填字段映射：{', '.join(missing_req)}；请补充列映射后重新预览。",
            })

        if not 1 <= len(frame) <= MAX_IMPORT_ROWS:
            raise ValueError(f"数据行数必须为 1..{MAX_IMPORT_ROWS} 行（当前读取到 {len(frame)} 行）")


        if spec.mode == "workflow":
            items, errors = await _build_workflow_plan(frame, fields, effective_header, conflict_mode)
        elif spec.mode == "bom":
            items, errors = await _build_bom_plan(frame, fields, effective_header, conflict_mode)
        else:
            items, errors = await _build_flat_plan(spec, frame, fields, effective_header, conflict_mode, reuse)

        if errors:
            return raw_json({
                "executable": False,
                "entity_type": spec.entity_type,
                "display_name": spec.display_name,
                "sheet_name": target_sheet,
                "header_row": effective_header,
                "used_mapping": fields,
                "conflict_mode": conflict_mode,
                "errors": errors,
                "validated_items": items,
            })

        warning = (
            "多次写入不具备跨请求数据库事务性；任一步骤失败会立即停止且不会自动回滚。"
            + (" 替换模式会删除原有子步骤/未保留明细。" if conflict_mode == "replace_children" else "")
        )
        plan = {
            "kind": "universal_excel_import",
            "source_digest": inspected["source_digest"],
            "source_filename": Path(file_path).name,
            "rules": rules,
            "excluded_columns": excluded,
            "other_sheets": [s for s in inspected["available_sheets"] if s != target_sheet],
            "reuse_existing": reuse,
            "environment_id": _environment_id(),
            "entity_type": spec.entity_type,
            "display_name": spec.display_name,
            "mode": spec.mode,
            "sheet_name": target_sheet,
            "header_row": effective_header,
            "conflict_mode": conflict_mode,
            "used_mapping": fields,
            "auto_detected": auto_detected,
            "row_count": len(frame),
            "items": items,
            "warning": warning,
        }
        return _store_preview(plan)
    except Exception as exc:
        return raw_json({"executable": False, "error": str(exc)})


@mcp.tool
async def execute_excel_import_plan(plan_id: str, plan_digest: str) -> str:
    """执行已预览确认的通用 Excel 导入计划（单次生效，1 小时过期）。写前重新核对所有目标与固定依赖版本，获取实体并发锁并逐请求记录日志，首个失败立即停止且不自动重试。

    必填参数：
      - plan_id: preview_excel_import 返回的计划 ID。
      - plan_digest: preview_excel_import 返回的计划摘要。
    """
    with _db() as db:
        row = db.execute("SELECT digest,payload FROM plans WHERE id=?", (plan_id,)).fetchone()
    if not row or row[0] != plan_digest:
        return raw_json({"error": "计划不存在或摘要不符"})
    stored_plan = json.loads(row[1])
    lock_targets = [
        (
            item["entity_type"],
            f"{item['name']}\0{item['revision']}" if item.get("revisioned") else item["name"],
        )
        for item in stored_plan.get("items", [])
    ]
    try:
        with entity_locks(PLAN_DB.parent / "import_locks", lock_targets):
            return await _execute_stored_plan(plan_id, plan_digest)
    except RuntimeError as exc:
        return raw_json({"error": str(exc)})


async def _execute_stored_plan(plan_id: str, plan_digest: str) -> str:
    outcomes: list[dict[str, Any]] = []
    with _db() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT digest,payload,state,created FROM plans WHERE id=?", (plan_id,)).fetchone()
        if not row or row[0] != plan_digest or row[2] != "ready" or time.time() - row[3] > PLAN_TTL_SECONDS:
            return raw_json({"error": "计划不存在、摘要不符、已使用或已过期；请重新预览"})
        plan = json.loads(row[1])
        if _digest(plan) != plan_digest:
            return raw_json({"error": "计划内容校验失败"})
        if plan.get("environment_id") != _environment_id():
            return raw_json({"error": "计划属于不同服务环境或缺少环境绑定；请在当前环境重新预览。"})
        db.execute("UPDATE plans SET state='running' WHERE id=?", (plan_id,))
    try:
        await _execute_plan_items(plan, outcomes, plan_id)
        result = {"status": "verified", "entity_type": plan["entity_type"], "actions": outcomes}
    except Exception as exc:
        result = {
            "status": "stopped",
            "entity_type": plan["entity_type"],
            "error": str(exc),
            "actions": outcomes,
            "note": "已完成的写入不会自动回滚；不要自动重试，请调用 reconcile_excel_import_plan 核对现场状态。",
        }
    with _db() as db:
        db.execute("UPDATE plans SET state=?, outcome=? WHERE id=?", (result["status"], raw_json(result), plan_id))
    try:
        report = json.loads(await get_excel_import_plan(plan_id))
        result["item_results"] = report["item_results"]
    except (ValueError, TypeError, KeyError, sqlite3.Error, OSError):
        result["report_warning"] = "报告生成失败，请按计划 ID 查询记录，禁止重放。"
    return raw_json(result)


@mcp.tool
async def get_excel_import_plan(plan_id: str, export_excel: bool = False) -> str:
    """按精确 plan_id 读取持久化通用 Excel 导入计划及逐请求执行日志（纯只读）。export_excel=true 附加 Base64 编码的 xlsx 报告。running 仅表示计划已领取，中断后不可自动重放，需结合 reconcile_excel_import_plan 核对现场。"""
    with _db() as db:
        row = db.execute("SELECT digest,payload,state,created,outcome FROM plans WHERE id=?", (plan_id,)).fetchone()
    if not row:
        return raw_json({"error": "计划不存在"})
    plan = json.loads(row[1])
    outcome = json.loads(row[4]) if row[4] else None
    item_results = []
    actions = (outcome or {}).get("actions", [])
    for item in plan.get("items", []):
        matching = [
            a for a in actions
            if (a.get("target") or {}).get("entity_type") == item["entity_type"]
            and (a.get("target") or {}).get("name") == item["name"]
            and (a.get("target") or {}).get("revision", "") == item.get("revision", "")
        ]
        if item["action"] == "noop":
            state = "无变更（已跳过）"
        elif row[2] == "verified":
            state = "已写入并核对通过"
        elif not matching:
            state = "尚无写入证据"
        else:
            last = matching[-1]["success"]
            state = {True: "写请求已返回成功（整体尚未全部核对）", False: "写请求失败", None: "结果未知，需核对现场"}[last]
        item_results.append({
            "entity_type": item["entity_type"],
            "name": item["name"],
            "revision": item.get("revision", ""),
            "excel_rows": item["excel_rows"],
            "action": item["action"],
            "state": state,
            "diffs": item.get("diffs", []),
            "error": (outcome or {}).get("error", "") if matching and row[2] == "stopped" and matching[-1] is actions[-1] else "",
        })
    report = _stage_report("导入执行结果", item_results)
    attachment = {}
    if export_excel and report:
        from base64 import b64encode
        from core.chat_tables import excel_bytes
        headers = list(report[0])
        content = await asyncio.to_thread(excel_bytes, headers,
            ([raw_json(v) if isinstance(v, (list, dict)) else v for v in record.values()] for record in report),
            "导入结果 " + plan["sheet_name"], plan_id + " / " + row[2])
        attachment["report_xlsx_base64"] = b64encode(content).decode("ascii")
    return raw_json({
        **attachment,
        "plan_id": plan_id,
        "plan_digest": row[0],
        "entity_type": plan.get("entity_type"),
        "display_name": plan.get("display_name"),
        "status": row[2],
        "expired": time.time() - row[3] > PLAN_TTL_SECONDS,
        "item_results": item_results,
        "plan": plan,
        "outcome": outcome,
        "note": "running 仅表示计划已领取；进程中断后不可自动重放，请调用 reconcile_excel_import_plan 核对现场。",
    })


@mcp.tool
async def reconcile_excel_import_plan(plan_id: str) -> str:
    """只读核对通用 Excel 导入计划与 MES 现场实际状态。逐项报告 matches_planned / matches_before_absent / matches_before / different / unknown，不重试写入、不重置审批。"""
    with _db() as db:
        row = db.execute("SELECT payload,state FROM plans WHERE id=?", (plan_id,)).fetchone()
    if not row:
        return raw_json({"error": "计划不存在"})
    plan = json.loads(row[0])
    if plan.get("environment_id") != _environment_id():
        return raw_json({"error": "计划环境与当前服务不一致或未绑定，不能跨环境核对。"})

    ctx = ReadContext(600)
    results = []
    for item in plan.get("items", []):
        entry: dict[str, Any] = {
            "entity_type": item["entity_type"],
            "name": item["name"],
            "revision": item.get("revision", ""),
            "planned_action": item["action"],
            "excel_rows": item["excel_rows"],
        }
        results.append(entry)
        try:
            if item["entity_type"] == "Workflows":
                from tools.workflow_steps import _read_steps
                cur_id, _ = await _lookup_target(ctx, "Workflows", item["name"], item["revision"], revisioned=True)
                if not cur_id:
                    entry["comparison"] = "matches_before_absent" if not item["target_id"] else "different_missing"
                    continue
                actual = await _read_steps(cur_id)
                if actual.get("error"):
                    raise ValueError(actual["error"])
                planned = item["after_rows"]
                refs = {s["name"]: s.get("spec") or {} for s in actual["steps"]}
                matches = (
                    actual.get("steps_complete")
                    and actual.get("standard_route_complete")
                    and actual["standard_route"] == [s["step_name"] for s in planned]
                    and len(refs) == len(planned)
                    and all(
                        refs.get(s["step_name"], {}).get("Name") == s["spec_name"]
                        and refs.get(s["step_name"], {}).get("Revision") == s["spec_revision"]
                        for s in planned
                    )
                )
                if matches:
                    entry["comparison"] = "matches_planned"
                else:
                    cur_before_id, cur_before = await workflow_existing(ctx, item["name"], item["revision"])
                    entry["comparison"] = "matches_before" if cur_before_id == item["target_id"] and cur_before == item["before"] else "different"
            elif item["entity_type"] == "BOMs":
                cur_id, cur_raw = await _lookup_target(ctx, "BOMs", item["name"], item["revision"], revisioned=True, expand="MaterialList")
                if not cur_id or not cur_raw:
                    entry["comparison"] = "matches_before_absent" if not item["target_id"] else "different_missing"
                    continue
                actual_lines = {str(ln.get("Name", "")).casefold(): ln for ln in (cur_raw.get("MaterialList") or [])}
                all_present = all(
                    ln["line_name"].casefold() in actual_lines
                    and (actual_lines[ln["line_name"].casefold()].get("Product") or {}).get("Name") == ln["product_name"]
                    and (actual_lines[ln["line_name"].casefold()].get("Product") or {}).get("Revision") == ln["product_revision"]
                    for ln in item["after_lines"]
                )
                all_removed = all(rem.casefold() not in actual_lines for rem in item.get("removed_lines", []))
                if all_present and all_removed:
                    entry["comparison"] = "matches_planned"
                elif _stable(cur_raw) == item["before"]:
                    entry["comparison"] = "matches_before"
                else:
                    entry["comparison"] = "different"
            else:
                cur_id, cur_raw = await _lookup_target(ctx, item["entity_type"], item["name"], item.get("revision", ""), bool(item.get("revisioned")))
                if not cur_id or not cur_raw:
                    entry["comparison"] = "matches_before_absent" if not item["target_id"] else "different_missing"
                    continue
                if item["action"] == "noop":
                    entry["comparison"] = "matches_planned" if _stable(cur_raw) == item["before"] else "different"
                else:
                    expected_body = item.get("body") or {}
                    all_match = all(
                        _normalize_compare_value(_extract_before_value(cur_raw, k)) == _normalize_compare_value(v)
                        for k, v in expected_body.items()
                        if k not in {"name", "revision"}
                    )
                    if all_match:
                        entry["comparison"] = "matches_planned"
                    elif item["before"] is not None and _stable(cur_raw) == item["before"]:
                        entry["comparison"] = "matches_before"
                    else:
                        entry["comparison"] = "different"
        except (ValueError, KeyError, TypeError) as exc:
            entry.update({"comparison": "unknown", "error": str(exc)})

    for entry in results:
        comparison = entry["comparison"]
        entry["recovery"] = ("保留，不重复写入" if comparison == "matches_planned" else
                             "重新预览并确认" if comparison in ("matches_before", "matches_before_absent") else
                             "人工核对，禁止重放")
    _stage_report("导入回读与差异", results)
    return raw_json({
        "plan_id": plan_id,
        "plan_status": row[1],
        "entity_type": plan.get("entity_type"),
        "items": results,
        "note": "只读现状核对，不代表执行归因或事务快照；不会重置计划或自动重试。",
    })
