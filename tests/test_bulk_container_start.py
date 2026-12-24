"""Unit tests for bulk container start (up to 2,000 containers per plan)."""
import asyncio
import json
import time
from unittest.mock import AsyncMock

import pytest

from core.tool_catalog import TOOL_POLICIES
from tools import bulk_container_start as bulk, get_tool_func

ORDER_ID = "0006548000000002"
PROD_ID = "0006228000000010"
LEVEL_ID = "0005288000000002"
OWNER_ID = "0005998000000001"
REASON_ID = "0005aa8000000001"
UOM_ID = "0008de8000000001"


def run(coro):
    return json.loads(asyncio.run(coro))


@pytest.fixture
def isolated_env(monkeypatch, tmp_path):
    monkeypatch.setattr(bulk, "PLAN_DB", tmp_path / "bulk_start.sqlite")
    monkeypatch.setattr(bulk, "CAMSTAR_SHOPFLOOR_BASE_URL", "https://camstar.test/Shopfloor")
    monkeypatch.setattr(bulk, "CAMSTAR_BASE_URL", "https://camstar.test/Modeling")

    objects = {
        ("MfgOrders", "MO-1000", None): (
            {"name": "MO-1000", "instanceId": ORDER_ID},
            {
                "InstanceID": ORDER_ID,
                "Name": "MO-1000",
                "Product": {"Name": "PROD-A", "Revision": "1", "InstanceID": PROD_ID},
                "UOM": {"Name": "EACH", "InstanceID": UOM_ID},
            },
        ),
        ("Products", "PROD-A", "1"): (
            {"name": "PROD-A", "revision": "1", "instanceId": PROD_ID},
            {"InstanceID": PROD_ID, "Name": "PROD-A", "Revision": "1"},
        ),
        ("ContainerLevels", "UNIT", None): (
            {"name": "UNIT", "instanceId": LEVEL_ID},
            {"InstanceID": LEVEL_ID, "Name": "UNIT"},
        ),
        ("Owners", "OWNER1", None): (
            {"name": "OWNER1", "instanceId": OWNER_ID},
            {"InstanceID": OWNER_ID, "Name": "OWNER1"},
        ),
        ("StartReasons", "NORMAL", None): (
            {"name": "NORMAL", "instanceId": REASON_ID},
            {"InstanceID": REASON_ID, "Name": "NORMAL"},
        ),
        ("UOMs", "EACH", None): (
            {"name": "EACH", "instanceId": UOM_ID},
            {"InstanceID": UOM_ID, "Name": "EACH"},
        ),
    }

    async def fake_resolve(_ctx, entity, name, revision=None):
        key = (entity, name, revision)
        if key not in objects:
            raise ValueError(f"not found: {key}")
        return objects[key]

    monkeypatch.setattr(bulk, "resolve", fake_resolve)
    state = {
        "order_row": {
            "MfgOrderId": ORDER_ID,
            "MfgOrderName": "MO-1000",
            "Qty": "1500",
            "QtyStarted": "0",
            "UOMId": UOM_ID,
            "ProductionCompleteDateGMT": None,
            "OrderStatusId": None,
        },
        "existing": {},
        "sql_calls": [],
    }

    async def fake_query_rows(sql):
        state["sql_calls"].append(sql)
        if "FROM MfgOrder " in sql:
            return [state["order_row"]]
        if "FROM Container " in sql:
            return [row for cname, row in state["existing"].items() if f"N'{cname}'" in sql]
        return []

    monkeypatch.setattr(bulk.p, "query_rows", fake_query_rows)
    return state


