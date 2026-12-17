"""MCP-04 acceptance over authenticated ASGI, no live MES."""
import asyncio
import json
from unittest.mock import AsyncMock

from jsonschema import Draft202012Validator

from core.mcp_inputs import ENTITIES, JSON_TYPES, REVISIONED, normalize_arguments, strict_inputs
from tests.test_mcp_directory import call, rpc, server
from tools import (container_inquiry, container_start, container_moves, container_quality, mcp,
                   mfgorders, modeling_details, operations, process_context, products, queries,
                   specs, workflows)


ID = "00071c8000000053"


def rejected(client, tool, **args):
    response = client.post("/mcp/", headers={
        "Authorization": "Bearer test-only", "Accept": "application/json, text/event-stream",
    }, json={"jsonrpc": "2.0", "id": 2, "method": "tools/call",
             "params": {"name": tool, "arguments": args}})
    assert response.status_code == 200
    result = response.json()["result"]
    assert result["isError"], result
    return result["content"][0]["text"]


def test_contracts_from_wire(server):
    original = {t.name: t.parameters for t in asyncio.run(mcp.list_tools())}
    with server("standard") as client:
        tools = {t["name"]: t["inputSchema"] for t in rpc(client, "tools/list")["tools"]}
        keys = json_fields = pages = 0
        for n, schema in tools.items():
            p = schema["properties"]
            old = original[n]["properties"]
            if "key" in old:
                keys += 1
                assert "instance_id" in p
                assert "key" not in schema["required"]
            if "top" in old or "choice_offset" in old or "start_row" in old:
                pages += 1
                assert p["offset"]["minimum"] == 0
            for k in JSON_TYPES.keys() & old.keys():
                json_fields += 1
                kinds = {v["type"] for v in p[k]["anyOf"]}
                assert {"string", *JSON_TYPES[k]} <= kinds
        assert (keys, json_fields, pages) == (28, 41, 18)
        for name in ENTITIES:
            validator = Draft202012Validator(tools[name])
            assert not validator.is_valid({})
            assert validator.is_valid({"key": ID}) and validator.is_valid({"instance_id": ID})
            assert validator.is_valid({"name": "part"}) == (name not in REVISIONED)
        spec = Draft202012Validator(tools["get_spec"])
        assert spec.is_valid({"name": "A", "use_ror": True})
        assert spec.is_valid({"name": "A", "revision": "1"})
        assert not spec.is_valid({"name": "A", "use_ror": False})
        assert not spec.is_valid({"name": "A", "revision": "1", "use_ror": True})
        assert not spec.is_valid({"name": "A", "revision": "1", "key": ID})
        assert not spec.is_valid({"instance_id": "bad"})
        exact = json.loads(call(client, "get_capabilities", tool_name="get_spec"))["tool"]
        assert exact["input_schema"] == tools["get_spec"]
        assert tools["get_mfgorder_progress"]["properties"]["limit"]["maximum"] == 200
        assert "offset" not in tools["get_sampling_lot_details"]["properties"]
        assert "offset" not in tools["list_export_import_queue"]["properties"]
    assert not strict_inputs.get()


def test_identity_resolution_and_old_plan(server, monkeypatch):
    lookup = AsyncMock()
    read = AsyncMock(return_value='{"Name":"ok"}')
    monkeypatch.setattr(process_context.ReadContext, "get", lookup)
    monkeypatch.setattr(modeling_details, "request", read)
    monkeypatch.setattr(operations, "request", read)
    with server("standard") as client:
        assert call(client, "get_operation", instance_id=ID) == read.return_value
        lookup.assert_not_awaited()
        read.assert_awaited_once_with("GET", "/api/Operations/" + ID)
        lookup.return_value = {"value": [{"Name": "A'B", "Revision": "V'1", "InstanceID": ID}]}
        result = json.loads(call(client, "get_spec", name="A'B", revision="V'1", view="summary"))
        assert result["complete"]
        lookup.assert_awaited_once_with("Specs", params={
            "$filter": "Name eq 'A''B' and Revision eq 'V''1'", "$top": 2})
        assert read.await_args.args[1] == "/api/Specs/" + ID
        lookup.return_value = {"value": [{"Name": "P", "IsRevOfRcd": True, "InstanceID": ID}]}
        plan = {"version": 1, "steps": [{"id": "p", "op": "call", "tool": "get_product",
                "arguments": {"name": "P", "use_ror": True, "view": "summary"}}],
                "output": {"$ref": "p#/data"}}
        assert json.loads(call(client, "execute_camstar_read_plan", plan=plan))["complete"]
        assert lookup.await_args.kwargs["params"]["$filter"] == "Name eq 'P' and IsRevOfRcd eq true"
        assert read.await_args.args[1] == "/api/Products/" + ID
        lookup.return_value = {"value": [{"Name": "OP", "InstanceID": ID}]}
        assert call(client, "get_operation", name="OP") == read.return_value
        assert lookup.await_args.kwargs["params"]["$filter"] == "Name eq 'OP'"


