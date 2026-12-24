"""Out-of-band paginated table snapshots and CSV exports for large read results.

Tools return a compact summary + preview to the LLM while staging up to
MAX_TABLE_ROWS structured rows here so the Web UI can search, sort, paginate,
and export the full result without bloating LLM context.
"""
import asyncio
from contextlib import contextmanager
from contextvars import ContextVar
import csv
import io
import json
from pathlib import Path
import re
import sqlite3
import time
import uuid

from config import CHAT_TABLE_DB, ENABLE_CHAT_TABLES
from core.read_catalog import digest

MAX_TABLE_ROWS = 2000
MAX_COLUMNS = 30
MAX_BYTES = 4 * 1024 * 1024
AUTO_TABLE_MIN_ROWS = 8

_staged_table: ContextVar[dict | None] = ContextVar("camstar_staged_chat_table", default=None)


def reset_staged() -> None:
    _staged_table.set(None)


def stage(payload: dict) -> None:
    """Stage a full table payload during a tool call for out-of-band UI delivery."""
    if not ENABLE_CHAT_TABLES:
        return
    _staged_table.set(payload)


def pop_staged() -> dict | None:
    payload = _staged_table.get()
    _staged_table.set(None)
    return payload


def _clean_text(value, maximum: int = 256) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > maximum or "\x00" in value:
        raise ValueError("表格文字字段无效。")
    return value.strip()


def _cell_value(value):
    if value is None:
        return ""
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, str):
        return value[:1000]
    return json.dumps(value, ensure_ascii=False)[:1000]


def validate_payload(payload: dict) -> dict:
    if not isinstance(payload, dict):
        raise ValueError("表格载荷须为对象。")
    title = _clean_text(payload.get("title"), 200)
    subtitle = str(payload.get("subtitle") or "")[:400]
    note = str(payload.get("note") or "")[:600]
    tool = _clean_text(payload.get("tool") or "unknown", 128)
    raw_cols = payload.get("columns")
    raw_rows = payload.get("rows")
    if not isinstance(raw_cols, list) or not 1 <= len(raw_cols) <= MAX_COLUMNS:
        raise ValueError("表格列定义为空或超限。")
    columns = []
    seen_keys = set()
    for col in raw_cols:
        if not isinstance(col, dict):
            raise ValueError("列定义须为对象。")
        key = _clean_text(col.get("key"), 100)
        label = _clean_text(col.get("label") or key, 100)
        if key in seen_keys:
            raise ValueError("表格列名重复。")
        seen_keys.add(key)
        columns.append({"key": key, "label": label})
    if not isinstance(raw_rows, list) or len(raw_rows) > MAX_TABLE_ROWS:
        raise ValueError("表格行数无效或超过上限。")
    rows = []
    for row in raw_rows:
        if not isinstance(row, dict):
            raise ValueError("表格行须为对象。")
        rows.append({col["key"]: _cell_value(row.get(col["key"])) for col in columns})
    total_rows = payload.get("total_rows")
    if type(total_rows) is not int or total_rows < len(rows):
        total_rows = len(rows)
    complete = bool(payload.get("complete", len(rows) >= total_rows))
    cleaned = {
        "version": 1,
        "title": title,
        "subtitle": subtitle,
        "note": note,
        "tool": tool,
        "complete": complete,
        "total_rows": total_rows,
        "stored_rows": len(rows),
        "columns": columns,
        "rows": rows,
    }
    if len(json.dumps(cleaned, ensure_ascii=False).encode("utf-8")) > MAX_BYTES:
        raise ValueError("表格快照超过大小上限。")
    return cleaned


def _extract_auto_rows(tool: str, data: dict) -> tuple[str, str, list[dict], bool] | None:
    if tool == "execute_camstar_read_plan":
        output = data.get("output")
        rows = None
        if isinstance(output, list) and all(isinstance(r, dict) for r in output):
            rows = output
        elif isinstance(output, dict):
            for val in output.values():
                if isinstance(val, list) and len(val) >= AUTO_TABLE_MIN_ROWS and all(isinstance(r, dict) for r in val):
                    rows = val
                    break
        if rows and len(rows) >= AUTO_TABLE_MIN_ROWS:
            return (
                "只读查询明细结果",
                f"共 {len(rows)} 条记录 · 来源：受控只读计划",
                rows[:MAX_TABLE_ROWS],
                bool(data.get("complete")),
            )
    elif tool == "get_container_history":
        rows = data.get("data", {}).get("Histories") if isinstance(data.get("data"), dict) else None
        if isinstance(rows, list) and len(rows) >= AUTO_TABLE_MIN_ROWS and all(isinstance(r, dict) for r in rows):
            return (
                "容器历史记录明细",
                f"当前页返回 {len(rows)} 条历史记录",
                rows[:MAX_TABLE_ROWS],
                bool(data.get("complete")),
            )
    return None


