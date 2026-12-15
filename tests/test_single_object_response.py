"""Tests for single-object Modeling response preservation vs collection trimming."""

import asyncio
import json
from unittest.mock import patch

import httpx

from agent.tool_routing import ROUTING_INSTRUCTION
from core import http_client, response
from tools import specs


def _make_realistic_spec_payload() -> dict:
    """Build a >4000-char single Spec payload resembling Camstar Modeling output."""
    payload = {
        "InstanceID": "00071c8000000098",
        "Name": "CDX-C4-20261104-SI",
        "Revision": "1",
        "Description": "Approved isolated C4 acceptance",
        "Status": 1,
        "IsFrozen": False,
        "IsRevOfRcd": True,
        "AllowOverrides": True,
        "AllowReprocess": False,
        "AllowOtherResource": False,
        "ValidateMaterialConsumption": False,
        "ValidateLotSamplingComplete": False,
        "ValidateSamplingOverallResult": False,
        "ValidateActiveMfgOrder": False,
        "RequirePreProductionProcedure": False,
        "AutoFillDataPointHistoryValue": False,
        "ES_VerifyToolPlan": False,
        "ThruputRequirement": "OPTIONAL",
        "MaxQueueTime": None,
        "PostProductionAction": None,
        "ES_BoardSide": None,
        "BillOfProcessAssignments": [],
        "Operation": {
            "InstanceId": "00060e8000000098",
            "CDOTypeName": "Operation",
            "Name": "CDX-C4-20261104-INSP",
        },
    }
    for idx in range(120):
        payload[f"ES_CustomFlag_{idx:03d}"] = False if idx % 3 else None
    return payload


def test_single_spec_exceeding_list_limit_preserves_all_fields():
    payload = _make_realistic_spec_payload()
    assert len(json.dumps(payload, ensure_ascii=False, indent=2)) > response.MAX_RESPONSE_LENGTH

    rendered = response.smart_response(payload)
    assert not rendered.startswith("⚠️")
    parsed = json.loads(rendered)
    assert parsed == payload
    assert parsed["AllowOverrides"] is True
    assert parsed["AllowReprocess"] is False
    assert parsed["ThruputRequirement"] == "OPTIONAL"
    assert "MaxQueueTime" in parsed and parsed["MaxQueueTime"] is None


def test_single_object_omits_nulls_before_falling_back_to_key_fields():
    payload = {
        "InstanceID": "00071c8000000098",
        "Name": "SPEC-WIDE",
        "AllowOverrides": True,
        "AllowReprocess": False,
        **{f"OptionalField_{i:03d}": None for i in range(60)},
    }
    compact_full_len = len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
    compact_non_null_len = len(
        json.dumps(
            {k: v for k, v in payload.items() if v is not None},
            ensure_ascii=False,
            separators=(",", ":"),
        )
    )
    assert compact_non_null_len < compact_full_len

    with patch.object(response, "MAX_RESPONSE_LENGTH", 200), patch.object(
        response, "MAX_SINGLE_OBJECT_LENGTH", compact_non_null_len + 20
    ):
        rendered = response.smart_response(payload)

    assert not rendered.startswith("⚠️")
    parsed = json.loads(rendered)
    assert parsed["AllowOverrides"] is True
    assert parsed["AllowReprocess"] is False
    assert "OptionalField_000" not in parsed


def test_oversized_single_object_warns_without_recommending_get_star():
    payload = {
        "InstanceID": "00071c8000000098",
        "Name": "SPEC-HUGE",
        "Revision": "1",
        "AllowOverrides": True,
        "HugeNotes": "x" * 2000,
    }
    with patch.object(response, "MAX_RESPONSE_LENGTH", 200), patch.object(
        response, "MAX_SINGLE_OBJECT_LENGTH", 400
    ):
        rendered = response.smart_response(payload)

    assert rendered.startswith("⚠️ Single-object response exceeded")
    assert "get_*_details(key)" in rendered
    assert "get_*(key)" not in rendered
    assert '"Name": "SPEC-HUGE"' in rendered