def test_no_guessing_targets(server, monkeypatch):
    lookup, send = AsyncMock(), AsyncMock()
    monkeypatch.setattr(process_context.ReadContext, "get", lookup)
    monkeypatch.setattr(specs, "request", send)
    with server("standard") as client:
        for args in ({"name": "S"}, {"name": "S", "revision": "1", "use_ror": True},
                     {"name": "S", "key": ID}, {"key": ID, "instance_id": "0"*16},
                     {"instance_id": "bad"}, {"key": " "}):
            rejected(client, "get_spec", **args)
        rejected(client, "update_spec", name="not-a-target", description="X")
        rejected(client, "delete_spec", instance_id=ID, key="wrong")
        lookup.assert_not_awaited()
        row = {"Name": "S", "Revision": "1", "InstanceID": ID}
        for result in ({"value": []}, {"value": [row, row]},
                       {"value": [row], "@odata.nextLink": "more"},
                       {"value": [dict(row, Revision="other")]},
                       {"value": [dict(row, InstanceID="../wrong")]}):
            lookup.return_value = result
            rejected(client, "get_spec", name="S", revision="1")
        send.assert_not_awaited()


def test_conflicts_and_compatibility(server, monkeypatch):
    send = AsyncMock(return_value="saved")
    for module in (operations, specs, products, mfgorders):
        monkeypatch.setattr(module, "request", send)
    with server("standard") as client:
        for body in ({"Description": "private-B"}, '{"description":"private-B"}',
                     {"Description": None}, '{"Description":"private-A","description":"private-A"}'):
            message = rejected(client, "update_operation", key=ID, description="private-A", body_json=body)
            assert "private-A" not in message and "private-B" not in message
        rejected(client, "create_operation", name="OP", thruput_reporting_level="BOX",
                 body_json={"NAME": "OTHER"})
        rejected(client, "update_product", key=ID, product_type_name="A", body_json={"ProductType": {"name": "B"}})
        rejected(client, "update_spec", instance_id=ID, status=1, body_json={"Status": True})
        rejected(client, "create_mfgorder", name="MO", product_name="P", product_revision="1", qty=2,
                 body_json={"Product": {"Name": "P", "Revision": "2"}})
        for body in ('{"foo":{"X":1,"x":1}}', '[]', '{', '{"Qty":NaN}', '"{}"'):
            rejected(client, "update_spec", instance_id=ID, body_json=body)
        send.assert_not_awaited()
        assert call(client, "update_operation", instance_id=ID, description="A",
                    body_json={"DESCRIPTION": "A", "Notes": "new"}) == "saved"
        send.assert_awaited_once_with("PUT", "/api/Operations/"+ID, body={"description": "A", "notes": "new"})
        send.reset_mock()
        call(client, "update_product", key=ID, instance_id=ID, product_type_name="A",
             body_json='{"ProductType":{"Name":"A"}}')
        assert send.await_args.kwargs["body"] == {"productType": {"name": "A"}}
    for profile in ("legacy", "full"):
        with server(profile) as client:
            assert call(client, "update_operation", key=ID, description="old",
                        body_json='{"Description":"new"}') == "saved"
            assert send.await_args.kwargs["body"] == {"description": "new"}


