"""Bounded read-only composition. All child calls use the original domain validators."""
import re
import asyncio
import inspect

from core.detail_contract import decode, pending, references, state
from core.http_client import BoundSessionChanged
from core.tool_catalog import TOOL_POLICIES
from tools.modeling_details import _details, raw_json

MODELS = {"Specs": "get_spec", "Operations": "get_operation", "Products": "get_product",
          "MfgOrders": "get_mfgorder"}
LABELS = dict(zip(MODELS.values(), ("工艺规范", "工序", "产品", "工单")))
LABELS.update({
    "get_workflow": "工艺路线", "get_bom_details": "物料清单", "get_container_details": "容器",
    "get_resource_details": "设备", "get_resource_group_details": "设备组",
    "get_quality_object_details": "质量对象", "get_nonconformance_report": "不合格报告",
    "get_sampling_lot_details": "抽样批", "get_data_collection_details": "采集定义",
    "get_catalog_item": "目录对象", "get_factory_modeling_object": "工厂建模",
    "get_quality_reference_details": "质量配置", "get_producttype": "产品类型",
    "get_mfgline": "生产线", "get_uom": "计量单位", "get_container_level": "容器层级",
    "get_sampling_reference_definition": "抽样定义", "get_inspection_test_definition": "检验定义",
    "get_component_requirement": "物料需求",
})


def identifier(ref):
    if isinstance(ref, dict):
        return ref.get("InstanceId") or ref.get("InstanceID") or ref.get("instance_id")


async def operation_specs(instance_id):
    from tools.production_reporting import query_rows
    if not isinstance(instance_id, str) or not re.fullmatch("[a-fA-F0-9]{16}", instance_id):
        raise ValueError("工序实例 ID 无效")
    rows = await query_rows(
        "SELECT TOP 51 s.SpecId,b.SpecName,s.SpecRevision,s.OperationId "
        "FROM Spec s LEFT JOIN SpecBase b ON s.SpecBaseId=b.SpecBaseId "
        f"WHERE s.OperationId='{instance_id}' ORDER BY s.SpecId")
    if any(str(row.get("OperationId")).lower() != instance_id.lower() or
           not all(row.get(k) for k in ("SpecId", "SpecName", "SpecRevision")) for row in rows):
        raise ValueError("关联规范身份不完整")
    return raw_json({"data": rows[:50], "complete": len(rows) <= 50,
                     "note": "仅含直接关联的工艺规范。核查用料还需产品版本或工单。"})


async def component_boms(lines):
    """Resolve one additional BOM level, with a shared request cap and no guessed revisions."""
    from tools.boms import materials
    from tools.process_context import ReadContext
    ctx = ReadContext(max_requests=20)
    rows = []
    complete = len(lines) <= 10
    for line in lines[:10]:
        item = {"line": line.get("Name")}
        rows.append(item)
        try:
            product = await ctx.resolve("Products", line.get("Product"))
            item["product"] = {k: product.get(k) for k in ("InstanceID", "Name", "Revision")}
            if product.get("BOM"):
                child = await materials(ctx, "BOMs", product["BOM"], limit=20)
                item["bom"] = child
                complete = complete and child.get("complete") is True
            else:
                item["bom_state"] = "null" if "BOM" in product else "not_returned"
                complete = False
        except BoundSessionChanged:
            raise
        except (ValueError, OSError):
            item["bom_state"] = "failed"
            complete = False
    return raw_json({"data": rows, "complete": complete, "scope": "当前页前10行的下一级产品及物料清单"})


