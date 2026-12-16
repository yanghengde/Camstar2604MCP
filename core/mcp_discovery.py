"""Local ranking and bounded discovery for the authenticated HTTP catalog."""
import math
import re
from collections import Counter
from contextvars import ContextVar
from functools import lru_cache

from core.mcp_inputs import InputError
from core.tool_catalog import TOOL_POLICIES
from core.tool_descriptions import CHOICE_HINTS, PLAN_EXECUTORS, TITLES


GROUPS = {
    "quality": "质量、NCR、CAPA、检验与抽样/SPC", "collection": "数据采集定义、参数维护与采集执行",
    "material": "BOM 与用料", "resource": "工厂建模、设备资源与工序资源配置",
    "workflow": "工艺路线", "spec": "规格与工序配置", "operation": "操作定义",
    "product": "产品", "mfgorder": "工单及现场进度", "container": "容器与生产事务",
    "reference": "基础资料与原因码", "query": "查询服务", "excel": "表格导入", "system": "系统与能力发现",
}
BOOTSTRAP = frozenset({"get_capabilities", "search_camstar_read_tools", "load_tool_group", "get_mcp_server_status"})
OPTIONS = {
    "adaptive": {"type":"boolean","description":"按自然语言跨组推荐，附候选输入定义和业务目录。仅发现，默认只读。"},
    "brief": {"type": "boolean", "description": "true 仅返回分组计数或简短候选。"},
    "query": {"type": "string", "minLength": 1, "maxLength": 200, "description": "保留原任务的对象和动作（预览、准备、执行、核验），省略具体编号和结果格式，可与 group 组合。"},
    "include_writes": {"type": "boolean", "default": False, "description": "候选包含写操作，不授权执行。"},
    "offset": {"type": "integer", "minimum": 0, "description": "候选从 0 起跳过的数量。"},
    "limit": {"type": "integer", "minimum": 1, "maximum": 10, "default": 5},
}
# Transport-only arguments never change the Python/Agent or legacy signature.
discovery_options = ContextVar("discovery_options", default=None)


def options(args, compact):
    controls = {key: args.pop(key) for key in OPTIONS if key in args}
    if not compact and not controls:
        return None
    if any(type(controls.get(k, False)) is not bool for k in ("brief", "include_writes","adaptive")):
        raise InputError("brief、include_writes 和 adaptive 必须是布尔值。")
    if controls.get("adaptive") and "query" not in controls:
        raise InputError("自适应发现需要 query。")
    brief = controls.pop("brief", True)
    if not brief and controls:
        raise InputError("搜索与分页参数仅用于 brief=true。")
    if not brief:
        return None
    if args.get("tool_name") is not None:
        if controls or args.get("group") is not None or not str(args["tool_name"]).strip():
            raise InputError("请单独传入非空 tool_name 获取完整定义。")
        return {}
    if "query" in controls:
        query = controls["query"]
        if not isinstance(query, str) or not query.strip() or len(query) > 200:
            raise InputError("query 需要 1 到 200 个字符。")
    offset, limit = controls.get("offset", 0), controls.get("limit", 5)
    if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 10:
        raise InputError("offset 从 0 起，limit 为 1 到 10 的整数。")
    return controls


