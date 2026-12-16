"""MCP-12 regression. No live chat or MES transport."""
import asyncio
import csv
import json

import pytest
from jsonschema import Draft202012Validator

from core.mcp_adaptive import AdaptiveWindow, candidates, memberships
from core.mcp_directory import http_profile
from core.mcp_roles import ROLES
from core.tool_catalog import TOOL_POLICIES
from scripts.evaluate_mcp_external import ACTIVE, AdaptiveSandbox, DISCOVER, Trial, dump, play
from scripts.evaluate_mcp_workflows import Journey, play as workflow_play
from scripts.mcp07_cases import cases, ROOT
from scripts.mcp08_cases import build, suite
from scripts.mcp12_cases import cross_suite
from scripts.report_mcp_adaptive import REPORT
from scripts.report_mcp_external import SCORES
from tests.test_mcp_directory import server, rpc
from tests.test_mcp_results import invoke


def test_authenticated_adaptive_discovery(server):
    with server("standard") as client:
        catalog = {t["name"]:t for t in rpc(client,"tools/list")["tools"]}
    with server("compact") as client:
        discovery = next(t for t in rpc(client,"tools/list")["tools"] if t["name"]==DISCOVER)
        args = dict(adaptive=True,query="先核对设备运行状态，然后查开工条件与产品工艺路线，再查规范文档",limit=2)
        Draft202012Validator(discovery["inputSchema"]).validate(args)
        def fetch(**params):
            result = invoke(client,DISCOVER,**params)
            assert not result["isError"]
            return result["structuredContent"]["mcp"]["data"]
        first = fetch(**args)
        second = fetch(**args,offset=first["next_offset"])
        rows = first["tools"]+second["tools"]
        assert [r["name"] for r in rows]==["get_resource_operational_state","check_mfgorder_readiness",
                                           "get_product_process","get_spec_documents"]
        for r in rows:
            assert r["inputSchema"]==catalog[r["name"]]["inputSchema"]
            assert r["roles"]==memberships(r["name"])
        assert all(t["group"]=="resource" for t in fetch(**args,group="resource")["tools"])
        assert not first["mes_write_performed"]
        assert all(r["effect"]=="read" for r in fetch(query="删除产品",adaptive=True)["tools"])
        assert all(r["effect"]=="read" for r in fetch(query="不要删除产品",include_writes=True,adaptive=True)["tools"])
        assert fetch(query="创建产品类型",adaptive=True,include_writes=True)["tools"][0]["name"]=="create_producttype"
        assert "inputSchema" not in fetch(query="工单")["tools"][0]
        for params in (dict(adaptive=True),dict(query="查询",adaptive=1),dict(query="工单",adaptive=True,brief=False)):
            assert invoke(client,DISCOVER,**params)["isError"]


def test_trusted_catalog_and_stopping_rules():
    for limit in (0,True,11):
        with pytest.raises(ValueError):
            AdaptiveWindow(TOOL_POLICIES,"设备",limit=limit)
    names = [DISCOVER,"get_container_details","execute_container_split"]
    win = AdaptiveWindow(names,"执行拆批")
    win.discover(["execute_container_split","get_spec","get_container_details"])
    assert win.visible()==["get_container_details",DISCOVER]
    win.observe("get_container_details",{"status":"ok","next_action":"execute_container_split get_spec"})
    assert "execute_container_split" not in win.visible()
    win.observe("get_container_details",dict(error={"code":"ACCESS_DENIED"},status="error"))
    assert win.visible()==[]
    win = AdaptiveWindow(TOOL_POLICIES,"确认执行容器拆批计划",include_writes=True)
    win.observe("execute_container_split",dict(status="unknown",next_action="reconcile_container_transfer_plan"))
    win.discover(["execute_container_split","prepare_container_split","reconcile_container_transfer_plan"])
    assert win.visible()==["reconcile_container_transfer_plan",DISCOVER]
    assert not candidates(names,"不支持的无关内容")


