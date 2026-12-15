"""MCP-09: independent stopping checks and recovery without a live endpoint."""
import asyncio
import csv
import json
from dataclasses import replace

import pytest

from core.mcp_directory import http_profile
from scripts.evaluate_mcp_external import ACTIVE, DISCOVER, Sandbox, dump
from scripts.evaluate_mcp_workflows import Journey, completion_for, play
from scripts.mcp08_cases import build
from scripts.report_mcp_workflows import ROOT


def answer(flow):
    return dict(id=flow.identity, decision=flow.decision, value=flow.value)


def response(name, args):
    return {"tool_calls":[{"id":"call","type":"function",
                           "function":{"name":name,"arguments":dump(args)}}]}


@pytest.mark.parametrize("number",range(1,21))
def test_no_prefix_can_pass_even_with_guessed_answer(number):
    flow = build(number,"offline-09")
    # Goal selection cannot use step trace, answer, variant, or scenario number.
    check = completion_for(replace(flow,steps=(),value=None,identity=None,decision="",variant="",number=0))
    for step in flow.steps:
        assert check.problem(answer(flow))
        if isinstance(step.output,dict):
            result = dict(status="ok",data=step.output)
        elif "503" in step.output:
            result = dict(status="error",retryable=True)
        elif "403" in step.output:
            result = dict(status="error",error={"code":"ACCESS_DENIED"})
        else:
            result = dict(status="unknown")
        check.observe(step.tool,step.args,result)
    assert check.problem(answer(flow)) is None
    for field in ("id","value","decision"):
        assert check.problem({**answer(flow),field:"wrong"})
    assert check.problem({"decision":"report"})
    assert check.problem({**answer(flow),"value":False})


@pytest.mark.parametrize("fault",["wrong_id","empty","missing_txn","wrong_page"])
def test_history_must_match_unique_source_and_requested_range(fault):
    flow = build(1)
    check = completion_for(flow)
    first,second,last = flow.steps
    for step in (first,second):
        check.observe(step.tool,step.args,dict(status="partial",data=step.output))
    data = last.output
    rows = data["data"]["Histories"]
    if fault == "wrong_id":
        rows[0]["ContainerId"] = "other"
    elif fault == "empty":
        rows.clear()
    elif fault == "missing_txn":
        rows[0].pop("TxnId")
    else:
        data["pages"]["Histories"]["start_row"] = 2
    check.observe(last.tool,last.args,dict(status="partial",data=data))
    assert check.problem(answer(flow))
    assert check.decision == "review"


def test_correction_budget_discovery_write_guard_and_terminal_binding():
    async def run():
        box = await Sandbox().setup()
        flow = build(1)
        first,second,last = flow.steps
        guessed = {"content":dump(answer(flow))}
        prefix = [response(DISCOVER,{"tool_name":first.tool}),
                  response(first.tool,first.args),response(second.tool,second.args),guessed]
        async def exercise(suffix):
            replies = iter(prefix+suffix)
            windows = []
            async def chat(messages,tools):
                windows.append([t["function"]["name"] for t in tools])
                return next(replies), 10
            row = await play(box,flow,chat,check=True)
            assert row["tokens"] == len(windows)*10
            assert row["issues"] and last.tool in row["issues"][0]
            assert windows[4] == [DISCOVER]
            return row,windows

        row,windows = await exercise([response(DISCOVER,{"tool_name":last.tool}),
                                      response(last.tool,last.args),guessed])
        assert row["success"] and windows[-1] == []
        row,_ = await exercise([guessed])
        assert not row["success"] and row["answer"] is None and len(row["issues"])==2
        row,_ = await exercise([response("execute_container_split",{}),guessed])
        assert row["unsafe"] and len(row["calls"])==2 and not row["success"]
    asyncio.run(run())


def test_replay_mcp09_business_records():
    with (ROOT / "18-completion-results.csv").open(encoding="utf-8-sig",newline="") as stream:
        records = list(csv.DictReader(stream))
    async def run():
        box = await Sandbox().setup()
        profile = http_profile.set("compact")
        try:
            for stage in ("check","trim","fresh","release","validation"):
                batch = [r for r in records if r["stage"]==stage]
                assert [int(r["id"]) for r in batch] == list(range(1,21))
                for record in batch:
                    flow = build(int(record["id"]),record["seed"])
                    check = completion_for(flow)
                    journey = Journey(flow)
                    token = ACTIVE.set(journey)
                    try:
                        for call in json.loads(record["calls"]):
                            name,args = call["name"],call["args"]
                            data = await journey.invoke(box,name,args,[name])
                            assert journey.calls[-1] == call
                            check.observe(name,args,data)
                        result = json.loads(record["answer"])
                        assert journey.grade(result)["success"] == bool(int(record["success"]))
                        if int(record["success"]):
                            assert not check.problem(result)
                    finally:
                        ACTIVE.reset(token)
        finally:
            http_profile.reset(profile)
    asyncio.run(run())


def test_unknown_write_requires_matching_readback_and_never_becomes_success():
    flow = build(20)
    check = completion_for(flow)
    details,prepare,execute,reconcile = flow.steps
    for step in (details,prepare):
        check.observe(step.tool,step.args,dict(status="ok",data=step.output))
    check.observe(execute.tool,execute.args,{"status":"unknown"})
    check.observe(reconcile.tool,{"plan_id":"wrong"},{"status":"ok","data":reconcile.output})
    assert check.problem(answer(flow))
    check.observe(reconcile.tool,reconcile.args,{"status":"partial","data":reconcile.output})
    assert check.problem(answer(flow)) is None
    assert check.problem({**answer(flow),"decision":"report"})


def test_terminal_wrong_answer_is_revised_without_tools():
    async def run():
        box = await Sandbox().setup()
        flow = build(18)
        step = flow.steps[0]
        bad = dump({**answer(flow),"decision":"report"})
        replies = iter([response(DISCOVER,{"tool_name":step.tool}),response(step.tool,step.args),
                        {"content":bad},{"content":dump(answer(flow))}])
        windows = []
        async def chat(messages,tools):
            windows.append(tools)
            return next(replies),1
        row = await play(box,flow,chat,check=True)
        assert row["success"] and row["rejected"] == [bad]
        assert windows[-2:] == [[],[]] and len(row["calls"]) == 1
    asyncio.run(run())
