"""Tests for core.ref_resolver TTL dictionary caching, batch IN resolution, and table enrichment."""

import asyncio
import json

from core import chat_tables, read_catalog as catalog, ref_resolver


def test_static_dict_cache_and_batch_product_lookup_enriches_table(monkeypatch):
    ref_resolver.clear_cache()
    sql_calls = []

    async def fake_sql(sql):
        sql_calls.append(sql)
        if "FROM OrderStatus" in sql:
            return [{"OrderStatusId": "001bd08000000005", "OrderStatusName": "Released"}]
        if "FROM UOM" in sql:
            return [{"UOMId": "0008de8000000002", "UOMName": "EACH"}]
        if "FROM Product p" in sql:
            return [
                {"ProductId": "00062c8000000002", "ProductName": "WM-900A", "ProductRevision": "A"},
                {"ProductId": "00062c8000000080", "ProductName": "CDX-PROD-B", "ProductRevision": "1"},
            ]
        raise AssertionError(f"Unexpected SQL: {sql}")

    monkeypatch.setattr(catalog, "sql_rows", fake_sql)
    raw_rows = [
        {
            "MfgOrderId": "0006548000000082",
            "MfgOrderName": "MO-00001",
            "OrderStatusId": "001bd08000000005",
            "Qty": "44",
            "QtyStarted": "20",
            "UOMId": "0008de8000000002",
            "ProductId": "00062c8000000002",
        },
        {
            "MfgOrderId": "0006548000000084",
            "MfgOrderName": "CDX-T05-MO",
            "OrderStatusId": "0000000000000000",
            "Qty": "1",
            "QtyStarted": None,
            "UOMId": "0008de8000000002",
            "ProductId": "00062c8000000080",
        },
    ]
    payload = {
        "title": "只读查询明细结果",
        "subtitle": "共 2 条记录",
        "note": "",
        "tool": "execute_camstar_read_plan",
        "complete": True,
        "total_rows": 2,
        "columns": [{"key": k, "label": k} for k in raw_rows[0].keys()],
        "rows": raw_rows,
    }

    enriched = asyncio.run(ref_resolver.enrich_table_payload(payload))
    col_keys = [c["key"] for c in enriched["columns"]]
    col_labels = {c["key"]: c["label"] for c in enriched["columns"]}

    # Redundant MfgOrderId primary key is hidden because MfgOrderName is present
    assert "MfgOrderId" not in col_keys
    assert col_labels["MfgOrderName"] == "工单号"
    assert col_labels["OrderStatusId"] == "工单状态"
    assert col_labels["UOMId"] == "单位"
    assert col_labels["ProductId"] == "产品"

    assert enriched["rows"][0]["OrderStatusId"] == "Released"
    assert enriched["rows"][0]["UOMId"] == "EACH"
    assert enriched["rows"][0]["ProductId"] == "WM-900A (A)"
    assert enriched["rows"][1]["OrderStatusId"] == ""  # zero-GUID cleaned
    assert enriched["rows"][1]["ProductId"] == "CDX-PROD-B (1)"

    # First call queried OrderStatus, UOM, Product once each (3 queries total)
    assert len(sql_calls) == 3

    # Second call reuses TTL cache for OrderStatus and UOM -> only 1 Product batch query
    asyncio.run(ref_resolver.enrich_table_payload(payload))
    assert len(sql_calls) == 4
    assert "FROM Product p" in sql_calls[-1]


def test_attach_resolved_refs_to_read_plan_json_preserves_original_rows(monkeypatch):
    ref_resolver.clear_cache()

    async def fake_sql(sql):
        if "FROM OrderStatus" in sql:
            return [{"OrderStatusId": "001bd08000000005", "OrderStatusName": "Released"}]
        if "FROM UOM" in sql:
            return [{"UOMId": "0008de8000000002", "UOMName": "EACH"}]
        return []

    monkeypatch.setattr(catalog, "sql_rows", fake_sql)
    plan_json = json.dumps({
        "complete": True,
        "output": {
            "orders": [{
                "MfgOrderId": "0006548000000082",
                "MfgOrderName": "MO-00001",
                "OrderStatusId": "001bd08000000005",
                "UOMId": "0008de8000000002",
            }]
        },
    })
    updated = json.loads(asyncio.run(ref_resolver.attach_resolved_refs_to_read_plan_json(plan_json)))
    assert updated["output"]["orders"][0]["OrderStatusId"] == "001bd08000000005"
    assert updated["resolved_refs"]["OrderStatusId"]["001bd08000000005"] == "Released"
    assert updated["resolved_refs"]["UOMId"]["0008de8000000002"] == "EACH"


def test_graceful_fallback_when_lookup_fails(monkeypatch):
    ref_resolver.clear_cache()

    async def boom(sql):
        raise RuntimeError("db unavailable")

    monkeypatch.setattr(catalog, "sql_rows", boom)
    payload = {
        "title": "t",
        "subtitle": "",
        "note": "",
        "tool": "execute_camstar_read_plan",
        "complete": True,
        "total_rows": 1,
        "columns": [
            {"key": "MfgOrderName", "label": "MfgOrderName"},
            {"key": "OrderStatusId", "label": "OrderStatusId"},
        ],
        "rows": [{"MfgOrderName": "MO-1", "OrderStatusId": "001bd08000000005"}],
    }
    enriched = asyncio.run(ref_resolver.enrich_table_payload(payload))
    assert enriched["rows"][0]["OrderStatusId"] == "001bd08000000005"
    assert enriched["columns"][1]["label"] == "工单状态"
