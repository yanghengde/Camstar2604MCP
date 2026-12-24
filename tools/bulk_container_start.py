"""Bulk Container Start MCP Tools
================================
High-throughput, single-confirmation bulk container creation against standard
Camstar Shopfloor POST /api/Start for large manufacturing orders (up to 2,000
containers per plan) with deterministic prefix numbering, batched SQL collision
and order-capacity preflight, SQLite audit tracking, circuit breaker, and
batched read-only reconciliation.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import re
import sqlite3
import time
import uuid
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field

from config import CAMSTAR_BASE_URL, CAMSTAR_SHOPFLOOR_BASE_URL
from core.http_client import request_shopfloor
from tools import mcp, production_reporting as p
from tools.component_issue_payload import reference
from tools.component_issue_receipts import number
from tools.modeling_details import raw_json
from tools.process_context import ReadContext
from tools.shopfloor_relocation import resolve

PLAN_DB = Path(__file__).resolve().parents[1] / "data" / "bulk_container_start.sqlite"
MAX_COUNT = 2000
DEFAULT_CONCURRENCY = 4
MAX_CONCURRENCY = 8
PLAN_TTL_SECONDS = 1800
SQL_IN_CHUNK = 200

_FORBIDDEN_NAME_CHARS = re.compile(r"['\"\r\n\t\x00]")


def _digest(obj: object) -> str:
    raw = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _shopfloor_env() -> str:
    return CAMSTAR_SHOPFLOOR_BASE_URL.rstrip("/")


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
            CREATE TABLE IF NOT EXISTS bulk_start_plans (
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
            CREATE TABLE IF NOT EXISTS bulk_start_items (
                plan_id TEXT NOT NULL,
                seq INTEGER NOT NULL,
                container_name TEXT NOT NULL,
                status TEXT NOT NULL,
                container_id TEXT,
                error TEXT,
                updated_at REAL,
                PRIMARY KEY (plan_id, seq)
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_bulk_start_items_status ON bulk_start_items(plan_id, status)"
        )
        yield conn
        conn.commit()
    finally:
        conn.close()


def _clean_name(value: str, label: str = "容器名称") -> str:
    if not isinstance(value, str):
        raise ValueError(f"{label}必须是字符串。")
    trimmed = value.strip()
    if not trimmed or trimmed != value:
        raise ValueError(f"{label}不能为空或包含首尾空白。")
    if len(trimmed) > 128 or not trimmed.isprintable() or _FORBIDDEN_NAME_CHARS.search(trimmed):
        raise ValueError(f"{label}包含非法字符或超过 128 字符：{trimmed!r}")
    return trimmed


def generate_container_names(
    *,
    prefix: str | None = None,
    count: int | None = None,
    start_index: int = 1,
    zero_pad: int | None = None,
    separator: str = "-",
    suffix: str = "",
    container_names: list[str] | None = None,
) -> list[str]:
    """Generate and validate a deterministic, case-insensitively unique list of 1..MAX_COUNT names."""
    has_prefix = prefix is not None or count is not None
    has_list = container_names is not None
    if has_prefix == has_list:
        raise ValueError("请二选一：提供 prefix + count 自动生成序列号，或提供显式 container_names 清单。")

    if has_list:
        if not isinstance(container_names, list) or not 1 <= len(container_names) <= MAX_COUNT:
            raise ValueError(f"container_names 须包含 1 至 {MAX_COUNT} 个容器名称。")
        names = [_clean_name(n, "container_names 项") for n in container_names]
    else:
        if not isinstance(prefix, str) or not prefix.strip() or prefix != prefix.strip():
            raise ValueError("prefix 必须是非空且无首尾空白的字符串。")
        if len(prefix) > 64 or not prefix.isprintable() or _FORBIDDEN_NAME_CHARS.search(prefix):
            raise ValueError("prefix 包含非法字符或超过 64 字符。")
        if type(count) is not int or not 1 <= count <= MAX_COUNT:
            raise ValueError(f"count 必须为 1 至 {MAX_COUNT} 的整数。")
        if type(start_index) is not int or start_index < 0:
            raise ValueError("start_index 必须为非负整数。")
        if zero_pad is not None and (type(zero_pad) is not int or not 0 <= zero_pad <= 10):
            raise ValueError("zero_pad 必须为 0 至 10 的整数。")
        if not isinstance(separator, str) or len(separator) > 4 or _FORBIDDEN_NAME_CHARS.search(separator):
            raise ValueError("separator 长度不得超过 4 且不能含非法字符。")
        if not isinstance(suffix, str) or len(suffix) > 32 or _FORBIDDEN_NAME_CHARS.search(suffix):
            raise ValueError("suffix 长度不得超过 32 且不能含非法字符。")
        if suffix and not suffix.isprintable():
            raise ValueError("suffix 包含不可打印字符。")

        end_index = start_index + count - 1
        width = max(4, len(str(end_index))) if zero_pad is None else zero_pad
        eff_sep = "" if (separator == "-" and prefix.endswith(("-", "_"))) else separator
        names = [
            _clean_name(f"{prefix}{eff_sep}{idx:0{width}d}{suffix}" if width > 0 else f"{prefix}{eff_sep}{idx}{suffix}")
            for idx in range(start_index, start_index + count)
        ]

    seen: set[str] = set()
    for name in names:
        key = name.casefold()
        if key in seen:
            raise ValueError(f"容器名称重复（不区分大小写）：{name}")
        seen.add(key)
    return names


async def _find_existing_containers(names: list[str]) -> dict[str, dict]:
    """Batch-query live Camstar Container table for existing names in chunks of SQL_IN_CHUNK."""
    found: dict[str, dict] = {}
    for offset in range(0, len(names), SQL_IN_CHUNK):
        chunk = names[offset : offset + SQL_IN_CHUNK]
        in_list = ",".join("N'" + n.replace("'", "''") + "'" for n in chunk)
        sql = (
            f"SELECT TOP {len(chunk) + 5} ContainerId, ContainerName, MfgOrderId, Qty, Status, UOMId "
            f"FROM Container WHERE ContainerName IN ({in_list})"
        )
        rows = await p.query_rows(sql)
        for row in rows:
            cname = str(row.get("ContainerName") or "")
            if cname:
                found[cname.casefold()] = row
    return found


def _parse_start_response(raw: str) -> tuple[str, str | None, str | None]:
    """Classify a POST /api/Start response into (status, container_id, error).

    status is one of: 'succeeded', 'failed', 'unknown'.
    Never treats transport timeouts or 5xx as confirmed failures without marking unknown.
    """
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
        # Request failed (timeout / connect error / DNS) -> uncertain outcome, never retry!
        return "unknown", None, text[:300]
    if text.startswith("✅"):
        return "succeeded", None, None
    try:
        data = json.loads(text)
    except ValueError:
        return "unknown", None, f"无法解析响应：{text[:200]}"
    if not isinstance(data, dict):
        return "unknown", None, "响应格式非 JSON 对象，结果未知。"
    if data.get("ErrorCode") or data.get("errorCode") or data.get("error") or data.get("Error"):
        msg = data.get("Message") or data.get("message") or data.get("error") or str(data)[:240]
        return "failed", None, str(msg)[:300]
    # Extract created container instanceId if echoed by Shopfloor Start
    cid = None
    details = data.get("Details") or data.get("details")
    if isinstance(details, dict):
        c_ref = details.get("Container") or details.get("container")
        if isinstance(c_ref, dict):
            cid = c_ref.get("InstanceId") or c_ref.get("instanceId") or c_ref.get("InstanceID")
    if not cid:
        c_ref = data.get("Container") or data.get("container")
        if isinstance(c_ref, dict):
            cid = c_ref.get("InstanceId") or c_ref.get("instanceId") or c_ref.get("InstanceID")
    return "succeeded", str(cid) if cid else None, None


def _build_start_payload(spec: dict, container_name: str, seq: int, plan_id: str) -> dict:
    details: dict = {
        "mfgOrder": {"name": spec["mfgorder"]["name"]},
        "product": {
            "name": spec["product"]["name"],
            "revision": spec["product"]["revision"],
        },
        "qty": spec["qty_per_container"],
        "level": {"name": spec["level"]["name"]},
        "owner": {"name": spec["owner"]["name"]},
        "startReason": {"name": spec["start_reason"]["name"]},
        "containerName": container_name,
        "autoNumber": False,
    }
    if spec.get("uom"):
        details["uom"] = {"name": spec["uom"]["name"]}
    payload: dict = {"details": details}
    if spec.get("workflow"):
        payload["currentStatusDetails"] = {
            "workflow": {
                "name": spec["workflow"]["name"],
                "revision": spec["workflow"]["revision"],
            }
        }
    if spec.get("factory"):
        payload["factory"] = {"name": spec["factory"]["name"]}
    marker = f"[MCP-BULKSTART:{plan_id[:12]}:{seq}]"
    base_comments = (spec.get("comments") or "").strip()
    payload["comments"] = f"{base_comments} {marker}".strip()
    return payload


@mcp.tool
async def prepare_bulk_container_start(
    mfgorder_name: str,
    level_name: str,
    owner_name: str,
    start_reason_name: str,
    prefix: str | None = None,
    count: int | None = None,
    start_index: int = 1,
    zero_pad: int | None = None,
    separator: str = "-",
    suffix: str = "",
    container_names: list[str] | None = None,
    qty_per_container: Annotated[float, Field(strict=True, gt=0, allow_inf_nan=False)] = 1,
    product_name: str | None = None,
    product_revision: str | None = None,
    uom_name: str | None = None,
    workflow_name: str | None = None,
    workflow_revision: str | None = None,
    factory_name: str | None = None,
    comments: str = "",
    conflict_policy: Literal["fail", "skip_existing"] = "fail",
    allow_exceed_order_qty: bool = False,
) -> str:
    """准备大工单批量创建独立容器（Container）的不可变计划，支持 1 至 2000 个容器，按指定前缀自动生成序号（如 PREFIX-0001..PREFIX-1000）或传入显式名称清单。
    一次性只读核对工单、产品版本、容器层级、所有者、开工原因、工单剩余量与全量重名冲突，不执行任何 MES 写入。
    展示计划摘要（编号首尾、数量、跳过项与工单余量），经用户确认一次后调用 execute_bulk_container_start 批量执行，再用 reconcile_bulk_container_start_plan 批量核对。"""
    try:
        if type(qty_per_container) not in (int, float) or not math.isfinite(qty_per_container) or qty_per_container <= 0:
            raise ValueError("qty_per_container 必须为有限正数。")
        if conflict_policy not in ("fail", "skip_existing"):
            raise ValueError("conflict_policy 仅支持 fail 或 skip_existing。")
        if bool(workflow_name) != bool(workflow_revision):
            raise ValueError("指定 workflow_name 时必须同时提供 workflow_revision。")
        if bool(product_name) != bool(product_revision):
            raise ValueError("指定 product_name 时必须同时提供 product_revision。")

        names = generate_container_names(
            prefix=prefix,
            count=count,
            start_index=start_index,
            zero_pad=zero_pad,
            separator=separator,
            suffix=suffix,
            container_names=container_names,
        )

        ctx = ReadContext(12)
        order_ref, order = await resolve(ctx, "MfgOrders", mfgorder_name)
        order_id = order_ref["instanceId"]
        order_rows = await p.query_rows(
            "SELECT TOP 2 MfgOrderId, MfgOrderName, Qty, QtyStarted, UOMId, ProductionCompleteDateGMT, OrderStatusId "
            f"FROM MfgOrder WHERE MfgOrderId='{order_id}'"
        )
        if len(order_rows) != 1 or order_rows[0]["MfgOrderId"] != order_id or order_rows[0]["MfgOrderName"] != order["Name"]:
            raise ValueError("未能唯一核实工单持久记录。")
        order_row = order_rows[0]
        if order_row.get("ProductionCompleteDateGMT"):
            raise ValueError(f"工单 {order['Name']} 已生产完工，禁止继续批量开工。")

        # Resolve Product (auto-derive from MfgOrder if caller omitted product_name/product_revision)
        order_prod = order.get("Product")
        if product_name is None:
            if not isinstance(order_prod, dict) or not order_prod.get("Name") or not order_prod.get("Revision"):
                raise ValueError("工单未绑定固定产品版本，请显式提供 product_name 和 product_revision。")
            product_name = str(order_prod["Name"])
            product_revision = str(order_prod["Revision"])
        product_ref, _ = await resolve(ctx, "Products", product_name, product_revision)
        if isinstance(order_prod, dict) and order_prod.get("Name") and reference(order_prod, revisioned=True) != product_ref:
            raise ValueError("指定产品版本与工单绑定的固定产品版本不一致。")

        level_ref, _ = await resolve(ctx, "ContainerLevels", level_name)
        owner_ref, _ = await resolve(ctx, "Owners", owner_name)
        reason_ref, _ = await resolve(ctx, "StartReasons", start_reason_name)

        uom_ref = None
        if uom_name is not None:
            uom_ref, _ = await resolve(ctx, "UOMs", uom_name)
            if order_row.get("UOMId") and uom_ref["instanceId"] != order_row["UOMId"]:
                raise ValueError("指定单位与工单单位不一致。")
        elif isinstance(order.get("UOM"), dict) and order["UOM"].get("Name"):
            uom_ref, _ = await resolve(ctx, "UOMs", str(order["UOM"]["Name"]))

        workflow_ref = None
        if workflow_name is not None:
            workflow_ref, _ = await resolve(ctx, "Workflows", workflow_name, workflow_revision)

        factory_ref = None
        if factory_name is not None:
            factory_ref, _ = await resolve(ctx, "Factories", factory_name)

        # Batched collision check against live Container table
        existing_map = await _find_existing_containers(names)
        existing_names = [n for n in names if n.casefold() in existing_map]
        to_create = [n for n in names if n.casefold() not in existing_map]

        if existing_names and conflict_policy == "fail":
            return raw_json(
                {
                    "executable": False,
                    "writes_executed": False,
                    "error": f"检测到 {len(existing_names)} 个容器名称已存在（conflict_policy='fail'）。请更换前缀/起始序号，或使用 conflict_policy='skip_existing' 仅创建缺失容器。",
                    "existing_count": len(existing_names),
                    "existing_sample": existing_names[:20],
                    "total_requested": len(names),
                    "would_create_count": len(to_create),
                }
            )
        if not to_create:
            return raw_json(
                {
                    "executable": False,
                    "writes_executed": False,
                    "error": f"全部 {len(names)} 个目标容器名称均已存在，没有需要新建的容器。",
                    "existing_count": len(existing_names),
                    "existing_sample": existing_names[:20],
                }
            )

        # Order capacity check
        qty_each = Decimal(str(qty_per_container))
        total_new_qty = qty_each * len(to_create)
        order_qty = number(order_row["Qty"]) if order_row.get("Qty") not in (None, "") else None
        order_started = number(order_row["QtyStarted"] or 0)
        remaining_before = (order_qty - order_started) if order_qty is not None else None
        if order_qty is not None and not allow_exceed_order_qty and order_started + total_new_qty > order_qty:
            return raw_json(
                {
                    "executable": False,
                    "writes_executed": False,
                    "error": (
                        f"本次计划新增总量 {total_new_qty} 超出工单 {order['Name']} 剩余可开工量 "
                        f"（计划量 {order_qty}，已开工 {order_started}，剩余 {remaining_before}）。"
                        "请调整数量，或明确确认后设置 allow_exceed_order_qty=true。"
                    ),
                    "order_qty": str(order_qty),
                    "order_qty_started": str(order_started),
                    "order_remaining": str(remaining_before),
                    "requested_total_qty": str(total_new_qty),
                    "to_create_count": len(to_create),
                }
            )

        now = time.time()
        plan_id = uuid.uuid4().hex
        spec = {
            "version": 1,
            "service": "Start",
            "environment": _shopfloor_env(),
            "modeling_environment": _modeling_env(),
            "mfgorder": order_ref,
            "product": product_ref,
            "level": level_ref,
            "owner": owner_ref,
            "start_reason": reason_ref,
            "uom": uom_ref,
            "workflow": workflow_ref,
            "factory": factory_ref,
            "qty_per_container": qty_per_container,
            "comments": comments.strip(),
            "conflict_policy": conflict_policy,
            "allow_exceed_order_qty": allow_exceed_order_qty,
            "total_requested": len(names),
            "to_create_count": len(to_create),
            "skipped_existing_count": len(existing_names),
            "names_digest": _digest(to_create),
            "first_name": to_create[0],
            "last_name": to_create[-1],
        }
        plan_digest = _digest(spec)

        with db_connect() as db:
            db.execute(
                "INSERT INTO bulk_start_plans VALUES (?,?,?,?,?,?,NULL,NULL,NULL)",
                (plan_id, plan_digest, raw_json(spec), "ready", now, now),
            )
            item_rows = [
                (
                    plan_id,
                    seq,
                    name,
                    "skipped_existing" if name.casefold() in existing_map else "pending",
                    str(existing_map[name.casefold()]["ContainerId"]) if name.casefold() in existing_map else None,
                    None,
                    now,
                )
                for seq, name in enumerate(names, start=1)
            ]
            db.executemany(
                "INSERT INTO bulk_start_items VALUES (?,?,?,?,?,?,?)",
                item_rows,
            )

        return raw_json(
            {
                "plan_id": plan_id,
                "plan_digest": plan_digest,
                "state": "ready",
                "writes_executed": False,
                "expires_in_seconds": PLAN_TTL_SECONDS,
                "mfgorder": order_ref,
                "product": product_ref,
                "level": level_ref,
                "owner": owner_ref,
                "start_reason": reason_ref,
                "uom": uom_ref,
                "workflow": workflow_ref,
                "factory": factory_ref,
                "naming": {
                    "first_name": to_create[0],
                    "last_name": to_create[-1],
                    "sample_first_5": to_create[:5],
                    "sample_last_3": to_create[-3:] if len(to_create) > 5 else [],
                    "total_requested": len(names),
                    "to_create_count": len(to_create),
                    "skipped_existing_count": len(existing_names),
                    "skipped_sample": existing_names[:10],
                },
                "quantities": {
                    "qty_per_container": qty_per_container,
                    "total_new_qty": str(total_new_qty),
                    "order_qty": str(order_qty) if order_qty is not None else None,
                    "order_qty_started_before": str(order_started),
                    "order_remaining_before": str(remaining_before) if remaining_before is not None else None,
                    "order_remaining_after": str(remaining_before - total_new_qty) if remaining_before is not None else None,
                },
                "execute_tool": "execute_bulk_container_start",
                "reconcile_tool": "reconcile_bulk_container_start_plan",
                "note": "仅完成只读预检与计划冻结，尚未向 MES 提交任何创建。用户确认后调用 execute_bulk_container_start(plan_id, plan_digest) 单次授权批量创建。",
            }
        )
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError, TimeoutError) as exc:
        return raw_json({"executable": False, "writes_executed": False, "error": str(exc)})


@mcp.tool
async def execute_bulk_container_start(
    plan_id: str,
    plan_digest: str,
    concurrency: Annotated[int, Field(ge=1, le=MAX_CONCURRENCY)] = DEFAULT_CONCURRENCY,
    stop_on_consecutive_errors: Annotated[int, Field(ge=1, le=100)] = 20,
) -> str:
    """按已确认的 plan_id 和 plan_digest 批量执行容器开工（POST Shopfloor /api/Start）。
    一次确认后由后端受控并发执行（默认 concurrency=4，可设 1..8），逐条落库审计状态并支持连续失败熔断。
    单次执行不可重放；遇超时或部分失败禁止重发同一计划，请用 reconcile_bulk_container_start_plan 只读核实真实已创建清单。"""
    if not isinstance(plan_id, str) or not plan_id.strip() or not isinstance(plan_digest, str) or not plan_digest.strip():
        return raw_json({"submission_state": "not_submitted", "error": "plan_id 和 plan_digest 不能为空。"})
    if type(concurrency) is not int or not 1 <= concurrency <= MAX_CONCURRENCY:
        return raw_json({"submission_state": "not_submitted", "error": f"concurrency 须为 1 至 {MAX_CONCURRENCY} 的整数。"})
    if type(stop_on_consecutive_errors) is not int or not 1 <= stop_on_consecutive_errors <= 100:
        return raw_json({"submission_state": "not_submitted", "error": "stop_on_consecutive_errors 须为 1 至 100 的整数。"})

    now = time.time()
    with db_connect() as db:
        row = db.execute("SELECT * FROM bulk_start_plans WHERE id=?", (plan_id,)).fetchone()
        if row is None:
            return raw_json({"submission_state": "not_submitted", "error": "未找到对应的批量开工计划。"})
        if row["digest"] != plan_digest:
            return raw_json({"submission_state": "not_submitted", "error": "plan_digest 与已冻结计划不匹配，拒绝执行。"})
        if row["state"] != "ready":
            return raw_json(
                {
                    "submission_state": "not_submitted",
                    "plan_id": plan_id,
                    "state": row["state"],
                    "error": f"该计划当前状态为 {row['state']}，不可重复执行。请用 get_bulk_container_start_plan 或 reconcile_bulk_container_start_plan 核对结果。",
                }
            )
        if now - float(row["created_at"]) > PLAN_TTL_SECONDS:
            db.execute("UPDATE bulk_start_plans SET state='expired', updated_at=? WHERE id=?", (now, plan_id))
            return raw_json({"submission_state": "not_submitted", "error": "批量开工计划已过期，请重新调用 prepare_bulk_container_start 核对现场后再确认。"})

        spec = json.loads(row["spec_json"])
        if spec.get("environment") != _shopfloor_env():
            return raw_json({"submission_state": "not_submitted", "error": "当前 Shopfloor 环境与计划冻结环境不一致，拒绝执行。"})

        cur = db.execute(
            "UPDATE bulk_start_plans SET state='executing', started_at=?, updated_at=? WHERE id=? AND digest=? AND state='ready'",
            (now, now, plan_id, plan_digest),
        )
        if cur.rowcount != 1:
            return raw_json({"submission_state": "not_submitted", "error": "计划已被其他请求占用，禁止并发重放。"})

        pending_rows = db.execute(
            "SELECT seq, container_name FROM bulk_start_items WHERE plan_id=? AND status='pending' ORDER BY seq",
            (plan_id,),
        ).fetchall()
        pending = [(int(r["seq"]), str(r["container_name"])) for r in pending_rows]

    t0 = time.perf_counter()
    sem = asyncio.Semaphore(concurrency)
    state_lock = asyncio.Lock()
    consecutive_errors = 0
    stopped_early = False
    stop_reason: str | None = None
    succeeded_names: list[str] = []
    failures: list[dict] = []
    unknowns: list[dict] = []

    def _mark_item(seq: int, status: str, cid: str | None = None, err: str | None = None) -> None:
        with db_connect() as db:
            db.execute(
                "UPDATE bulk_start_items SET status=?, container_id=?, error=?, updated_at=? WHERE plan_id=? AND seq=?",
                (status, cid, err, time.time(), plan_id, seq),
            )

    async def _run_item(seq: int, cname: str) -> None:
        nonlocal consecutive_errors, stopped_early, stop_reason
        async with sem:
            if stopped_early:
                return
            _mark_item(seq, "submitting")
            payload = _build_start_payload(spec, cname, seq, plan_id)
            try:
                raw = await request_shopfloor("POST", "/api/Start", body=payload)
                status, cid, err = _parse_start_response(raw)
            except Exception as exc:  # noqa: BLE001
                status, cid, err = "unknown", None, f"{type(exc).__name__}: {exc}"
            _mark_item(seq, status, cid, err)
            async with state_lock:
                if status == "succeeded":
                    consecutive_errors = 0
                    succeeded_names.append(cname)
                else:
                    consecutive_errors += 1
                    entry = {"seq": seq, "container_name": cname, "error": err}
                    if status == "failed":
                        failures.append(entry)
                    else:
                        unknowns.append(entry)
                    if consecutive_errors >= stop_on_consecutive_errors and not stopped_early:
                        stopped_early = True
                        stop_reason = f"连续 {consecutive_errors} 次提交未确认成功，触发熔断停止剩余提交。"

    await asyncio.gather(*(_run_item(seq, cname) for seq, cname in pending))

    elapsed = round(time.perf_counter() - t0, 2)
    with db_connect() as db:
        counts_rows = db.execute(
            "SELECT status, COUNT(*) AS cnt FROM bulk_start_items WHERE plan_id=? GROUP BY status",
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

        throughput = round(succ / elapsed, 2) if elapsed > 0 and succ > 0 else 0.0
        summary = {
            "plan_id": plan_id,
            "plan_digest": plan_digest,
            "state": final_state,
            "mfgorder": spec["mfgorder"],
            "product": spec["product"],
            "level": spec["level"],
            "concurrency": concurrency,
            "elapsed_seconds": elapsed,
            "throughput_per_sec": throughput,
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
            "sample_succeeded_first_5": succeeded_names[:5],
            "sample_succeeded_last_3": succeeded_names[-3:] if len(succeeded_names) > 5 else [],
            "sample_failures": failures[:10],
            "sample_unknown": unknowns[:10],
            "readback_recommended": True,
            "reconcile_tool": "reconcile_bulk_container_start_plan",
            "retry_guidance": (
                "禁止重发同一计划。请调用 reconcile_bulk_container_start_plan 批量核对现场真实已创建清单；"
                "如需补建剩余缺失容器，再以 conflict_policy='skip_existing' 重新准备新计划。"
            ),
        }
        finished_at = time.time()
        db.execute(
            "UPDATE bulk_start_plans SET state=?, finished_at=?, updated_at=?, summary_json=? WHERE id=?",
            (final_state, finished_at, finished_at, raw_json(summary), plan_id),
        )
    return raw_json(summary)


@mcp.tool
async def get_bulk_container_start_plan(
    plan_id: str,
    status_filter: Literal[
        "all", "succeeded", "failed", "unknown", "pending", "skipped_existing", "verified_created", "confirmed_absent"
    ] = "all",
    offset: int = 0,
    limit: int = 50,
) -> str:
    """只读查询批量容器开工计划的当前状态、统计汇总与分页明细（支持按状态筛选失败/未知/已创建项），不执行任何 MES 操作。"""
    if not isinstance(plan_id, str) or not plan_id.strip():
        return raw_json({"error": "plan_id 不能为空。"})
    if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 200:
        return raw_json({"error": "offset 须 >= 0，limit 须在 1..200 之间。"})

    with db_connect() as db:
        row = db.execute("SELECT * FROM bulk_start_plans WHERE id=?", (plan_id,)).fetchone()
        if row is None:
            return raw_json({"error": "未找到对应的批量开工计划。"})
        spec = json.loads(row["spec_json"])
        counts_rows = db.execute(
            "SELECT status, COUNT(*) AS cnt FROM bulk_start_items WHERE plan_id=? GROUP BY status",
            (plan_id,),
        ).fetchall()
        counts = {str(r["status"]): int(r["cnt"]) for r in counts_rows}

        if status_filter == "all":
            items = db.execute(
                "SELECT seq, container_name, status, container_id, error FROM bulk_start_items "
                "WHERE plan_id=? ORDER BY seq LIMIT ? OFFSET ?",
                (plan_id, limit + 1, offset),
            ).fetchall()
        else:
            items = db.execute(
                "SELECT seq, container_name, status, container_id, error FROM bulk_start_items "
                "WHERE plan_id=? AND status=? ORDER BY seq LIMIT ? OFFSET ?",
                (plan_id, status_filter, limit + 1, offset),
            ).fetchall()

        has_more = len(items) > limit
        page = [dict(r) for r in items[:limit]]
        return raw_json(
            {
                "plan_id": plan_id,
                "plan_digest": row["digest"],
                "state": row["state"],
                "mfgorder": spec["mfgorder"],
                "product": spec["product"],
                "level": spec["level"],
                "first_name": spec["first_name"],
                "last_name": spec["last_name"],
                "counts": counts,
                "status_filter": status_filter,
                "offset": offset,
                "limit": limit,
                "has_more": has_more,
                "next_offset": offset + limit if has_more else None,
                "items": page,
                "summary": json.loads(row["summary_json"]) if row["summary_json"] else None,
            }
        )


@mcp.tool
async def reconcile_bulk_container_start_plan(
    plan_id: str,
    plan_digest: str | None = None,
) -> str:
    """只读批量核对批量容器开工计划在 Camstar MES 中的真实持久化结果（分批 SQL 查询 Container 表），确认实际已创建数量、缺失清单和工单匹配情况，并更新本地审计状态。不执行任何 MES 写入或补建。"""
    if not isinstance(plan_id, str) or not plan_id.strip():
        return raw_json({"error": "plan_id 不能为空。"})

    with db_connect() as db:
        row = db.execute("SELECT * FROM bulk_start_plans WHERE id=?", (plan_id,)).fetchone()
        if row is None:
            return raw_json({"error": "未找到对应的批量开工计划。"})
        if plan_digest is not None and row["digest"] != plan_digest:
            return raw_json({"error": "plan_digest 与计划不匹配。"})
        spec = json.loads(row["spec_json"])
        items = db.execute(
            "SELECT seq, container_name, status FROM bulk_start_items WHERE plan_id=? ORDER BY seq",
            (plan_id,),
        ).fetchall()

    expected_order_id = spec["mfgorder"]["instanceId"]
    expected_qty = Decimal(str(spec["qty_per_container"]))
    all_names = [str(r["container_name"]) for r in items]

    try:
        live_map = await _find_existing_containers(all_names)
    except (ValueError, TypeError, OSError) as exc:
        return raw_json({"verified": False, "writes_executed": False, "error": f"现场核对查询失败：{exc}"})

    verified_created: list[str] = []
    confirmed_absent: list[str] = []
    mismatches: list[dict] = []
    skipped_preexisting: list[str] = []
    updates: list[tuple] = []
    now = time.time()

    for r in items:
        seq = int(r["seq"])
        cname = str(r["container_name"])
        old_status = str(r["status"])
        live = live_map.get(cname.casefold())
        if old_status == "skipped_existing":
            skipped_preexisting.append(cname)
            continue
        if live is not None:
            cid = str(live.get("ContainerId") or "")
            order_ok = str(live.get("MfgOrderId") or "") == expected_order_id
            qty_ok = live.get("Qty") not in (None, "") and number(live["Qty"]) == expected_qty
            if order_ok and qty_ok:
                verified_created.append(cname)
                updates.append(("verified_created", cid, None, now, plan_id, seq))
            else:
                msg = f"现场已存在但工单/数量不符（MfgOrderId={live.get('MfgOrderId')}, Qty={live.get('Qty')}）"
                mismatches.append({"seq": seq, "container_name": cname, "container_id": cid, "detail": msg})
                updates.append(("failed", cid, msg, now, plan_id, seq))
        else:
            confirmed_absent.append(cname)
            updates.append(("confirmed_absent", None, "现场未查到该容器", now, plan_id, seq))

    with db_connect() as db:
        db.executemany(
            "UPDATE bulk_start_items SET status=?, container_id=?, error=?, updated_at=? WHERE plan_id=? AND seq=?",
            updates,
        )

    planned_count = len(items) - len(skipped_preexisting)
    all_verified = len(verified_created) == planned_count and not mismatches
    return raw_json(
        {
            "plan_id": plan_id,
            "plan_digest": row["digest"],
            "writes_executed": False,
            "verified": all_verified,
            "mfgorder": spec["mfgorder"],
            "counts": {
                "total_in_plan": len(items),
                "planned_to_create": planned_count,
                "verified_created": len(verified_created),
                "confirmed_absent": len(confirmed_absent),
                "mismatched": len(mismatches),
                "skipped_preexisting": len(skipped_preexisting),
            },
            "sample_verified_first_5": verified_created[:5],
            "sample_verified_last_3": verified_created[-3:] if len(verified_created) > 5 else [],
            "sample_absent": confirmed_absent[:20],
            "sample_mismatches": mismatches[:10],
            "next_step": (
                "全部计划容器已在 Camstar MES 核实持久化。"
                if all_verified
                else "存在未创建容器；如需补建剩余项，请使用原前缀与数量并传 conflict_policy='skip_existing' 重新调用 prepare_bulk_container_start。"
            ),
        }
    )
