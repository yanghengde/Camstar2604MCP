import asyncio
import json

import pytest

from agent.list_tables import list_snapshot, table_notice
from core import chat_tables


@pytest.mark.parametrize("name", ["list_specs", "list_workflows", "list_products"])
def test_full_list_pages(tmp_path, monkeypatch, name):
    monkeypatch.setattr(chat_tables, "ENABLE_CHAT_TABLES", True)
    rows = [{"Name": f"Spec{i}", "Revision": "1"} for i in range(48)]
    calls = []

    async def read(skip=0, **kwargs):
        calls.append(skip)
        assert kwargs["filter_expr"] == "Active eq true"
        return json.dumps({"@odata.count": 48, "value": rows[skip:skip+20]})

    args = dict(top=20, filter_expr="Active eq true")
    raw = asyncio.run(read(**args))
    payload = asyncio.run(list_snapshot(name, args, raw, "列出所有工艺规格信息", lambda _: read))
    assert calls == [0, 20, 40]
    store = chat_tables.TableStore(tmp_path / "tables.sqlite3")
    meta = store.save("u", "s", "c", payload)
    assert meta["complete"] and "48 条" in table_notice(raw, meta)
    pages = [store.get_page("u", "s", meta["id"], page=i) for i in range(1, 4)]
    assert [len(p["rows"]) for p in pages] == [20, 20, 8]
    assert [row for p in pages for row in p["rows"]] == rows
    assert store.get_page("u", "s", meta["id"], q="Spec47")["filtered_rows"] == 1


def test_partial_and_explicit_page(monkeypatch):
    monkeypatch.setattr(chat_tables, "ENABLE_CHAT_TABLES", True)
    raw = json.dumps({"value": [{"Name": str(i)} for i in range(20)], "total": 48})

    async def repeat(**kwargs):
        return raw

    async def fail(**kwargs):
        raise TimeoutError

    for read in (repeat, fail):
        result = asyncio.run(list_snapshot("list_specs", {}, raw, "所有规格", lambda _: read))
        assert not result["complete"] and len(result["rows"]) == 20
    assert asyncio.run(list_snapshot("list_specs", {}, raw, "列出前10条", None)) is None


def test_short_overview_has_searchable_snapshot(monkeypatch):
    monkeypatch.setattr(chat_tables, "ENABLE_CHAT_TABLES", True)
    raw = json.dumps({"total": 1, "value": [{"Name": "WF", "Revision": "1"}]})
    payload = asyncio.run(list_snapshot("list_workflows", {}, raw, "工艺路线概览", None))
    assert payload["complete"] and payload["total_rows"] == 1


def test_order_progress_snapshot_auto_pages_all_containers(tmp_path, monkeypatch):
    monkeypatch.setattr(chat_tables, "ENABLE_CHAT_TABLES", True)
    containers = [
        {
            "name": f"BOX-{i:04d}",
            "instance_id": f"{i:016x}",
            "current": {
                "Product": {"Name": "WM-900A", "Revision": "A"},
                "Workflow": {"Name": "WF-WM-900A", "Revision": "A"},
                "Step": {"Name": "SP-PACKING-001" if i == 1 else "SP-STAMPING-001"},
                "Qty": 1,
                "StatusName": "Active",
                "InProcess": True,
                "OnHold": False,
                "InRework": False,
                "LastMoveDate": "2026-09-24T12:36:26+08:00",
            },
        }
        for i in range(1, 81)
    ]
    calls = []

    async def read(mfgorder_name, offset=0, limit=50, include_history=False):
        calls.append((offset, limit, include_history))
        chunk = containers[offset:offset + limit]
        has_more = offset + limit < len(containers)
        return json.dumps({
            "order": {"Name": mfgorder_name},
            "containers": chunk,
            "page": {
                "offset": offset, "limit": limit, "has_more": has_more,
                "next_offset": offset + limit if has_more else None, "total_count": 80,
            },
        })

    first_raw = asyncio.run(read("MO-100076435", offset=0, limit=50))
    payload = asyncio.run(
        list_snapshot("get_mfgorder_progress", {"mfgorder_name": "MO-100076435"}, first_raw, "帮我全部列出来", lambda _: read)
    )
    assert calls == [(0, 50, False), (50, 200, False)]
    assert payload["complete"] is True
    assert payload["total_rows"] == 80
    assert len(payload["rows"]) == 80
    assert payload["rows"][0]["name"] == "BOX-0001"
    assert payload["rows"][0]["step"] == "SP-PACKING-001"
    assert payload["rows"][-1]["name"] == "BOX-0080"
    store = chat_tables.TableStore(tmp_path / "tables.sqlite3")
    meta = store.save("u", "s", "c1", payload)
    assert meta["complete"] and meta["stored_rows"] == 80
    partial_notice = json.loads(table_notice(first_raw, meta))["web_table"]
    assert "80 条" in partial_notice
    assert "仅为首批记录" in partial_notice
    assert "条件筛选或调用下游工具追查" in partial_notice

    full_raw = asyncio.run(read("MO-100076435", offset=0, limit=200))
    full_notice = json.loads(table_notice(full_raw, meta))["web_table"]
    assert "已覆盖全部记录" in full_notice
    assert "条件筛选" not in full_notice
    # Explicit partial request should not auto-fetch full snapshot
    assert asyncio.run(
        list_snapshot("get_mfgorder_progress", {"mfgorder_name": "MO-100076435"}, first_raw, "只看前10个容器", lambda _: read)
    ) is None