# Synonyms attach to concepts, not to complete prompts. Prefer the task-specific
# vocabulary over incidental mentions of neighbouring tools in long docstrings.
ALIASES = {
    "get_mfgorder_progress": "在制品 WIP 工序分布 工单进度 在制数量",
    "get_mfgorder_production_summary": "工单产量 全单产量 完工数量 整单汇总",
    "get_mfgorder_execution": "前置流程 后置流程 前置过程 后置过程",
    "get_mfgorder_tasks": "待办任务 任务清单 任务阻塞",
    "get_mfgorder_task_history": "任务历史 已执行任务 执行记录",
    "check_mfgorder_readiness": "开工准备 能否开工 开工检查 工单绑定产品 开工工艺路线",
    "get_mfgorder_completion_readiness": "能否结单 能否收尾 完工条件",
    "run_camstar_read_template": "工单日期 开工日期 完工日期 order_dates",
    "get_product_process": "产品路线 产品工艺 实际流程",
    "list_workflows": "工艺路线列表",
    "get_product_material_requirements": "产品用料 物料需求 标准用量",
    "get_container_details": "容器状态 当前位置 当前工序",
    "get_container_trace": "直接父子 一层追溯 单跳",
    "get_container_genealogy": "多层追溯 递归 谱系",
    "get_container_history": "容器历史 交易记录 过站记录",
    "get_resource_operational_state": "设备状态 运行中 可用状态",
    "get_resource_details": "设备档案 基本资料",
    "get_spec_usage": "规范被引用 哪些路线 引用关系",
    "get_spec_documents": "作业指导书 规范文件",
    "get_uom_conversion": "计量单位转换 换算系数",
    "get_spec_resource_context": "工艺规范设备 可用设备",
    "get_workflow_import_plan": "工作流导入日志",
    "get_bom_details": "BOM明细",
    "preview_workflow_import": "试导入 工作流导入预览",
    "inspect_excel_import": "通用导入 Excel识别 自动匹配模型 字段映射 表格识别",
    "preview_excel_import": "通用导入预览 批量导入 工单导入 产品导入 BOM导入 基础资料导入",
    "execute_excel_import_plan": "执行通用导入 批量写入",
    "get_excel_import_plan": "通用导入计划 日志",
    "reconcile_excel_import_plan": "核对通用导入 现场核对",
    "get_workflow_structure": "子工作流 分支路径",
    "get_workflow_step": "步骤定义 单步详情 指定步骤",
    "get_container_collection_requirements": "待采集 采集要求",
    "prepare_spec_revision": "规范升版 创建新版 版本升级",
    "request_container_level_selection_values": "层级选择表达式 字段候选值",
    "get_moveout_diagnostics": "不能出站 出站失败",
}
ACTIONS = {"列出": "list", "列表": "list", "总数": "count", "统计": "count", "多少": "count",
           "创建": "create", "新增": "create", "修改": "update", "更新": "update",
           "删除": "delete", "预览": "preview", "准备": "prepare", "执行": "execute"}
NEGATED = re.compile(r"(?:不要|无需|禁止|请勿|不必|先不|不|别)\s*(创建|建立|新增|删除|修改|更新|执行|提交)")
BOUNDARIES = {
    "get_quality_transaction_plan": "只有计划 ID 时先查本地快照、响应与审计状态。",
    "inspect_quality_transaction": "结果未知时查现场记录和有限历史，不解锁或重放。",
    "reconcile_quality_execution": "按已支持的核对规则比对尝试记录，可传候选事务 ID。",
    "get_workflow_step": "已知步骤名查单步定义。展开分支或子流程用 get_workflow_structure。",
}