def test_odata_list_still_trims_at_max_response_length():
    big_list = {
        "value": [
            {"InstanceID": f"{i:016x}", "Name": f"SPEC-{i}", "Extra": "x" * 200}
            for i in range(30)
        ]
    }
    rendered = response.smart_response(big_list)
    assert rendered.startswith("⚠️ Collection response was too large")
    assert '"returned_count": 30' in rendered
    assert "get_*_details(key)" in rendered
    assert "Do NOT answer single-object detail queries from this list summary alone" in rendered
    assert "Extra" not in rendered


def test_get_spec_http_returns_full_attributes_above_4000_chars(monkeypatch):
    payload = _make_realistic_spec_payload()
    assert len(json.dumps(payload, ensure_ascii=False, indent=2)) > response.MAX_RESPONSE_LENGTH

    def server(req):
        assert req.url.path.endswith("/api/Specs/00071c8000000098")
        return httpx.Response(200, json=payload)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(server)) as client:
            monkeypatch.setattr(http_client, "_client", client)
            monkeypatch.setattr(http_client, "get_headers", lambda: {})
            return await specs.get_spec("00071c8000000098")

    result = asyncio.run(run())
    parsed = json.loads(result)
    assert parsed["AllowOverrides"] is True
    assert parsed["ValidateMaterialConsumption"] is False
    assert parsed["Operation"]["Name"] == "CDX-C4-20261104-INSP"


def test_routing_instruction_prioritizes_details_tools_for_full_attributes():
    from agent.prompts import BUSINESS_PRESENTATION_RULE, BUSINESS_RESPONSE_CHECK, QUERY_EFFICIENCY_RULE
    assert "不能停留在 list_* 浅层摘要" in ROUTING_INSTRUCTION
    assert "get_spec" in ROUTING_INSTRUCTION
    assert "不能停留在 list_* 结果就直接回答" in QUERY_EFFICIENCY_RULE
    assert "按业务分组完整展示其关键配置与开关" in BUSINESS_PRESENTATION_RULE
    assert "不要把真实的业务配置属性" in BUSINESS_RESPONSE_CHECK


def test_unverified_instance_id_blocks_hallucinated_hex_id_only():
    from agent.read_efficiency import unverified_instance_id
    history = [
        {"role": "user", "content": "查询当前活动工单的生产进度与容器分布"},
        {"role": "tool", "name": "list_mfgorders", "content": '{"value":[{"InstanceID":"00065480000000b1","Name":"MO-1"}]}'},
    ]
    # Hallucinated hex ID (b0 instead of b1) is blocked before hitting Camstar
    blocked = unverified_instance_id(history, "get_mfgorder", {"key": "00065480000000b0"})
    assert blocked is not None and "00065480000000b0" in blocked
    # Exact returned ID is allowed
    assert unverified_instance_id(history, "get_mfgorder", {"key": "00065480000000b1"}) is None
    # Non-hex name is allowed
    assert unverified_instance_id(history, "get_mfgorder", {"key": "MO-1"}) is None
    # User-provided hex ID is allowed
    user_given = [{"role": "user", "content": "查询 00065480000000b0 的详情"}]
    assert unverified_instance_id(user_given, "get_mfgorder", {"key": "00065480000000b0"}) is None


def test_active_mfgorder_progress_query_exposes_read_plan_tools():
    from agent.tool_routing import select_tools
    from core.tool_catalog import TOOL_POLICIES
    tools = [{"function": {"name": n}} for n in TOOL_POLICIES]
    selected = {
        t["function"]["name"]
        for t in select_tools(tools, [{"role": "user", "content": "查询当前活动工单的生产进度与容器分布"}])
    }
    assert {"execute_camstar_read_plan", "get_camstar_read_metadata", "get_mfgorder_progress"} <= selected
