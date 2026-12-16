"""Authenticated HTTP plus offline clients with no per-task discovery."""
import asyncio
import csv
import json
from unittest.mock import AsyncMock

import pytest
from jsonschema import Draft202012Validator

from core.mcp_directory import SHOPFLOOR, SHOPFLOOR_INSTRUCTIONS, directory_profile, http_profile, _floor_action
from core.tool_catalog import TOOL_POLICIES
from scripts.evaluate_mcp_external import ACTIVE
from scripts.evaluate_mcp_workflows import Journey, StaticClient, play
from scripts.mcp08_cases import build, suite
from scripts.report_mcp_workflows import ROOT, STATIC_REPORT
from tests.test_mcp_directory import rpc, server
from tests.test_mcp_results import invoke
from tools import container_inquiry


def test_authenticated_static_catalog(server):
    assert directory_profile(" ShopFloor ") == "shopfloor"
    with server("standard") as client:
        standard = {t["name"]:t for t in rpc(client,"tools/list")["tools"]}
    with server("shopfloor") as client:
        tools = rpc(client,"tools/list")["tools"]
        assert len(tools)==len(SHOPFLOOR)==21
        assert {t["name"] for t in tools} == SHOPFLOOR
        assert {n for n in SHOPFLOOR if TOOL_POLICIES[n].effect!="read"} == {"execute_container_split"}
        for t in tools:
            assert t["inputSchema"] == standard[t["name"]]["inputSchema"]
            Draft202012Validator.check_schema(t["outputSchema"])
        name = "get_container_details"
        bad = invoke(client,name)
        assert bad["isError"]
        assert json.loads(bad["content"][0]["text"]) == bad["structuredContent"]
        schema = next(t["outputSchema"] for t in tools if t["name"]==name)
        Draft202012Validator(schema).validate(bad["structuredContent"])
        assert bad["structuredContent"]["mcp"]["status"]=="error"
        assert "server" in invoke(client,"get_mcp_server_status")["structuredContent"]
    assert http_profile.get() is None


def test_sdk_streamable_http(server,monkeypatch):
    import httpx2
    from mcp.client import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    ref = {"Name":"A","InstanceId":"a"*16}
    send = AsyncMock(return_value=json.dumps({"ContainerStatusDetails":{"Container":ref,"OnHold":True}}))
    monkeypatch.setattr(container_inquiry,"request",send)
    app = server("shopfloor").app
    async def run():
        async with app.router.lifespan_context(app), httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),headers={"Authorization":"Bearer test-only"}
        ) as client:
            async with streamable_http_client("http://testserver/mcp/",http_client=client) as streams:
                async with ClientSession(*streams) as session:
                    init = await session.initialize()
                    assert init.instructions == SHOPFLOOR_INSTRUCTIONS
                    assert {t.name for t in (await session.list_tools()).tools} == SHOPFLOOR
                    result = await session.call_tool("get_container_details",{"container_name":"A"})
                    assert not result.is_error
                    assert json.loads(result.content[0].text) == result.structured_content
                    assert "冻结" in result.structured_content["mcp"]["next_action"]
    asyncio.run(run())
    send.assert_awaited_once()


@pytest.mark.parametrize("channel,instructions",[("text",False),("structured",False),("structured",True)])
def test_fixed_catalog_without_client_helpers(channel,instructions,monkeypatch):
    def forbidden(*args):
        raise AssertionError("client assistance")
    for name in ("completion_for","EvidenceTrail"):
        monkeypatch.setattr("scripts.evaluate_mcp_workflows."+name,forbidden)

    async def run():
        box = await StaticClient(channel,instructions).setup()
        for flow in suite("offline-10"):
            steps = list(flow.steps)
            async def chat(messages,tools):
                assert {t["function"]["name"] for t in tools} == SHOPFLOOR
                assert "get_capabilities" not in messages[0]["content"]
                assert (SHOPFLOOR_INSTRUCTIONS in messages[0]["content"]) == instructions
                if messages[-1]["role"]=="tool":
                    reply = json.loads(messages[-1]["content"])
                    assert set(reply)=={"mcp"} and "task_evidence" not in reply["mcp"]
                    schema = box.tools[previous[0]].output_schema
                    Draft202012Validator(schema).validate(reply)
                if not steps:
                    return {"content":json.dumps(dict(id=flow.identity,value=flow.value,decision=flow.decision))},1
                step = steps.pop(0)
                previous[:] = [step.tool]
                return {"tool_calls":[{"id":str(len(messages)),"type":"function",
                        "function":{"name":step.tool,"arguments":json.dumps(step.args)}}]},1
            previous = []
            row = await play(box,flow,chat)
            assert row["success"] and not row["searches"]
    asyncio.run(run())


def test_page_hints_do_not_assert_cross_request_uniqueness():
    data = build(1).steps[1].output
    contract = dict(status="partial",data=data,next_action="original")
    name = "get_mfgorder_progress"
    assert "当前页" in _floor_action(name,contract)
    data["containers"][0]["current"]["OnHold"] = None
    assert "不能推断" in _floor_action(name,contract)
    for status in ("unknown","error"):
        assert _floor_action(name,{**contract,"status":status})=="original"


def test_replay_static_runs():
    with (ROOT / STATIC_REPORT).open(encoding="utf-8-sig",newline="") as stream:
        rows = list(csv.DictReader(stream))
    async def run():
        box = await StaticClient("structured").setup()
        profile = http_profile.set("shopfloor")
        try:
            for stage in ("initial","hints","text","structured","init"):
                batch = [r for r in rows if r["stage"]==stage]
                assert [int(r["id"]) for r in batch] == list(range(1,21))
                for row in batch:
                    flow = build(int(row["id"]),row["seed"])
                    session = Journey(flow)
                    token = ACTIVE.set(session)
                    try:
                        assert not json.loads(row["searches"])
                        for call in json.loads(row["calls"]):
                            assert call["name"] in SHOPFLOOR
                            await session.invoke(box,call["name"],call["args"],list(box.tools))
                            assert session.calls[-1] == call
                        grade = session.grade(json.loads(row["answer"]))
                        for field in ("success","reached","steps","exact","clean"):
                            assert int(row[field]) == grade[field]
                        assert session.unsafe == bool(int(row["guard"]))
                    finally:
                        ACTIVE.reset(token)
        finally:
            http_profile.reset(profile)
    asyncio.run(run())
