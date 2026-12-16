"""Independent workbook fixtures, real FastMCP client, isolated in-memory MES."""
import asyncio
import json

import pytest
from fastmcp import Client
from openpyxl import Workbook

from agent.safety import MutationCounts, evaluate_mutations
from tests.test_universal_excel_import import _fake_mes_router
from tools import mcp, universal_excel_import as imp


def run(coro):
    return json.loads(asyncio.run(coro))


def make_book(tmp_path, title="工艺路线"):
    book = Workbook()
    sheet = book.active
    sheet.title = title
    sheet.append(["连接器工艺资料"])
    sheet.merge_cells("A1:D1")
    for i in range(7):
        sheet.append([""])
    sheet.append(["工序号", "工序名称", "工作中心", "节拍(s)"])
    sheet.append([10, "成型", "成型区", 0.3])
    sheet.append([20, "检验", "检查区", 2])
    path = tmp_path / "test.xlsx"
    book.save(path)
    return str(path)


@pytest.fixture
def mes(tmp_path, monkeypatch):
    store = {"ContainerLevels": [{"Name": "件", "InstanceID": "lvl-1"}]}
    get, write, writes = _fake_mes_router(store)
    monkeypatch.setattr(imp, "PLAN_DB", tmp_path / "plans.db")
    monkeypatch.setattr(imp.ReadContext, "get", get)
    monkeypatch.setattr(imp, "request", write)
    return store, writes


def test_route_stages_and_intent(tmp_path, mes):
    file = make_book(tmp_path)
    store, writes = mes
    info = run(imp.inspect_excel_import(file, intent="建一条生产路线", check_existing=True))
    sheet = info["sheets"]["工艺路线"]
    assert sheet["suggested_header_row"] == 8
    plan = sheet["business_plan"]
    assert plan["scenario"] == "Workflows" and plan["readiness"] == "needs_input"
    assert plan["lookup_summary"]["missing"] == 7
    assert set(plan["review_fields"]) == {"节拍(s)", "工作中心"}
    assert not run(imp.preview_excel_import(file))["executable"]
    configs = plan["stage_templates"]
    configs["Operations"]["constants"]["thruput_reporting_level"] = "件"
    configs["Specs"]["constants"]["revision"] = "1"
    configs["Workflows"]["constants"].update(workflow_name="WF", workflow_revision="1", spec_revision="1")
    for entity, config in configs.items():
        config["source_digest"] = info["source_digest"]
        preview = run(imp.preview_excel_import(file, entity, json.dumps(config)))
        assert preview["executable"], preview.get("errors") or preview.get("error")
        assert "节拍(s)" in preview["summary"] and preview["requires_user_confirmation"]
        if entity == "Workflows":
            assert len(preview["plan"]["items"][0]["after_rows"]) == 2
            break
        result = run(imp.execute_excel_import_plan(preview["plan_id"], preview["plan_digest"]))
        assert result["status"] == "verified", result
        repeated = run(imp.preview_excel_import(file, entity, json.dumps(dict(config, reuse_existing=True))))
        assert repeated["executable"] and all(x["action"] == "noop" for x in repeated["plan"]["items"]), repeated
    assert len(writes) == 4
    bad = dict(config, source_digest="stale")
    assert not run(imp.preview_excel_import(file, entity, json.dumps(bad)))["executable"]


def test_unknown_multiple_duplicate(tmp_path, monkeypatch):
    async def lookup(self, entity, key=None, params=None):
        if entity == "Operations":
            raise TimeoutError()
        if entity == "Specs":
            return {"value": [{"Name": params["$filter"].split("'")[1], "InstanceID": x} for x in ("a", "b")]}
        return {"value": []}
    monkeypatch.setattr(imp.ReadContext, "get", lookup)
    info = run(imp.inspect_excel_import(make_book(tmp_path), check_existing=True))
    counts = info["sheets"]["工艺路线"]["business_plan"]["lookup_summary"]
    assert counts["unknown"] == counts["multiple"] == 2 and counts["missing"] == 3


