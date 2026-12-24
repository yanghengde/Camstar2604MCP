"""Tests for SQLite bilingual Camstar field dictionary and detail table enrichment."""

from __future__ import annotations

import json
import time

from core import chat_tables
from core.field_dictionary import FieldDictionaryStore


def test_field_dictionary_offline_seed_lookup_and_locked_override(tmp_path):
    store = FieldDictionaryStore(tmp_path / "dict.sqlite3")
    seeded = store.seed_offline_defaults(include_swagger=True)
    assert seeded > 200

    # MfgOrder specific fields resolve bilingual ZH (top) + EN (bottom)
    es_info = store.lookup("get_mfgorder", "ES_ContinueOnFail")
    assert es_info is not None
    assert "不良" in es_info.label_zh
    assert "Continue On Fail" in es_info.label_en
    assert "\n" in es_info.format_name_cell()
    assert es_info.format_name_cell().startswith(es_info.label_zh)
    assert es_info.format_desc_cell().startswith(es_info.desc_zh)

    # Nested dotted & indexed path resolution (e.g. MaterialList[1].QtyRequired, Product.Name)
    qty_info = store.lookup("get_mfgorder", "MaterialList[1].QtyRequired")
    assert qty_info is not None and "需求用量" in qty_info.label_zh
    prod_name = store.lookup("get_mfgorder", "Product.Name")
    assert prod_name is not None and "产品" in prod_name.label_zh

    # Locked manual override is never overwritten by subsequent syncs
    store.upsert_entries(
        [
            {
                "cdo_name": "mfgorder",
                "field_name": "isKittingOrder",
                "label_zh": "备料齐套工单（自定义）",
                "desc_zh": "由实施团队锁定的标准术语",
                "source": "manual",
                "locked": 1,
            }
        ],
        preserve_locked=False,
    )
    store.upsert_entries(
        [
            {
                "cdo_name": "mfgorder",
                "field_name": "isKittingOrder",
                "label_zh": "不该覆盖",
                "label_en": "Kitting Order",
                "desc_en": "Kitting Order",
                "source": "camstar_db",
            }
        ],
        preserve_locked=True,
    )
    kit = store.lookup("get_mfgorder", "isKittingOrder")
    assert kit is not None
    assert kit.label_zh == "备料齐套工单（自定义）"
    assert kit.label_en == "Kitting Order"

    # Lookup hot path is memory-cached and sub-millisecond
    t0 = time.perf_counter()
    for _ in range(500):
        store.lookup("get_mfgorder", "ExternallyControlled")
    elapsed_ms = (time.perf_counter() - t0) * 1000
    assert elapsed_ms < 50, f"Expected sub-50ms for 500 lookups, got {elapsed_ms:.2f}ms"


def test_detail_snapshot_includes_bilingual_columns_and_skips_odata_noise(monkeypatch, tmp_path):
    store = FieldDictionaryStore(tmp_path / "dict.sqlite3")
    store.seed_offline_defaults(include_swagger=True)
    monkeypatch.setattr("core.field_dictionary.STORE", store)

    raw = json.dumps(
        {
            "data": {
                "@odata.context": "https://mes/Modeling/api/$metadata#MfgOrders/$entity",
                "Name": "MO-100076438",
                "ExternallyControlled": False,
                "ES_ContinueOnFail": False,
                "isKittingOrder": False,
                "Containers": [],
            },
            "coverage": {
                "sections": {"Containers": "empty"},
                "root_null_fields": ["PlannedStartDate"],
            },
            "complete": True,
            "warnings": [],
        },
        ensure_ascii=False,
    )
    snapshot = chat_tables.validate_payload(chat_tables.detail_snapshot("get_mfgorder", raw))
    col_keys = [c["key"] for c in snapshot["columns"]]
    assert col_keys == ["分组", "字段", "字段名称", "字段说明", "值", "读取状态"]

    by_field = {r["字段"]: r for r in snapshot["rows"]}
    assert "@odata.context" not in by_field
    assert "ES_ContinueOnFail" in by_field
    assert "\n" in by_field["ES_ContinueOnFail"]["字段名称"]
    assert by_field["ES_ContinueOnFail"]["字段名称"].splitlines()[0].startswith("不良")
    assert "Continue On Fail" in by_field["ES_ContinueOnFail"]["字段名称"].splitlines()[1]
    assert "\n" in by_field["ES_ContinueOnFail"]["字段说明"]
    assert "计划开工日期" in by_field["PlannedStartDate"]["字段名称"]