def test_generate_container_names_modes_and_validation():
    names = bulk.generate_container_names(prefix="LOT24", count=1000)
    assert len(names) == 1000 and names[0] == "LOT24-0001" and names[-1] == "LOT24-1000"

    # Trailing hyphen in prefix should not produce double hyphen by default.
    dedup = bulk.generate_container_names(prefix="LOT24-", count=3, start_index=10, zero_pad=3)
    assert dedup == ["LOT24-010", "LOT24-011", "LOT24-012"]

    no_sep = bulk.generate_container_names(prefix="SN", count=2, start_index=1, zero_pad=0, separator="", suffix="A")
    assert no_sep == ["SN1A", "SN2A"]

    explicit = bulk.generate_container_names(container_names=["C1", "C2"])
    assert explicit == ["C1", "C2"]

    for bad_kwargs in (
        {"prefix": "A", "count": 0},
        {"prefix": "A", "count": bulk.MAX_COUNT + 1},
        {"prefix": "A'B", "count": 2},
        {"prefix": "A", "count": 2, "container_names": ["A1"]},
        {"container_names": ["A1", "a1"]},
        {},
    ):
        with pytest.raises(ValueError):
            bulk.generate_container_names(**bad_kwargs)


def test_prepare_1000_containers_batched_preflight_and_execute(isolated_env, monkeypatch):
    send = AsyncMock(side_effect=lambda method, path, body=None: json.dumps({
        "Details": {"Container": {"InstanceId": "0004108000000001", "Name": body["details"]["containerName"]}}
    }))
    monkeypatch.setattr(bulk, "request_shopfloor", send)

    plan = run(bulk.prepare_bulk_container_start(
        mfgorder_name="MO-1000",
        level_name="UNIT",
        owner_name="OWNER1",
        start_reason_name="NORMAL",
        prefix="WM900",
        count=1000,
    ))
    assert plan["state"] == "ready" and plan["writes_executed"] is False
    assert plan["product"]["name"] == "PROD-A" and plan["product"]["revision"] == "1"
    assert plan["naming"]["first_name"] == "WM900-0001"
    assert plan["naming"]["last_name"] == "WM900-1000"
    assert plan["naming"]["to_create_count"] == 1000
    assert plan["quantities"]["order_remaining_after"] == "500"
    # 1 MfgOrder SQL + 5 batched Container SQL (1000 / 200)
    assert len(isolated_env["sql_calls"]) == 6
    send.assert_not_awaited()

    exec_res = run(bulk.execute_bulk_container_start(plan["plan_id"], plan["plan_digest"], concurrency=8))
    assert exec_res["state"] == "completed"
    assert exec_res["counts"]["succeeded"] == 1000
    assert exec_res["counts"]["failed"] == 0 and exec_res["counts"]["unknown"] == 0
    assert send.await_count == 1000
    first_body = send.await_args_list[0].kwargs["body"]
    assert first_body["details"]["autoNumber"] is False
    assert "[MCP-BULKSTART:" in first_body["comments"]

    # Replay must be blocked with zero additional calls.
    replay = run(bulk.execute_bulk_container_start(plan["plan_id"], plan["plan_digest"]))
    assert replay["submission_state"] == "not_submitted"
    assert send.await_count == 1000


def test_collision_policies_and_order_capacity_guard(isolated_env, monkeypatch):
    send = AsyncMock()
    monkeypatch.setattr(bulk, "request_shopfloor", send)

    isolated_env["existing"]["SN-0002"] = {
        "ContainerId": "0004108000000002",
        "ContainerName": "SN-0002",
        "MfgOrderId": ORDER_ID,
        "Qty": "1",
        "Status": "1",
        "UOMId": UOM_ID,
    }
    blocked = run(bulk.prepare_bulk_container_start(
        mfgorder_name="MO-1000", level_name="UNIT", owner_name="OWNER1", start_reason_name="NORMAL",
        prefix="SN", count=4, conflict_policy="fail",
    ))
    assert blocked["executable"] is False and blocked["existing_count"] == 1
    assert blocked["existing_sample"] == ["SN-0002"]

    skipped = run(bulk.prepare_bulk_container_start(
        mfgorder_name="MO-1000", level_name="UNIT", owner_name="OWNER1", start_reason_name="NORMAL",
        prefix="SN", count=4, conflict_policy="skip_existing",
    ))
    assert skipped["state"] == "ready"
    assert skipped["naming"]["to_create_count"] == 3
    assert skipped["naming"]["skipped_existing_count"] == 1

    # Order capacity exceeded guard.
    isolated_env["order_row"]["Qty"] = "5"
    isolated_env["order_row"]["QtyStarted"] = "4"
    over = run(bulk.prepare_bulk_container_start(
        mfgorder_name="MO-1000", level_name="UNIT", owner_name="OWNER1", start_reason_name="NORMAL",
        prefix="OVER", count=3,
    ))
    assert over["executable"] is False and over["order_remaining"] == "1"
    send.assert_not_awaited()


