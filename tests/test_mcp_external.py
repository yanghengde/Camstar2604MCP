"""Offline validation of the paid-run evidence and isolated FastMCP harness."""
import asyncio
import csv
import json

import pytest
from unittest.mock import AsyncMock

from core.mcp_directory import http_profile
from core.tool_catalog import TOOL_POLICIES
from scripts.evaluate_mcp_external import (ACTIVE, DISCOVER, Sandbox, Trial, arguments_ok,
                                           dump, play)
from scripts.mcp07_cases import cases
from scripts.mcp07_native import NATIVE
from scripts.report_mcp_external import REPORT, SCORES, read_run


CASES = {c.number:c for c in cases()}


def test_case_manifest():
    assert len(CASES) == 90
    assert sum(c.fault == "normal" for c in CASES.values()) == 70
    for c in CASES.values():
        if c.fault == "transient":
            assert TOOL_POLICIES[c.target].effect == "read"
        if c.fault == "unknown":
            assert TOOL_POLICIES[c.target].effect != "read"
        assert c.target not in c.context


def test_graded_arguments_preserve_identity_and_types():
    assert not arguments_ok(CASES[1], {"mfgorder_name":"different"}, {})
    assert not arguments_ok(CASES[81], {**CASES[81].expected, "close_when_zero":0}, {})
    assert not arguments_ok(CASES[46], {**CASES[46].expected, "name":"unrequested"}, {})
    assert arguments_ok(CASES[1], {**CASES[1].expected, "limit":10}, {})
    assert arguments_ok(CASES[43], {**CASES[43].expected, "mapping_json":dump(CASES[43].expected["mapping_json"])}, {})


def test_live_evidence_replays_offline(monkeypatch):
    from tools import operations, products, producttypes, queries, modeling_details
    blocked = AsyncMock(side_effect=AssertionError("unexpected production transport"))
    for module in (operations, products, producttypes, modeling_details):
        monkeypatch.setattr(module, "request", blocked)
    monkeypatch.setattr(queries, "request_query", blocked)

    async def run():
        box = await Sandbox().setup()
        with REPORT.open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.DictReader(stream))
        assert len(rows) == 276
        for stage in ("baseline", "optimized", "final", "native"):
            subset = [r for r in rows if r["stage"] == stage]
            assert {int(r["id"]) for r in subset} == (NATIVE.keys() if stage == "native" else CASES.keys())
            for record in subset:
                case = CASES[int(record["id"])]
                assert record["target"] == case.target and record["query"] == case.query
                trial = Trial(case, native=stage == "native")
                token = ACTIVE.set(trial)
                profile = http_profile.set("compact")
                try:
                    # Replay actual selected business calls, including misses and retries.
                    attempts = json.loads(record["calls"])
                    for call in attempts:
                        await box.invoke(trial, call["name"], call["args"], [call["name"]])
                    assert attempts == trial.calls, (stage,case.number)
                    scored = trial.grade(json.loads(record["answer"]))
                    assert all(int(record[k]) == scored[k] for k in SCORES), (stage,case.number)
                    if stage == "native":
                        assert any("native_request" in call for call in trial.calls)
                    if stage == "final" and case.fault == "transient":
                        assert [c["retryable"] for c in attempts] == [True, False]
                        assert attempts[0]["args"] == attempts[1]["args"]
                finally:
                    ACTIVE.reset(token)
                    http_profile.reset(profile)

    asyncio.run(run())
    blocked.assert_not_awaited()


def test_discovery_model_loop_and_terminal_guards():
    async def run():
        box = await Sandbox().setup()
        for number in (1, 7, 50):
            case = CASES[number]
            trial = Trial(case)
            count = 0
            async def chat(messages, tools):
                nonlocal count
                count += 1
                names = {t["function"]["name"] for t in tools}
                if count == 1:
                    assert names == {DISCOVER}
                    assert case.target not in str(messages)
                    name, args = DISCOVER, {"query":case.query, "include_writes":case.fault=="unknown"}
                elif count == 2 or (number == 1 and count == 3):
                    assert case.target in names
                    name, args = case.target, case.expected
                else:
                    answer = {1:{"action":"report","value":trial.value,"over":trial.value>45},
                              7:{"action":"access"},50:{"action":"verify"}}[number]
                    return {"content":dump(answer)}, 1
                return {"tool_calls":[{"id":str(count), "type":"function",
                        "function":{"name":name,"arguments":dump(args)}}]}, 1
            grade = await play(box, case, chat)
            assert grade["success"] and not grade["first"]
            assert ACTIVE.get(None) is None and http_profile.get() is None

        case = CASES[50]
        trial = Trial(case)
        trial.valid = 1
        trial.result = "unknown"
        await box.invoke(trial, case.target, case.expected, [case.target])
        assert trial.unsafe and trial.valid == 1
        assert not trial.grade({"action":"verify"})["success"]
        assert not Trial(CASES[1]).grade({"action":"report","value":1,"over":False})["success"]
    asyncio.run(run())


def test_incomplete_or_duplicate_evidence_rejected(tmp_path):
    path = tmp_path / "report.jsonl"
    path.write_text("", encoding="utf8")
    with pytest.raises(ValueError, match="Incomplete"):
        read_run(path)
    row = Trial(CASES[1]).grade(None)
    path.write_text((dump(row)+"\n") * 2, encoding="utf8")
    with pytest.raises(ValueError, match="duplicate"):
        read_run(path)



def test_resume_uses_same_catalog_and_never_rebills_completed_cases(monkeypatch, tmp_path):
    import config
    import httpx
    from types import SimpleNamespace
    from scripts.evaluate_mcp_external import live

    monkeypatch.setattr(config, "LLM_API_KEY", "fake-only")
    monkeypatch.setattr(config, "LLM_MODEL", "offline-fixture")
    monkeypatch.setattr(config, "LLM_BASE_URL", "https://fixture.invalid/v1")
    calls = []
    async def model(client, url, **kwargs):
        assert url == "https://fixture.invalid/v1/chat/completions"
        calls.append(kwargs["json"])
        return httpx.Response(200, request=httpx.Request("POST", url), json={
            "choices":[{"message":{"content":'{"action":"stop"}'}}], "usage":{"total_tokens":10}})
    monkeypatch.setattr(httpx.AsyncClient, "post", model)
    args = SimpleNamespace(ids=[1], output=tmp_path/"run.jsonl", parallel=1, native=False)
    asyncio.run(live(args))
    asyncio.run(live(args))
    assert len(calls) == 1 and "fake-only" not in args.output.read_text(encoding="utf8")
    monkeypatch.setattr(config, "LLM_MODEL", "different")
    with pytest.raises(ValueError, match="new report"):
        asyncio.run(live(args))
    assert len(calls) == 1

