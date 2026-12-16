"""Evidence-based Excel proposals. Never use a proposal as an approved field mapping."""
import hashlib
import re
from collections import Counter
from pathlib import Path

from core.excel_import_models import MODEL_SPECS, _norm

# Additional scenarios can be recognized even without a generic write contract.
SCENARIOS = {
    "Workflows": ("工艺路线|工艺流程|制程路线|workflow|routing|route", ("工序号|工步号|顺序|序号|sequence|opno", "工序名称|步骤名|工步|operationname|stepname", "节拍|工时|工作中心|工艺规范|设备工装|cycletime")),
    "BOMs": ("物料清单|物料明细|bom|配方", ("母件|父项|成品料号|bom名称", "子件|子项|组件料号|component", "用量|单耗|发料控制|qtyper")),
    "Products": ("产品清单|产品资料|物料主数据|products?", ("产品编码|产品名称|物料编码|产品料号|productname", "产品类型|产品族|producttype", "版本|revision")),
    "MfgOrders": ("工单|生产订单|mfgorder", ("工单号|工单名称|生产订单号|mfgorder", "计划数量|生产数量|订单数量|计划开始", "产品料号|产品编码")),
    "Resources": ("设备台账|设备清单|资源档案|resources?", ("设备编号|设备编码|资源名称|设备名称|resourcename", "设备类型|设备型号|资源类型|序列号|所属工厂", "设备组|资源组")),
    "FactoryHierarchy": ("工厂组织|工厂层级|组织架构", ("工厂|factory", "车间|产线|生产线", "工作中心|workcenter")),
    "ProcessParameters": ("工艺参数|参数表", ("参数名称|参数名|参数编码", "目标值|设定值|标准值", "上限|下限|公差")),
    "QualityInspection": ("检验标准|检验表|质量检验|检验计划", ("检验项目|检测项目|检验特性", "抽样|检验方法|判定标准", "上限|下限|公差")),
}
REVIEW = {
    "FactoryHierarchy": ["Factories", "MfgLines", "WorkCenters"],
    "ProcessParameters": ["Specs", "DataCollectionDefinitions"],
    "QualityInspection": ["检验项目", "抽样及判定规则", "DataCollectionDefinitions"],
}
EXTRAS = {
    "工作中心|workcenter": "WorkCenters：核实工序归属",
    "设备|工装|equipment|resource": "Resources / ResourceGroups：拆分设备和工装并确认身份",
    "质量|检验|控制点": "质量控制及采集：确认检查方式和判定规则",
    "参数|工艺要点": "工艺参数或作业指导：确认单位、上下限及适用步骤",
    "工时|节拍|cycletime": "工时：确认单位、批量与排程口径",
    "人员|人数": "人员需求：确认人数与资质",
    "关键工序|工序类型": "工序分类或扩展属性：核实可写字段",
}