def build_from_tool(tool: str, raw: str) -> dict | None:
    if not isinstance(raw, str) or len(raw.encode("utf-8")) > MAX_BYTES:
        return None
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict) or data.get("error"):
        return None
    extracted = _extract_auto_rows(tool, data)
    if not extracted:
        return None
    title, subtitle, rows, complete = extracted
    keys = []
    for row in rows[:50]:
        for k in row:
            if k not in keys and len(keys) < MAX_COLUMNS:
                keys.append(k)
    if not keys:
        return None
    return validate_payload({
        "title": title,
        "subtitle": subtitle,
        "note": "保存当次只读查询结果快照；支持表内搜索、排序、分页和导出 CSV。",
        "tool": tool,
        "complete": complete,
        "total_rows": len(rows),
        "columns": [{"key": k, "label": k} for k in keys],
        "rows": rows,
    })


def _sort_key(value):
    if value is None or value == "":
        return (1, 0.0, "")
    if isinstance(value, (int, float)):
        return (0, float(value), "")
    text = str(value)
    try:
        return (0, float(text), text)
    except ValueError:
        return (0, 0.0, text.casefold())


def _filter_and_sort(rows: list[dict], columns: list[dict], q: str = "", sort_by: str = "", sort_dir: str = "desc") -> list[dict]:
    result = rows
    query = (q or "").strip().casefold()
    if query:
        col_keys = [c["key"] for c in columns]
        result = [
            row for row in result
            if any(query in str(row.get(k, "")).casefold() for k in col_keys)
        ]
    valid_keys = {c["key"] for c in columns}
    if sort_by and sort_by in valid_keys:
        reverse = (sort_dir or "desc").lower() != "asc"
        result = sorted(result, key=lambda r: _sort_key(r.get(sort_by)), reverse=reverse)
    return result


def excel_bytes(headers, rows, question="", context=""):
    """Keep identifiers and untrusted formulas as literal text."""
    from openpyxl import Workbook
    book = Workbook()
    book.active.title = "查询结果"
    _fill_sheet(book.active, headers, rows, question, context)
    return _workbook_bytes(book)


