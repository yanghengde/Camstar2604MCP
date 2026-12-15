"""Tests for Good/Bad response feedback lifecycle, learning integration, and API routes."""

import json

from fastapi import FastAPI
from fastapi.testclient import TestClient

from agent import experience, learning, memory
from core import response_feedback as rf
from web import routes


def _use_isolated_db(monkeypatch, tmp_path):
    db_path = tmp_path / "exp_feedback.sqlite3"
    monkeypatch.setattr(experience, "EXPERIENCE_DB", str(db_path))
    experience._INITIALIZED.clear()
    return db_path


def _sample_messages():
    return [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "010-CELL-INSP这个工步经历过多少container的执行"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{
                "id": "call_1",
                "type": "function",
                "function": {
                    "name": "run_camstar_read_template",
                    "arguments": json.dumps({"template": "step_execution_history", "parameters": {"step_name": "010-CELL-INSP"}}),
                },
            }],
        },
        {
            "role": "tool",
            "tool_call_id": "call_1",
            "name": "run_camstar_read_template",
            "content": json.dumps({"complete": True, "summary": {"distinct_containers": 80}}),
        },
        {
            "role": "assistant",
            "content": "010-CELL-INSP 共经历 80 个容器、101 次执行。",
        },
    ]


def test_save_update_delete_feedback_and_learning_sync(monkeypatch, tmp_path):
    _use_isolated_db(monkeypatch, tmp_path)
    msgs = _sample_messages()

    bad = rf.save_feedback(
        username="CamstarAdmin",
        session_id="sess-a",
        message_index=4,
        rating="bad",
        reason_tags=["wrong_tool", "incomplete", "invalid_tag"],
        comment="漏了事务明细 token=secret123",
        messages=msgs,
    )
    assert bad["rating"] == "bad"
    assert bad["reason_tags"] == ["wrong_tool", "incomplete"]
    assert "secret123" not in bad["comment"]

    # Bad response automatically lands in learning_feedback as pending
    with learning.db() as conn:
        lf = conn.execute("SELECT state, correction FROM learning_feedback").fetchall()
    assert len(lf) == 1 and lf[0]["state"] == "pending"
    assert "工具选错/漏查" in lf[0]["correction"]

    # Switching to good updates record and withdraws pending learning_feedback
    good = rf.save_feedback(
        username="CamstarAdmin",
        session_id="sess-a",
        message_index=4,
        rating="good",
        messages=msgs,
    )
    assert good["id"] == bad["id"]
    assert good["rating"] == "good"
    with learning.db() as conn:
        lf2 = conn.execute("SELECT state FROM learning_feedback").fetchone()
    assert lf2["state"] == "withdrawn"

    session_fb = rf.list_session_feedback("CamstarAdmin", "sess-a")
    assert session_fb["4"]["rating"] == "good"

    # Summary & golden export
    summary = rf.feedback_summary()
    assert summary["counts"] == {"total": 1, "good": 1, "bad": 0, "good_rate": 100.0}
    assert summary["by_tool"][0]["tool"] == "run_camstar_read_template"
    golden = rf.export_golden_cases()
    assert golden["count"] == 1
    assert golden["cases"][0]["expected_tools"] == ["run_camstar_read_template"]

    # Delete removes feedback
    assert rf.delete_feedback(username="CamstarAdmin", session_id="sess-a", message_index=4) is True
    assert rf.list_session_feedback("CamstarAdmin", "sess-a") == {}


