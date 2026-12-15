"""Comprehensive tests for universal Excel/CSV model detection, preview, execution, and reconciliation."""
import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock

import pandas as pd
import pytest

from agent.approval_display import business_preview
from agent.safety import plan_preview
from agent.tool_routing import select_tools
from core.excel_import_models import resolve_model_spec
from core.import_lock import entity_locks, workflow_locks
from core.tool_catalog import TOOL_POLICIES
from tools import get_tool_func, universal_excel_import as uei


def _write_xlsx(path: Path, sheets: dict[str, pd.DataFrame], index: bool = False, header: bool = True) -> str:
    with pd.ExcelWriter(path, engine="openpyxl") as writer:
        for name, df in sheets.items():
            df.to_excel(writer, sheet_name=name, index=index, header=header)
    return str(path)


# ---------------------------------------------------------------------------
# 1. Auto-Detection, Column Matching, Header Probing & Dependency Order
# ---------------------------------------------------------------------------

def test_inspect_multi_sheet_workbook_auto_detects_and_orders(tmp_path):
    xlsx = _write_xlsx(tmp_path / "full_mes.xlsx", {
        "工单导入": pd.DataFrame([
            {"工单号": "MO-1001", "产品料号": "PROD-A", "计划数量": "50", "产线": "LINE-1", "计划开始日期": "2026-12-20"},
        ]),
        "产品清单": pd.DataFrame([
            {"产品编码": "PROD-A", "版本": "A", "产品类型": "FinishedGood", "工艺路线": "WF-1", "描述": "主板"},
        ]),
        "BOM表": pd.DataFrame([
            {"BOM名称": "BOM-A", "BOM版本": "A", "子件料号": "RES-01", "用量": "4", "发料控制": "序列号", "位号": "R1,R2"},
            {"BOM名称": "BOM-A", "BOM版本": "A", "子件料号": "CAP-01", "用量": "2", "发料控制": "批量", "位号": "C1"},
        ]),
        "工艺路线": pd.DataFrame([
            {"工艺路线": "WF-1", "路线版本": "A", "步骤名称": "SMT", "工艺规范": "SPEC-SMT", "序号": "1"},
            {"工艺路线": "WF-1", "路线版本": "A", "步骤名称": "TEST", "工艺规范": "SPEC-TEST", "序号": "2"},
        ]),
        "工艺规范": pd.DataFrame([
            {"规范名称": "SPEC-SMT", "规范版本": "A", "关联工序": "OP-SMT", "描述": "贴片规范"},
        ]),
        "工序": pd.DataFrame([
            {"工序名称": "OP-SMT", "报工层级": "PCB", "描述": "SMT贴片"},
        ]),
        "计量单位": pd.DataFrame([
            {"单位名称": "PCS", "描述": "件"},
        ]),
    })
    res = json.loads(asyncio.run(uei.inspect_excel_import(xlsx)))
    assert res["success"] is True
    assert res["sheet_count"] == 7

    expected = {
        "工单导入": "MfgOrders",
        "产品清单": "Products",
        "BOM表": "BOMs",
        "工艺路线": "Workflows",
        "工艺规范": "Specs",
        "工序": "Operations",
        "计量单位": "UOMs",
    }
    for sheet, entity in expected.items():
        det = res["sheets"][sheet]["detection"]
        assert det["status"] == "matched", (sheet, det)
        assert det["best_match"]["entity_type"] == entity
        assert det["best_match"]["missing_required"] == []

    order = [entry["entity_type"] for entry in res["recommended_import_order"]]
    assert order.index("UOMs") < order.index("Operations") < order.index("Specs")
    assert order.index("Specs") < order.index("Workflows") < order.index("Products") < order.index("MfgOrders")
    assert order.index("BOMs") < order.index("Products")


def test_inspect_generic_dictionary_without_sheet_hint_is_ambiguous(tmp_path):
    xlsx = _write_xlsx(tmp_path / "generic.xlsx", {
        "Sheet1": pd.DataFrame([{"名称": "X1", "描述": "测试"}]),
    })
    res = json.loads(asyncio.run(uei.inspect_excel_import(xlsx)))
    det = res["sheets"]["Sheet1"]["detection"]
    assert det["status"] == "ambiguous"


