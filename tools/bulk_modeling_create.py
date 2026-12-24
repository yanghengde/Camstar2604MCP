"""Bulk Modeling Create MCP Tools
================================
Unified, single-confirmation bulk creation for 36 core Camstar Modeling
entities (MfgOrders, Products, Specs, Operations, Resources, factory master
data, reference data, and reason/business dictionaries) without requiring an
Excel file.

Supports two input modes (1..500 objects per plan):
  1. Prefix + count auto-numbering (e.g. MO-2026-001..MO-2026-050)
  2. Explicit items list with per-object fields + optional common_fields

Uses live Camstar Swagger contract normalization (fetched once per plan),
batched OData collision preflight, single confirmation gate, controlled
concurrent execution with circuit breaker, SQLite audit tracking, and batched
OData read-only reconciliation.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated, Literal, get_args

from pydantic import Field

from config import CAMSTAR_BASE_URL
from core.http_client import request
from core.modeling_payload import normalize_modeling_payload
from core.modeling_requirements import supplied
from tools import mcp, modeling_maintenance as native
from tools.modeling_details import raw_json

PLAN_DB = Path(__file__).resolve().parents[1] / "data" / "bulk_modeling_create.sqlite"
MAX_COUNT = 500
DEFAULT_CONCURRENCY = 4
MAX_CONCURRENCY = 6
PLAN_TTL_SECONDS = 1800
ODATA_FILTER_CHUNK = 12

BulkModelingEntity = Literal[
    # Production & Engineering core
    "MfgOrders", "Products", "Specs", "Operations", "Resources",
    # Factory & Equipment master data
    "Factories", "WorkCenters", "Shifts", "MfgCalendars", "PhysicalLocations",
    "ResourceGroups", "ResourceTypes", "ResourceFamilies",
    "ResourceStatusModels", "ResourceStatusCodes", "ResourceStatusReasons",
    "Organizations",
    # Reference master data
    "UOMs", "MfgLines", "ProductTypes", "ContainerLevels",
    # Reasons & business dictionaries
    "HoldReasons", "ReleaseReasons", "ScrapReasons", "LossReasons",
    "ReworkReasons", "StartReasons", "ContainerDefectReasons",
    "ComponentDefectReasons", "RemovalReasons", "IssueReasons",
    "IssueDifferenceReasons", "RemoveDifferenceReasons",
    "Owners", "Customers", "Vendors", "OrderTypes", "ProductFamilies",
    "Occupations", "PriorityCodes", "EmployeeGroups",
]

SUPPORTED_ENTITIES = frozenset(get_args(BulkModelingEntity))
VERSIONED_ENTITIES = frozenset({"Products", "Specs"})
_FORBIDDEN_CHARS = re.compile(r"['\"\r\n\t\x00]")
_SECRET_KEY_RE = re.compile(r"password|passwd|secret|token|credential|signature", re.I)


def _digest(obj: object) -> str:
    raw = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _modeling_env() -> str:
    return CAMSTAR_BASE_URL.rstrip("/")


@contextmanager
def db_connect():
    PLAN_DB.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(PLAN_DB), timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=30000")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS bulk_modeling_plans (
                id TEXT PRIMARY KEY,
                digest TEXT NOT NULL,
                spec_json TEXT NOT NULL,
                state TEXT NOT NULL,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL,
                started_at REAL,
                finished_at REAL,
                summary_json TEXT
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS bulk_modeling_items (
                plan_id TEXT NOT NULL,
                seq INTEGER NOT NULL,
                object_name TEXT NOT NULL,
                revision TEXT,
                payload_json TEXT NOT NULL,
                status TEXT NOT NULL,
                instance_id TEXT,
                error TEXT,
                updated_at REAL,
                PRIMARY KEY (plan_id, seq)
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_bulk_modeling_items_status ON bulk_modeling_items(plan_id, status)"
        )
        yield conn
        conn.commit()
    finally:
        conn.close()


def _reject_secrets(obj: object) -> None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            if _SECRET_KEY_RE.search(str(k)):
                raise ValueError(f"禁止在批量建模字段中传入凭据或敏感键：{k}")
            _reject_secrets(v)
    elif isinstance(obj, list):
        for item in obj:
            _reject_secrets(item)


def _clean_text(value: str, label: str, max_len: int = 128) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{label}必须是字符串。")
    trimmed = value.strip()
    if not trimmed or trimmed != value:
        raise ValueError(f"{label}不能为空或包含首尾空白。")
    if len(trimmed) > max_len or not trimmed.isprintable() or _FORBIDDEN_CHARS.search(trimmed):
        raise ValueError(f"{label}包含非法字符或超过 {max_len} 字符：{trimmed!r}")
    return trimmed


def build_raw_items(
    *,
    entity: str,
    prefix: str | None = None,
    count: int | None = None,
    start_index: int = 1,
    zero_pad: int | None = None,
    separator: str = "-",
    suffix: str = "",
    description_template: str | None = None,
    items: list[dict] | None = None,
    common_fields: dict | None = None,
) -> list[dict]:
    """Build merged raw payload dicts from either prefix+count or explicit items list."""
    if entity not in SUPPORTED_ENTITIES:
        raise ValueError(f"不支持的批量创建实体：{entity}。")
    if common_fields is not None and not isinstance(common_fields, dict):
        raise ValueError("common_fields 必须是 JSON 对象。")
    base_fields = dict(common_fields or {})
    _reject_secrets(base_fields)

    has_prefix = prefix is not None or count is not None
    has_items = items is not None
    if has_prefix == has_items:
        raise ValueError("请二选一：提供 prefix + count 自动生成对象，或提供显式 items 对象清单。")

    built: list[dict] = []
    if has_items:
        if not isinstance(items, list) or not 1 <= len(items) <= MAX_COUNT:
            raise ValueError(f"items 须包含 1 至 {MAX_COUNT} 个对象字典。")
        for idx, row in enumerate(items, start=1):
            if not isinstance(row, dict) or not row:
                raise ValueError(f"items[{idx}] 必须是非空字典。")
            _reject_secrets(row)
            merged = {**base_fields, **row}
            # Allow Name or name before schema normalization
            raw_name = merged.pop("Name", None)
            if "name" not in merged and raw_name is not None:
                merged["name"] = raw_name
            merged["name"] = _clean_text(merged.get("name"), f"items[{idx}].name")
            if entity in VERSIONED_ENTITIES:
                raw_rev = merged.pop("Revision", None)
                if "revision" not in merged and raw_rev is not None:
                    merged["revision"] = raw_rev
                merged["revision"] = _clean_text(merged.get("revision"), f"items[{idx}].revision", max_len=32)
            built.append(merged)
    else:
        pfx = _clean_text(prefix, "prefix", max_len=64)
        if type(count) is not int or not 1 <= count <= MAX_COUNT:
            raise ValueError(f"count 必须为 1 至 {MAX_COUNT} 的整数。")
        if type(start_index) is not int or start_index < 0:
            raise ValueError("start_index 必须为非负整数。")
        if zero_pad is not None and (type(zero_pad) is not int or not 0 <= zero_pad <= 10):
            raise ValueError("zero_pad 必须为 0 至 10 的整数。")
        if not isinstance(separator, str) or len(separator) > 4 or _FORBIDDEN_CHARS.search(separator):
            raise ValueError("separator 长度不得超过 4 且不能含非法字符。")
        if not isinstance(suffix, str) or len(suffix) > 32 or _FORBIDDEN_CHARS.search(suffix):
            raise ValueError("suffix 长度不得超过 32 且不能含非法字符。")
        if suffix and not suffix.isprintable():
            raise ValueError("suffix 包含不可打印字符。")

        end_index = start_index + count - 1
        width = max(3, len(str(end_index))) if zero_pad is None else zero_pad
        eff_sep = "" if (separator == "-" and pfx.endswith(("-", "_"))) else separator
        for seq, idx in enumerate(range(start_index, start_index + count), start=1):
            name = _clean_text(
                f"{pfx}{eff_sep}{idx:0{width}d}{suffix}" if width > 0 else f"{pfx}{eff_sep}{idx}{suffix}",
                "生成名称",
            )
            merged = dict(base_fields)
            merged.pop("Name", None)
            merged["name"] = name
            if description_template is not None:
                if not isinstance(description_template, str):
                    raise ValueError("description_template 必须是字符串。")
                merged["description"] = description_template.format(name=name, seq=seq, index=idx)
            if entity in VERSIONED_ENTITIES:
                raw_rev = merged.pop("Revision", None)
                if "revision" not in merged and raw_rev is not None:
                    merged["revision"] = raw_rev
                merged["revision"] = _clean_text(merged.get("revision"), "common_fields.revision", max_len=32)
            built.append(merged)

    seen: set[tuple[str, str | None]] = set()
    for row in built:
        rev = row.get("revision") if entity in VERSIONED_ENTITIES else None
        key = (row["name"].casefold(), rev.casefold() if isinstance(rev, str) else None)
        if key in seen:
            label = f"{row['name']} (Rev {rev})" if rev else row["name"]
            raise ValueError(f"计划中存在重复对象（不区分大小写）：{label}")
        seen.add(key)
    return built


async def _read_create_schema(entity: str) -> tuple[dict, dict, str]:
    """Read POST /api/{entity} Swagger contract once for the entire bulk batch."""
    path = f"/api/{entity}"
    op, schemas = await native.read_operation_contract(entity, "POST", path)
    schema = native.request_body_schema(op, schemas, "POST", path)
    stamp = _digest([op, schema])
    return schema, schemas, stamp


async def _find_existing_objects(entity: str, keys: list[tuple[str, str | None]]) -> dict[tuple[str, str | None], dict]:
    """Batched OData lookup for existing objects in Modeling."""
    versioned = entity in VERSIONED_ENTITIES
    select = "InstanceID,Name,Revision" if versioned else "InstanceID,Name"
    found: dict[tuple[str, str | None], dict] = {}
    unique_names = list(dict.fromkeys(name for name, _ in keys))
    for offset in range(0, len(unique_names), ODATA_FILTER_CHUNK):
        chunk = unique_names[offset : offset + ODATA_FILTER_CHUNK]
        expr = " or ".join(f"Name eq '{n.replace(chr(39), chr(39)*2)}'" for n in chunk)
        raw = await request(
            "GET",
            f"/api/{entity}",
            params={"$filter": expr, "$select": select, "$top": str(len(chunk) * 5 + 10)},
            response_formatter=raw_json,
        )
        if isinstance(raw, str) and raw.startswith("❌"):
            raise ValueError(f"查询 {entity} 既有记录失败：{raw[:220]}")
        data = json.loads(raw)
        rows = data.get("value") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            raise ValueError(f"{entity} 既有记录查询返回格式异常。")
        for row in rows:
            name = str(row.get("Name") or "")
            rev = str(row.get("Revision") or "") if versioned else None
            if name:
                found[(name.casefold(), rev.casefold() if rev is not None else None)] = row
    return found


def _parse_create_response(raw: str) -> tuple[str, str | None, str | None]:
    """Classify POST /api/{entity} response into ('succeeded'|'failed'|'unknown', instance_id, error)."""
    if not isinstance(raw, str) or not raw.strip():
        return "unknown", None, "服务端返回空响应，结果未知。"
    text = raw.strip()
    if text.startswith("❌ HTTP "):
        m = re.match(r"❌ HTTP (\d{3})\b", text)
        code = int(m.group(1)) if m else 0
        if 400 <= code < 500:
            return "failed", None, text[:300]
        return "unknown", None, text[:300]
    if text.startswith("❌"):
        return "unknown", None, text[:300]
    if text.startswith("✅"):
        return "succeeded", None, None
    try:
        data = json.loads(text)
    except ValueError:
        return "unknown", None, f"无法解析响应：{text[:200]}"
    if not isinstance(data, dict):
        return "unknown", None, "响应非 JSON 对象，结果未知。"
    if data.get("ErrorCode") or data.get("errorCode") or data.get("error") or data.get("Error"):
        msg = data.get("Message") or data.get("message") or data.get("error") or str(data)[:240]
        return "failed", None, str(msg)[:300]
    iid = data.get("InstanceID") or data.get("instanceID") or data.get("InstanceId") or data.get("instanceId")
    return "succeeded", str(iid) if iid else None, None


@mcp.tool
async def prepare_bulk_modeling_create(
    entity: BulkModelingEntity,
    prefix: str | None = None,
    count: int | None = None,
    start_index: int = 1,
    zero_pad: int | None = None,
    separator: str = "-",
    suffix: str = "",
    description_template: str | None = None,
    items: list[dict] | None = None,
    common_fields: dict | None = None,
    conflict_policy: Literal["fail", "skip_existing"] = "fail",
) -> str:
    """准备大批量创建 Camstar Modeling 主数据对象的不可变计划（支持 1 至 500 个对象，覆盖 MfgOrders/Products/Specs/Operations/Resources/工作中心/班次/产线/计量单位/容器层级/各类原因码与字典等 36 类核心实体）。
    支持“前缀+数量自动编号”（prefix+count）或“显式对象清单”（items + common_fields），无需制作 Excel 文件。
    一次性读取现场 Swagger 校验所有字段，分批查重，不执行任何写入；展示计划摘要后经用户确认一次调用 execute_bulk_modeling_create 批量创建，再用 reconcile_bulk_modeling_create_plan 核对。"""
    try:
        if conflict_policy not in ("fail", "skip_existing"):
            raise ValueError("conflict_policy 仅支持 fail 或 skip_existing。")

        raw_items = build_raw_items(
            entity=entity,
            prefix=prefix,
            count=count,
            start_index=start_index,
            zero_pad=zero_pad,
            separator=separator,
            suffix=suffix,
            description_template=description_template,
            items=items,
            common_fields=common_fields,
        )

        # Fetch live Swagger create contract ONCE and strictly normalize/validate every payload
        schema, schemas, contract_digest = await _read_create_schema(entity)
        required = set(schema.get("required", ()))
        normalized_items: list[tuple[str, str | None, dict]] = []
        for idx, raw_body in enumerate(raw_items, start=1):
            norm = normalize_modeling_payload(entity, raw_body, schema, schemas, strict=True)
            missing = required - supplied(norm)
            if missing:
                raise ValueError(f"第 {idx} 项（{raw_body['name']}）缺少必填字段：{', '.join(sorted(missing))}")
            if entity == "ResourceStatusCodes" and norm.get("availability") not in (1, 2):
                raise ValueError("ResourceStatusCodes 须明确指定 availability=1（可用）或 2（不可用）。")
            rev = str(norm["revision"]) if entity in VERSIONED_ENTITIES else None
            normalized_items.append((str(norm["name"]), rev, norm))

        # Batched OData collision check
        keys = [(name, rev) for name, rev, _ in normalized_items]
        existing_map = await _find_existing_objects(entity, keys)
        existing_labels: list[str] = []
        to_create: list[tuple[str, str | None, dict]] = []
        for name, rev, norm in normalized_items:
            lookup_key = (name.casefold(), rev.casefold() if rev is not None else None)
            if lookup_key in existing_map:
                existing_labels.append(f"{name} (Rev {rev})" if rev else name)
            else:
                to_create.append((name, rev, norm))

        if existing_labels and conflict_policy == "fail":
            return raw_json(
                {
                    "executable": False,
                    "writes_executed": False,
                    "entity": entity,
                    "error": (
                        f"检测到 {len(existing_labels)} 个 {entity} 对象已存在（conflict_policy='fail'）。"
                        "请调整名称/前缀，或传 conflict_policy='skip_existing' 仅创建缺失对象。"
                    ),
                    "existing_count": len(existing_labels),
                    "existing_sample": existing_labels[:20],
                    "total_requested": len(normalized_items),
                    "would_create_count": len(to_create),
                }
            )
        if not to_create:
            return raw_json(
                {
                    "executable": False,
                    "writes_executed": False,
                    "entity": entity,
                    "error": f"全部 {len(normalized_items)} 个 {entity} 对象均已存在，没有需要新建的条目。",
                    "existing_count": len(existing_labels),
                    "existing_sample": existing_labels[:20],
                }
            )

        now = time.time()
        plan_id = uuid.uuid4().hex
        first_label = f"{to_create[0][0]} (Rev {to_create[0][1]})" if to_create[0][1] else to_create[0][0]
        last_label = f"{to_create[-1][0]} (Rev {to_create[-1][1]})" if to_create[-1][1] else to_create[-1][0]
        spec = {
            "version": 1,
            "entity": entity,
            "versioned": entity in VERSIONED_ENTITIES,
            "environment": _modeling_env(),
            "contract_digest": contract_digest,
            "conflict_policy": conflict_policy,
            "total_requested": len(normalized_items),
            "to_create_count": len(to_create),
            "skipped_existing_count": len(existing_labels),
            "first_item": first_label,
            "last_item": last_label,
            "items_digest": _digest([norm for _, _, norm in to_create]),
        }
        plan_digest = _digest(spec)

        with db_connect() as db:
            db.execute(
                "INSERT INTO bulk_modeling_plans VALUES (?,?,?,?,?,?,NULL,NULL,NULL)",
                (plan_id, plan_digest, raw_json(spec), "ready", now, now),
            )
            rows = []
            for seq, (name, rev, norm) in enumerate(normalized_items, start=1):
                lookup_key = (name.casefold(), rev.casefold() if rev is not None else None)
                ex = existing_map.get(lookup_key)
                rows.append(
                    (
                        plan_id,
                        seq,
                        name,
                        rev,
                        raw_json(norm),
                        "skipped_existing" if ex is not None else "pending",
                        str(ex.get("InstanceID")) if ex is not None else None,
                        None,
                        now,
                    )
                )
            db.executemany("INSERT INTO bulk_modeling_items VALUES (?,?,?,?,?,?,?,?,?)", rows)

        return raw_json(
            {
                "plan_id": plan_id,
                "plan_digest": plan_digest,
                "state": "ready",
                "writes_executed": False,
                "expires_in_seconds": PLAN_TTL_SECONDS,
                "entity": entity,
                "route": f"POST /api/{entity}",
                "naming": {
                    "first_item": first_label,
                    "last_item": last_label,
                    "sample_first_5": [f"{n} (Rev {r})" if r else n for n, r, _ in to_create[:5]],
                    "sample_last_3": [f"{n} (Rev {r})" if r else n for n, r, _ in to_create[-3:]] if len(to_create) > 5 else [],
                    "total_requested": len(normalized_items),
                    "to_create_count": len(to_create),
                    "skipped_existing_count": len(existing_labels),
                    "skipped_sample": existing_labels[:10],
                },
                "sample_payload": to_create[0][2],
                "execute_tool": "execute_bulk_modeling_create",
                "reconcile_tool": "reconcile_bulk_modeling_create_plan",
                "note": "仅完成只读契约校验、查重与计划冻结，尚未向 MES 写入。用户确认后调用 execute_bulk_modeling_create(plan_id, plan_digest) 单次授权批量创建。",
            }
        )
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError, TimeoutError) as exc:
        return raw_json({"executable": False, "writes_executed": False, "entity": entity, "error": str(exc)})


@mcp.tool
async def execute_bulk_modeling_create(
    plan_id: str,
    plan_digest: str,
    concurrency: Annotated[int, Field(ge=1, le=MAX_CONCURRENCY)] = DEFAULT_CONCURRENCY,
    stop_on_consecutive_errors: Annotated[int, Field(ge=1, le=100)] = 15,
) -> str:
    """按已确认的 plan_id 和 plan_digest 批量创建 Camstar Modeling 主数据对象（POST /api/{entity}）。
    一次确认后由后端受控并发执行（默认 concurrency=4，可设 1..6），逐条记录 SQLite 审计结果并支持连续失败熔断。
    单次执行不可重放；结果未知或部分失败禁止重发旧计划，请用 reconcile_bulk_modeling_create_plan 核对现场后再以 skip_existing 补建。"""
    if not isinstance(plan_id, str) or not plan_id.strip() or not isinstance(plan_digest, str) or not plan_digest.strip():
        return raw_json({"submission_state": "not_submitted", "error": "plan_id 和 plan_digest 不能为空。"})
    if type(concurrency) is not int or not 1 <= concurrency <= MAX_CONCURRENCY:
        return raw_json({"submission_state": "not_submitted", "error": f"concurrency 须为 1 至 {MAX_CONCURRENCY} 的整数。"})
    if type(stop_on_consecutive_errors) is not int or not 1 <= stop_on_consecutive_errors <= 100:
        return raw_json({"submission_state": "not_submitted", "error": "stop_on_consecutive_errors 须为 1 至 100 的整数。"})

    now = time.time()
    with db_connect() as db:
        row = db.execute("SELECT * FROM bulk_modeling_plans WHERE id=?", (plan_id,)).fetchone()
        if row is None:
            return raw_json({"submission_state": "not_submitted", "error": "未找到对应的批量建模创建计划。"})
        if row["digest"] != plan_digest:
            return raw_json({"submission_state": "not_submitted", "error": "plan_digest 与已冻结计划不匹配，拒绝执行。"})
        if row["state"] != "ready":
            return raw_json(
                {
                    "submission_state": "not_submitted",
                    "plan_id": plan_id,
                    "state": row["state"],
                    "error": f"该计划当前状态为 {row['state']}，不可重复执行。请用 get_bulk_modeling_create_plan 或 reconcile_bulk_modeling_create_plan 核对结果。",
                }
            )
        if now - float(row["created_at"]) > PLAN_TTL_SECONDS:
            db.execute("UPDATE bulk_modeling_plans SET state='expired', updated_at=? WHERE id=?", (now, plan_id))
            return raw_json({"submission_state": "not_submitted", "error": "批量建模创建计划已过期，请重新调用 prepare_bulk_modeling_create。"})

        spec = json.loads(row["spec_json"])
        if spec.get("environment") != _modeling_env():
            return raw_json({"submission_state": "not_submitted", "error": "当前 Modeling 环境与计划冻结环境不一致，拒绝执行。"})

        cur = db.execute(
            "UPDATE bulk_modeling_plans SET state='executing', started_at=?, updated_at=? WHERE id=? AND digest=? AND state='ready'",
            (now, now, plan_id, plan_digest),
        )
        if cur.rowcount != 1:
            return raw_json({"submission_state": "not_submitted", "error": "计划已被占用，禁止并发重放。"})

        pending_rows = db.execute(
            "SELECT seq, object_name, revision, payload_json FROM bulk_modeling_items WHERE plan_id=? AND status='pending' ORDER BY seq",
            (plan_id,),
        ).fetchall()
        pending = [
            (int(r["seq"]), str(r["object_name"]), r["revision"], json.loads(r["payload_json"]))
            for r in pending_rows
        ]

    entity = spec["entity"]
    path = f"/api/{entity}"
    t0 = time.perf_counter()
    sem = asyncio.Semaphore(concurrency)
    lock = asyncio.Lock()
    consecutive_errors = 0
    stopped_early = False
    stop_reason: str | None = None
    succeeded_labels: list[str] = []
    failures: list[dict] = []
    unknowns: list[dict] = []

    def _mark(seq: int, status: str, iid: str | None = None, err: str | None = None) -> None:
        with db_connect() as db:
            db.execute(
                "UPDATE bulk_modeling_items SET status=?, instance_id=?, error=?, updated_at=? WHERE plan_id=? AND seq=?",
                (status, iid, err, time.time(), plan_id, seq),
            )

    async def _run_item(seq: int, name: str, rev: str | None, payload: dict) -> None:
        nonlocal consecutive_errors, stopped_early, stop_reason
        async with sem:
            if stopped_early:
                return
            _mark(seq, "submitting")
            label = f"{name} (Rev {rev})" if rev else name
            try:
                raw = await request("POST", path, body=payload, response_formatter=raw_json)
                status, iid, err = _parse_create_response(raw)
            except Exception as exc:  # noqa: BLE001
                status, iid, err = "unknown", None, f"{type(exc).__name__}: {exc}"
            _mark(seq, status, iid, err)
            async with lock:
                if status == "succeeded":
                    consecutive_errors = 0
                    succeeded_labels.append(label)
                else:
                    consecutive_errors += 1
                    entry = {"seq": seq, "name": label, "error": err}
                    if status == "failed":
                        failures.append(entry)
                    else:
                        unknowns.append(entry)
                    if consecutive_errors >= stop_on_consecutive_errors and not stopped_early:
                        stopped_early = True
                        stop_reason = f"连续 {consecutive_errors} 次提交未确认成功，触发熔断停止剩余创建。"

    await asyncio.gather(*(_run_item(seq, name, rev, payload) for seq, name, rev, payload in pending))

    elapsed = round(time.perf_counter() - t0, 2)
    with db_connect() as db:
        counts_rows = db.execute(
            "SELECT status, COUNT(*) AS cnt FROM bulk_modeling_items WHERE plan_id=? GROUP BY status",
            (plan_id,),
        ).fetchall()
        counts = {str(r["status"]): int(r["cnt"]) for r in counts_rows}
        succ = counts.get("succeeded", 0)
        fail = counts.get("failed", 0)
        unk = counts.get("unknown", 0)
        rem_pending = counts.get("pending", 0)
        skipped = counts.get("skipped_existing", 0)

        if unk > 0 and succ == 0 and fail == 0:
            final_state = "unknown"
        elif fail == 0 and unk == 0 and rem_pending == 0 and succ == len(pending):
            final_state = "completed"
        elif succ > 0:
            final_state = "partial"
        else:
            final_state = "failed"

        summary = {
            "plan_id": plan_id,
            "plan_digest": plan_digest,
            "entity": entity,
            "state": final_state,
            "concurrency": concurrency,
            "elapsed_seconds": elapsed,
            "throughput_per_sec": round(succ / elapsed, 2) if elapsed > 0 and succ > 0 else 0.0,
            "counts": {
                "total_requested": spec["total_requested"],
                "planned_to_create": len(pending),
                "succeeded": succ,
                "failed": fail,
                "unknown": unk,
                "not_submitted_pending": rem_pending,
                "skipped_existing": skipped,
            },
            "stopped_early": stopped_early,
            "stop_reason": stop_reason,
            "sample_succeeded_first_5": succeeded_labels[:5],
            "sample_succeeded_last_3": succeeded_labels[-3:] if len(succeeded_labels) > 5 else [],
            "sample_failures": failures[:10],
            "sample_unknown": unknowns[:10],
            "readback_recommended": True,
            "reconcile_tool": "reconcile_bulk_modeling_create_plan",
            "retry_guidance": (
                "禁止重发同一计划。请调用 reconcile_bulk_modeling_create_plan 核对现场真实持久化清单；"
                "如需补建缺失条目，请以 conflict_policy='skip_existing' 重新准备新计划。"
            ),
        }
        finished_at = time.time()
        db.execute(
            "UPDATE bulk_modeling_plans SET state=?, finished_at=?, updated_at=?, summary_json=? WHERE id=?",
            (final_state, finished_at, finished_at, raw_json(summary), plan_id),
        )
    return raw_json(summary)


@mcp.tool
async def get_bulk_modeling_create_plan(
    plan_id: str,
    status_filter: Literal[
        "all", "succeeded", "failed", "unknown", "pending", "skipped_existing", "verified_created", "confirmed_absent"
    ] = "all",
    offset: int = 0,
    limit: int = 50,
) -> str:
    """只读查询批量建模创建计划的当前状态、计数统计与分页明细，不执行任何 MES 写入。"""
    if not isinstance(plan_id, str) or not plan_id.strip():
        return raw_json({"error": "plan_id 不能为空。"})
    if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 200:
        return raw_json({"error": "offset 须 >= 0，limit 须在 1..200 之间。"})

    with db_connect() as db:
        row = db.execute("SELECT * FROM bulk_modeling_plans WHERE id=?", (plan_id,)).fetchone()
        if row is None:
            return raw_json({"error": "未找到对应的批量建模创建计划。"})
        spec = json.loads(row["spec_json"])
        counts_rows = db.execute(
            "SELECT status, COUNT(*) AS cnt FROM bulk_modeling_items WHERE plan_id=? GROUP BY status",
            (plan_id,),
        ).fetchall()
        counts = {str(r["status"]): int(r["cnt"]) for r in counts_rows}

        if status_filter == "all":
            items = db.execute(
                "SELECT seq, object_name, revision, status, instance_id, error FROM bulk_modeling_items "
                "WHERE plan_id=? ORDER BY seq LIMIT ? OFFSET ?",
                (plan_id, limit + 1, offset),
            ).fetchall()
        else:
            items = db.execute(
                "SELECT seq, object_name, revision, status, instance_id, error FROM bulk_modeling_items "
                "WHERE plan_id=? AND status=? ORDER BY seq LIMIT ? OFFSET ?",
                (plan_id, status_filter, limit + 1, offset),
            ).fetchall()

        has_more = len(items) > limit
        return raw_json(
            {
                "plan_id": plan_id,
                "plan_digest": row["digest"],
                "entity": spec["entity"],
                "state": row["state"],
                "first_item": spec["first_item"],
                "last_item": spec["last_item"],
                "counts": counts,
                "status_filter": status_filter,
                "offset": offset,
                "limit": limit,
                "has_more": has_more,
                "next_offset": offset + limit if has_more else None,
                "items": [dict(r) for r in items[:limit]],
                "summary": json.loads(row["summary_json"]) if row["summary_json"] else None,
            }
        )


@mcp.tool
async def reconcile_bulk_modeling_create_plan(
    plan_id: str,
    plan_digest: str | None = None,
) -> str:
    """只读批量核对批量建模创建计划在 Camstar Modeling 中的真实持久化结果（分批 OData 查询），确认实际已创建数量与缺失清单，并更新本地审计状态。不执行任何写入或补建。"""
    if not isinstance(plan_id, str) or not plan_id.strip():
        return raw_json({"error": "plan_id 不能为空。"})

    with db_connect() as db:
        row = db.execute("SELECT * FROM bulk_modeling_plans WHERE id=?", (plan_id,)).fetchone()
        if row is None:
            return raw_json({"error": "未找到对应的批量建模创建计划。"})
        if plan_digest is not None and row["digest"] != plan_digest:
            return raw_json({"error": "plan_digest 与计划不匹配。"})
        spec = json.loads(row["spec_json"])
        items = db.execute(
            "SELECT seq, object_name, revision, status FROM bulk_modeling_items WHERE plan_id=? ORDER BY seq",
            (plan_id,),
        ).fetchall()

    entity = spec["entity"]
    keys = [(str(r["object_name"]), str(r["revision"]) if r["revision"] is not None else None) for r in items]
    try:
        live_map = await _find_existing_objects(entity, keys)
    except (ValueError, TypeError, OSError) as exc:
        return raw_json({"verified": False, "writes_executed": False, "entity": entity, "error": f"现场核对查询失败：{exc}"})

    verified_created: list[str] = []
    confirmed_absent: list[str] = []
    skipped_preexisting: list[str] = []
    updates: list[tuple] = []
    now = time.time()

    for r in items:
        seq = int(r["seq"])
        name = str(r["object_name"])
        rev = str(r["revision"]) if r["revision"] is not None else None
        label = f"{name} (Rev {rev})" if rev else name
        if str(r["status"]) == "skipped_existing":
            skipped_preexisting.append(label)
            continue
        live = live_map.get((name.casefold(), rev.casefold() if rev is not None else None))
        if live is not None:
            iid = str(live.get("InstanceID") or "")
            verified_created.append(label)
            updates.append(("verified_created", iid, None, now, plan_id, seq))
        else:
            confirmed_absent.append(label)
            updates.append(("confirmed_absent", None, "现场未查到该对象", now, plan_id, seq))

    with db_connect() as db:
        db.executemany(
            "UPDATE bulk_modeling_items SET status=?, instance_id=?, error=?, updated_at=? WHERE plan_id=? AND seq=?",
            updates,
        )

    planned_count = len(items) - len(skipped_preexisting)
    all_verified = len(verified_created) == planned_count
    return raw_json(
        {
            "plan_id": plan_id,
            "plan_digest": row["digest"],
            "entity": entity,
            "writes_executed": False,
            "verified": all_verified,
            "counts": {
                "total_in_plan": len(items),
                "planned_to_create": planned_count,
                "verified_created": len(verified_created),
                "confirmed_absent": len(confirmed_absent),
                "skipped_preexisting": len(skipped_preexisting),
            },
            "sample_verified_first_5": verified_created[:5],
            "sample_verified_last_3": verified_created[-3:] if len(verified_created) > 5 else [],
            "sample_absent": confirmed_absent[:20],
            "next_step": (
                f"全部计划中的 {entity} 对象已在 Camstar Modeling 核实持久化。"
                if all_verified
                else "存在未创建对象；如需补建缺失项，请以 conflict_policy='skip_existing' 重新调用 prepare_bulk_modeling_create。"
            ),
        }
    )
