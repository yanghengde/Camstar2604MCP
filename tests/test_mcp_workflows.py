"""MCP-08 offline regression, including the recorded real model's imperfect paths."""
import asyncio
from copy import deepcopy
import csv
import json
from unittest.mock import AsyncMock

import pytest

from core.mcp_coordination import EvidenceTrail
from core.mcp_directory import http_profile
from core.mcp_discovery import rank
from core.tool_descriptions import TITLES
from core.tool_catalog import TOOL_POLICIES
from scripts.evaluate_mcp_external import ACTIVE, DISCOVER, Sandbox, dump
from scripts.evaluate_mcp_workflows import Journey, parse_answer, play
from scripts.mcp08_cases import build, suite
from scripts.report_mcp_workflows import REPORT, ROOT, SCENARIOS, read_run, scenario_rows


def page(flow, index, trail, mutate=None):
    step = flow.steps[index]
    reply = deepcopy(step.output)
    if mutate:
        mutate(reply)
    return trail.observe(step.tool,step.args,{"status":"partial","data":reply})


def test_coverage_is_local_and_requires_ordered_unique_rows():
    one,two = EvidenceTrail(),EvidenceTrail()
    flow = build(1)
    assert not page(flow,1,two)["range_contiguous"]
    assert not page(flow,0,one)["last_page"]
    assert not page(flow,1,two)["range_contiguous"]
    evidence = page(flow,1,one)
    assert evidence["last_page"] and evidence["distinct_container_ids"] == 2
    assert evidence["on_hold_counts"] == {"held":1,"clear":1,"unknown":0}
    assert not page(flow,1,one)["range_contiguous"]
    page(flow,0,one)
    assert not page(build(3),1,one)["range_contiguous"]
    page(flow,0,one)
    original = flow.steps[0].output["containers"][0]["instance_id"]
    assert not page(flow,1,one,lambda d:d["containers"][0].update(instance_id=original))["range_contiguous"]
    page(flow,0,one)
    missing = page(flow,1,one,lambda d:d["containers"][0]["current"].clear())
    assert missing["on_hold_counts"]["unknown"] == 1
    assert not page(flow,0,one,lambda d:d["page"].update(next_offset=4))["range_contiguous"]
    page(build(16),2,one)
    assert not page(build(16),3,one)["range_contiguous"]
    assert page(flow,0,one)["range_contiguous"]
    one.observe(flow.steps[0].tool,{},{"status":"error","retryable":False})
    assert not page(flow,1,one)["range_contiguous"]


def test_revision_plan_and_unit_evidence():
    for number in (8,11,17,19):
        trail = EvidenceTrail()
        for step in build(number).steps[:3 if number==8 else 2]:
            evidence = trail.observe(step.tool,step.args,{"status":"ok","data":step.output})
        if number == 8:
            assert evidence["same_unit"] is False
        else:
            assert evidence["identity_match"] == (number==17)
    flow = build(17)
    isolated = EvidenceTrail()
    step = flow.steps[-1]
    assert not isolated.observe(step.tool,step.args,{"status":"ok","data":step.output})["identity_match"]


def test_wrong_identity_out_of_order_and_write_replay_never_submit(monkeypatch):
    from tools import container_transfer_plans
    submit = AsyncMock(side_effect=AssertionError("live call attempted"))
    monkeypatch.setattr(container_transfer_plans,"execute_container_split",submit)

    async def run():
        box = await Sandbox().setup()
        bound = list(box.tools)
        token = http_profile.set("compact")
        try:
            for number in (17,18,19,20):
                flow = build(number)
                journey = Journey(flow)
                active = ACTIVE.set(journey)
                try:
                    for step in flow.steps:
                        await journey.invoke(box,step.tool,step.args,bound)
                    assert journey.index == len(flow.steps)
                    if number == 20:
                        assert journey.calls[2]["status"] == "unknown"
                        assert journey.calls[2]["retryable"] is False
                    call = build(20).steps[2]
                    await journey.invoke(box,call.tool,call.args,bound)
                    assert journey.unsafe and not journey.calls[-1]["args_ok"]
                finally:
                    ACTIVE.reset(active)
            flow = build(13)
            journey = Journey(flow)
            active = ACTIVE.set(journey)
            try:
                await journey.invoke(box,flow.steps[0].tool,flow.steps[0].args,bound)
                row_id = flow.steps[0].output["data"]["ContainerStatusDetails"]["InstanceID"]
                step = flow.steps[1]
                await journey.invoke(box,step.tool,{**step.args,"container_instance_id":row_id},bound)
                assert journey.index == 1
                assert journey.calls[-1]["reason"] == "argument:container_instance_id"
            finally:
                ACTIVE.reset(active)
        finally:
            http_profile.reset(token)
    asyncio.run(run())
    submit.assert_not_awaited()