def routes(tool, args, root, data):
    from tools import (boms, collection_history, component_issue, container_inquiry, container_trace,
                       operations, order_progress, process_context, production_reporting, quality,
                       quality_lot_execution, resource_operations, resources, spec_context, workflow_steps)
    quality_ref = data.get("QualityObject") or {}
    name = (data.get("Name") or data.get("name") or data.get("NonconformanceReportName")
            or quality_ref.get("Name") or args.get("name"))
    key = identifier(data) or args.get("instance_id") or args.get("key")
    if tool == "get_operation":
        yield "deep", operation_specs, dict(instance_id=key)
    elif tool == "get_bom_details" and isinstance(data.get("MaterialList"), list):
        yield "deep", component_boms, dict(lines=data["MaterialList"])
    elif tool == "get_workflow":
        yield "full", workflow_steps.list_workflow_steps, dict(workflow_id=args["key"])
        yield "deep", process_context.get_workflow_structure, dict(workflow_id=args["key"], max_depth=2)
    elif tool == "get_spec":
        op = data.get("Operation")
        if identifier(op):
            yield "deep", operations.get_operation, dict(key=identifier(op), view="full")
        if name and data.get("Revision"):
            yield "deep", spec_context.get_spec_usage, dict(spec_name=name, spec_revision=data["Revision"])
        yield "deep", resources.get_spec_resource_context, dict(instance_id=key)
    elif tool in ("get_product", "get_mfgorder"):
        product = data if tool == "get_product" else data.get("Product")
        prod_id = identifier(product)
        if tool == "get_mfgorder" and name:
            yield "deep", order_progress.get_mfgorder_progress, dict(mfgorder_name=name, include_history=False)
            yield "deep", production_reporting.get_mfgorder_production_summary, dict(mfgorder_name=name)
        if prod_id:
            yield "deep", boms.get_product_material_requirements, dict(
                instance_id=prod_id, mfgorder_name=name if tool == "get_mfgorder" else "")
            yield "deep", process_context.get_product_process, dict(product_id=prod_id, max_depth=2)
    elif tool == "get_container_details":
        ref = dict(container_name=args["container_name"], container_instance_id=root.get("container_instance_id")
                   or args.get("container_instance_id"))
        if ref["container_instance_id"]:
            yield "full", container_inquiry.get_container_details, dict(**ref, view="info")
            for fn in (container_inquiry.get_container_history, container_trace.get_container_trace,
                       quality.get_container_quality_context, component_issue.get_component_issue_history,
                       collection_history.get_container_collection_history):
                yield "deep", fn, dict(**ref, limit=10)
    elif tool == "get_resource_details" and name:
        ref = dict(resource_name=name, resource_instance_id=key)
        yield "deep", resource_operations.get_resource_operational_state, ref
        yield "deep", resource_operations.get_resource_history, dict(**ref, limit=10)
        yield "deep", resource_operations.get_resource_throughput_history, dict(**ref, limit=10)
        yield "deep", resource_operations.get_resource_collection_history, dict(**ref, limit=10)
    elif tool in ("get_nonconformance_report", "get_quality_object_details") and name:
        kind = "ncr" if tool == "get_nonconformance_report" else "quality_object"
        yield "deep", quality.get_quality_history, dict(kind=kind, name=name, instance_id=args.get("instance_id") or identifier(quality_ref) or data.get("NonconformanceReportId"))
    elif tool == "get_sampling_lot_details" and (args.get("lot_name") or data.get("MfgLotName")):
        yield "deep", quality_lot_execution.get_sampling_lot_history, dict(
            lot_name=args["lot_name"] or data["MfgLotName"], lot_instance_id=args.get("lot_instance_id") or data.get("MfgLotId"))
    elif tool in ("get_quality_reference_details", "get_resource_group_details",
                  "get_factory_modeling_object", "get_data_collection_details", "get_catalog_item"):
        from tools import catalog_modeling, data_collection, factory_modeling, modeling_usage
        supported = {"get_catalog_item": (args.get("entity"), modeling_usage.CATALOG),
                     "get_factory_modeling_object": (args.get("entity"), modeling_usage.FACTORY),
                     "get_quality_reference_details": (args.get("kind"), modeling_usage.QUALITY)}
        if tool in supported and supported[tool][0] not in supported[tool][1]:
            return
        fn = {"get_quality_reference_details": quality.get_quality_reference_details,
              "get_resource_group_details": resources.get_resource_group_details,
              "get_factory_modeling_object": factory_modeling.get_factory_modeling_object,
              "get_data_collection_details": data_collection.get_data_collection_details,
              "get_catalog_item": catalog_modeling.get_catalog_item}[tool]
        view = "change_impact" if tool == "get_data_collection_details" else "where_used"
        params = dict(args, view=view)
        if view == "change_impact":
            params.update(offset=0, limit=50)
        elif view == "where_used":
            for field in ("include_details", "detail_fields"):
                params.pop(field, None)
        yield "deep", fn, params