def test_inspect_probes_title_banner_header_row(tmp_path):
    # Row 0 is a single-cell title banner; Row 1 is the actual header
    raw = pd.DataFrame([
        ["2026年12月产线工单导入表", "", "", ""],
        ["工单号", "产品料号", "计划数量", "产线"],
        ["MO-2001", "PROD-A", "120", "LINE-1"],
    ])
    xlsx = _write_xlsx(tmp_path / "banner.xlsx", {"Sheet1": raw}, header=False)
    res = json.loads(asyncio.run(uei.inspect_excel_import(xlsx)))
    info = res["sheets"]["Sheet1"]
    assert info["suggested_header_row"] == 1
    assert info["detection"]["status"] == "matched"
    assert info["detection"]["best_match"]["entity_type"] == "MfgOrders"


def test_dynamic_catalog_model_resolution():
    spec = resolve_model_spec("StartReasons")
    assert spec is not None and spec.entity_type == "StartReasons" and spec.mode == "flat"
    assert resolve_model_spec("工单").entity_type == "MfgOrders"
    assert resolve_model_spec("物料清单").entity_type == "BOMs"
    assert resolve_model_spec("产品").entity_type == "Products"


# ---------------------------------------------------------------------------
# 2. MfgOrders Preview, Execute, Drift Check & Reconcile
# ---------------------------------------------------------------------------

def _fake_mes_router(store: dict[str, list[dict]]):
    """In-memory mock for ReadContext.get and request() supporting GET/POST/PUT."""
    async def _get(self, entity, key=None, params=None):
        records = store.get(entity, [])
        if key:
            for r in records:
                if r.get("InstanceID") == key:
                    return dict(r)
            raise ValueError(f"{entity}/{key} not found")
        filt = (params or {}).get("$filter", "")
        matched = []
        for r in records:
            ok = True
            for clause in filt.split(" and "):
                clause = clause.strip()
                if not clause:
                    continue
                if " eq true" in clause:
                    field = clause.replace(" eq true", "").strip()
                    if r.get(field) is not True:
                        ok = False
                elif " eq '" in clause:
                    field, val = clause.split(" eq '", 1)
                    val = val.rstrip("'").replace("''", "'")
                    if str(r.get(field.strip(), "")) != val:
                        ok = False
            if ok:
                matched.append(dict(r))
        return {"value": matched}

    writes = []

    async def _req(method, path, body=None, **kwargs):
        writes.append((method, path, body))
        parts = path.strip("/").split("/")
        entity = parts[1]
        if method == "POST":
            new_id = f"{entity[:3].upper()}-{len(store.get(entity, [])) + 1}"
            rec = {"InstanceID": new_id, "IsFrozen": False, "InstanceLocked": False}
            for k, v in (body or {}).items():
                # Capitalize wire key to match Camstar OData readback style
                if k == "uom":
                    rec["UOM"] = {"Name": v["name"]} if isinstance(v, dict) else v
                elif k == "qty":
                    rec["Qty"] = v
                elif k == "product" and isinstance(v, dict):
                    rec["Product"] = {"Name": v["name"], "Revision": v["revision"], "UseROR": False}
                elif k == "productType" and isinstance(v, dict):
                    rec["ProductType"] = {"Name": v["name"]}
                elif k == "mfgLine" and isinstance(v, dict):
                    rec["MfgLine"] = {"Name": v["name"]}
                elif k == "plannedStartDate":
                    rec["PlannedStartDate"] = v
                elif k == "materialList" and isinstance(v, list):
                    rec["MaterialList"] = [
                        {
                            "Name": ln["name"],
                            "Product": {"Name": ln["product"]["name"], "Revision": ln["product"]["revision"]},
                            "QtyRequired": ln["qtyRequired"],
                            "IssueControl": ln["issueControl"],
                        }
                        for ln in v
                    ]
                else:
                    rec[k[0].upper() + k[1:]] = v
            store.setdefault(entity, []).append(rec)
            return json.dumps(rec)
        if method == "PUT":
            target_id = parts[2]
            for r in store.get(entity, []):
                if r.get("InstanceID") == target_id:
                    for k, v in (body or {}).items():
                        if k == "materialList-Expanded" and isinstance(v, list):
                            lines = list(r.get("MaterialList") or [])
                            for w in v:
                                if w.get("listItemAction") == "add":
                                    ln = w["value"]
                                    lines.append({
                                        "Name": ln["name"],
                                        "Product": {"Name": ln["product"]["name"], "Revision": ln["product"]["revision"]},
                                        "QtyRequired": ln["qtyRequired"],
                                        "IssueControl": ln["issueControl"],
                                    })
                                elif w.get("value") == {}:
                                    key_name = w["key"]["name"].casefold()
                                    lines = [x for x in lines if x["Name"].casefold() != key_name]
                                else:
                                    key_name = w["key"]["name"].casefold()
                                    ln = w["value"]
                                    for x in lines:
                                        if x["Name"].casefold() == key_name:
                                            x["Product"] = {"Name": ln["product"]["name"], "Revision": ln["product"]["revision"]}
                                            x["QtyRequired"] = ln["qtyRequired"]
                                            x["IssueControl"] = ln["issueControl"]
                            r["MaterialList"] = lines
                        elif k == "description":
                            r["Description"] = v
                        elif k == "qty":
                            r["Qty"] = v
                        elif k == "status":
                            r["Status"] = v
                        else:
                            r[k[0].upper() + k[1:]] = v
                    return json.dumps({"ok": True})
            return "Error: not found"
        return "Error: unsupported"

    return _get, _req, writes