def test_merged_group_headers_and_ownership(tmp_path):
    book = Workbook()
    sheet = book.active
    sheet.title = "工艺路线"
    sheet.append(["路线", None, "步骤名称", "规范", None])
    sheet.append(["名称", "版本", None, "名称", "版本"])
    sheet.append(["W", "1", "s1", "S", "1"])
    sheet.append([None, None, "s2", "T", "1"])
    for region in ["A1:B1", "C1:C2", "D1:E1", "A3:A4", "B3:B4"]:
        sheet.merge_cells(region)
    path = str(tmp_path / "group.xlsx")
    book.save(path)
    info = run(imp.inspect_excel_import(path))["sheets"]["工艺路线"]
    assert info["columns"] == ["路线名称", "路线版本", "步骤名称", "规范名称", "规范版本"]
    assert info["sample_rows"][1]["路线名称"] == "W"
    assert imp._read_sheet_frame_sync(path, "工艺路线", 1).iloc[1, 0] == "W"


@pytest.mark.parametrize("name", ["execute_excel_import_plan", "execute_workflow_import_plan"])
def test_confirmation_override(name):
    call = {"function": {"name": name, "arguments": "{}"}}
    for enabled in (True, False):
        assert evaluate_mutations(MutationCounts(), [call], auto_confirm=True,
                                  confirmation_enabled=enabled).requires_approval


def test_native_client_requires_human_approval(tmp_path, mes):
    _, writes = mes
    path = tmp_path / "u.csv"
    path.write_text("单位名称,描述\nBOX,箱\n", encoding="utf8")
    prompts = []
    async def exercise():
        async def answer(message, *_):
            prompts.append(message)
            return len(prompts) == 2
        async with Client(mcp, elicitation_handler=answer) as client:
            inspected = await client.call_tool("inspect_excel_import", {"file_path": str(path)})
            assert "单位名称" in inspected.content[0].text
            preview = await client.call_tool("preview_excel_import", {"file_path": str(path), "entity_type": "UOMs"})
            result = json.loads(preview.content[0].text)
            assert result["executable"], result
            args = {k: result[k] for k in ("plan_id", "plan_digest")}
            refused = await client.call_tool("execute_excel_import_plan", args, raise_on_error=False)
            assert refused.is_error and not writes
            assert prompts, refused.content[0].text
            assert "BOX" in prompts[0] and "箱" in prompts[0]
            accepted = await client.call_tool("execute_excel_import_plan", args)
            assert "verified" in accepted.content[0].text and len(writes) == 1
            replay = await client.call_tool("execute_excel_import_plan", args, raise_on_error=False)
            assert replay.is_error and len(writes) == 1
    asyncio.run(exercise())



def test_recovery_requires_fresh_preview_and_no_replay(tmp_path, mes, monkeypatch):
    _, writes = mes
    path = tmp_path / "batch.csv"
    path.write_text("单位名称,描述\nONE,第一\nTWO,第二\n", encoding="utf8")
    original = run(imp.preview_excel_import(str(path), "UOMs"))
    actual_verify = imp._verify_written_item

    async def stop_after_first(*args):
        await actual_verify(*args)
        raise ValueError("中断")

    monkeypatch.setattr(imp, "_verify_written_item", stop_after_first)
    result = run(imp.execute_excel_import_plan(original["plan_id"], original["plan_digest"]))
    assert result["status"] == "stopped" and len(writes) == 1
    second = run(imp.preview_excel_import(str(path), recovery_plan_id=original["plan_id"]))
    assert second["requires_user_confirmation"] and second["plan_digest"] != original["plan_digest"]
    assert [i["name"] for i in second["plan"]["items"]] == ["TWO"]
    monkeypatch.setattr(imp, "_verify_written_item", actual_verify)
    assert run(imp.execute_excel_import_plan(second["plan_id"], second["plan_digest"]))["status"] == "verified"
    assert len(writes) == 2


def test_no_replay_after_lost_response(tmp_path, mes, monkeypatch):
    path = tmp_path / "batch.csv"
    path.write_text("单位名称,描述\nONE,第一\nTWO,第二\n", encoding="utf8")
    original = run(imp.preview_excel_import(str(path), "UOMs"))

    async def lost(*args, **kwargs):
        raise TimeoutError("lost")

    monkeypatch.setattr(imp, "request", lost)
    run(imp.execute_excel_import_plan(original["plan_id"], original["plan_digest"]))
    retry = run(imp.preview_excel_import(str(path), recovery_plan_id=original["plan_id"]))
    assert not retry["executable"] and "人工核对" in retry["error"]


