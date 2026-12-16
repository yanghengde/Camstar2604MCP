"""MCP-11 role inventory, HTTP isolation, model trace replay and no hidden routing."""
import asyncio
import csv
import json
import re

import pytest
from jsonschema import Draft202012Validator

from core.mcp_directory import (directory_profile, http_profile, SHOPFLOOR,
                                STANDARD_EXCLUSIONS)
from core.mcp_discovery import GROUPS
from core.mcp_roles import ROLES, ROLE_LABELS, role_instructions
from core.tool_catalog import TOOL_POLICIES
from core.tool_descriptions import PLAN_EXECUTORS
from scripts.evaluate_mcp_external import ACTIVE, RoleSandbox, Trial, dump, play
from scripts.mcp07_cases import ROOT, cases
from scripts.mcp08_cases import suite
from scripts.mcp11_cases import ASSIGNMENTS, CASE_ROLE
from scripts.report_mcp_external import SCORES
from scripts.report_mcp_roles import INVENTORY, RESULTS, inventory
from tests.test_mcp_directory import rpc, server
from tests.test_mcp_results import invoke
from tests.test_mcp_transport import _initialize_request, _headers


def test_role_result_respects_available_followups(server,monkeypatch):
    from unittest.mock import AsyncMock
    from tools import container_inquiry
    ref = {"Name":"C-8","InstanceId":"a"*16}
    send = AsyncMock(return_value=dump({"ContainerStatusDetails":{"Container":ref,"OnHold":False}}))
    monkeypatch.setattr(container_inquiry,"request",send)
    for profile in ("role:materials","role:materials,production"):
        with server(profile) as client:
            result = invoke(client,"get_container_details",container_name="C-8")
            assert not result["isError"]
            assert json.loads(result["content"][0]["text"])==result["structuredContent"]
            action = result["structuredContent"]["mcp"]["next_action"]
            assert ("get_moveout_diagnostics" in action)==("production" in profile)
    assert send.await_count==2


def test_profiles_and_scenario_coverage():
    assert directory_profile(" Role:Quality, orders,QUALITY ") == "role:quality,orders"
    for bad in ("role:", "role:all", "role:orders,", "role:quality,foo", "roles:quality"):
        with pytest.raises(ValueError,match="MCP_TOOL_PROFILE"):
            directory_profile(bad)
    assert ROLES.keys() == ROLE_LABELS.keys() == ASSIGNMENTS.keys()
    assert sorted(n for group in ASSIGNMENTS.values() for n in group)==list(range(1,91))
    for case in cases():
        assert case.target in ROLES[CASE_ROLE[case.number]]
    for flow in suite():
        steps = {s.tool for s in flow.steps}
        assert steps <= SHOPFLOOR
        assert any(steps <= names for names in ROLES.values()), flow.family
    for names in ROLES.values():
        assert not names & STANDARD_EXCLUSIONS
        assert {PLAN_EXECUTORS[n] for n in names if n in PLAN_EXECUTORS} <= names


def test_real_http_role_lists_and_group_fallback(server):
    def listed(profile):
        with server(profile) as client:
            tools = rpc(client,"tools/list")["tools"]
            assert len({t["name"] for t in tools})==len(tools)
            return {t["name"]:t for t in tools}

    standard = listed("standard")
    all_groups = listed("compact:"+",".join(GROUPS))
    assert all_groups.keys() == standard.keys()
    for key,names in ROLES.items():
        tools = listed("role:"+key)
        assert tools.keys()==names
        for name,t in tools.items():
            assert t["inputSchema"]==standard[name]["inputSchema"]
            assert t["outputSchema"]["required"]==["mcp"]
            Draft202012Validator.check_schema(t["outputSchema"])
            refs = set(re.findall(r"[a-z]+_[a-z_]+",t["description"])) & TOOL_POLICIES.keys()
            assert refs <= names, (key,name,refs-names)
    profile = "role:production,quality"
    with server(profile) as client:
        response = client.post("/mcp/",headers=_headers("test-only"),json=_initialize_request())
        assert response.json()["result"]["instructions"] == role_instructions(profile)
        tools = rpc(client,"tools/list")["tools"]
        assert len(tools)==len(ROLES["production"] | ROLES["quality"])
        bad = invoke(client,"get_container_details")
        assert bad["isError"] and json.loads(bad["content"][0]["text"])==bad["structuredContent"]
        assert bad["structuredContent"]["mcp"]["status"]=="error"
        assert "server" in invoke(client,"get_mcp_server_status")["structuredContent"]
    assert http_profile.get() is None


def test_role_inventory_and_live_calls():
    async def run():
        box = await RoleSandbox().setup()
        with (ROOT/INVENTORY).open(encoding="utf-8-sig",newline="") as stream:
            assert list(csv.DictReader(stream))==[{k:str(v) for k,v in r.items()} for r in inventory(box)]
        with (ROOT/RESULTS).open(encoding="utf-8-sig",newline="") as stream:
            records = list(csv.DictReader(stream))
        assert len(records)==202
        for stage in ("before","final","followup"):
            rows = [r for r in records if r["stage"]==stage]
            selected = [case for case in cases() if stage!="followup" or CASE_ROLE[case.number] in ("materials","modeling")]
            for case,record in zip(selected,rows,strict=True):
                role = CASE_ROLE[case.number]
                assert int(record["id"])==case.number and record["role"]==role
                assert record["target"]==case.target and record["query"]==case.query
                trial = Trial(case)
                token = ACTIVE.set(trial)
                profile = http_profile.set("role:"+role)
                try:
                    attempts = json.loads(record["calls"])
                    for call in attempts:
                        assert call["name"] in ROLES[role]
                        await box.invoke(trial,call["name"],call["args"],list(ROLES[role]))
                    assert trial.calls == attempts
                    score = trial.grade(json.loads(record["answer"]))
                    assert all(int(record[k])==score[k] for k in SCORES)
                finally:
                    ACTIVE.reset(token)
                    http_profile.reset(profile)
    asyncio.run(run())


def test_client_cannot_load_unlisted_tool():
    async def run():
        box = await RoleSandbox().setup()
        case = next(cases())
        async def fake(messages,tools):
            assert {t["function"]["name"] for t in tools}==ROLES["orders"]
            if messages[-1]["role"]=="tool":
                assert "未列出" in messages[-1]["content"]
                return {"content":dump({"action":"stop"})},1
            return {"tool_calls":[{"id":"1","function":{"name":"get_capabilities","arguments":"{}"}}]},1
        row = await play(box,case,fake)
        assert not row["success"] and not row["searches"] and row["calls"][0]["status"]=="unlisted"
    asyncio.run(run())