def test_mfgorders_auto_preview_execute_and_reconcile(monkeypatch, tmp_path):
    monkeypatch.setattr(uei, "PLAN_DB", tmp_path / "uni_plans.db")
    store = {
        "Products": [{"InstanceID": "PRD-1", "Name": "PROD-A", "Revision": "B", "IsRevOfRcd": True}],
        "MfgLines": [{"InstanceID": "LN-1", "Name": "LINE-1"}],
        "UOMs": [{"InstanceID": "UOM-1", "Name": "PCS"}],
        "MfgOrders": [],
    }
    _get, _req, writes = _fake_mes_router(store)
    monkeypatch.setattr(uei.ReadContext, "get", _get)
    monkeypatch.setattr(uei, "request", _req)

    xlsx = _write_xlsx(tmp_path / "orders.xlsx", {
        "工单": pd.DataFrame([
            {"工单号": "MO-9001", "产品料号": "PROD-A", "计划数量": "100", "单位": "PCS", "产线": "LINE-1", "计划开始日期": "2026-12-20"},
            {"工单号": "MO-9002", "产品料号": "PROD-A", "计划数量": "250", "单位": "PCS", "产线": "LINE-1", "计划开始日期": "2026-12-21"},
        ]),
    })

    # Auto-detect model and column mapping without passing entity_type or mapping_json
    preview = json.loads(asyncio.run(uei.preview_excel_import(xlsx)))
    assert preview["executable"] is True
    assert preview["entity_type"] == "MfgOrders"
    assert preview["auto_detected"] is True
    assert len(writes) == 0
    # Product revision was omitted in Excel -> resolved ROR 'B' and frozen with useROR=False
    first_body = preview["plan"]["items"][0]["body"]
    assert first_body["product"] == {"name": "PROD-A", "revision": "B", "instanceId": "PRD-1", "useROR": False}
    assert first_body["qty"] == 100.0
    assert first_body["plannedStartDate"] == "2026-12-20T00:00:00"

    # Confirmation summary integrates with safety & approval_display
    call = {"function": {"name": "execute_excel_import_plan", "arguments": json.dumps({"plan_id": preview["plan_id"], "plan_digest": preview["plan_digest"]})}}
    tech = plan_preview([call])
    assert "MO-9001" in tech and "MO-9002" in tech and "MfgOrders" in tech
    biz = business_preview([call], tech)
    assert "批量导入建模数据" in biz and "MO-9001" in biz

    # Reconcile BEFORE execute -> matches_before_absent
    pre_rec = json.loads(asyncio.run(uei.reconcile_excel_import_plan(preview["plan_id"])))
    assert all(x["comparison"] == "matches_before_absent" for x in pre_rec["items"])

    # Execute MUST NOT re-read Excel
    Path(xlsx).unlink()
    exec_res = json.loads(asyncio.run(uei.execute_excel_import_plan(preview["plan_id"], preview["plan_digest"])))
    assert exec_res["status"] == "verified"
    assert len(writes) == 2

    # Single-use: second execute fails
    second = json.loads(asyncio.run(uei.execute_excel_import_plan(preview["plan_id"], preview["plan_digest"])))
    assert "error" in second and len(writes) == 2

    # Get plan status & journal
    journal = json.loads(asyncio.run(uei.get_excel_import_plan(preview["plan_id"])))
    assert journal["status"] == "verified"
    assert all(r["state"] == "已写入并核对通过" for r in journal["item_results"])

    # Reconcile AFTER execute -> matches_planned
    post_rec = json.loads(asyncio.run(uei.reconcile_excel_import_plan(preview["plan_id"])))
    assert all(x["comparison"] == "matches_planned" for x in post_rec["items"])


# ---------------------------------------------------------------------------
# 3. Products Conflict Modes (create_only / upsert_fields / noop / frozen)
# ---------------------------------------------------------------------------

