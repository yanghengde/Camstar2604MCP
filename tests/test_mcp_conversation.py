"""Offline continuity and recorded DeepSeek decision checks."""
import asyncio
from collections import Counter
import json

from core.mcp_conversation import Conversation
from core.mcp_directory import http_profile
from core.tool_catalog import TOOL_POLICIES
from scripts.evaluate_mcp_external import ACTIVE, Sandbox
from scripts.evaluate_mcp_language import Dialogue, ROOT, asks_for
from scripts.mcp14_cases import cases


def test_scope_isolation_and_bound():
    name = "get_container_history"
    state = Conversation([name])
    for i in range(6):
        state.observe(str(i), [
            dict(name=name, status="ok", args=dict(container_name="BOX", raw="secret")),
            dict(name=name, status="error", args=dict(container_name="failed")),
            dict(name="get_mfgorder_tasks", status="ok", args=dict(mfgorder_name="forbidden")),
        ], {"receipts": ["private"]})
    assert not Conversation().history()
    summary = state.history()[0]["content"]
    assert all(value not in summary for value in ("secret", "failed", "forbidden", "private"))
    assert summary.count("BOX") == 4
    assert state.prepare("这张工单的任务")[0].visible() == [name]


def test_pending_question_and_follow_up():
    state = Conversation()
    state.observe("查质量事件关闭条件", [], {"ask":"请提供事件名及组织"})
    window, prompt = state.prepare("事件名是 Q-33")
    assert window.hint and "组织" in prompt
    state.observe("事件名是 Q-33", [], {"ask":"所属组织？"})
    window, _ = state.prepare("组织是 ORG-9")
    assert not window.hint
    assert "get_quality_event_closure_context" in window.visible()
    state.observe("组织是 ORG-9", [dict(name="get_quality_event_closure_context",status="ok",
                  args=dict(event_name="Q-33",organization_name="ORG-9"))], {})
    assert "get_quality_event_closure_context" in state.prepare("换到 ORG-8")[0].visible()


def test_all_dialogues_replay():
    suite = cases()
    assert len(suite) == 12 and len(set(c[0] for c in suite)) == 6
    assert set(Counter(c[0] for c in suite).values()) == {2}
    records = [json.loads(line) for line in (ROOT/"31-conversation-results.jsonl").read_text(
        encoding="utf8").splitlines()]
    assert len(records) == len({(r["stage"],r["id"]) for r in records}) == 72

    async def run():
        box = await Sandbox().setup()
        profile = http_profile.set("compact")
        try:
            for record in records:
                group, *tasks = suite[record["id"]-1]
                assert record["group"] == group
                assert record["tokens"] == sum(t["tokens"] for t in record["turns"])
                assert record["success"] == all(t["success"] for t in record["turns"])
                for task, row in zip(tasks, record["turns"], strict=True):
                    assert row["tokens"] > 0
                    assert all(TOOL_POLICIES[n].effect == "read" for w in row["windows"] for n in w)
                    if task.topics:
                        qs = row["questions"]
                        ok = not row["calls"] and len(qs)==1 and asks_for(task,qs[0])
                        assert row["success"] == ok
                        continue
                    trial = Dialogue(task)
                    token = ACTIVE.set(trial)
                    try:
                        for call in row["calls"]:
                            name = call["name"]
                            attempt = dict(name=name,args=call["args"],status="invalid",args_ok=False)
                            trial.calls.append(attempt)
                            if call["status"] != "invalid":
                                assert any(name in w for w in row["windows"])
                                await box.dispatch(trial,attempt,[name])
                            assert call == attempt
                        for question in row["questions"]:
                            trial.ask(question)
                        ok = trial.grade(row["answer"])["success"] and len(trial.calls)==1
                        assert row["success"] == ok
                    finally:
                        ACTIVE.reset(token)
        finally:
            http_profile.reset(profile)
    asyncio.run(run())

def test_new_ambiguous_id_does_not_inherit_type():
    state = Conversation()
    state.observe("查设备 E-07 历史", [dict(name="get_resource_history",status="ok",
                  args=dict(resource_name="E-07"))], {})
    assert state.prepare("查一下 Z-42")[0].hint
    assert not state.prepare("它的运行状态呢")[0].hint
    assert "回执" not in state.prepare("它的运行状态呢")[1]

def test_model_cannot_skip_clarification_or_reuse_receipts():
    from scripts.evaluate_mcp_conversation import conversation

    async def run():
        box = await Sandbox().setup()
        task = cases()[-1]
        messages_seen = []

        async def chat(messages, tools):
            messages_seen.append(messages[-1]["content"])
            return {"role":"assistant", "content":'{"receipts":["old"]}'}, 10

        result = await conversation(box, task, chat, True)
        assert not result["success"] and not any(t["success"] for t in result["turns"])
        assert result["tokens"] == 30
        assert messages_seen == [turn.text for turn in task[1:]]
    asyncio.run(run())