def _fill_sheet(sheet, headers, rows, question, context):
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
    from openpyxl.utils import get_column_letter

    sheet.freeze_panes = "A3"
    summary = " ".join(question.split())
    summary = re.sub(r"^(?:麻烦你|请你|请)?帮我(?=查询|列出|统计|查一下)", "", summary)
    if len(summary) > 160:
        summary = summary[:108] + "…" + summary[-48:]
    title = "查询问题：" + (summary or "未提供原始提问")
    if context:
        title += "  ·  " + " ".join(context.split())
    sheet.merge_cells(start_row=1, start_column=1, end_row=1, end_column=len(headers))
    cell = sheet["A1"]
    cell.value = ILLEGAL_CHARACTERS_RE.sub("", title)
    cell.font = Font(bold=True, size=12, color="183C59")
    cell.fill = PatternFill("solid", fgColor="E7F1FB")
    cell.alignment = Alignment(vertical="center", wrap_text=True, indent=1)
    widths = [max(12, 64 // len(headers))] * len(headers)
    for i, values in enumerate([headers, *rows], 2):
        for j, value in enumerate(values, 1):
            cell = sheet.cell(i, j)
            if isinstance(value, str):
                if len(value) > 32767:
                    raise ValueError("单元格超过 Excel 长度限制")
                cell.value = ILLEGAL_CHARACTERS_RE.sub("", value)
                cell.data_type = "s"
            else:
                cell.value = value
            if i == 2:
                cell.font = Font(bold=True, color="FFFFFF")
                cell.fill = PatternFill("solid", fgColor="285577")
            widths[j-1] = min(55, max(widths[j-1], len(str(value).encode("utf-8")) + 3))
    for j, width in enumerate(widths, 1):
        sheet.column_dimensions[get_column_letter(j)].width = width
    text_width = sum(2 if ord(ch) > 127 else 1 for ch in title)
    sheet.row_dimensions[1].height = min(400, 12 + 22 * (1 + text_width // max(1, int(sum(widths) * 0.8))))
    sheet.auto_filter.ref = f"A2:{get_column_letter(len(headers))}{sheet.max_row}"


def _workbook_bytes(book):
    buf = io.BytesIO()
    book.save(buf)
    return buf.getvalue()


def _csv_safe(value) -> str:
    text = "" if value is None else str(value)
    if text and text[0] in ("=", "+", "-", "@", "\t", "\r"):
        # Allow ordinary negative numbers without prefixing.
        if not (text[0] == "-" and re.fullmatch(r"-\d+(?:\.\d+)?", text)):
            return "'" + text
    return text


class TableStore:
    def __init__(self, path):
        self.path = Path(path)

    @contextmanager
    def db(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=10)
        db.execute(
            "CREATE TABLE IF NOT EXISTS tables("
            "id TEXT PRIMARY KEY, username TEXT, session_id TEXT, tool_call_id TEXT, "
            "created REAL, payload TEXT, digest TEXT, title TEXT, subtitle TEXT, "
            "total_rows INTEGER, stored_rows INTEGER, complete INTEGER, "
            "UNIQUE(username, session_id, tool_call_id))"
        )
        try:
            yield db
            db.commit()
        finally:
            db.close()

    def save(self, username: str, session_id: str, tool_call_id: str, payload: dict) -> dict:
        for value in (username, session_id, tool_call_id):
            _clean_text(value, 128)
        if tool_call_id == "unknown":
            raise ValueError("表格必须绑定实际工具调用。")
        cleaned = validate_payload(payload)
        raw = json.dumps(cleaned, ensure_ascii=False)
        checksum = digest(cleaned)
        with self.db() as db:
            existing = db.execute(
                "SELECT id, digest, created FROM tables WHERE username=? AND session_id=? AND tool_call_id=?",
                (username, session_id, tool_call_id),
            ).fetchone()
            if existing:
                if existing[1] != checksum:
                    raise ValueError("原工具调用已绑定其他表格快照。")
                key, _, created = existing
            else:
                key, created = uuid.uuid4().hex, time.time()
                db.execute(
                    "INSERT INTO tables VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        key, username, session_id, tool_call_id, created, raw, checksum,
                        cleaned["title"], cleaned["subtitle"],
                        cleaned["total_rows"], cleaned["stored_rows"], 1 if cleaned["complete"] else 0,
                    ),
                )
        return {
            "id": key,
            "tool_call_id": tool_call_id,
            "title": cleaned["title"],
            "subtitle": cleaned["subtitle"],
            "total_rows": cleaned["total_rows"],
            "stored_rows": cleaned["stored_rows"],
            "complete": cleaned["complete"],
            "created": created,
        }

    def get(self, username: str, session_id: str, key: str) -> dict | None:
        if not re.fullmatch(r"[0-9a-f]{32}", key or ""):
            return None
        if not self.path.exists():
            return None
        with self.db() as db:
            row = db.execute(
                "SELECT payload, digest FROM tables WHERE id=? AND username=? AND session_id=?",
                (key, username, session_id),
            ).fetchone()
        if not row:
            return None
        payload = json.loads(row[0])
        if digest(payload) != row[1]:
            raise ValueError("表格快照损坏。")
        return payload

    def get_page(
        self, username: str, session_id: str, key: str,
        page: int = 1, page_size: int = 20, q: str = "", sort_by: str = "", sort_dir: str = "desc",
    ) -> dict | None:
        payload = self.get(username, session_id, key)
        if payload is None:
            return None
        page_size = max(1, min(200, int(page_size)))
        filtered = _filter_and_sort(payload["rows"], payload["columns"], q=q, sort_by=sort_by, sort_dir=sort_dir)
        total_pages = max(1, (len(filtered) + page_size - 1) // page_size)
        page = max(1, min(int(page), total_pages))
        start = (page - 1) * page_size
        return {
            "id": key,
            "title": payload["title"],
            "subtitle": payload["subtitle"],
            "note": payload["note"],
            "tool": payload["tool"],
            "complete": payload["complete"],
            "total_rows": payload["total_rows"],
            "stored_rows": payload["stored_rows"],
            "filtered_rows": len(filtered),
            "page": page,
            "page_size": page_size,
            "total_pages": total_pages,
            "columns": payload["columns"],
            "rows": filtered[start:start + page_size],
        }

    def export_workbook(self, username, session_id, sources, question):
        """Resolve every stored snapshot in the same session. Never export a partial workbook."""
        from openpyxl import Workbook
        book = Workbook()
        book.remove(book.active)
        names = set()
        cells = 0
        for source in sources:
            if source.get("table_id"):
                payload = self.get(username, session_id, source["table_id"])
                if payload is None:
                    raise LookupError("表格不存在或已过期")
                title = payload["title"]
                context = title + (" · 部分结果" if not payload["complete"] else "")
                columns = payload["columns"]
                headers = [col["label"] for col in columns]
                rows = [[row[col["key"]] for col in columns] for row in payload["rows"]]
            else:
                title = source["title"] or "问答明细"
                context = title + " · 回答中展示的记录"
                records = source["rows"]
                width = max(map(len, records), default=0)
                if not width or width > 256 or len(records) > 10001:
                    raise ValueError("问答表格为空或超过导出上限")
                headers = records[0] + [""] * (width - len(records[0]))
                rows = records[1:]
            cells += (len(rows) + 1) * len(headers)
            if cells > 600000:
                raise ValueError("合并导出超过 60 万个单元格，请分表导出")
            base = re.sub(r"[\x00-\x1f\\/*?:\[\]]", "_", title).strip(" '") or "查询结果"
            name = base[:31].rstrip(" '")
            number = 1
            while name.casefold() in names:
                number += 1
                suffix = f" ({number})"
                name = base[:31-len(suffix)] + suffix
            names.add(name.casefold())
            _fill_sheet(book.create_sheet(name), headers, rows, question, context)
        return _workbook_bytes(book)

    def export_xlsx(self, username, session_id, key, q="", sort_by="", sort_dir="desc", question=""):
        payload = self.get(username, session_id, key)
        if payload is None:
            return None
        columns = payload["columns"]
        rows = _filter_and_sort(payload["rows"], columns, q=q, sort_by=sort_by, sort_dir=sort_dir)
        title = re.sub(r"[^A-Za-z0-9_一-龥-]+", "_", payload["title"])[:60] or "table"
        if not payload["complete"]:
            title += "_部分结果"
        context = payload["title"]
        if q:
            context += f" · 表内筛选：{q}"
        if not payload["complete"]:
            context += " · 部分结果"
        return title + ".xlsx", excel_bytes(
            [col["label"] for col in columns],
            ([row.get(col["key"], "") for col in columns] for row in rows), question, context,
        )

    def export_csv(
        self, username: str, session_id: str, key: str,
        q: str = "", sort_by: str = "", sort_dir: str = "desc",
    ) -> tuple[str, bytes] | None:
        payload = self.get(username, session_id, key)
        if payload is None:
            return None
        filtered = _filter_and_sort(payload["rows"], payload["columns"], q=q, sort_by=sort_by, sort_dir=sort_dir)
        buf = io.StringIO()
        writer = csv.writer(buf)
        columns = payload["columns"]
        writer.writerow([_csv_safe(col["label"]) for col in columns])
        for row in filtered:
            writer.writerow([_csv_safe(row.get(col["key"], "")) for col in columns])
        safe_name = re.sub(r"[^A-Za-z0-9_\u4e00-\u9fff-]+", "_", payload["title"]).strip("_") or "table"
        filename = f"{safe_name[:60]}.csv"
        return filename, buf.getvalue().encode("utf-8-sig")

    def list(self, username: str, session_id: str, messages: list[dict]) -> list[dict]:
        if not self.path.exists():
            return []
        calls = {m.get("tool_call_id") for m in messages if m.get("role") == "tool"}
        with self.db() as db:
            rows = db.execute(
                "SELECT id, tool_call_id, created, title, subtitle, total_rows, stored_rows, complete "
                "FROM tables WHERE username=? AND session_id=? ORDER BY created",
                (username, session_id),
            ).fetchall()
        return [
            {
                "id": key,
                "tool_call_id": call,
                "created": created,
                "title": title,
                "subtitle": subtitle,
                "total_rows": total_rows,
                "stored_rows": stored_rows,
                "complete": bool(complete),
            }
            for key, call, created, title, subtitle, total_rows, stored_rows, complete in rows
            if call in calls
        ]


STORE = TableStore(CHAT_TABLE_DB)


def publish(username: str, session_id: str, call_id: str, tool: str, raw: str, staged: dict | None = None) -> dict | None:
    if not ENABLE_CHAT_TABLES:
        return None
    try:
        payload = staged if staged is not None else build_from_tool(tool, raw)
        return STORE.save(username, session_id, call_id, payload) if payload else None
    except (ValueError, TypeError, KeyError, AttributeError, OSError, sqlite3.Error):
        return None


def detail_snapshot(tool: str, raw: str) -> dict | None:
    from core.field_dictionary import lookup_field
    from tools.detail_views import LABELS
    label = LABELS.get(tool) or LABELS.get(tool.removesuffix("_details"))
    if not label:
        return None
    result = json.loads(raw)
    if not isinstance(result, dict) or not isinstance(result.get("coverage"), dict) or "root_null_fields" not in result["coverage"]:
        return None
    data = result["data"]
    coverage = result["coverage"]
    sections = coverage["sections"]
    statuses = {"empty": "空列表", "null": "接口空值", "failed": "读取失败",
                "partial": "分页片段", "identity_mismatch": "身份不符", "not_returned": "未返回"}
    rows = []

    def add(group, path, value, state):
        if isinstance(path, str) and path.startswith("@odata."):
            return
        if isinstance(value, dict) and value:
            for k, v in value.items():
                add(group, f"{path}.{k}", v, state)
        elif isinstance(value, list) and value:
            for i, v in enumerate(value, 1):
                add(group, f"{path}[{i}]", v, state)
        else:
            meta = lookup_field(tool, path)
            name_cell = meta.format_name_cell() if meta else ""
            desc_cell = meta.format_desc_cell() if meta else ""
            parts = [value]
            if isinstance(value, str) and len(value) > 1000:
                parts = [value[i:i+1000] for i in range(0, len(value), 1000)]
            for i, part in enumerate(parts, 1):
                rows.append({
                    "分组": group,
                    "字段": path if len(parts) == 1 else f"{path} ({i}/{len(parts)})",
                    "字段名称": name_cell,
                    "字段说明": desc_cell,
                    "值": part,
                    "读取状态": statuses.get(state, "已返回"),
                })

    statuses.update(not_requested="未请求", unsupported="不支持")
    for key, value in data.items():
        if key not in sections and key not in coverage["root_null_fields"]:
            add("主属性", key, value, "returned")
    for key, state in sections.items():
        add(key, key, data.get(key), state)
    for key, status in coverage.get("supplementary", {}).items():
        add(key, key, result[key], status)
    for name, status in coverage.get("relations", {}).items():
        child = result.get("related", {}).get(name, {}).get("result")
        add(name, name, child, status)
    for key in coverage["root_null_fields"]:
        add("主属性", key, None, "null")
    notes = list(result.get("warnings", []))
    if len(rows) > MAX_TABLE_ROWS:
        notes.insert(0, f"仅展示前 {MAX_TABLE_ROWS} 行。")
    return {"tool": tool, "title": f"{label}详情 · {data.get('Name', '')}",
            "subtitle": "本次读取的字段及关联分组，接口空值不代表未配置",
            "columns": [{"key": k, "label": k} for k in ("分组", "字段", "字段名称", "字段说明", "值", "读取状态")],
            "rows": rows[:MAX_TABLE_ROWS], "total_rows": len(rows), "note": " ".join(notes),
            "complete": result["complete"] and len(rows) <= MAX_TABLE_ROWS}


async def publish_async(username: str, session_id: str, call_id: str, tool: str, raw: str, staged: dict | None = None) -> dict | None:
    """Optional table snapshot must never block or fail a completed tool call."""
    if not ENABLE_CHAT_TABLES:
        return None
    try:
        if staged is None and tool not in ("execute_camstar_read_plan", "get_container_history"):
            staged = detail_snapshot(tool, raw)
            if staged is None:
                return None
        payload = staged if staged is not None else build_from_tool(tool, raw)
        if not payload:
            return None
        if staged is None:
            try:
                from core.ref_resolver import enrich_table_payload
                payload = await enrich_table_payload(payload)
            except Exception:
                pass
        return await asyncio.wait_for(
            asyncio.to_thread(STORE.save, username, session_id, call_id, payload),
            0.5,
        )
    except Exception:
        return None
