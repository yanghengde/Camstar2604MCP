"""MCP-13. Replay all dialogues with a local tool server, no LLM or MES."""
import asyncio
import csv
import json
from collections import Counter

import pytest

from core.mcp_adaptive import candidates
from core.mcp_directory import http_profile
from core.mcp_language import (LanguageWindow, clarification_hint, identifier_cues,
                               language_candidates, search_text)
from core.tool_catalog import TOOL_POLICIES
from scripts.evaluate_mcp_external import ACTIVE, DISCOVER, Sandbox, dump
from scripts.evaluate_mcp_language import (Dialogue, MAX_ROUNDS, ROOT, asks_for, dataset,
                                           partition, play)
from scripts.mcp13_variants import distinct
from scripts.report_mcp_language import REPORT, load_run
from tests.test_mcp_directory import server
from tests.test_mcp_results import invoke


def test_frozen_partitions_and_rewordings():
    data = list(dataset())
    assert len(data)==len({t.text for _,_,t in data})==70
    assert Counter(s for _,s,t in data)=={"dev":35,"blind":35}
    counts = Counter((s,t.group) for _,s,t in data)
    assert len(counts)==14 and set(counts.values())=={5}
    with (ROOT/"10-selection-scenarios.csv").open(encoding="utf-8-sig") as f:
        old = {r["query"] for r in csv.DictReader(f)}
    for _,_,t in data:
        assert t.text not in old
        assert bool(t.reply)==bool(t.topics)
        assert all(TOOL_POLICIES[n].effect=="read" and n not in t.text for n,_ in t.steps)
    for (i,t),(j,v) in zip(partition("blind"),partition("variants"),strict=True):
        assert i==j and distinct(t,v.text) and t.steps==v.steps
        assert t.reply==v.reply and t.topics==v.topics


def test_discovery_aliases_and_no_new_writes(server):
    assert identifier_cues("EQP PR-0005 的 WIP")=="保留原文标识 PR-0005"
    assert "工单" in search_text("MO AB-22")
    assert "MO-019" in search_text("MO-019")
    assert "设备" in search_text("设各")
    for query in ("不要创建工单","只预览，不执行拆批","列出机抬，禁止修改","容气编号"):
        allowed = set(candidates(TOOL_POLICIES,query,include_writes=True))
        ranked = language_candidates(TOOL_POLICIES,query,include_writes=True)
        assert all(n in allowed or TOOL_POLICIES[n].effect=="read" for n in ranked)
    assert language_candidates({"get_container_history"},"设备运行状态",group="resource")==[]
    with server("compact") as client:
        def discover(**kwargs):
            return invoke(client,DISCOVER,**kwargs)["structuredContent"]["mcp"]["data"]
        response = discover(query="机台 W-09 趴窝了吗",adaptive=True)
        assert response["tools"][0]["name"]=="get_resource_operational_state"
        assert all(t["effect"]=="read" for t in response["tools"])
        assert "clarification_hint" in discover(query="抽样批的事务历史",adaptive=True)
        assert "clarification_hint" not in discover(query="抽样批的事务历史")
    assert http_profile.get() is None


def test_questions_and_terminal_behavior():
    task = dict(partition("blind"))[57]
    assert not asks_for(task,"请再给一些信息")
    assert asks_for(task,"能提供所属组织名称吗？")
    assert clarification_hint(task.text)
    assert not clarification_hint(task.text+" 所属组织为 ABC")
    assert not clarification_hint("查设备 EQ-17 的运行状态")
    for text,multi in (("看设备 EQ-17 的运行状态",False),("先查机台历史，然后查设备吞吐",True)):
        window = LanguageWindow(TOOL_POLICIES,text)
        window.consume("get_resource_history",{},dict(status="partial",complete=False,data={}))
        assert not window.suggest_answer
        window.consume("get_resource_history",{},dict(status="ok",complete=True,data={}))
        assert window.suggest_answer != multi
    session = Dialogue(task)
    assert not session.grade({"receipts":[]})["success"]
    assert session.ask("所属组织名称？")==task.reply
    assert session.ask("所属组织名称？") is None


def test_multi_step_and_clarification_without_live_api():
    async def run():
        box = await Sandbox().setup()
        task = dict(partition("blind"))[57]
        async def premature(messages,tools):
            return {"tool_calls":[{"id":"bad","function":{"name":task.steps[0][0],"arguments":"{}"}}]},1
        result = await play(box,task,premature,True,True)
        assert result["premature"] and not result["success"] and not result["completed"]
        async def chat(messages,tools):
            if len(messages)==2:
                assert not tools and task.reply not in dump(messages)
                return {"content":dump({"ask":"请提供组织名称"})},1
            if messages[-1]["role"]=="user":
                assert messages[-1]["content"]==task.reply
                name,args = task.steps[0]
                assert name in [item["function"]["name"] for item in tools]
                return {"tool_calls":[{"id":"ok","function":{"name":name,"arguments":dump(args)}}]},1
            receipt = json.loads(messages[-1]["content"])["data"]["receipt"]
            return {"content":dump({"receipts":[receipt]})},1
        row = await play(box,task,chat,True,True)
        assert row["success"] and row["tokens"]==3 and row["clarified"]
        assert http_profile.get() is None and ACTIVE.get(None) is None
    asyncio.run(run())


def test_replay_model_attempts():
    with (ROOT/REPORT).open(encoding="utf-8-sig",newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows)==280
    assert Counter(r["stage"] for r in rows)==dict.fromkeys(
        ("base","first","second","final","blind_base","blind","rewrite","reviewed"),35)
    tasks = {s:dict(partition(s)) for s in ("dev","blind","variants")}
    async def run():
        box = await Sandbox().setup()
        profile = http_profile.set("compact")
        try:
            for r in rows:
                task = tasks[r["split"]][int(r["id"])]
                trial = Dialogue(task)
                token = ACTIVE.set(trial)
                try:
                    windows = json.loads(r["windows"])
                    assert len(windows)==int(r["rounds"])<=MAX_ROUNDS
                    assert all(len(w)<=4 and all(n in box.tools and TOOL_POLICIES[n].effect=="read" for n in w)
                               for w in windows)
                    for question in json.loads(r["questions"]):
                        trial.ask(question)
                    for attempt in json.loads(r["calls"]):
                        n = attempt["name"]
                        call = dict(name=n,args=attempt["args"],args_ok=False,status="invalid")
                        trial.calls.append(call)
                        if task.reply and not trial.clarified:
                            trial.premature=True
                        elif n!=DISCOVER and any(n in w for w in windows) and (
                                attempt["status"]!="invalid" or attempt["args_ok"]):
                            await box.dispatch(trial,call,[n])
                        assert call==attempt,(r["stage"],r["id"],call)
                    grade = trial.grade(json.loads(r["answer"]))
                    for k in ("success","arguments","selected","clarified","premature","completed"):
                        assert int(r[k])==grade[k],(r["stage"],r["id"],k)
                    assert bool(int(r["reviewed"]))==(r["stage"]=="reviewed")
                finally:
                    ACTIVE.reset(token)
        finally:
            http_profile.reset(profile)
    asyncio.run(run())


def test_incomplete_report_rejected(tmp_path):
    path = tmp_path/"truncated.jsonl"
    path.write_text('{"id":1}\n')
    with pytest.raises(ValueError,match="partition"):
        load_run(path,"blind",True,"sample")