async def model_view(entity, key, view, offset, limit):
    raw = await _details(entity, key, "full", offset, limit)
    return await compose(MODELS[entity], {"key": key}, view, decode(raw))


async def read_view(fn, supplied):
    args = {k: supplied[k] for k in inspect.signature(fn).parameters if k != "view"}
    tool = fn.__name__
    options = dict(args)
    if tool == "get_workflow":
        options.pop("offset")
        options.pop("limit")
    flags = {"get_resource_details": "include_maintenance", "get_component_requirement": "include_return_balance",
             "get_quality_reference_details": "include_details", "get_uom": "include_usage"}
    if tool in flags:
        options[flags[tool]] = True
    if tool == "get_catalog_item":
        from tools import catalog_modeling as catalog
        entity = args["entity"]
        if args.get("detail_fields") is None and not args.get("concrete_entity"):
            if entity in catalog.IDENTITY_ENTITIES:
                options["detail_fields"] = [*catalog.IDENTITY_METADATA.values(),
                                            *catalog.IDENTITY_CONFIGURATION.get(entity, ()),
                                            *catalog.IDENTITY_COLLECTIONS.get(entity, {}).values()]
            elif entity in catalog.DETAIL_COLLECTIONS or entity in catalog.members.FIELDS:
                options["include_details"] = True
    root = decode(await fn(**options))
    if root.get("error") and options != args and tool != "get_workflow":
        # Preserve the domain-approved root projection if an optional expansion fails.
        base = decode(await fn(**args))
        if not base.get("error") and base.get("data"):
            root = base
            root["complete"] = False
            root.setdefault("warnings", []).append("明细展开失败，已保留基础查询结果。")
            root.setdefault("coverage", {}).setdefault("sections", {})["expanded_details"] = "failed"
    return await compose(tool, args, supplied["view"], root)