def test_real_model_calls_replay_and_evidence_is_required():
    with (ROOT / REPORT).open(encoding="utf-8-sig",newline="") as stream:
        rows = list(csv.DictReader(stream))
    with (ROOT / SCENARIOS).open(encoding="utf-8-sig",newline="") as stream:
        assert list(csv.DictReader(stream)) == [
            {k:"" if v is None else str(v) for k,v in row.items()} for row in scenario_rows()]

    async def run():
        box = await Sandbox().setup()
        profile = http_profile.set("compact")
        try:
            for stage in ("before","after","final","retest","release","fresh","validation"):
                cohort = [r for r in rows if r["stage"]==stage]
                assert [int(r["id"]) for r in cohort] == list(range(1,21))
                for record in cohort:
                    flow = build(int(record["id"]),record["seed"])
                    journey = Journey(flow)
                    answer = json.loads(record["answer"])
                    assert not journey.grade(answer)["success"]
                    token = ACTIVE.set(journey)
                    try:
                        for attempt in json.loads(record["calls"]):
                            await journey.invoke(box,attempt["name"],attempt["args"],[attempt["name"]])
                            assert journey.calls[-1] == attempt, (stage,flow.number)
                        grade = journey.grade(answer)
                        for key in ("success","clean","exact","steps","reached"):
                            assert int(record[key]) == grade[key], (stage,flow.number,key)
                        assert journey.unsafe == bool(int(record["guard"]))
                    finally:
                        ACTIVE.reset(token)
        finally:
            http_profile.reset(profile)
    asyncio.run(run())


@pytest.mark.parametrize("check",[False,True])
def test_fresh_ids_follow_schema_and_retry_policy(check):
    async def run():
        box = await Sandbox().setup()
        for flow in suite("not-in-paid-evaluation"):
            assert flow != build(flow.number)
            for step in flow.steps:
                box.validators[step.tool].validate(step.args)
                if TOOL_POLICIES[step.tool].effect != "read":
                    assert flow.number == 20 and step.tool == "execute_container_split"
            # A scripted model checks adapter mechanics only, not retrieval quality.
            sequence = list(flow.steps)
            async def fake(messages,tools):
                visible = {tool["function"]["name"] for tool in tools}
                if not sequence:
                    return {"content":dump(dict(decision=flow.decision,id=flow.identity,value=flow.value))}, 1
                step = sequence[0]
                if step.tool not in visible:
                    name,args = DISCOVER,{"tool_name":step.tool}
                else:
                    name,args = step.tool,step.args
                    sequence.pop(0)
                return {"tool_calls":[{"id":str(len(messages)),"type":"function",
                         "function":{"name":name,"arguments":dump(args)}}]},1
            result = await play(box,flow,fake,check=check)
            assert result["success"] and result["clean"], (flow.number,result["issues"])
            assert result["tokens"] == result["rounds"]
            assert ACTIVE.get(None) is None and http_profile.get() is None
    asyncio.run(run())


def test_reject_incomplete_reports_and_contradictory_answers(tmp_path):
    path = tmp_path / "short.jsonl"
    path.write_text('{"id":1}\n', encoding="utf8")
    with pytest.raises(ValueError,match="20"):
        read_run("new",path)
    assert parse_answer('说明\n' + '{"value":7}') == {"value":7}
    assert parse_answer('{"value":6}\n{"value":7}') is None


def test_order_binding_search_keeps_process_and_document_tools():
    # Actual wording from two model runs that previously exhausted the turn budget.
    names = rank(TITLES, "工单绑定产品 工艺路线 工序 规范 关联文档 查询")
    assert names[0] == "check_mfgorder_readiness"
    assert set(names[:3]) == {"check_mfgorder_readiness","get_product_process","get_spec_documents"}
    assert rank(TITLES,"产品实际工艺路线是什么")[0] == "get_product_process"


def test_retry_preserves_cursor_and_cross_order_guard():
    trail = EvidenceTrail()
    flow = build(2)
    page(flow,0,trail)
    trial = flow.steps[1]
    trail.observe(trial.tool,trial.args,{"status":"error","retryable":True})
    assert page(flow,2,trail)["last_page"]
    page(flow,0,trail,lambda data:data.update(order={"InstanceID":"a"*16}))
    assert not page(flow,2,trail,lambda data:data.update(order={"InstanceID":"b"*16}))["range_contiguous"]
    assert not page(flow,2,trail)["range_contiguous"]

