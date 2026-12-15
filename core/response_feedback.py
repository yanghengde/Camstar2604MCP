"""User Good/Bad response feedback store integrated with evidence-backed learning.

Feedback never auto-modifies prompts or write permissions. Bad responses feed
sanitized tool traces into the review queue and flag stale knowledge rules;
Good responses accumulate sanitized golden regression cases and tool metrics.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any

from config import MEMORY_CONTRACT_VERSION
from agent.experience import _is_failure, _now, _sanitize
from agent import learning

REASON_TAGS: dict[str, str] = {
    "wrong_tool": "工具选错/漏查",
    "wrong_data": "数据/口径不对",
    "incomplete": "信息不全/格式差",
    "slow_or_error": "报错多/太慢",
    "other": "其他问题",
}
STALE_BAD_THRESHOLD = 3


def _ensure_schema(connection) -> None:
    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS response_feedback (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL,
            session_id TEXT NOT NULL,
            message_index INTEGER NOT NULL,
            rating TEXT NOT NULL CHECK(rating IN ('good', 'bad')),
            reason_tags TEXT NOT NULL DEFAULT '[]',
            comment TEXT NOT NULL DEFAULT '',
            question TEXT NOT NULL DEFAULT '',
            answer_excerpt TEXT NOT NULL DEFAULT '',
            tool_trace TEXT NOT NULL DEFAULT '[]',
            knowledge_ids TEXT NOT NULL DEFAULT '[]',
            environment TEXT NOT NULL,
            contract_version TEXT NOT NULL,
            promoted_knowledge_id INTEGER,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(username, session_id, message_index)
        );
        CREATE INDEX IF NOT EXISTS response_feedback_session
            ON response_feedback(username, session_id, message_index);
        CREATE INDEX IF NOT EXISTS response_feedback_rating
            ON response_feedback(rating, updated_at DESC);
        """
    )


def _extract_turn_context(
    messages: list[dict[str, Any]],
    message_index: int,
    fallback_question: str = "",
    fallback_answer: str = "",
) -> tuple[str, str, list[dict[str, Any]]]:
    question = _sanitize(fallback_question or "", 1200)
    answer = _sanitize(fallback_answer or "", 2000)
    tool_trace: list[dict[str, Any]] = []

    if not isinstance(messages, list) or not (0 <= message_index < len(messages)):
        return question, answer, tool_trace

    target = messages[message_index]
    if target.get("role") == "assistant" and target.get("content"):
        answer = _sanitize(str(target.get("content") or ""), 2000)

    user_idx = -1
    for i in range(message_index - 1, -1, -1):
        if messages[i].get("role") == "user":
            user_idx = i
            question = _sanitize(str(messages[i].get("content") or ""), 1200)
            break

    start = user_idx + 1 if user_idx >= 0 else max(0, message_index - 12)
    call_args: dict[str, list[str]] = {}
    for msg in messages[start:message_index]:
        if msg.get("role") == "assistant" and msg.get("tool_calls"):
            for call in msg.get("tool_calls") or []:
                cid = call.get("id")
                fn = call.get("function") or {}
                try:
                    parsed = json.loads(fn.get("arguments") or "{}")
                    keys = sorted(parsed.keys()) if isinstance(parsed, dict) else []
                except (ValueError, TypeError):
                    keys = []
                if cid:
                    call_args[cid] = keys
        elif msg.get("role") == "tool":
            raw = str(msg.get("content") or "")
            failed = _is_failure(raw)
            tool_trace.append({
                "tool": str(msg.get("name") or "unknown")[:128],
                "arg_keys": call_args.get(msg.get("tool_call_id") or "", [])[:20],
                "failed": failed,
                "excerpt": _sanitize(raw, 400) if failed else "ok",
            })
            if len(tool_trace) >= 20:
                break

    return question, answer, tool_trace


