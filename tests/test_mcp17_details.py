"""Read-only composition contracts, independent of an MES installation."""
import asyncio
import csv
import inspect
import json
from pathlib import Path
from typing import get_args, get_type_hints
from unittest.mock import AsyncMock

import pytest

from core.chat_tables import detail_snapshot, validate_payload
from core.detail_contract import pending, references
from core.tool_catalog import TOOL_POLICIES
from tools import get_tool_func, detail_views as views, resource_operations, quality, container_inquiry
from tools import process_context, production_reporting, boms

KEY = "00060e8000000098"


def run(coro):
    return json.loads(asyncio.run(coro))


def test_all_reads_classified():
    with Path("docs/mcp17-reads.csv").open(encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    assert {r["工具"] for r in rows} == {k for k, v in TOOL_POLICIES.items() if v.effect == "read"}
    assert {r["工具"] for r in rows if "deep" in r["视图"].split("/")} >= set(views.LABELS)


@pytest.mark.parametrize("name", views.LABELS)
def test_schema_and_table(name):
    fn = get_tool_func(name)
    assert TOOL_POLICIES[name].effect == "read"
    assert {"full", "related", "deep"} <= set(get_args(get_type_hints(fn)["view"]))
    assert inspect.signature(fn).parameters["view"].default not in ("full", "related", "deep")
    result = {"data": {"Name": "A", "Flag": False, "Value": 0, "Missing": None},
              "coverage": {"root_null_fields": ["Missing"], "sections": {}}, "complete": False}
    t = validate_payload(detail_snapshot(name, json.dumps(result)))
    assert t["stored_rows"] == 4 and not t["complete"]


def test_identity_link_limit_and_nested_paging():
    links, capped = references({"Rows": [{"InstanceId": KEY, "UseROR": False}] * 81})
    assert capped and len(links) == 80 and links[0]["UseROR"] is False
    assert pending({"a": [{"Sub@odata.nextLink": "more"}]})
    assert pending({"pages": {"history": {"next_offset": 5}}})
    assert not pending({"data": {"Qty": 0, "enabled": False}})


def test_operation_reverse_only_fixed_identity(monkeypatch):
    sql = AsyncMock(return_value=[{"SpecId": "s", "SpecName": "S", "SpecRevision": "A", "OperationId": KEY}])
    monkeypatch.setattr(production_reporting, "query_rows", sql)
    assert run(views.operation_specs(KEY))["complete"]
    with pytest.raises(ValueError):
        run(views.operation_specs("bad-id"))
    assert sql.await_count == 1
    sql.return_value[0]["OperationId"] = "wrong"
    with pytest.raises(ValueError):
        run(views.operation_specs(KEY))


def test_bom_child_limit(monkeypatch):
    monkeypatch.setattr(process_context.ReadContext, "resolve", AsyncMock(return_value={"BOM": {"InstanceId": KEY}}))
    child = AsyncMock(return_value={"complete": True, "data": {"MaterialList": []}})
    monkeypatch.setattr(boms, "materials", child)
    result = run(views.component_boms([{"Product": {"InstanceId": KEY}}] * 11))
    assert child.await_count == 10 and not result["complete"]


def test_container_requires_verified_id(monkeypatch):
    history = AsyncMock()
    monkeypatch.setattr(container_inquiry, "get_container_history", history)
    result = run(views.compose("get_container_details", {"container_name": "C"}, "deep",
                              {"data": {"ContainerStatusDetails": {"InstanceID": KEY}}}))
    assert not result["complete"] and result["coverage"]["relations"]["container_identity"] == "not_returned"
    history.assert_not_called()


def test_quality_native_id(monkeypatch):
    calls = []

    async def get_quality_history(**kwargs):
        calls.append(kwargs)
        return '{"complete":false,"has_more":true,"data":[1]}'

    monkeypatch.setattr(quality, "get_quality_history", get_quality_history)
    result = run(views.compose("get_quality_object_details", {}, "deep",
                              {"data": {"QualityObject": {"Name": "Q", "InstanceId": KEY}}}))
    assert calls == [{"kind": "quality_object", "name": "Q", "instance_id": KEY}]
    assert result["coverage"]["relations"]["get_quality_history"] == "partial"
    assert not result["complete"]


def test_resource_failure_preserves_pm_and_sibling_reads(monkeypatch):
    async def get_resource_operational_state(**kwargs):
        raise TimeoutError()

    async def get_resource_history(**kwargs):
        assert kwargs["resource_instance_id"] == KEY
        return '{"data":[],"complete":true}'

    async def get_resource_throughput_history(**kwargs):
        return '{"data":[{"value":0}],"complete":true}'

    async def get_resource_collection_history(**kwargs):
        return '{"data":[],"complete":true}'

    for fn in (get_resource_operational_state, get_resource_history, get_resource_throughput_history,
               get_resource_collection_history):
        monkeypatch.setattr(resource_operations, fn.__name__, fn)
    result = run(views.compose("get_resource_details", {}, "deep",
                              {"data": {"Name": "R", "InstanceID": KEY}, "maintenance": [{"Due": 0}]}))
    assert not result["complete"]
    assert set(result["coverage"]["relations"].values()) == {"failed", "empty", "returned"}
    rows = detail_snapshot("get_resource_details", json.dumps(result))["rows"]
    assert any(row["字段"] == "maintenance[1].Due" and row["值"] == 0 for row in rows)


def test_found_false_and_empty_distinct():
    obj = run(views.compose("get_nonconformance_report", {}, "full",
                            {"data": None, "found": False, "complete": True}))
    assert obj["found"] is False and obj["complete"] and not obj.get("error")


@pytest.mark.parametrize("kind,tool,field", [
    ("容器", "get_container_details", "container_name"),
    ("设备", "get_resource_details", "name"),
    ("质量事件", "get_quality_object_details", "name"),
    ("不合格报告", "get_nonconformance_report", "name"),
    ("抽样批", "get_sampling_lot_details", "lot_name"),
])
def test_refresh_specialized_details(kind, tool, field):
    from agent.detail_reads import next_detail_call
    messages = [{"role": "user", "content": f"查询{kind} ABC123的详细信息"}]
    tools = [{"function": {"name": tool}}]
    call = next_detail_call(messages, tools)["function"]
    assert json.loads(call["arguments"]) == {field: "ABC123", "view": "full"}
    messages.append({"role": "tool", "name": tool, "content": "{}"})
    assert next_detail_call(messages, tools) is None


def test_workflow_page_and_distinct_root(monkeypatch):
    from tools import workflows, workflow_steps

    async def list_workflow_steps(workflow_id):
        return json.dumps({"steps": [1, 2, 3], "standard_route_complete": True})

    monkeypatch.setattr(workflow_steps, "list_workflow_steps", list_workflow_steps)
    monkeypatch.setattr(workflows, "request", AsyncMock(return_value=json.dumps({"Name": "W", "InstanceID": KEY})))
    value = run(workflows.get_workflow(KEY, "full", 1, 1))
    assert value["pages"]["steps"]["next_offset"] == 2
    assert not value["complete"] and value["related"]["list_workflow_steps"]["result"]["steps"] == [2]
    conflict = run(workflows.get_workflow("0000000000000000", "full"))
    assert conflict["coverage"]["result"] == "identity_mismatch" and "data" not in conflict
