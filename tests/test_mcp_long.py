"""MCP-15 offline read-only acceptance."""
import asyncio
import hashlib
import json

import pytest

from core.mcp_directory import SHOPFLOOR, SHOPFLOOR_INSTRUCTIONS, http_profile
from scripts.evaluate_mcp_external import ACTIVE
from scripts.evaluate_mcp_long import DEV, ROOT, Echo, grade, setup
from scripts.report_mcp_long import summary


def suite():
    raw = (ROOT/"33-long-blind.json").read_text(encoding="utf8")
    assert hashlib.sha256(raw.encode()).hexdigest() == "936bba618e63245db0bbcbf90344a4b76f393aef1fd5e6add087e5a3fcd30df6"
    cases = json.loads(raw)
    assert [len(c) for c in cases] == [10,20,30]
    assert not {t[0] for t in DEV}.intersection(t[0] for case in cases for t in case)
    return cases


def test_initialize_retains_guards():
    from scripts.evaluate_mcp_long import BASE
    assert SHOPFLOOR_INSTRUCTIONS.startswith(BASE)
    assert "历史记录不授权写入" in SHOPFLOOR_INSTRUCTIONS


def test_inherited_limit_and_object_must_match():
    case = ["", "get_resource_history", {"resource_name":"R-1"}]
    call = dict(name=case[1],args={"resource_name":"R-1","limit":5},status="ok")
    row = dict(calls=[call],receipt="a",answer={"receipt":"a"})
    props = {"limit":{"default":20}}
    assert not grade(case,row,props)
    call["args"]["limit"] = 20
    assert grade(case,row,props)
    call["args"]["resource_name"] = "R-2"
    assert not grade(case,row,props)
    assert not grade(["","ask","机台"],dict(row,answer={"ask":"机台？"}),{})


def test_replay_paired_runs():
    scripts = suite()
    records = [json.loads(line) for line in (ROOT/"34-long-results.jsonl").read_text(
        encoding="utf8").splitlines()]
    async def run():
        box = await setup()
        profile = http_profile.set("shopfloor")
        try:
            for stage in ("base","blind","post"):
                rows = [r for r in records if r["stage"]==stage]
                assert [r["id"] for r in rows]==list(range(1,7))
                with pytest.raises(ValueError):
                    summary(rows[:-1],scripts)
                summary(rows,scripts)
                for record in rows:
                    case = scripts[(record["id"]-1)%3]
                    for i,(task,row) in enumerate(zip(case,record["turns"],strict=True),1):
                        name = task[1]
                        props = box.tools[name].parameters["properties"] if name!="ask" else {}
                        assert grade(task,row,props)==row["success"]
                        trial = Echo(i)
                        token = ACTIVE.set(trial)
                        try:
                            for call in row["calls"]:
                                if call["status"]=="invalid":
                                    continue
                                attempt = dict(name=call["name"],args=call["args"],status="invalid",args_ok=False)
                                await box.dispatch(trial,attempt,SHOPFLOOR)
                                attempt.pop("args_ok")
                                assert attempt == call
                            assert trial.receipt == row["receipt"]
                        finally:
                            ACTIVE.reset(token)
        finally:
            http_profile.reset(profile)
    asyncio.run(run())


def test_pagination_alias_and_expired_receipt():
    task = ["","get_container_history",{"container_name":"CZ","limit":7}]
    args = {"container_name":"CZ","limit":7,"offset":0,"start_row":1}
    row = dict(calls=[dict(name=task[1],args=args,status="ok")],receipt="fresh",answer={"receipt":"old"})
    props = {"start_row":{"default":1}}
    assert not grade(task,row,props)
    row["answer"]["receipt"] = "fresh"
    assert grade(task,row,props)
    args["offset"] = 1
    assert not grade(task,row,props)


def test_no_dynamic_host_or_answer_leakage():
    from scripts.evaluate_mcp_long import play

    async def run():
        box = await setup()
        seen = []

        async def chat(messages, tools):
            assert tools is box.catalog
            assert {t["function"]["name"] for t in tools} == SHOPFLOOR
            seen.append([m["content"] for m in messages if m["role"]=="user"])
            return dict(role="assistant",content='{"ask":"设备名？"}'), 10

        tasks = suite()[0]
        result = await play(box,tasks,chat,True,False)
        assert not result["success"] and result["tokens"]==100
        for i,history in enumerate(seen,1):
            assert history == [task[0] for task in tasks[:i]]
    asyncio.run(run())