def _fingerprint(env: str, username: str, session_id: str, message_index: int) -> str:
    raw = f"rf:{env}:{username}:{session_id}:{message_index}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _flag_stale_knowledge(connection, knowledge_ids: list[int], env: str) -> list[int]:
    """Mark active learned_knowledge stale if it receives repeated bad responses."""
    flagged: list[int] = []
    for kid in knowledge_ids:
        row = connection.execute(
            "SELECT id, state, verified_at, updated_at FROM learned_knowledge WHERE id=?",
            (kid,),
        ).fetchone()
        if not row or row["state"] != "active":
            continue
        since = row["verified_at"] or row["updated_at"] or ""
        bad_rows = connection.execute(
            "SELECT knowledge_ids FROM response_feedback WHERE rating='bad' AND environment=? AND updated_at>=?",
            (env, since),
        ).fetchall()
        hits = 0
        for bad in bad_rows:
            try:
                if kid in json.loads(bad["knowledge_ids"]):
                    hits += 1
            except (ValueError, TypeError):
                continue
        if hits >= STALE_BAD_THRESHOLD:
            learning._change(
                connection,
                kid,
                "stale",
                f"关联回答累计收到 {hits} 次不满意反馈，自动转为待复核。",
            )
            flagged.append(kid)
    return flagged


