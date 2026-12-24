"""Unit tests for unified bulk Modeling create tools (36 entities)."""
import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from core.tool_catalog import TOOL_POLICIES
from tools import bulk_modeling_create as bm, get_tool_func


def run(coro):
    return json.loads(asyncio.run(coro))


def _schema_for(entity):
    props = {
        "name": {"type": "string"},
        "description": {"type": "string"},
        "notes": {"type": "string"},
    }
    req = ["name"]
    schemas = {}
    if entity == "MfgOrders":
        props["qty"] = {"type": "number"}
        props["product"] = {"$ref": "#/components/schemas/RevisionedObjectRef"}
        schemas["RevisionedObjectRef"] = {
            "type": "object",
            "properties": {"name": {"type": "string"}, "revision": {"type": "string"}},
        }
    elif entity == "Specs":
        props["revision"] = {"type": "string"}
        props["operation"] = {"$ref": "#/components/schemas/NamedObjectRef"}
        schemas["NamedObjectRef"] = {"type": "object", "properties": {"name": {"type": "string"}}}
        req = ["name", "revision", "operation"]
    elif entity == "Resources":
        props["factory"] = {"$ref": "#/components/schemas/NamedObjectRef"}
        schemas["NamedObjectRef"] = {"type": "object", "properties": {"name": {"type": "string"}}}
    return {"type": "object", "required": req, "properties": props}, schemas


@pytest.fixture
def isolated_modeling(monkeypatch, tmp_path):
    monkeypatch.setattr(bm, "PLAN_DB", tmp_path / "bulk_modeling.sqlite")
    monkeypatch.setattr(bm, "CAMSTAR_BASE_URL", "https://camstar.test/Modeling")

    state = {"existing": {}, "posted": [], "get_calls": []}

    async def fake_read_schema(entity):
        schema, schemas = _schema_for(entity)
        return schema, schemas, f"digest-{entity}"

    async def fake_request(method, path, body=None, params=None, **kwargs):
        if method == "GET":
            state["get_calls"].append((path, params))
            entity = path.split("/")[-1]
            rows = [
                row for (e, _k), row in state["existing"].items()
                if e == entity and f"Name eq '{row['Name']}'" in (params or {}).get("$filter", "")
            ]
            return json.dumps({"value": rows})
        state["posted"].append((path, body))
        name = body["name"]
        if name.endswith("-BAD"):
            return "❌ HTTP 400 Error\nResponse: invalid field"
        if name.endswith("-TIMEOUT"):
            return "❌ Request failed: ReadTimeout"
        return json.dumps({"InstanceID": f"000654800000{len(state['posted']):04x}", "Name": name})

    monkeypatch.setattr(bm, "_read_create_schema", fake_read_schema)
    monkeypatch.setattr(bm, "request", fake_request)
    return state


def test_build_raw_items_prefix_explicit_and_guards():
    rows = bm.build_raw_items(
        entity="MfgOrders",
        prefix="MO-2026",
        count=50,
        description_template="工单 {name} (#{seq})",
        common_fields={"qty": 100},
    )
    assert len(rows) == 50
    assert rows[0] == {"qty": 100, "name": "MO-2026-001", "description": "工单 MO-2026-001 (#1)"}
    assert rows[-1]["name"] == "MO-2026-050"

    explicit = bm.build_raw_items(
        entity="Specs",
        items=[{"name": "SP-10", "operation": {"name": "OP-10"}}, {"name": "SP-20", "operation": {"name": "OP-20"}}],
        common_fields={"revision": "A"},
    )
    assert [r["name"] for r in explicit] == ["SP-10", "SP-20"] and all(r["revision"] == "A" for r in explicit)

    for bad in (
        {"entity": "MfgOrders", "prefix": "MO", "count": 0},
        {"entity": "MfgOrders", "prefix": "MO", "count": bm.MAX_COUNT + 1},
        {"entity": "MfgOrders", "prefix": "MO", "count": 2, "common_fields": {"password": "x"}},
        {"entity": "Specs", "prefix": "SP", "count": 2},  # missing revision
        {"entity": "MfgOrders", "items": [{"name": "A"}, {"name": "a"}]},  # duplicate
    ):
        with pytest.raises(ValueError):
            bm.build_raw_items(**bad)