def test_products_upsert_diff_and_frozen_guard(monkeypatch, tmp_path):
    monkeypatch.setattr(uei, "PLAN_DB", tmp_path / "uni_plans.db")
    store = {
        "ProductTypes": [{"InstanceID": "PT-1", "Name": "FG"}],
        "Products": [
            {"InstanceID": "P-EXIST", "Name": "P001", "Revision": "A", "ProductType": {"Name": "FG"}, "Description": "旧描述", "IsFrozen": False, "InstanceLocked": False},
            {"InstanceID": "P-SAME", "Name": "P002", "Revision": "A", "ProductType": {"Name": "FG"}, "Description": "不变", "IsFrozen": False, "InstanceLocked": False},
            {"InstanceID": "P-FRZ", "Name": "P003", "Revision": "A", "ProductType": {"Name": "FG"}, "Description": "冻结", "IsFrozen": True, "InstanceLocked": False},
        ],
    }
    _get, _req, writes = _fake_mes_router(store)
    monkeypatch.setattr(uei.ReadContext, "get", _get)
    monkeypatch.setattr(uei, "request", _req)

    xlsx = _write_xlsx(tmp_path / "products.xlsx", {
        "产品": pd.DataFrame([
            {"产品编码": "P001", "产品版本": "A", "产品类型": "FG", "产品描述": "新描述"},
            {"产品编码": "P002", "产品版本": "A", "产品类型": "FG", "产品描述": "不变"},
            {"产品编码": "P004", "产品版本": "A", "产品类型": "FG", "产品描述": "全新品"},
        ]),
    })

    # create_only rejects existing P001/P002
    blocked = json.loads(asyncio.run(uei.preview_excel_import(xlsx, conflict_mode="create_only")))
    assert blocked["executable"] is False and len(blocked["errors"]) == 2

    # upsert_fields computes sparse diff for P001, marks P002 as noop, creates P004
    preview = json.loads(asyncio.run(uei.preview_excel_import(xlsx, conflict_mode="upsert_fields")))
    assert preview["executable"] is True
    by_name = {i["name"]: i for i in preview["plan"]["items"]}
    assert by_name["P001"]["action"] == "update" and by_name["P001"]["body"] == {"description": "新描述"}
    assert by_name["P002"]["action"] == "noop"
    assert by_name["P004"]["action"] == "create"

    exec_res = json.loads(asyncio.run(uei.execute_excel_import_plan(preview["plan_id"], preview["plan_digest"])))
    assert exec_res["status"] == "verified"
    assert len(writes) == 2  # Only P001 PUT + P004 POST; P002 noop skipped

    # Frozen product is rejected even in upsert_fields
    frozen_xlsx = _write_xlsx(tmp_path / "frozen.xlsx", {
        "产品": pd.DataFrame([{"产品编码": "P003", "产品版本": "A", "产品类型": "FG", "产品描述": "强改"}]),
    })
    frz_res = json.loads(asyncio.run(uei.preview_excel_import(frozen_xlsx, conflict_mode="upsert_fields")))
    assert frz_res["executable"] is False and "冻结" in frz_res["errors"][0]["error"]


# ---------------------------------------------------------------------------
# 4. BOMs Grouped Import (Create + Replace Children + Validation)
# ---------------------------------------------------------------------------

