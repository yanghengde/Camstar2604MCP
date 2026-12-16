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