def save_feedback(
    *,
    username: str,
    session_id: str,
    message_index: int,
    rating: str,
    reason_tags: list[str] | None = None,
    comment: str = "",
    messages: list[dict[str, Any]] | None = None,
    fallback_question: str = "",
    fallback_answer: str = "",
) -> dict[str, Any]:
    if rating not in ("good", "bad"):
        raise ValueError("rating 须为 good 或 bad。")
    if type(message_index) is not int or message_index < 0:
        raise ValueError("message_index 须为非负整数。")
    tags = []
    for tag in (reason_tags or []):
        if tag in REASON_TAGS and tag not in tags:
            tags.append(tag)
    clean_comment = _sanitize(comment or "", 600).strip()
    question, answer, tool_trace = _extract_turn_context(
        messages or [], message_index, fallback_question, fallback_answer
    )
    tool_names = [t["tool"] for t in tool_trace]
    matched_knowledge = []
    if question or tool_names:
        try:
            matched_knowledge = [r["id"] for r in learning.retrieve(question, tool_names, owner=username)]
        except Exception:
            matched_knowledge = []

    env = learning.environment()
    now = _now()
    fp = _fingerprint(env, username, session_id, message_index)
    stale_flagged: list[int] = []

    with learning.db() as conn:
        _ensure_schema(conn)
        existing = conn.execute(
            "SELECT id, created_at FROM response_feedback WHERE username=? AND session_id=? AND message_index=?",
            (username, session_id, message_index),
        ).fetchone()
        if existing:
            conn.execute(
                """UPDATE response_feedback
                   SET rating=?, reason_tags=?, comment=?, question=?, answer_excerpt=?,
                       tool_trace=?, knowledge_ids=?, environment=?, contract_version=?, updated_at=?
                   WHERE id=?""",
                (
                    rating, json.dumps(tags, ensure_ascii=False), clean_comment,
                    question, answer, json.dumps(tool_trace, ensure_ascii=False),
                    json.dumps(matched_knowledge), env, MEMORY_CONTRACT_VERSION, now,
                    existing["id"],
                ),
            )
            fid = existing["id"]
            created_at = existing["created_at"]
        else:
            cur = conn.execute(
                """INSERT INTO response_feedback
                   (username, session_id, message_index, rating, reason_tags, comment,
                    question, answer_excerpt, tool_trace, knowledge_ids, environment,
                    contract_version, created_at, updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    username, session_id, message_index, rating,
                    json.dumps(tags, ensure_ascii=False), clean_comment,
                    question, answer, json.dumps(tool_trace, ensure_ascii=False),
                    json.dumps(matched_knowledge), env, MEMORY_CONTRACT_VERSION, now, now,
                ),
            )
            fid = cur.lastrowid
            created_at = now

        if rating == "bad":
            tag_labels = [REASON_TAGS[t] for t in tags]
            correction_text = "；".join(p for p in ["、".join(tag_labels), clean_comment] if p) or "用户标记为不满意"
            conn.execute(
                """INSERT INTO learning_feedback
                   (environment, owner, session_id, fingerprint, question, answer, correction,
                    tool_evidence, knowledge_ids, created_at, state)
                   VALUES (?,?,?,?,?,?,?,?,?,?,'pending')
                   ON CONFLICT(fingerprint) DO UPDATE SET
                    correction=excluded.correction,
                    tool_evidence=excluded.tool_evidence,
                    knowledge_ids=excluded.knowledge_ids,
                    state='pending'""",
                (
                    env, username, session_id, fp, question, answer, correction_text,
                    json.dumps(tool_trace, ensure_ascii=False),
                    json.dumps(matched_knowledge), now,
                ),
            )
            stale_flagged = _flag_stale_knowledge(conn, matched_knowledge, env)
        else:
            conn.execute(
                "UPDATE learning_feedback SET state='withdrawn' WHERE fingerprint=?",
                (fp,),
            )

    return {
        "id": fid,
        "message_index": message_index,
        "rating": rating,
        "reason_tags": tags,
        "comment": clean_comment,
        "created_at": created_at,
        "updated_at": now,
        "stale_knowledge_flagged": stale_flagged,
    }


def delete_feedback(*, username: str, session_id: str, message_index: int) -> bool:
    if type(message_index) is not int or message_index < 0:
        raise ValueError("message_index 须为非负整数。")
    env = learning.environment()
    fp = _fingerprint(env, username, session_id, message_index)
    with learning.db() as conn:
        _ensure_schema(conn)
        cur = conn.execute(
            "DELETE FROM response_feedback WHERE username=? AND session_id=? AND message_index=?",
            (username, session_id, message_index),
        )
        conn.execute("UPDATE learning_feedback SET state='withdrawn' WHERE fingerprint=?", (fp,))
        return cur.rowcount > 0


def list_session_feedback(username: str, session_id: str) -> dict[str, dict[str, Any]]:
    with learning.db() as conn:
        _ensure_schema(conn)
        rows = conn.execute(
            "SELECT id, message_index, rating, reason_tags, comment, updated_at "
            "FROM response_feedback WHERE username=? AND session_id=?",
            (username, session_id),
        ).fetchall()
    result: dict[str, dict[str, Any]] = {}
    for r in rows:
        result[str(r["message_index"])] = {
            "id": r["id"],
            "rating": r["rating"],
            "reason_tags": json.loads(r["reason_tags"] or "[]"),
            "comment": r["comment"] or "",
            "updated_at": r["updated_at"],
        }
    return result


def feedback_summary(limit: int = 50) -> dict[str, Any]:
    limit = max(1, min(200, int(limit)))
    with learning.db() as conn:
        _ensure_schema(conn)
        rows = conn.execute(
            "SELECT * FROM response_feedback ORDER BY updated_at DESC, id DESC"
        ).fetchall()

    good = sum(1 for r in rows if r["rating"] == "good")
    bad = sum(1 for r in rows if r["rating"] == "bad")
    total = len(rows)
    reason_counts = {k: 0 for k in REASON_TAGS}
    tool_stats: dict[str, dict[str, int]] = {}

    for r in rows:
        is_good = r["rating"] == "good"
        if not is_good:
            for tag in json.loads(r["reason_tags"] or "[]"):
                if tag in reason_counts:
                    reason_counts[tag] += 1
        seen_tools = set()
        for step in json.loads(r["tool_trace"] or "[]"):
            name = step.get("tool")
            if not name or name in seen_tools:
                continue
            seen_tools.add(name)
            entry = tool_stats.setdefault(name, {"good": 0, "bad": 0})
            entry["good" if is_good else "bad"] += 1

    by_reason = [
        {"tag": k, "label": REASON_TAGS[k], "count": reason_counts[k]}
        for k in REASON_TAGS
    ]
    by_tool = [
        {
            "tool": name,
            "good": s["good"],
            "bad": s["bad"],
            "total": s["good"] + s["bad"],
            "good_rate": round(s["good"] * 100.0 / (s["good"] + s["bad"]), 1),
        }
        for name, s in sorted(tool_stats.items(), key=lambda item: (-item[1]["bad"], -(item[1]["good"] + item[1]["bad"]), item[0]))
    ]
    recent = [
        {
            "id": r["id"],
            "username": r["username"],
            "session_id": r["session_id"],
            "message_index": r["message_index"],
            "rating": r["rating"],
            "reason_tags": json.loads(r["reason_tags"] or "[]"),
            "reason_labels": [REASON_TAGS.get(t, t) for t in json.loads(r["reason_tags"] or "[]")],
            "comment": r["comment"] or "",
            "question": r["question"] or "",
            "answer_excerpt": r["answer_excerpt"] or "",
            "tool_trace": json.loads(r["tool_trace"] or "[]"),
            "promoted_knowledge_id": r["promoted_knowledge_id"],
            "created_at": r["created_at"],
            "updated_at": r["updated_at"],
        }
        for r in rows[:limit]
    ]
    return {
        "counts": {
            "total": total,
            "good": good,
            "bad": bad,
            "good_rate": round(good * 100.0 / total, 1) if total else None,
        },
        "reason_definitions": REASON_TAGS,
        "by_reason": by_reason,
        "by_tool": by_tool[:30],
        "recent": recent,
    }


def promote_to_knowledge(
    feedback_id: int,
    *,
    content: str = "",
    topics: list[str] | None = None,
    tool_name: str = "",
) -> dict[str, Any]:
    with learning.db() as conn:
        _ensure_schema(conn)
        row = conn.execute("SELECT * FROM response_feedback WHERE id=?", (feedback_id,)).fetchone()
        if not row:
            raise ValueError("反馈记录不存在。")
        trace = json.loads(row["tool_trace"] or "[]")
        tags = [REASON_TAGS.get(t, t) for t in json.loads(row["reason_tags"] or "[]")]
        derived_tool = tool_name.strip() or (trace[0]["tool"] if trace else "")
        derived_topics = topics or learning.topics_for((row["question"] or "") + " " + (row["comment"] or "")) or ["wip"]
        derived_content = (
            content.strip()
            or f"问题「{(row['question'] or '')[:120]}」改进要点：{'、'.join(tags) or '待补充'}；{row['comment'] or '请核对工具选择与字段完整性。'}"
        )
        evidence = (
            f"源自用户差评反馈 #{feedback_id}（会话 {row['session_id']} 第 {row['message_index']} 条）；"
            f"原工具链：{[s.get('tool') for s in trace]}"
        )
    kid = learning.propose_knowledge(
        content=derived_content,
        evidence=evidence,
        topics=derived_topics,
        tool_name=derived_tool,
        kind="procedure",
        owner="",
        source=f"response_feedback:{feedback_id}",
    )
    with learning.db() as conn:
        _ensure_schema(conn)
        conn.execute("UPDATE response_feedback SET promoted_knowledge_id=? WHERE id=?", (kid, feedback_id))
    return {"feedback_id": feedback_id, "knowledge_id": kid, "state": "candidate"}


def export_golden_cases(limit: int = 200) -> dict[str, Any]:
    limit = max(1, min(1000, int(limit)))
    with learning.db() as conn:
        _ensure_schema(conn)
        rows = conn.execute(
            "SELECT id, question, answer_excerpt, tool_trace, created_at "
            "FROM response_feedback WHERE rating='good' ORDER BY updated_at DESC, id DESC LIMIT ?",
            (limit,),
        ).fetchall()
    cases = []
    for r in rows:
        trace = json.loads(r["tool_trace"] or "[]")
        cases.append({
            "feedback_id": r["id"],
            "question": r["question"] or "",
            "expected_tools": [s.get("tool") for s in trace if s.get("tool")],
            "answer_excerpt": (r["answer_excerpt"] or "")[:600],
            "created_at": r["created_at"],
        })
    return {
        "version": 1,
        "exported_at": _now(),
        "count": len(cases),
        "cases": cases,
    }
