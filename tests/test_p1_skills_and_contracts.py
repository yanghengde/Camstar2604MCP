"""Tests for P1: pagination SSOT, runtime Skill registry, and multi-domain routing narrowing."""
from core.mcp_coordination import EvidenceTrail
from core.mcp_directory import _FLOOR_HINTS, _NATIVE_HINTS
from core.mcp_inputs import page_contract, page_default_limit, page_max_limit
from core.tool_catalog import TOOL_POLICIES
from agent import experience, skills
from agent.tool_routing import routing_instructions, select_tools
from tools import order_progress


def test_pagination_contracts_single_source_of_truth():
    contract = page_contract("get_mfgorder_progress")
    assert contract == {"default_limit": 50, "max_limit": 200}
    assert order_progress.DEFAULT_LIMIT == page_default_limit("get_mfgorder_progress") == 50
    assert order_progress.MAX_LIMIT == page_max_limit("get_mfgorder_progress") == 200
    assert "1..200" in _FLOOR_HINTS["get_mfgorder_progress"]
    assert "默认 50" in _FLOOR_HINTS["get_mfgorder_progress"]
    assert "1..200" in _NATIVE_HINTS["get_mfgorder_progress"]

    # EvidenceTrail uses shared default limit when limit is omitted
    trail = EvidenceTrail()
    ev = trail.observe(
        "get_mfgorder_progress",
        {"mfgorder_name": "MO-1"},
        {
            "status": "ok",
            "data": {
                "order": {"InstanceID": "0006548000000002"},
                "page": {"offset": 0, "limit": 50, "has_more": False, "next_offset": None},
                "containers": [
                    {"name": "BOX-1", "instance_id": "0001000000000001", "current": {"OnHold": False}}
                ],
            },
        },
    )
    assert ev["range_contiguous"] is True
    assert ev["last_page"] is True


def test_runtime_vs_dev_skill_discovery_and_fail_closed(tmp_path):
    runtime_names = {s.name for s in skills.discover_skills(scope="runtime")}
    dev_names = {s.name for s in skills.discover_skills(scope="dev")}
    assert {"camstar-container-start", "camstar-equipment-maintenance"} <= runtime_names
    assert "camstar-mcp-deduplication" in dev_names
    assert "camstar-mcp-deduplication" not in runtime_names

    # Untagged skills fail closed as dev-only
    untagged = tmp_path / "untagged-skill"
    untagged.mkdir()
    (untagged / "SKILL.md").write_text("---\nname: untagged\ndescription: test\n---\nBody", encoding="utf-8")
    assert skills.discover_skills(scope="runtime", root=tmp_path) == []
    assert [s.name for s in skills.discover_skills(scope="dev", root=tmp_path)] == ["untagged"]


def test_runtime_skill_on_demand_loading(tmp_path, monkeypatch):
    monkeypatch.setattr(experience, "EXPERIENCE_DB", str(tmp_path / "exp.sqlite"))

    maint_ctx = experience.build_runtime_experience_context("查一下设备 EQ-01 的保养要求和停机状态")
    assert "[Runtime Skill: camstar-equipment-maintenance]" in maint_ctx
    assert "prepare_resource_activation" in maint_ctx
    assert "Camstar Start Contract" not in maint_ctx

    start_ctx = experience.build_runtime_experience_context("请生成50个序列号")
    assert "Camstar Start Contract" in start_ctx
    assert "camstar-equipment-maintenance" not in start_ctx

    readonly_order_ctx = experience.build_runtime_experience_context("帮我查工单 MO-100076435 下的所有序列号")
    assert readonly_order_ctx == ""

    dev_mention_ctx = experience.build_runtime_experience_context("检查 MCP 工具去重和 OData 键")
    assert "camstar-mcp-deduplication" not in dev_mention_ctx


def test_multidomain_subtopic_narrowing_reduces_routing_prompt():
    tools = [{"function": {"name": n}} for n in TOOL_POLICIES]

    # 1) Order progress & serial-number read query drops unrelated container movement/batch/electronics rules
    order_msgs = [{"role": "user", "content": "查工单 MO-100076435 下的所有序列号和进度"}]
    order_tools = select_tools(tools, order_msgs)
    order_narrowed = routing_instructions(order_tools, order_msgs)
    order_broad = routing_instructions(order_tools)
    assert "get_mfgorder_progress" in order_narrowed
    assert "容器移动规则：" not in order_narrowed
    assert "容器层级完整维护：" not in order_narrowed
    assert "prepare_electronics_transaction" not in order_narrowed
    assert len(order_narrowed) < len(order_broad) * 0.65

    # 2) Container movement query keeps MOVEMENT_RULE and drops unrelated electronics/recipe rules
    move_msgs = [{"role": "user", "content": "把容器 BOX-0001 过站 MoveIn 到下一工步"}]
    move_tools = select_tools(tools, move_msgs)
    move_narrowed = routing_instructions(move_tools, move_msgs)
    assert "容器移动规则：" in move_narrowed
    assert "prepare_electronics_transaction" not in move_narrowed

    # 3) Equipment maintenance query drops change package / export-import / SignalR rules
    res_msgs = [{"role": "user", "content": "查一下设备 EQ-01 的保养要求和维修状态"}]
    res_tools = select_tools(tools, res_msgs)
    res_narrowed = routing_instructions(res_tools, res_msgs)
    res_broad = routing_instructions(res_tools)
    assert "prepare_resource_repair" in res_narrowed
    assert "prepare_change_package_deployment" not in res_narrowed
    assert "prepare_signalr_broadcast" not in res_narrowed
    assert "list_export_import_queue" not in res_narrowed
    assert len(res_narrowed) < len(res_broad) * 0.75

    # 4) BOM query drops unrelated catalog modeling paragraphs
    bom_msgs = [{"role": "user", "content": "查询产品 WM-900A 的 BOM 物料清单"}]
    bom_tools = select_tools(tools, bom_msgs)
    bom_narrowed = routing_instructions(bom_tools, bom_msgs)
    bom_broad = routing_instructions(bom_tools)
    assert "prepare_bom_change" in bom_narrowed
    assert "ChecklistTemplates" not in bom_narrowed
    assert "SalesOrders" not in bom_narrowed
    assert len(bom_narrowed) < len(bom_broad) * 0.6