def source_digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def business_plan(sheet, columns, rows, detection, intent, filename):
    best = detection.get("best_match") or {}
    model = best.get("entity_type")
    evidence = []
    names = [_norm(c) for c in columns]
    proposals = []
    for entity, (hint, signals) in SCENARIOS.items():
        hits = [next((c for c, n in zip(columns, names) if re.search(sig, n)), None) for sig in signals]
        hints = [key for key, text in (("工作表", sheet), ("文件名", filename), ("用户意图", intent))
                 if re.search(hint, _norm(text))]
        matched = list(dict.fromkeys(x for x in hits if x))
        if len(matched) >= 2 and (hits[0] or hints or entity == "BOMs" and hits[1]):
            proposals.append((len(matched) * 2 + len(hints), entity, matched + hints))
    proposals.sort(reverse=True)
    matched_contract = detection["status"] == "matched"
    conflict = False
    if proposals:
        _, proposed, evidence = proposals[0]
        conflict = len(proposals) > 1 and proposals[1][0] == proposals[0][0]
        if not matched_contract or proposed in REVIEW or proposed == "Workflows":
            model = proposed
        elif model != proposed:
            evidence = best.get("reasons", [])
    elif not matched_contract and (not best or best.get("confidence") == "low"
                                   or set(names) <= {"名称", "编码", "描述", "备注", "name", "description", "code"}):
        model = None
    if (model and model != best.get("entity_type")) or conflict or (not model and best):
        detection["status"] = "ambiguous"
        detection["best_match"] = None
    spec = MODEL_SPECS.get(model)
    mapping = {}
    if spec:
        from core.excel_import_models import _match_columns
        mapping, _ = _match_columns(columns, spec)
    missing = sorted(spec.required_keys - mapping.keys()) if spec else []
    unused = [c for c in columns if c not in mapping.values()]
    plans = []
    def add(entity, values, relation):
        counts = Counter(str(v).strip() for v in values if str(v).strip())
        plans.append(dict(entity=entity, role=relation, distinct_names=len(counts),
                          _names=set(counts), samples=list(counts)[:8], repeated_names=sum(n > 1 for n in counts.values())))
    def values(key):
        return [r.get(mapping.get(key), "") for r in rows]
    questions = []
    if spec:
        for field in spec.fields:
            if field.key in mapping and field.ref_entity and not field.key.endswith("revision"):
                add(field.ref_entity, values(field.key), "引用，按名称和版本核实")
        add(model, values({"Workflows": "workflow_name", "BOMs": "bom_name"}.get(model, "name")), "目标")
        questions.extend("请提供" + spec.field_map[k].label for k in missing)
    for obj in REVIEW.get(model, []):
        add(obj, [], "仅规划，需核对专用工具契约")
    stage_templates = {}
    suggested_defaults = {}
    review_notes = []
    if model == "BOMs":
        add("MaterialList", values("product_name"), "明细行，按父件及版本分组")
    if model == "Workflows":
        for col in unused:
            key = _norm(col)
            if key in ("工作中心", "workcenter"):
                add("WorkCenters", (r[col] for r in rows), "候选工作中心，未自动绑定")
            if re.search(r"设备|工装|equipment", key):
                equipment = [part.strip() for r in rows for part in re.split(r"[、；;\n+＋]", r[col]) if part.strip()]
                add("Resources", equipment, "设备或工装候选，未确认身份")
                review_notes.append("设备描述可能是型号、工装或资源组，不能直接作为实例名")
            if "节拍" in key:
                review_notes.append(f"{col} 保留原数值和单位，不能直接视作标准工时")
        suggested_defaults = {
            "workflow_name": re.sub(r"^[0-9a-f]{32}_", "", filename, flags=re.I).strip(),
            "workflow_revision": "1", "spec_revision": "1",
        }
        suggested_defaults = {k: v for k, v in suggested_defaults.items() if k not in mapping}
        steps = values("step_name")
        add("WorkflowSteps", steps, "步骤，按路线分组")
        if "spec_name" not in mapping and mapping.get("step_name"):
            source = mapping["step_name"]
            add("Operations", steps, "建议同名工序，待确认")
            add("Specs", ["SPEC_" + x for x in steps if x], "建议规范，待确认")
            stage_templates = {
                "Operations": {"fields": {"name": source}, "constants": {"thruput_reporting_level": ""}},
                "Specs": {"fields": {"operation": source}, "templates": {"name": "SPEC_{" + source + "}"},
                          "constants": {"revision": ""}},
                "Workflows": {"fields": mapping, "templates": {"spec_name": "SPEC_{" + source + "}"},
                              "constants": {k: "" for k in ("workflow_name", "workflow_revision", "spec_revision") if k not in mapping}},
            }
            questions.append("确认工序与规范命名、版本、报工层级及已有对象复用策略")
        sequence = values("sequence")
        if sequence and all(x.isdecimal() for x in sequence):
            evidence.append("数字工序号，去重后共 %d 个" % len(set(sequence)))
        questions.append("确认按序串联或存在并行、返工、汇合；通用导入只支持线性路线")
    if not model or conflict:
        questions.append("请确认业务类型和目标工作表")
    return dict(scenario=model, evidence=evidence or best.get("reasons", []),
                confidence="low" if conflict or not model else "high" if matched_contract or evidence else "medium",
                alternatives=[p[1] for p in proposals], proposed_objects=plans,
                readiness="review_only" if not spec else "needs_input" if missing or detection["status"] != "matched" else "needs_validation",
                missing_required=missing, suggested_mapping=mapping, unmapped_columns=unused,
                review_fields={c: next((v for pattern, v in EXTRAS.items() if re.search(pattern, _norm(c))), "未映射，不写入") for c in unused},
                questions=questions, stage_templates=stage_templates, executable=False,
                suggested_defaults=suggested_defaults, review_notes=review_notes, source_rows=len(rows))