def test_nested_shopfloor_overrides_fail_before_submit(server, monkeypatch):
    send = AsyncMock(return_value="saved")
    for module in (container_start, container_moves, container_quality):
        monkeypatch.setattr(module, "request_shopfloor", send)
    args = dict(container_name="C", mfg_order_name="MO", product_name="P", product_revision="1",
                qty=2, level_name="L", owner_name="O", start_reason_name="start")
    with server("standard") as client:
        for value in ({"Name": "wrong"}, {"Revision": "2"}, {"InstanceID": ID}, {"UseROR": True}):
            rejected(client, "container_start", **args, body_json={"Details": {"Product": value}})
        rejected(client, "container_defect", container_name="C", reason_code_name="D", defect_count=1,
                 body_json={"container": {"name": "other"}})
        rejected(client, "container_move", container_name="C", comments="A", body_json={"Comments": "B"})
        send.assert_not_awaited()
        call(client, "container_start", **args, body_json={"Details": {"Qty": 2, "UOM": {"name": "PCS"}}})
        assert send.await_args.kwargs["body"]["details"]["uom"]["name"] == "PCS"


def test_json_arrays_and_mapping(server, monkeypatch):
    send = AsyncMock(return_value="ok")
    monkeypatch.setattr(workflows, "request", send)
    monkeypatch.setattr(queries, "request_query", send)
    with server("standard") as client:
        call(client, "delete_workflow_steps", workflow_id=ID, step_names_json=["A", "B"])
        assert [s["key"]["name"] for s in send.await_args.kwargs["body"]["steps-Expanded"]] == ["A", "B"]
        for payload in ({"p": "42"}, [{"name": "p", "value": "42"}], '{"p":"42"}'):
            call(client, "execute_user_query", query_name="Q", parameters_json=payload)
            assert send.await_args.kwargs["body"]["parameters"] == [{"name": "p", "value": "42"}]
        rejected(client, "delete_workflow_steps", workflow_id=ID, step_names_json=[{}])
        rejected(client, "rebuild_workflow_route", workflow_id=ID, workflow_name="W",
                 workflow_revision="1", route_json=[{"name": "A", "step_name": "B"}])
        assert send.await_count == 4
        route = ["A", {"step_name": "B", "spec_name": "SPEC"}]
        for raw in (route, json.dumps(route)):
            args = asyncio.run(normalize_arguments("rebuild_workflow_route", {"route_json": raw},
                                                  {"route_json": {}}))
            assert json.loads(args["route_json"]) == route


def test_page_aliases(server, monkeypatch):
    send = AsyncMock(return_value="ok")
    history = AsyncMock(return_value='{"data":{"Histories":[]}}')
    monkeypatch.setattr(operations, "request", send)
    monkeypatch.setattr(container_inquiry, "_inquiry", history)
    with server("standard") as client:
        for args in ({"limit": 5, "offset": 10}, {"top": 5, "skip": 10},
                     {"limit": 5, "offset": 10, "top": 5, "skip": 10}):
            call(client, "list_operations", **args)
            assert send.await_args.kwargs["params"] == {"$top": 5, "$skip": 10}
        for args in ({"offset": 2, "skip": 3}, {"limit": 2, "top": 1}, {"offset": -1},
                     {"limit": 0}, {"offset": True}, {"limit": 1.2}, {"skip": -1}, {"top": -1}):
            rejected(client, "list_operations", **args)
        assert send.await_count == 3
        for args in ({"offset": 0}, {"offset": 8, "start_row": 9}, {"start_row": 9}):
            call(client, "get_container_history", container_name="C", history_source="inquiry", **args)
            assert history.await_args.args[1]["resultsetStartRow"] == args.get("start_row", 1)
        rejected(client, "get_container_history", container_name="C", start_row=1, offset=1)
        rejected(client, "get_mfgorder_progress", mfgorder_name="MO", limit=201)
        assert history.await_count == 3
    assert asyncio.run(normalize_arguments("request_selection_values", {"offset": 10},
                                          {"choice_offset": {}})) == {"choice_offset": 10}

