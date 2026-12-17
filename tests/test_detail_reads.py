import asyncio
import json
from unittest.mock import AsyncMock

from agent.detail_reads import next_detail_call
from core.chat_tables import detail_snapshot, validate_payload
from tools import modeling_details as md

TOOLS = [{"function": {"name": n}} for n in ("list_specs", "get_spec", "get_operation")]
OP = {"Name": "CDX-C4-20261104-INSP", "InstanceId": "00060e8000000098"}
SPEC = {"Name": "CDX-C4-20261104-SI", "InstanceId": "00071c8000000098"}


def tool(name, body):
    return {"role": "tool", "name": name, "content": json.dumps(body)}


def test_refresh_known_object_each_turn():
    question = {"role": "user", "content": OP["Name"] + "的详细信息"}
    history = [tool("list_workflow_steps", {"steps": [{"operation": OP, "spec": SPEC}]}), question]
    first = next_detail_call(history, TOOLS)
    assert first["function"]["name"] == "get_operation"
    assert json.loads(first["function"]["arguments"]) == {"key": OP["InstanceId"], "view": "full"}
    history.append(tool("get_operation", {"data": OP}))
    assert next_detail_call(history, TOOLS) is None
    assert next_detail_call(history + [question], TOOLS)["id"] != first["id"]
    assert next_detail_call(history + [question], []) is None
    assert next_detail_call(history + [dict(question, content=OP["Name"]+"下挂的bom物料")], TOOLS) is None


def test_spec_link_and_ambiguity():
    messages = [{"role": "user", "content": "查询 Spec " + SPEC["Name"] + "的详情"}]
    assert next_detail_call(messages, TOOLS)["function"]["name"] == "list_specs"
    other = dict(SPEC, InstanceId="00071c8000000099")
    assert not next_detail_call(messages + [tool("list_specs", {"value": [SPEC, other]})], TOOLS)
    messages.append(tool("list_specs", {"value": [SPEC]}))
    assert next_detail_call(messages, TOOLS)["function"]["name"] == "get_spec"
    messages.append(tool("get_spec", {"data": dict(SPEC, Operation=OP)}))
    assert next_detail_call(messages, TOOLS)["function"]["name"] == "get_operation"
    messages.append(tool("get_operation", {"error": "timeout"}))
    assert not next_detail_call(messages, TOOLS)


def test_full_retains_root_and_partial_evidence(monkeypatch):
    root = dict(SPEC, Enabled=False, Count=0, ES_SNEntryDefaultMode=None)
    group = dict(SPEC, TxnMap=[1, 2], SchedulingDetail=None, BillOfProcessAssignments=[])
    monkeypatch.setattr(md, "request", AsyncMock(side_effect=[json.dumps(root), json.dumps(group), TimeoutError()]))
    raw = asyncio.run(md.get_spec_details(SPEC["InstanceId"], "full", limit=1))
    result = json.loads(raw)
    assert result["data"]["Enabled"] is False and result["data"]["Count"] == 0
    assert not result["complete"] and result["pages"]["TxnMap"]["next_offset"] == 1
    states = result["coverage"]["sections"]
    assert states["SchedulingDetail"] == "null" and states["TxnMap"] == "partial"
    assert states["BillOfProcessAssignments"] == "empty" and states["WIPMsgDefMgr"] == "not_returned"
    assert states["ESigTxnMap"] == "failed"
    snapshot = validate_payload(detail_snapshot("get_spec", raw))
    rows = {r["字段"]: r for r in snapshot["rows"]}
    assert rows["Enabled"]["值"] == "否" and rows["Count"]["值"] == 0
    assert rows["ES_SNEntryDefaultMode"]["读取状态"] == "接口空值"
    assert rows["ESigTxnMap"]["读取状态"] == "读取失败"


def test_reject_wrong_expansion(monkeypatch):
    monkeypatch.setattr(md, "request", AsyncMock(side_effect=[json.dumps(OP), json.dumps(dict(SPEC, TDAList=[1]))]))
    result = json.loads(asyncio.run(md.get_operation_details(OP["InstanceId"], "full")))
    assert not result["complete"] and "TDAList" not in result["data"]
    assert result["coverage"]["sections"]["TDAList"] == "identity_mismatch"