def dependency_order(sheets):
    """Order references before owners. Self/cross-sheet cycles stay visible."""
    targets = {}
    for name, info in sheets.items():
        targets.setdefault(info["business_plan"]["scenario"], []).append(name)
    edges = {}
    for name, info in sheets.items():
        plan = info["business_plan"]
        refs = {s for item in plan["proposed_objects"] if item["role"].startswith("引用")
                for s in targets.get(item["entity"], []) if s != name
                and any(o["role"] == "目标" and o["_names"] & item["_names"]
                        for o in sheets[s]["business_plan"]["proposed_objects"])}
        plan["depends_on_sheets"] = sorted(refs)
        edges[name] = refs
    ordered = []
    while edges:
        ready = [s for s, refs in edges.items() if not refs.difference(ordered)]
        if not ready:
            break
        ready.sort(key=lambda s: (sheets[s]["detection"].get("best_match") or {}).get("dependency_level", 100))
        ordered.append(ready[0])
        del edges[ready[0]]
    for info in sheets.values():
        for item in info["business_plan"]["proposed_objects"]:
            item.pop("_names")
    return ordered, sorted(edges)


def apply_rules(frame, spec, fields, options):
    """Materialize explicitly provided constants/templates only. Never evaluate expressions."""
    source = set(frame.columns)
    used = set()
    rules = {}
    for mode in ("constants", "templates"):
        values = options.get(mode, {})
        if not isinstance(values, dict):
            raise ValueError(f"{mode} 须为对象")
        for key, value in values.items():
            if key in fields or key not in spec.field_map:
                raise ValueError(f"规则与列映射冲突或字段无效：{key}")
            if not isinstance(value, (str, int, float)) or not str(value).strip():
                raise ValueError(f"请确认并提供 {key} 的值")
            value = str(value).strip()
            col = "__import_" + key
            if col in source:
                raise ValueError("源表列名与计算字段冲突")
            if mode == "templates":
                refs = re.findall(r"\{([^{}]+)\}", value)
                if not refs or set(refs) - source or re.search(r"[{}]", re.sub(r"\{[^{}]+\}", "", value)):
                    raise ValueError(f"模板须使用原始列名，如 SPEC_{{工序名称}}：{key}")
                used.update(refs)
                def render(row):
                    def lookup(m):
                        text = str(row[m[1]]).strip()
                        if not text:
                            raise ValueError(f"模板 {key} 引用空单元格：{m[1]}")
                        return text
                    return re.sub(r"\{([^{}]+)\}", lookup, value)
                frame[col] = frame.apply(render, axis=1)
            else:
                frame[col] = value
            fields[key] = col
            rules[key] = {mode: value}
    return rules, used


def expand_merges(book, target, frame):
    """Read only declared XLSX merges, never forward-fill unrelated blank cells."""
    from openpyxl.utils.cell import range_boundaries
    from xml.etree.ElementTree import iterparse
    sheet = book[target]
    if not hasattr(sheet, "_worksheet_path"):
        return []
    ranges = []
    with book._archive.open(sheet._worksheet_path) as handle:
        for _, elem in iterparse(handle, events=("end",)):
            if elem.tag.endswith("}mergeCell"):
                x, y, end_x, end_y = range_boundaries(elem.attrib["ref"])
                if x <= len(frame.columns) and y <= len(frame):
                    ranges.append((x, y, end_x, end_y))
            elem.clear()
    # Only inherit vertical cells. A horizontal banner does not assign data to its neighbours.
    for x, y, end_x, end_y in ranges:
        if x == end_x:
            frame.iloc[y-1:min(end_y, len(frame)), x-1] = frame.iloc[y-1, x-1]
    return ranges


def combine_headers(raw, merges):
    """Disambiguate grouped name/revision columns with their parent label."""
    for x, y, end_x, end_y in merges:
        if y != end_y or x == end_x or y >= min(len(raw), 31):
            continue
        parent = str(raw[y-1][x-1]).strip()
        if not parent or len(parent) > 16 or _norm(parent) not in {"工艺路线", "路线", "规范", "规格", "产品", "工艺规范", "工序", "物料", "子件", "bom", "workflow", "spec", "product", "operation"}:
            continue
        for j in range(x-1, min(end_x, len(raw[y]))):
            child = str(raw[y][j]).strip()
            if _norm(child) in {"名称", "版本", "编码", "name", "rev", "revision", "编号"}:
                raw[y][j] = parent + child