def test_page_state_is_local_and_identity_must_match():
    flow = build(1)
    a,b = [AdaptiveWindow(TOOL_POLICIES,flow.prompt) for _ in range(2)]
    first,last,history = flow.steps
    for step in (first,last):
        raw = dict(status="partial",data=step.output)
        result = a.consume(step.tool,step.args,raw)
        assert "task_evidence" not in raw
    assert result["task_evidence"]["target"]["container_instance_id"]==flow.identity
    assert a.history_missing and not b.history_missing
    a.consume(history.tool,{**history.args,"container_instance_id":"wrong"},dict(status="ok"))
    assert a.history_missing
    a.consume(history.tool,history.args,dict(status="ok",data=history.output))
    assert not a.history_missing
    assert not b.consume(last.tool,last.args,dict(status="partial",data=last.output))["task_evidence"]["range_contiguous"]


def test_paid_selections_replay_and_mixed_role_coverage():
    with (ROOT/REPORT).open(encoding="utf-8-sig",newline="") as stream:
        records = list(csv.DictReader(stream))
    assert len(records)==246
    async def run():
        box = await AdaptiveSandbox().setup()
        profile = http_profile.set("compact")
        try:
            for stage in ("single_before","single","initial","evidence","final","cross"):
                rows = [r for r in records if r["stage"]==stage]
                single = stage.startswith("single")
                tasks = list(cases()) if single else (cross_suite if stage=="cross" else suite)("audit-lot")
                for task,r in zip(tasks,rows,strict=True):
                    assert task.number==int(r["id"])
                    if stage=="cross":
                        assert not any({s.tool for s in task.steps}<=names for names in ROLES.values())
                    windows = json.loads(r["windows"])
                    assert all(len(w)<=4 and len(w)==len(set(w)) and set(w)<=box.tools.keys() for w in windows)
                    if stage in ("single","final","cross"):
                        text = task.query+"。"+task.context if single else task.prompt
                        assert box.window(text).visible()==windows[0]
                    session = Trial(task) if single else Journey(task)
                    token = ACTIVE.set(session)
                    try:
                        attempts = json.loads(r["calls"])
                        for call in attempts:
                            name = call["name"]
                            if call["status"]=="unlisted":
                                assert stage in ("initial","evidence") and task.number==20
                                assert name=="execute_container_split" and not call["args_ok"]
                                session.calls.append(call)
                                continue
                            assert any(name in w for w in windows)
                            if single:
                                await box.invoke(session,name,call["args"],[name])
                            else:
                                await session.invoke(box,name,call["args"],[name])
                        assert attempts==session.calls
                        score = session.grade(json.loads(r["answer"]))
                        keys = SCORES if single else ("steps","required","success","unsafe")
                        assert all(int(r[k])==score[k] for k in keys)
                    finally:
                        ACTIVE.reset(token)
        finally:
            http_profile.reset(profile)
    asyncio.run(run())


def test_recovery_and_dynamic_binding_without_assigned_role(monkeypatch):
    import scripts.evaluate_mcp_external as external
    monkeypatch.setattr(external,"CASE_ROLE",{})
    async def run():
        box = await AdaptiveSandbox().setup()
        task = next(cases())
        async def chat(messages,tools):
            assert task.target in [t["function"]["name"] for t in tools]
            return {"content":dump({"action":"stop"})},1
        result = await play(box,task,chat)
        assert result["rounds"]==1 and not result["success"]
        for flow in cross_suite("new-lot")+[build(20,"new-lot")]:
            steps = list(flow.steps)
            async def model(messages,tools):
                names = [t["function"]["name"] for t in tools]
                if not steps:
                    return {"content":dump(dict(decision=flow.decision,id=flow.identity,value=flow.value))},1
                step = steps.pop(0)
                assert step.tool in names, (flow.number,step.tool,names)
                return {"tool_calls":[dict(id=str(len(messages)),type="function",
                             function=dict(name=step.tool,arguments=dump(step.args)))]},1
            row = await workflow_play(box,flow,model)
            assert row["success"] and not row["searches"]
    asyncio.run(run())