# Short selection and argument cues for clients which bind tools dynamically.
# Preserve all original descriptions and the legacy/full profiles.
CALL_HINTS = {
    "get_container_trace": "直接父子追溯默认 section=all，兼顾当前关系和历史变化。仅明确只查当前关系时用 current_family。",
    "get_resource_history": "查设备事件变化，数量和单位明细改用 get_resource_throughput_history。",
    "get_resource_throughput_history": "按设备名称和持久 ID 核对吞吐数量及原始单位。",
    "get_container_inspection_tasks": "沿用容器持久 ID。按 has_more 和 next_offset 连续翻页，剩余量看 remaining_required。",
    "get_mfgorder_progress": "全单定位需逐页核对 has_more、instance_id 和 current.OnHold，同名容器不能合并。",
    "get_mfgorder_execution": "查前后置过程时默认深度即可，明确要求层数才传 info_depth。",
    "get_resource_details": "只查档案传 name 或 instance_id，明确需要保养信息才加 include_maintenance。",
    "get_resource_group_details": "查组详情优先默认视图，明确反查使用方才选 where_used。",
    "get_container_genealogy": "按容器名递归，未指定深度或预算时省略 max_depth、max_nodes、max_pages。",
    "get_container_level_schema": "查字段定义。已知表达式要候选值用 request_container_level_selection_values。",
    "request_container_level_selection_values": "已有表达式直接传 selection_values_expression 查候选。",
    "get_spc_native_readiness": "只检查图表依赖传 spc_chart_name，无需展开配置明细。",
    "get_maintenance_class_activation": "保养类名称与 ID 分开传，maintenance_class_name 不拼接编号。",
    "preview_container_combine": "仅试算数量时省略 verify_service，只有明确要求现场核实时才开启。",
    "prepare_spec_revision": "规范从旧版本创建新版用 action=create，提供规范名及源、目标版本。",
    "prepare_quality_event_draft_update": "只改未提交草稿，修改项放在 changes 中。",
    "prepare_quality_event_update": "正式事件文字修改直接传对应项，未给出的 comments 留空，不代拟备注。",
    "get_production_labor_submission": "询问工时是否已提交到现场时用此入口，分别看提交响应与核实状态。未核实不等于已落账。",
    "verify_production_labor_submission": "会登记核实结果，属于写操作。只问是否提交用 get_production_labor_submission，不能自动追加核验。",
    "get_sampling_lot_scrap_readiness": "只查处置条件，不产生计划。明确要求准备报废时用 prepare_sampling_lot_scrap。",
    "prepare_sampling_lot_scrap": "已指定抽样批和损失原因、明确要求准备报废时用此入口，包含处置前检查。",
    "get_quality_transaction_plan": "只需计划 ID 查看本地快照。已有摘要并要检查提交的现场执行证据用 inspect_quality_transaction。",
    "inspect_quality_transaction": "已有计划 ID 与摘要，检查提交情况和现场执行证据时用此入口。证据不足不可认定成功。",
    "get_component_requirement": "仅查需求时传容器名和需求对象名，明确要退料余额才启用 include_return_balance。",
}


def _terms(text):
    tokens = set()
    for word in re.findall(r"[a-z0-9]+|[\u4e00-\u9fff]+", text.casefold()):
        if word.isascii():
            tokens.add(word)
        else:
            tokens.update(word[i:i+size] for size in (2, 3, 4) for i in range(len(word)-size+1))
    return tokens


@lru_cache(maxsize=512)
def _index(name):
    title = _terms(TITLES[name].removeprefix("查询") + " " + name)
    if name in PLAN_EXECUTORS:
        title.add("计划")
    if name.startswith("update_") and name + "_maintenance" in TITLES:
        title.update(_terms("普通字段"))
    synonyms = _terms(ALIASES.get(name, ""))
    hints = _terms(CHOICE_HINTS.get(name, "")) - title - synonyms
    return title, synonyms, hints


@lru_cache(maxsize=1)
def _weights():
    counts = Counter(w for name in TITLES for w in set.union(*_index(name)[:2]))
    return {word: 1 + math.log((len(TITLES) + 1) / (count + 1)) for word, count in counts.items()}