def test_prepare_execute_no_replay_and_reconcile(isolated_modeling):
    plan = run(bm.prepare_bulk_modeling_create(
        entity="MfgOrders",
        prefix="MO-2026",
        count=30,
        common_fields={"qty": 100, "product": {"name": "WM-900A", "revision": "A"}},
    ))
    assert plan["state"] == "ready" and plan["writes_executed"] is False
    assert plan["naming"]["first_item"] == "MO-2026-001"
    assert plan["naming"]["last_item"] == "MO-2026-030"
    assert plan["naming"]["to_create_count"] == 30
    # 30 items -> 3 batched OData GETs (12 + 12 + 6, safely under Camstar's 100-node OData AST limit)
    assert len(isolated_modeling["get_calls"]) == 3
    assert not isolated_modeling["posted"]

    exec_res = run(bm.execute_bulk_modeling_create(plan["plan_id"], plan["plan_digest"], concurrency=4))
    assert exec_res["state"] == "completed" and exec_res["counts"]["succeeded"] == 30
    assert len(isolated_modeling["posted"]) == 30

    # Replay must be blocked
    replay = run(bm.execute_bulk_modeling_create(plan["plan_id"], plan["plan_digest"]))
    assert replay["submission_state"] == "not_submitted" and len(isolated_modeling["posted"]) == 30

    # Reconcile against live OData
    for i in range(1, 31):
        name = f"MO-2026-{i:03d}"
        isolated_modeling["existing"][("MfgOrders", name)] = {"InstanceID": f"000654800000{i:04x}", "Name": name}
    rec = run(bm.reconcile_bulk_modeling_create_plan(plan["plan_id"], plan["plan_digest"]))
    assert rec["verified"] is True and rec["counts"]["verified_created"] == 30 and rec["writes_executed"] is False


def test_collision_skip_existing_and_partial_circuit_breaker(isolated_modeling):
    isolated_modeling["existing"][("Resources", "EQ-002")] = {"InstanceID": "0005008000000002", "Name": "EQ-002"}

    blocked = run(bm.prepare_bulk_modeling_create(entity="Resources", prefix="EQ", count=4, conflict_policy="fail"))
    assert blocked["executable"] is False and blocked["existing_sample"] == ["EQ-002"]

    plan = run(bm.prepare_bulk_modeling_create(
        entity="Resources",
        items=[
            {"name": "EQ-001"},
            {"name": "EQ-002"},  # already exists -> skipped
            {"name": "EQ-003-TIMEOUT"},
            {"name": "EQ-004-BAD"},
            {"name": "EQ-005"},
        ],
        conflict_policy="skip_existing",
    ))
    assert plan["naming"]["skipped_existing_count"] == 1 and plan["naming"]["to_create_count"] == 4

    exec_res = run(bm.execute_bulk_modeling_create(
        plan["plan_id"], plan["plan_digest"], concurrency=1, stop_on_consecutive_errors=2,
    ))
    assert exec_res["state"] == "partial" and exec_res["stopped_early"] is True
    assert exec_res["counts"]["succeeded"] == 1
    assert exec_res["counts"]["unknown"] == 1
    assert exec_res["counts"]["failed"] == 1
    assert exec_res["counts"]["not_submitted_pending"] == 1
    assert exec_res["counts"]["skipped_existing"] == 1

    page = run(bm.get_bulk_modeling_create_plan(plan["plan_id"], status_filter="unknown"))
    assert len(page["items"]) == 1 and page["items"][0]["object_name"] == "EQ-003-TIMEOUT"


def test_policy_registration_and_routing():
    from agent.llm_client import register_tools
    from agent.tool_routing import routing_instructions, select_tools

    for name, effect, confirm in (
        ("prepare_bulk_modeling_create", "read", False),
        ("execute_bulk_modeling_create", "create", True),
        ("get_bulk_modeling_create_plan", "read", False),
        ("reconcile_bulk_modeling_create_plan", "read", False),
    ):
        assert get_tool_func(name) is getattr(bm, name)
        p = TOOL_POLICIES[name]
        assert p.group == "material" and p.effect == effect and p.always_confirm is confirm

    tools = asyncio.run(register_tools())
    for prompt in (
        "帮我按前缀 MO-2026 批量创建 20 个工单",
        "帮我批量创建 10 台设备资源 SMT-EQ-01 到 10",
        "帮我批量新建 15 个工序和对应的规范",
        "帮我批量创建 8 个报废原因和冻结原因",
    ):
        msgs = [{"role": "user", "content": prompt}]
        selected = select_tools(tools, msgs)
        names = {t["function"]["name"] for t in selected}
        assert {"prepare_bulk_modeling_create", "execute_bulk_modeling_create",
                "get_bulk_modeling_create_plan", "reconcile_bulk_modeling_create_plan"} <= names, prompt
        assert "prepare_bulk_modeling_create" in routing_instructions(selected, msgs)