def test_boms_create_and_replace_children(monkeypatch, tmp_path):
    monkeypatch.setattr(uei, "PLAN_DB", tmp_path / "uni_plans.db")
    store = {
        "Products": [
            {"InstanceID": "P-R1", "Name": "RES-01", "Revision": "A", "IsRevOfRcd": True},
            {"InstanceID": "P-C1", "Name": "CAP-01", "Revision": "A", "IsRevOfRcd": True},
        ],
        "UOMs": [{"InstanceID": "U-1", "Name": "PCS"}],
        "BOMs": [],
    }
    _get, _req, writes = _fake_mes_router(store)
    monkeypatch.setattr(uei.ReadContext, "get", _get)
    monkeypatch.setattr(uei, "request", _req)

    xlsx = _write_xlsx(tmp_path / "bom.xlsx", {
        "BOM": pd.DataFrame([
            {"BOM名称": "BOM-100", "BOM版本": "A", "子件料号": "RES-01", "用量": "4", "发料控制": "序列号", "单位": "PCS", "位号": "R1-R4"},
            {"BOM名称": "BOM-100", "BOM版本": "A", "子件料号": "CAP-01", "用量": "2.5", "发料控制": "批量", "单位": "PCS", "位号": "C1,C2"},
        ]),
    })

    preview = json.loads(asyncio.run(uei.preview_excel_import(xlsx)))
    assert preview["executable"] is True
    assert preview["entity_type"] == "BOMs"
    bom_item = preview["plan"]["items"][0]
    assert bom_item["action"] == "create"
    assert len(bom_item["body"]["materialList"]) == 2
    assert bom_item["body"]["materialList"][0]["issueControl"] == 1
    assert bom_item["body"]["materialList"][1]["issueControl"] == 2

    res = json.loads(asyncio.run(uei.execute_excel_import_plan(preview["plan_id"], preview["plan_digest"])))
    assert res["status"] == "verified"
    assert len(store["BOMs"]) == 1 and len(store["BOMs"][0]["MaterialList"]) == 2

    # Now replace_children removing CAP-01 and updating RES-01 qty to 8
    xlsx2 = _write_xlsx(tmp_path / "bom2.xlsx", {
        "BOM": pd.DataFrame([
            {"BOM名称": "BOM-100", "BOM版本": "A", "明细名称": "RES-01_1", "子件料号": "RES-01", "用量": "8", "发料控制": "1", "单位": "PCS"},
        ]),
    })
    preview2 = json.loads(asyncio.run(uei.preview_excel_import(xlsx2, conflict_mode="replace_children")))
    assert preview2["executable"] is True
    assert preview2["plan"]["items"][0]["removed_lines"] == ["CAP-01_2"]
    res2 = json.loads(asyncio.run(uei.execute_excel_import_plan(preview2["plan_id"], preview2["plan_digest"])))
    assert res2["status"] == "verified"
    assert len(store["BOMs"][0]["MaterialList"]) == 1
    assert store["BOMs"][0]["MaterialList"][0]["QtyRequired"] == 8.0


# ---------------------------------------------------------------------------
# 5. Drift Detection, Ambiguity Blocking, Locking & Routing Integration
# ---------------------------------------------------------------------------

def test_target_drift_blocks_before_any_write(monkeypatch, tmp_path):
    monkeypatch.setattr(uei, "PLAN_DB", tmp_path / "uni_plans.db")
    store = {"UOMs": []}
    _get, _req, writes = _fake_mes_router(store)
    monkeypatch.setattr(uei.ReadContext, "get", _get)
    monkeypatch.setattr(uei, "request", _req)

    xlsx = _write_xlsx(tmp_path / "uoms.xlsx", {
        "计量单位": pd.DataFrame([{"单位名称": "BOX", "描述": "箱"}]),
    })
    preview = json.loads(asyncio.run(uei.preview_excel_import(xlsx)))
    assert preview["executable"] is True

    # Simulate another user creating BOX between preview and execute
    store["UOMs"].append({"InstanceID": "UOM-NEW", "Name": "BOX", "Description": "箱"})
    res = json.loads(asyncio.run(uei.execute_excel_import_plan(preview["plan_id"], preview["plan_digest"])))
    assert res["status"] == "stopped" and "变化" in res["error"]
    assert len(writes) == 0


def test_ambiguous_sheet_refuses_auto_preview_without_entity_type(tmp_path):
    xlsx = _write_xlsx(tmp_path / "ambig.xlsx", {
        "Sheet1": pd.DataFrame([{"名称": "ITEM1", "描述": "说明"}]),
    })
    res = json.loads(asyncio.run(uei.preview_excel_import(xlsx)))
    assert res["executable"] is False and res.get("needs_confirmation") is True


def test_workflow_locks_and_entity_locks_share_key_space(tmp_path):
    lock_dir = tmp_path / "locks"
    with workflow_locks(lock_dir, [{"name": "WF-A", "revision": "1"}]):
        with pytest.raises(RuntimeError):
            with entity_locks(lock_dir, [("Workflows", "WF-A\x001")]):
                pass


def test_routing_and_registry_expose_universal_excel_tools():
    for name in (
        "inspect_excel_import",
        "preview_excel_import",
        "get_excel_import_plan",
        "reconcile_excel_import_plan",
        "execute_excel_import_plan",
    ):
        assert get_tool_func(name) is not None
        assert TOOL_POLICIES[name].group == "excel"
    assert TOOL_POLICIES["execute_excel_import_plan"].always_confirm is True
    assert TOOL_POLICIES["inspect_excel_import"].effect == "read"
    assert TOOL_POLICIES["preview_excel_import"].effect == "read"

    all_tools = [{"function": {"name": n}} for n in TOOL_POLICIES]
    selected = {t["function"]["name"] for t in select_tools(all_tools, [{"role": "user", "content": "我上传了一个工单 Excel 表格，帮我识别并导入"}])}
    assert {"inspect_excel_import", "preview_excel_import", "execute_excel_import_plan"} <= selected