async def compose(tool, args, view, root):
    if root.get("error") or root.get("ErrorCode") or root.get("success") is False or root.get("ok") is False:
        return raw_json(dict(root, complete=False))
    if root.get("found") is False and root.get("data") is None:
        return raw_json(dict(root, view=view, coverage={"scope": "requested_identity", "result": "empty"}))
    if "data" not in root:
        root = {"data": root, "complete": not pending(root)}
    data = root["data"]
    if not isinstance(data, dict):
        return raw_json(dict(root, complete=False, error="主对象结构不完整，未展开关联。"))
    if (identifier(data) and re.fullmatch("[0-9a-fA-F]{16}", args.get("key") or "")
            and str(identifier(data)).casefold() != args["key"].casefold()):
        return raw_json({"error": "请求和返回对象身份冲突。", "complete": False,
                         "coverage": {"result": "identity_mismatch"}})
    root.setdefault("source", tool)
    root["view"] = view
    if not data:
        root["complete"] = False
    root["complete"] = root.get("complete", True) is True and not pending(root)
    if not isinstance(root.get("warnings"), list):
        root["warnings"] = [str(root["warnings"])] if root.get("warnings") else []
    if not isinstance(root.get("coverage", {}), dict):
        root["native_coverage"] = root.pop("coverage")
    coverage = root.setdefault("coverage", {})
    coverage.setdefault("sections", {k: state(v) for k, v in data.items() if isinstance(v, list)})
    coverage.setdefault("root_null_fields", [k for k, v in data.items() if v is None])
    coverage["scope"] = "selected_view"
    coverage["supplementary"] = {k: "partial" if pending(root[k]) else state(root[k])
                                 for k in ("maintenance", "containers", "samples", "availability",
                                           "scheduling_summary", "field_states", "unknown_fields", "usage")
                                 if k in root}
    links = coverage["relations"] = {}
    evidence = root["related"] = {}
    if view in ("related", "deep"):
        root["references"], clipped = references(data)
        if clipped:
            root["complete"] = False
            root["warnings"].append("引用索引超过80条，请按原始明细分页核查。")
    if tool == "get_container_details" and not (root.get("container_instance_id") or args.get("container_instance_id")):
        links["container_identity"] = "not_returned"
        root["complete"] = False
    if view == "deep" and tool == "get_mfgorder" and not identifier(data.get("Product")):
        links["product"] = "not_returned"
        root["complete"] = False
    if view == "deep" and tool == "get_spec" and not identifier(data.get("Operation")):
        links["operation"] = "not_returned"
        root["complete"] = False
    budget = 80000 - len(raw_json(root))
    deadline = asyncio.get_running_loop().time() + 55
    for level, fn, params in routes(tool, args, root, data):
        name = fn.__name__
        if level == "deep" and view != "deep":
            links[name] = "not_requested"
            continue
        if fn not in (operation_specs, component_boms) and TOOL_POLICIES[name].effect != "read":
            raise RuntimeError("Non-read detail route")
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0 or budget < 1000:
            links[name] = "not_requested"
            root["warnings"].append(f"已到查询上限，请单独调用 {name}。")
            root["complete"] = False
            continue
        try:
            raw = await asyncio.wait_for(fn(**params), remaining)
            child = decode(raw)
        except BoundSessionChanged:
            raise
        except (ValueError, TypeError, OSError, KeyError):
            child = {"error": "关联读取失败，请单独核查。"}
        if name == "list_workflow_steps" and isinstance(child.get("steps"), list):
            start, size = args.get("offset", 0), args.get("limit", 100)
            steps = child["steps"]
            child["steps"] = steps[start:start+size]
            root.setdefault("pages", {})["steps"] = {
                "offset": start, "available_count": len(steps), "returned_count": len(child["steps"]),
                "next_offset": start + size if start + size < len(steps) else None}
            if start or len(steps) > size or child.get("standard_route_complete") is False:
                child["complete"] = False
        failed = child.get("error") or child.get("ErrorCode") or child.get("ok") is False
        status = "failed" if failed else "partial" if pending(child) else state(child.get("data", child))
        if len(raw_json(child)) > budget:
            child = {"note": "关联结果超过限制，请单独调用并分页。"}
            status = "partial"
        evidence[name] = {"arguments": args if fn in (component_boms, operation_specs) else params, "result": child}
        budget -= len(raw_json(evidence[name]))
        links[name] = status
        if status not in ("returned", "empty"):
            root["complete"] = False
    if view == "deep" and tool == "get_uom" and root.get("usage") is not None:
        links["usage"] = coverage["supplementary"]["usage"]
    if view == "deep" and not links:
        links["cross_object"] = "unsupported"
        root["complete"] = False
        root["warnings"].append("未建立可验证的自动关联路径，请依据引用和业务上下文调用专项查询。")
    root["scope_note"] = "仅覆盖当前视图列出的字段及关联。未请求、空值或读取失败均不能证明业务数据不存在。"
    encoded = raw_json(root)
    if len(encoded) > 80000:
        return raw_json({"source": root["source"], "view": view, "complete": False,
                         "error": "详情超过输出限制。请缩小分页、改用基础视图或单独请求关联明细。"})
    return encoded

