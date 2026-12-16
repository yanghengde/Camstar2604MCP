"""Build bounded web-only snapshots for OData list questions."""
import json
import re

from core import chat_tables
from core.http_client import BoundSessionChanged
from core.tool_descriptions import TITLES

LISTS = {
    "list_specs", "list_products", "list_operations", "list_workflows",
    "list_mfgorders", "list_container_levels", "list_mfglines",
    "list_numbering_rules", "list_producttypes",
}
LABELS = {"Name": "名称", "Revision": "版本", "IsRevOfRcd": "当前生效版本",
          "Description": "描述", "Status": "状态", "IsFrozen": "冻结", "InstanceID": "实例 ID"}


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


async def list_snapshot(name, args, raw, question, lookup):
    if not chat_tables.ENABLE_CHAT_TABLES or name not in LISTS or args.get("skip"):
        return None
    if not re.search(r"所有|全部|全量|完整清单|列出|清单|列表|\ball\b", question or "", re.I):
        return None
    if re.search(r"第.{1,5}页|前\s*[一二三四五六七八九十百\d]|最多|仅看|只看|\b(?:top|first|page)\b", question or "", re.I):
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
    if len(rows) < chat_tables.AUTO_TABLE_MIN_ROWS and complete:
        return None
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


def table_notice(raw, table):
    status = "已取全" if table["complete"] else "仅部分结果，请明确提示未取全"
    notice = (f"网页已附可翻页、搜索、导出的清单，共载入 {table['stored_rows']} 条，{status}。"
            "上方工具数据为首批记录。摘要说明表格范围即可，无需重复铺表或再次请求后续页。")
    if str(raw).lstrip().startswith("{"):
        return json.dumps({**json.loads(raw), "web_table": notice}, ensure_ascii=False)
    return f"{raw}\n\n{notice}"