def rank(names, query, group=None, include_writes=False):
    query = query.strip().casefold()
    denied_actions = {**ACTIONS, "建立": "create", "提交": "execute"}
    excluded = {denied_actions[word] for word in NEGATED.findall(query)}
    query = NEGATED.sub("", query).strip()
    if excluded and not query:
        return []
    normalized = re.sub("某个|一个|指定的", "单个", query)
    terms = _terms(query) | _terms(re.sub("的|全部|所有|哪些|使用", "", normalized))
    terms -= {"查询", "查看", "获取", "如何", "请问", "一下", "帮我"}
    weights = _weights()
    actions = {action for token, action in ACTIONS.items() if token in query}
    if actions & {"count", "list"}:
        actions &= {"count", "list"}
    elif query.startswith(("查询", "查看", "检查", "核实", "追溯")) or "是否" in query:
        actions = {"get"}
    ranked = []
    for name in names:
        policy = TOOL_POLICIES.get(name)
        if not policy or name not in TITLES or (group and group != policy.group):
            continue
        if not include_writes and policy.effect != "read":
            continue
        if excluded and policy.effect != "read":
            # Staging creates a temporary upload, not a permanent document.
            staging = name == "stage_modeling_file" and "暂存" in query
            if not staging and (policy.effect not in actions or policy.effect in excluded or "execute" in excluded):
                continue
        title, synonyms, hints = _index(name)
        # Longer n-grams overlap several bigrams. Count them as corroboration
        # so a noun phrase cannot drown out the requested operation.
        score = sum(weights[w] * (1 if w.isascii() or len(w) == 2 else 0.25)
                    for w in sorted(terms & (title | synonyms)))
        if query and not score and query != name:
            continue
        if name == query:
            score += 100000
        if "单个" in normalized and "单个" in title:
            score += 5
        if (actions.intersection(name.split("_")) or policy.effect in actions
                or any(TITLES[name].startswith(word) and action in actions for word, action in ACTIONS.items())):
            score += 7
        if name.startswith("get_") and actions.intersection({"prepare", "preview", "execute"}):
            score -= 5
        if query and policy.effect != "read" and not actions:
            score -= 2
        if "_bulk_" in name and not re.search(r"单来源|批量|模式\s*2|bulk", query):
            score -= 2
        score += min(2, len(terms & hints)) * 0.4
        ranked.append((-score, len(title) if query else 0, name))
    return [item[2] for item in sorted(ranked)]


def summary(registered, group, query="", include_writes=False, limit=5, offset=0, adaptive=False):
    if group is not None and group not in GROUPS:
        raise InputError("未知分组，请从以下分组选择 " + ", ".join(GROUPS))
    base = {"registered_tool_count": len(registered), "mes_write_performed": False}
    if not group and not query:
        counts = Counter((TOOL_POLICIES[n].group, TOOL_POLICIES[n].effect == "read") for n in registered)
        return {**base, "groups": [{"group": k, "label": label, "read": counts[k, True],
                                   "write": counts[k, False]} for k, label in GROUPS.items()],
                "next": "按 group 或 query 搜索，写操作加 include_writes=true。仅发现，不授权或执行。"}
    if adaptive:
        from core.mcp_adaptive import memberships
        from core.mcp_language import clarification_hint, language_candidates
        names = language_candidates(registered, query, group, include_writes)
        hint = clarification_hint(query)
        if hint:
            base["clarification_hint"] = hint
    else:
        names = rank(registered, query, group, include_writes)
    rows = []
    for name in names[offset:offset+limit]:
        tool, policy = registered[name], TOOL_POLICIES[name]
        row = dict(name=name, group=policy.group, effect=policy.effect, title=tool.title,
                   guidance=tool.description.splitlines()[0])
        if name in BOUNDARIES:
            row["guidance"] += BOUNDARIES[name]
        if tool.parameters.get("required"):
            row["required"] = tool.parameters["required"]
        if tool.parameters.get("anyOf"):
            row["alternatives"] = [option["required"] for option in tool.parameters["anyOf"]
                                   if "required" in option]
        if name in PLAN_EXECUTORS:
            row["executor"] = PLAN_EXECUTORS[name]
        if adaptive:
            row.update(roles=memberships(name), inputSchema=tool.parameters, description=tool.description)
        rows.append(row)
    end = offset + len(rows)
    return {**base, "tools": rows, "offset": offset, "limit": limit, "total": len(names),
            "returned_count": len(rows), "has_more": end < len(names),
            "next_offset": end if end < len(names) else None, "complete": offset == 0 and end == len(names),
            "next": "用 tool_name 查完整定义。已绑定时按原动作选专用工具，仅传必要和明确指定的参数，不猜可选值。满足需求且结果完整即停止。发现不授予写权限。"}

