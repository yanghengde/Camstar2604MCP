"""Build bounded web-only snapshots for OData list and order progress questions."""
import json
import re

from core import chat_tables
from core.http_client import BoundSessionChanged
from core.mcp_inputs import page_max_limit
from core.tool_descriptions import TITLES

LISTS = {
    "list_specs", "list_products", "list_operations", "list_workflows",
    "list_mfgorders", "list_container_levels", "list_mfglines",
    "list_numbering_rules", "list_producttypes",
}
LABELS = {"Name": "名称", "Revision": "版本", "IsRevOfRcd": "当前生效版本",
          "Description": "描述", "Status": "状态", "IsFrozen": "冻结", "InstanceID": "实例 ID"}
_EXPLICIT_PARTIAL_RE = re.compile(
    r"第.{1,5}页|前\s*[一二三四五六七八九十百\d]|最多|仅看|只看|\b(?:top|first|page)\b",
    re.I,
)
_LIST_INTENT_RE = re.compile(r"所有|全部|全量|完整清单|列出|清单|列表|概览|一览|\ball\b", re.I)
_ORDER_LIST_INTENT_RE = re.compile(r"所有|全部|全量|完整|列出|清单|列表|序列号|容器|明细|一览|\ball\b", re.I)
_ORDER_STATUS_LABELS = {
    "Active": "在制(Active)",
    "Closed": "已关闭(Closed)",
    "InTransit": "在途(InTransit)",
    "IssuedComponent": "已发料组件(IssuedComponent)",
    "Deleted": "已删除(Deleted)",
}
_ORDER_COLUMNS = [
    ("name", "容器号"),
    ("status", "状态"),
    ("qty", "数量"),
    ("uom", "单位"),
    ("step", "当前工步"),
    ("workflow", "工艺路线"),
    ("product", "产品"),
    ("spec", "规范"),
    ("operation", "工序"),
    ("in_process", "已进站"),
    ("on_hold", "冻结"),
    ("in_rework", "返工"),
    ("last_move", "最近移站时间"),
]


def _page(raw):
    text = str(raw)
    if text.startswith("⚠️ Collection response"):
        text = text.partition("\n\n")[2]
    try:
        data = json.loads(text)
    except ValueError:
        return None
    if not isinstance(data, dict) or data.get("error"):
        return None
    rows = data.get("value")
    if isinstance(rows, list) and all(isinstance(r, dict) for r in rows):
        return data


def _fmt_rev(ref):
    if not isinstance(ref, dict):
        return ""
    name = str(ref.get("Name") or "").strip()
    rev = str(ref.get("Revision") or "").strip()
    if name and rev:
        return f"{name}:{rev}"
    return name


def _fmt_name(ref):
    if not isinstance(ref, dict):
        return ""
    return str(ref.get("Name") or "").strip()


def _fmt_bool(value):
    if value is True:
        return "是"
    if value is False:
        return "否"
    return ""


def _parse_order_page(raw):
    try:
        data = json.loads(str(raw))
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict) or data.get("error"):
        return None
    containers = data.get("containers")
    page = data.get("page")
    if not isinstance(containers, list) or not isinstance(page, dict):
        return None
    if not all(isinstance(r, dict) for r in containers):
        return None
    return data


def _format_order_row(item):
    current = item.get("current") if isinstance(item.get("current"), dict) else {}
    status_raw = str(current.get("StatusName") or "").strip()
    status = _ORDER_STATUS_LABELS.get(status_raw, status_raw)
    if item.get("error") and not status:
        status = f"读取异常: {item['error']}"
    return {
        "name": str(item.get("name") or "").strip(),
        "status": status,
        "qty": current.get("Qty") if current.get("Qty") is not None else "",
        "uom": _fmt_name(current.get("UOM")),
        "step": _fmt_name(current.get("Step")),
        "workflow": _fmt_rev(current.get("Workflow")),
        "product": _fmt_rev(current.get("Product")),
        "spec": _fmt_rev(current.get("Spec")),
        "operation": _fmt_name(current.get("Operation")),
        "in_process": _fmt_bool(current.get("InProcess")),
        "on_hold": _fmt_bool(current.get("OnHold")),
        "in_rework": _fmt_bool(current.get("InRework")),
        "last_move": str(current.get("LastMoveDate") or current.get("LastMoveDateGMT") or "").strip(),
    }