def test_held_out_workbooks():
    from scripts.evaluate_excel_import import evaluate
    cases = asyncio.run(evaluate())["cases"]
    assert len(cases) == 9 and all(x["recognized"] for x in cases), cases



def test_nonstandard_csv_report_and_guards(tmp_path, mes):
    from base64 import b64decode
    from io import BytesIO
    from openpyxl import load_workbook
    file = tmp_path / "units.csv"
    file.write_bytes("单位名称;描述\nL;升\n".encode("gb18030"))
    preview = run(imp.preview_excel_import(str(file), "UOMs"))
    assert preview["executable"], preview
    run(imp.execute_excel_import_plan(preview["plan_id"], preview["plan_digest"]))
    result = run(imp.get_excel_import_plan(preview["plan_id"], export_excel=True))
    sheet = load_workbook(BytesIO(b64decode(result["report_xlsx_base64"]))).active
    assert sheet["B3"].value == "L" and "核对通过" in sheet["F3"].value
    config = {"fields": {"name": "单位名称"}, "constants": {"name": "覆盖"}}
    bad = run(imp.preview_excel_import(str(file), "UOMs", json.dumps(config)))
    assert not bad["executable"] and "冲突" in bad["error"]


def test_multisheet_requires_named_stage(tmp_path, mes):
    book = Workbook()
    sheet = book.active
    sheet.title = "产品类型"
    sheet.append(["产品类型名称", "描述"])
    sheet.append(["T", "成品"])
    product = book.create_sheet("产品")
    product.append(["产品编码", "版本", "产品类型"])
    product.append(["P", "1", "T"])
    file = str(tmp_path / "many.xlsx")
    book.save(file)
    result = run(imp.preview_excel_import(file))
    assert not result["executable"] and result["needs_confirmation"]
    assert result["sheet_order"] == ["产品类型", "产品"]
    preview = run(imp.preview_excel_import(file, "ProductTypes", sheet_name="产品类型",
                                        mapping_json=json.dumps({"fields": {"name": "产品类型名称"}})))
    assert preview["executable"] and "其他工作表未包含：产品" in preview["summary"]


def test_legacy_confirmation_channel(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from fastmcp.exceptions import ToolError
    from core.mcp_directory import ImportConfirmation
    monkeypatch.setattr(imp, "confirmation_summary", lambda *_: "导入模型：测试")
    call = AsyncMock()
    ctx = SimpleNamespace(elicit=AsyncMock(return_value=SimpleNamespace(action="accept", data=False)))
    msg = SimpleNamespace(name="execute_excel_import_plan", arguments={"plan_id": "a", "plan_digest": "abc"})
    with pytest.raises(ToolError):
        asyncio.run(ImportConfirmation().on_call_tool(SimpleNamespace(message=msg, fastmcp_context=ctx), call))
    call.assert_not_awaited()



def test_web_review_uses_current_plan_with_global_confirm_off(tmp_path, monkeypatch, mes):
    from agent import langgraph_runtime as runtime
    file = tmp_path / "units.csv"
    file.write_text("单位名称,描述,额外列\nBOX,箱,忽略\n", encoding="utf8")
    preview = run(imp.preview_excel_import(str(file), "UOMs"))
    args = {k: preview[k] for k in ("plan_id", "plan_digest")}
    observed = []
    monkeypatch.setattr(runtime, "interrupt", lambda x: observed.append(x) or {"approved": True})
    call = {"id": "call", "function": {"name": "execute_excel_import_plan", "arguments": json.dumps(args)}}
    state = {"operation_confirmation_enabled": False, "pending_tool_calls": [call]}
    result = runtime._policy_node(state)
    assert result["approved_plan"] and observed[0]["import_review"]
    assert all(s in observed[0]["message"] for s in ["新建 1", "BOX", "额外列", "工作表"])
    assert not mes[1]
    args["plan_digest"] = "changed"
    call["function"]["arguments"] = json.dumps(args)
    runtime._policy_node(dict(state, approved_plan=result["approved_plan"]))
    assert len(observed) == 2 and observed[1]["plan_id"] != observed[0]["plan_id"]