def test_repeated_bad_feedback_flags_active_knowledge_stale_and_promote_creates_candidate(monkeypatch, tmp_path):
    _use_isolated_db(monkeypatch, tmp_path)
    kid = learning.propose_knowledge(
        content="工单开工日期口径测试规则",
        evidence="live verified",
        topics=["order_dates"],
        tool_name="run_camstar_read_template",
    )
    learning.review_knowledge(kid, action="activate", evidence="approved")

    msgs = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "这批工单的开工日期是多少"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{"id": "c1", "function": {"name": "run_camstar_read_template", "arguments": "{}"}}],
        },
        {"role": "tool", "tool_call_id": "c1", "name": "run_camstar_read_template", "content": '{"complete":true}'},
        {"role": "assistant", "content": "开工日期如下"},
    ]

    last = None
    for idx in range(rf.STALE_BAD_THRESHOLD):
        last = rf.save_feedback(
            username="CamstarAdmin",
            session_id=f"sess-{idx}",
            message_index=4,
            rating="bad",
            reason_tags=["wrong_data"],
            comment="口径不一致",
            messages=msgs,
        )

    assert kid in last["stale_knowledge_flagged"]
    all_k = {row["id"]: row["state"] for row in learning.list_knowledge()}
    assert all_k[kid] == "stale"

    promoted = rf.promote_to_knowledge(last["id"])
    assert promoted["state"] == "candidate"
    assert promoted["knowledge_id"] != kid
    all_k2 = {row["id"]: row["state"] for row in learning.list_knowledge()}
    assert all_k2[promoted["knowledge_id"]] == "candidate"


def test_feedback_http_routes_and_history_payload(monkeypatch, tmp_path):
    _use_isolated_db(monkeypatch, tmp_path)
    msgs = _sample_messages()
    fake_memories = {
        routes.CAMSTAR_USERNAME: {
            "active_session": "sess-ui",
            "sessions": {
                "sess-ui": {"id": "sess-ui", "title": "测试", "messages": msgs, "updated_at": 1700000000}
            },
        }
    }
    monkeypatch.setattr(routes, "user_memories", fake_memories)
    monkeypatch.setattr(routes, "get_user_messages", lambda u, s=None: msgs)
    monkeypatch.setattr(routes, "set_active_session", lambda u, s: None)
    monkeypatch.setattr(routes, "get_active_session", lambda u: "sess-ui")
    monkeypatch.setattr(routes.RUNS, "latest", lambda u, s: None)

    app = FastAPI()
    app.include_router(routes.router)
    client = TestClient(app)

    # Post with message_index=-1 resolves automatically to index 4
    r = client.post("/api/chat/feedback", json={
        "username": routes.CAMSTAR_USERNAME,
        "session_id": "sess-ui",
        "message_index": -1,
        "rating": "bad",
        "reason_tags": ["incomplete"],
        "comment": "缺少子表说明",
        "question": "010-CELL-INSP这个工步经历过多少container的执行",
        "answer": "010-CELL-INSP 共经历 80 个容器、101 次执行。",
    })
    assert r.status_code == 200
    body = r.json()
    assert body["message_index"] == 4
    assert body["rating"] == "bad"

    hist = client.get(f"/history/{routes.CAMSTAR_USERNAME}?session_id=sess-ui&presentation=true")
    assert hist.status_code == 200
    hdata = hist.json()
    assert hdata["messages"][4]["index"] == 4
    assert hdata["feedback"]["4"]["rating"] == "bad"

    summ = client.get("/api/feedback/summary")
    assert summ.status_code == 200
    assert summ.json()["counts"]["bad"] == 1

    prom = client.post(f"/api/feedback/{body['id']}/promote", json={})
    assert prom.status_code == 200
    assert prom.json()["state"] == "candidate"

    # Switch to good & export golden JSON
    r2 = client.post("/api/chat/feedback", json={
        "username": routes.CAMSTAR_USERNAME,
        "session_id": "sess-ui",
        "message_index": 4,
        "rating": "good",
    })
    assert r2.status_code == 200
    exp = client.get("/api/feedback/export-golden")
    assert exp.status_code == 200
    assert exp.json()["count"] == 1

    rem = client.delete(f"/api/chat/feedback?username={routes.CAMSTAR_USERNAME}&session_id=sess-ui&message_index=4")
    assert rem.status_code == 200 and rem.json()["removed"] is True