def test_partial_unknown_circuit_breaker_and_reconcile(isolated_env, monkeypatch):
    async def flaky_start(method, path, body=None):
        cname = body["details"]["containerName"]
        if cname == "BK-0001":
            return json.dumps({"Details": {"Container": {"InstanceId": "0004108000000101"}}})
        if cname == "BK-0002":
            return "❌ Request failed: ReadTimeout"
        return "❌ HTTP 400 Error\nResponse: invalid"

    monkeypatch.setattr(bulk, "request_shopfloor", flaky_start)

    plan = run(bulk.prepare_bulk_container_start(
        mfgorder_name="MO-1000", level_name="UNIT", owner_name="OWNER1", start_reason_name="NORMAL",
        prefix="BK", count=6,
    ))
    exec_res = run(bulk.execute_bulk_container_start(
        plan["plan_id"], plan["plan_digest"], concurrency=1, stop_on_consecutive_errors=2,
    ))
    assert exec_res["state"] == "partial" and exec_res["stopped_early"] is True
    assert exec_res["counts"]["succeeded"] == 1
    assert exec_res["counts"]["unknown"] == 1
    assert exec_res["counts"]["failed"] == 1
    assert exec_res["counts"]["not_submitted_pending"] == 3

    # Paginated status query
    page = run(bulk.get_bulk_container_start_plan(plan["plan_id"], status_filter="unknown", offset=0, limit=10))
    assert len(page["items"]) == 1 and page["items"][0]["container_name"] == "BK-0002"

    # Reconcile against live DB: suppose BK-0001 and BK-0002 actually persisted on server!
    for cname, cid in (("BK-0001", "0004108000000101"), ("BK-0002", "0004108000000102")):
        isolated_env["existing"][cname] = {
            "ContainerId": cid, "ContainerName": cname, "MfgOrderId": ORDER_ID,
            "Qty": "1", "Status": "1", "UOMId": UOM_ID,
        }
    rec = run(bulk.reconcile_bulk_container_start_plan(plan["plan_id"], plan["plan_digest"]))
    assert rec["writes_executed"] is False and rec["verified"] is False
    assert rec["counts"]["verified_created"] == 2
    assert rec["counts"]["confirmed_absent"] == 4
    assert "BK-0003" in rec["sample_absent"]


def test_policy_registration_and_routing():
    from agent.llm_client import register_tools
    from agent.tool_routing import routing_instructions, select_tools

    for name, effect, confirm in (
        ("prepare_bulk_container_start", "read", False),
        ("execute_bulk_container_start", "create", True),
        ("get_bulk_container_start_plan", "read", False),
        ("reconcile_bulk_container_start_plan", "read", False),
    ):
        assert get_tool_func(name) is getattr(bulk, name)
        policy = TOOL_POLICIES[name]
        assert policy.group == "container" and policy.effect == effect and policy.always_confirm is confirm

    tools = asyncio.run(register_tools())
    msgs = [{"role": "user", "content": "帮我给大工单 MO-100076435 按前缀 WM900 批量创建 1000 个容器"}]
    selected = select_tools(tools, msgs)
    names = {t["function"]["name"] for t in selected}
    assert {"prepare_bulk_container_start", "execute_bulk_container_start",
            "get_bulk_container_start_plan", "reconcile_bulk_container_start_plan"} <= names
    assert "prepare_bulk_container_start" in routing_instructions(selected, msgs)
