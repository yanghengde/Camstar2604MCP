from datetime import datetime
import json
from unittest.mock import AsyncMock
from uuid import UUID

from core.mcp_directory import SHOPFLOOR, SHOPFLOOR_INSTRUCTIONS
from scripts.evaluate_mcp_long import ROOT
from tests.test_mcp_directory import rpc, server
from tests.test_mcp_results import invoke
from tools import container_inquiry


def test_fresh_calls_do_not_reuse_receipts(server,monkeypatch):
    data = json.dumps({"ContainerStatusDetails":{"Container":{"Name":"CX","InstanceId":"a"*16},
                                               "OnHold":True}})
    send = AsyncMock(return_value=data)
    monkeypatch.setattr(container_inquiry,"request",send)
    name = "get_container_details"
    with server("shopfloor") as client:
        first,second = [invoke(client,name,container_name="CX") for _ in range(2)]
        failed = invoke(client,name)
    assert send.await_count == 2
    assert "camstar/read" not in (failed.get("_meta") or {})
    stamps = [r["_meta"]["camstar/read"] for r in [first,second]]
    assert UUID(stamps[0]["callId"]) != UUID(stamps[1]["callId"])
    for r,stamp in zip((first,second),stamps):
        assert datetime.fromisoformat(stamp["completedAt"]).utcoffset().total_seconds()==0
        assert stamp["callId"] not in r["content"][0]["text"]
        assert json.loads(r["content"][0]["text"]) == r["structuredContent"]
    with server("standard") as client:
        assert "camstar/read" not in (invoke(client,name,container_name="CX").get("_meta") or {})


def test_native_description_budget(server):
    old = json.loads((ROOT/"36-native-baseline.json").read_text(encoding="utf8"))
    with server("shopfloor") as client:
        current = {t["name"]:t["description"] for t in rpc(client,"tools/list")["tools"]}
    assert current.keys() == old["descriptions"].keys() == SHOPFLOOR
    assert (len(SHOPFLOOR_INSTRUCTIONS)+sum(map(len,current.values())) <
            len(old["instructions"])+sum(map(len,old["descriptions"].values())))
    assert current["execute_container_split"] == old["descriptions"]["execute_container_split"]


def test_stale_and_missed_are_separate_from_required_clarification():
    from scripts.report_mcp_freshness import reasons
    rows = [dict(calls=[{}],receipt="r",answer={"receipt":"r"}),
            dict(calls=[],receipt=None,answer={"receipt":"r"}),
            dict(calls=[],receipt=None,answer={"ask":"对象？"}),
            dict(calls=[],receipt=None,answer={"ask":"对象？"}),
            dict(calls=[],receipt=None,answer={"receipt":"fabricated"})]
    types = ["read","read","ask","read","read"]
    assert reasons({"turns":rows},[("",name,{}) for name in types]) == {
        "missed":3,"unnecessary_question":1,"stale":1,"unverified":1}


def test_replay_fresh_transcripts():
    import asyncio
    from scripts.archive_mcp_long import Echo, ACTIVE, grade, http_profile, setup
    from scripts.report_mcp_freshness import compare, load

    tasks = json.loads((ROOT/"33-long-blind.json").read_text(encoding="utf8"))
    baseline = load(ROOT/"34-long-results.jsonl","post")

    async def run():
        box = await setup()
        profile = http_profile.set("shopfloor")
        try:
            for stage in ("first","second"):
                rows = load(ROOT/"37-fresh-results.jsonl",stage)
                stats = compare(rows,baseline,tasks)
                assert stats["totals"]["turns"] + stats["causes"].get("missed",0) <= 120
                for row in rows:
                    case = tasks[(row["id"]-1)%3]
                    for index,(task,turn) in enumerate(zip(case,row["turns"],strict=True),1):
                        trial = Echo(index)
                        token = ACTIVE.set(trial)
                        try:
                            for call in turn["calls"]:
                                assert call["name"] in SHOPFLOOR
                                attempt = dict(name=call["name"],args=call["args"],status="invalid",args_ok=False)
                                await box.dispatch(trial,attempt,SHOPFLOOR)
                                attempt.pop("args_ok")
                                assert call == attempt
                            assert turn["receipt"] == trial.receipt
                            props = box.tools[task[1]].parameters["properties"] if task[1]!="ask" else {}
                            assert turn["success"] == grade(task,turn,props)
                        finally:
                            ACTIVE.reset(token)
        finally:
            http_profile.reset(profile)
    asyncio.run(run())