async def _order_progress_snapshot(args, raw, question, lookup):
    if args.get("offset") or _EXPLICIT_PARTIAL_RE.search(question or ""):
        return None
    data = _parse_order_page(raw)
    if not data or not data["containers"]:
        return None
    page = data["page"]
    has_more = bool(page.get("has_more"))
    if (not has_more and len(data["containers"]) < chat_tables.AUTO_TABLE_MIN_ROWS
            and not _ORDER_LIST_INTENT_RE.search(question or "")):
        return None

    limit = chat_tables.MAX_TABLE_ROWS
    order_name = (data.get("order") or {}).get("Name") or str(args.get("mfgorder_name") or "").strip() or "工单"
    total = page.get("total_count") if isinstance(page.get("total_count"), int) else None
    rows, seen = [], set()
    complete = False
    current_data = data

    for attempt in range(11):
        batch = current_data["containers"]
        cur_page = current_data["page"]
        cur_total = cur_page.get("total_count")
        if isinstance(cur_total, int) and total is None:
            total = cur_total
        if not batch:
            complete = cur_page.get("has_more") is False
            break
        ids = {str(r.get("instance_id") or r.get("name") or json.dumps(r, sort_keys=True)).casefold() for r in batch}
        if seen & ids or (attempt and len(ids) != len(batch)):
            break
        seen.update(ids)
        rows.extend(batch[:limit - len(rows)])
        if cur_page.get("has_more") is False:
            complete = True
            break
        if len(rows) >= limit or attempt == 10 or lookup is None:
            break
        next_offset = cur_page.get("next_offset")
        if not isinstance(next_offset, int) or next_offset <= 0:
            break
        try:
            reader = lookup("get_mfgorder_progress")
            if reader is None:
                break
            next_raw = await reader(
                mfgorder_name=args.get("mfgorder_name") or order_name,
                offset=next_offset,
                limit=min(page_max_limit("get_mfgorder_progress"), limit - len(rows)),
                include_history=False,
            )
            current_data = _parse_order_page(next_raw)
        except BoundSessionChanged:
            raise
        except Exception:
            break
        if current_data is None:
            break

    formatted = [_format_order_row(item) for item in rows]
    if not formatted:
        return None
    if any(item.get("error") for item in rows):
        complete = False
    columns = [
        {"key": k, "label": label}
        for k, label in _ORDER_COLUMNS
        if k == "name" or any(r.get(k) not in ("", None) for r in formatted)
    ]
    total_rows = max(total or 0, len(formatted))
    subtitle = (
        f"共 {total_rows} 个容器 · 支持分页、搜索、排序及导出"
        if complete
        else f"已载入 {len(formatted)} / {total_rows} 个容器 · 仅部分结果"
    )
    return {
        "title": f"{order_name} · 工单容器明细",
        "subtitle": subtitle,
        "note": "展示工单当前关联容器状态；容器数量不等同于产品完工量。跨页读取不保证事务快照。",
        "tool": "get_mfgorder_progress",
        "complete": complete,
        "total_rows": total_rows,
        "columns": columns,
        "rows": formatted,
    }


async def list_snapshot(name, args, raw, question, lookup):
    if not chat_tables.ENABLE_CHAT_TABLES:
        return None
    if name == "get_mfgorder_progress":
        return await _order_progress_snapshot(args, raw, question, lookup)
    if name not in LISTS or args.get("skip"):
        return None
    if not _LIST_INTENT_RE.search(question or ""):
        return None
    if _EXPLICIT_PARTIAL_RE.search(question or ""):
        return None
    page = _page(raw)
    if not page or not page["value"]:
        return None
    rows, seen = [], set()
    total = None
    complete = False
    limit = chat_tables.MAX_TABLE_ROWS
    for attempt in range(21):
        count = next((page[k] for k in ("@odata.count", "odata.count", "total_count", "total")
                      if str(page.get(k)).isdecimal()), None)
        if count is not None:
            if total is not None and int(count) != total:
                break
            total = int(count)
        batch = page["value"]
        continuation = page.get("@odata.nextLink") or page.get("odata.nextLink")
        if not batch:
            complete = total in (None, len(rows)) and not continuation
            break
        ids = {str(r.get("InstanceID") or json.dumps(r, sort_keys=True)) for r in batch}
        if seen & ids or (attempt and len(ids) != len(batch)):
            break
        seen.update(ids)
        rows.extend(batch[:limit-len(rows)])
        if len(rows) == total and len(seen) == total and not continuation:
            complete = True
            break
        if len(rows) >= limit or attempt == 20 or continuation:
            break
        try:
            query = dict(args, skip=len(rows), top=min(100, limit-len(rows)))
            page = _page(await lookup(name)(**query))
        except BoundSessionChanged:
            raise
        except Exception:
            break
        if page is None:
            break
    fields = dict.fromkeys(k for r in rows for k, v in r.items()
                           if v is not None and not k.startswith("@") and not isinstance(v, (dict, list)))
    keys = [k for k in LABELS if k in fields]
    keys.extend(k for k in fields if k not in LABELS)
    if not keys:
        return None
    return dict(title=TITLES.get(name, name).removeprefix("列出") + "清单",
                tool=name, complete=complete, total_rows=total or len(rows), rows=rows,
                subtitle="列表摘要 · 支持分页、搜索及导出" if complete else "仅部分结果 · 未能确认已取全",
                note="仅包含本次已读取的列表字段，详情请按对象查询。",
                columns=[dict(key=k, label=LABELS.get(k, k)) for k in keys[:chat_tables.MAX_COLUMNS]])


def _raw_row_count(parsed):
    if not isinstance(parsed, dict):
        return None
    for key in ("containers", "value", "preview_rows"):
        items = parsed.get(key)
        if isinstance(items, list):
            return len(items)
    return None


def table_notice(raw, table):
    status = "已取全" if table["complete"] else "仅部分结果，请明确提示未取全"
    parsed = None
    if str(raw).lstrip().startswith("{"):
        try:
            parsed = json.loads(raw)
        except ValueError:
            parsed = None
    returned = _raw_row_count(parsed)
    all_in_batch = bool(table["complete"]) and returned is not None and returned >= table["stored_rows"]
    if all_in_batch:
        tail = "上方工具数据已覆盖全部记录，直接回复简短结论和必要限制，不要输出重复的 Markdown 表格、逐行清单或再次请求后续页。"
    else:
        tail = ("上方工具数据仅为首批记录；若只需展示或导出清单，直接回复简短结论和必要限制，"
                "不要输出重复的 Markdown 表格、逐行清单或为展示而翻页；"
                "若需对超出首批范围的记录做条件筛选或调用下游工具追查，可按需继续翻页或使用专项筛选查询。")
    notice = f"网页已附可翻页、搜索、导出的清单，共载入 {table['stored_rows']} 条，{status}。{tail}"
    if isinstance(parsed, dict):
        return json.dumps({**parsed, "web_table": notice}, ensure_ascii=False)
    return f"{raw}\n\n{notice}"
