"""Additive input adapters for standard HTTP discovery and dispatch only."""

import json
import re
from contextvars import ContextVar

from fastmcp.exceptions import ToolError


class InputError(ToolError):
    """A rejected standard input, before submission."""


# Set only around a standard HTTP call, never during an Agent or legacy call.
strict_inputs = ContextVar("strict_mcp_inputs", default=False)

ENTITIES = {
    "get_spec": "Specs", "get_operation": "Operations", "get_product": "Products",
    "get_workflow": "Workflows", "get_mfgorder": "MfgOrders", "get_mfgline": "MfgLines",
    "get_producttype": "ProductTypes", "get_uom": "UOMs",
    "get_container_level": "ContainerLevels", "get_numbering_rule": "NumberingRules",
}
REVISIONED = {"get_spec", "get_product", "get_workflow"}
JSON_TYPES = {
    "body_json": ("object",), "mapping_json": ("object",),
    "parameters_json": ("object", "array"), "route_json": ("array",),
    "step_names_json": ("array",),
}
ID_PATTERN = r"^[0-9a-fA-F]{16}$"
ARRAY_ITEMS = {
    "step_names_json": {"type": "string", "minLength": 1},
    "route_json": {"anyOf": [
        {"type": "string", "minLength": 1},
        {"type": "object", "properties": {field: {"type": "string"} for field in
         ("step_name", "name", "spec_name", "spec_revision")},
         "anyOf": [{"required": ["step_name"]}, {"required": ["name"]}]},
    ]},
    "parameters_json": {"type": "object", "required": ["name"],
                        "properties": {"name": {"type": "string", "minLength": 1},
                                       "value": {"type": ["string", "number", "boolean", "null"]}}},
}

# Native page sizes are not interchangeable. Keep the smaller business limits
# visible so a model need not discover them via a failed request.
PAGE_LIMITS = {
    "search_camstar_read_tools": 10, "get_container_inspection_tasks": 20,
    "get_mfgorder_progress": 200, "get_spec_documents": 20, "get_spec_transaction_requirements": 20,
    "get_bom_change_plan": 50, "get_container_trace": 50, "get_current_sampling_status": 50,
    "get_spec_usage": 50, "list_approval_date_delegations": 50, "get_mfg_operation_comments": 50,
    "list_export_import_queue": 50, "list_production_reasons": 100,
    "get_spec": 200, "get_operation": 200, "get_product": 200, "get_mfgorder": 200,
    "get_bom_details": 200, "get_product_material_requirements": 200, "get_data_collection_details": 200,
    "list_factory_hierarchy": 500,
}

# Single source of truth for default page sizes shared by tools, EvidenceTrail, and hints.
PAGE_DEFAULTS = {
    "search_camstar_read_tools": 5,
    "get_container_inspection_tasks": 10,
    "get_mfgorder_progress": 50,
    "get_spec_documents": 20,
    "get_spec_transaction_requirements": 20,
}


def page_max_limit(name: str, fallback: int = 100) -> int:
    return PAGE_LIMITS.get(name, fallback)


def page_default_limit(name: str, fallback: int = 10) -> int:
    return PAGE_DEFAULTS.get(name, fallback)


def page_contract(name: str, default_fallback: int = 10, max_fallback: int = 100) -> dict[str, int]:
    return {
        "default_limit": page_default_limit(name, default_fallback),
        "max_limit": page_max_limit(name, max_fallback),
    }


def _describe(prop, text):
    return {**prop, "description": (text + " " + prop.get("description", "")).rstrip()}


def standard_definition(name, schema, description):
    """Project the callable schema without editing the shared FastMCP tool."""
    props = dict(schema["properties"])
    result = {**schema, "properties": props}
    for field, explanation in (
        ("maintenance_class_name", "仅保养类名称，去掉后面的编号标签及实例 ID。"),
        ("maintenance_class_id", "仅保养类的实例 ID，与名称分开。"),
        ("instance_id", "目标对象的实例 ID。"),
        ("expected_name", "用于核对原对象的名称，不是新名称。"),
        ("expected_revision", "用于核对原对象的版本。"),
        ("container_instance_id", "目标容器的实例 ID，同名容器须核对该 ID。"),
    ):
        if field in props:
            props[field] = _describe(props[field], explanation)
    if "key" in props:
        props["key"] = _describe(props["key"], "原路径键。优先用查询返回的目标 InstanceID。")
        props["key"]["minLength"] = 1
        props["instance_id"] = {"type": "string", "pattern": ID_PATTERN,
                                "description": "目标的 16 位十六进制 InstanceID，可代替 key。"}
        result["required"] = [k for k in schema.get("required", []) if k != "key"]
        alternatives = [{"required": ["key"]}, {"required": ["instance_id"]}]
        if name in ENTITIES:
            props["name"] = {"type": "string", "minLength": 1, "description": "精确业务名称，不能和 ID 混用。"}
            conflicts = [{"required": ["name", field]} for field in ("key", "instance_id")]
            if name in REVISIONED:
                props["revision"] = {"type": "string", "minLength": 1, "description": "固定版本，不能同时选当前版本。"}
                props["use_ror"] = {"type": "boolean", "description": "仅按名称查当前记录版本时传 true。"}
                alternatives += [{"required": ["name", "revision"]},
                                 {"required": ["name", "use_ror"], "properties": {"use_ror": {"const": True}}}]
                conflicts += [{"required": [field], "not": {"required": ["name"]}}
                              for field in ("revision", "use_ror")]
                conflicts.append({"required": ["revision", "use_ror"], "properties": {"use_ror": {"const": True}}})
                description += "按 key、instance_id、name + revision 或 name + use_ror=true 定位。"
            else:
                alternatives.append({"required": ["name"]})
                description += "按 key、instance_id 或精确 name 定位。"
            result["not"] = {"anyOf": conflicts}
        elif "name" in props and name.startswith("update_"):
            props["name"] = _describe(props["name"], "这是要写入的新名称，不能用来定位原对象。")
        result["anyOf"] = alternatives

    if "top" in props and "skip" in props:
        props["limit"] = {"type": "integer", "minimum": 1, "description": "每页条数，兼容 top。"}
        props["offset"] = {"type": "integer", "minimum": 0, "description": "从 0 起跳过的条数，兼容 skip。"}
    elif "start_row" in props:
        props["offset"] = {"type": "integer", "minimum": 0, "description": "从 0 起，等于 start_row 减 1。"}
    elif "choice_offset" in props:
        props["offset"] = {"type": "integer", "minimum": 0, "description": "候选值页起点，兼容 choice_offset。"}
    for key, minimum in (("offset", 0), ("limit", 1), ("choice_offset", 0), ("start_row", 1),
                         ("container_offset", 0), ("sample_offset", 0)):
        if key in props:
            props[key] = {"minimum": minimum, **props[key]}
    if "offset" in props and "description" not in props["offset"]:
        props["offset"] = _describe(props["offset"], "从 0 起跳过的条数，不是页码。")
    if "limit" in props and ("top" not in props or name in PAGE_LIMITS):
        props["limit"]["maximum"] = PAGE_LIMITS.get(name, 100)

    for key in JSON_TYPES.keys() & props.keys():
        old = props[key]
        choices = list(old.get("anyOf", [{"type": "string"}]))
        for kind in JSON_TYPES[key]:
            option = {"type": kind}
            if kind == "array":
                option["items"] = ARRAY_ITEMS[key]
                if key != "parameters_json":
                    option["minItems"] = 1
            elif key == "mapping_json" and name == "preview_excel_import":
                option["properties"] = {
                    "fields": {"type": "object", "description": "逻辑字段对应原始列名"},
                    "constants": {"type": "object", "description": "已确认的固定值"},
                    "templates": {"type": "object", "description": "仅允许 {原始列名} 占位符"},
                    "source_digest": {"type": "string", "description": "inspect_excel_import 返回的文件摘要"},
                    "reuse_existing": {"type": "boolean", "description": "仅复用字段一致的已有主数据"},
                }
            elif key == "mapping_json":
                option.update(required=["fields"], properties={
                    "fields": {"type": "object", "required": [
                        "workflow_name", "workflow_revision", "step_name", "spec_name"]}})
            choices.append(option)
        label = {"body_json": "对象", "mapping_json": "映射对象", "parameters_json": "对象或参数数组",
                 "route_json": "步骤名或步骤对象组成的数组", "step_names_json": "步骤名称数组"}[key]
        props[key] = _describe({**old, "anyOf": choices}, f"直接传{label}，兼容 JSON 字符串。")
        props[key].pop("type", None)
    if "body_json" in props:
        description = description.replace("重名时 JSON 优先", "同名异值拒绝")
        props["body_json"]["description"] += " 不要与显式参数重复指定字段。"
    return result, description


def _unique(pairs):
    result = {}
    seen = set()
    for key, value in pairs:
        if key.casefold() in seen:
            raise InputError(f"重复字段 {key}，请只提供一次。")
        seen.add(key.casefold())
        result[key] = value
    return result


def _json_argument(key, raw):
    try:
        text = raw if isinstance(raw, str) else json.dumps(raw, ensure_ascii=False, allow_nan=False)
        value = json.loads(text, object_pairs_hook=_unique)
        json.dumps(value, allow_nan=False)  # Reject NaN, Infinity and overflowing exponents in text.
    except (TypeError, ValueError, RecursionError) as exc:
        raise InputError(f"{key} 不是有效 JSON，请直接传结构化值。") from exc
    kind = "object" if isinstance(value, dict) else "array" if isinstance(value, list) else None
    if kind not in JSON_TYPES[key]:
        raise InputError(f"{key} 需要 {' 或 '.join(JSON_TYPES[key])}，请勿双重编码。")
    if kind == "array":
        from jsonschema import Draft202012Validator
        validator = Draft202012Validator(ARRAY_ITEMS[key])
        if not value and key != "parameters_json":
            raise InputError(f"{key} 数组不能为空。")
        for i, item in enumerate(value):
            if not validator.is_valid(item):
                raise InputError(f"{key}[{i}] 与参数结构不符，请核对字段和类型。")
            if key == "route_json" and isinstance(item, dict):
                if "step_name" in item and "name" in item and item["step_name"] != item["name"]:
                    raise InputError(f"{key}[{i}] 的 step_name 与 name 冲突。")
                if not (item.get("step_name") or item.get("name") or "").strip():
                    raise InputError(f"{key}[{i}] 的步骤名不能为空。")
            if isinstance(item, str) and not item.strip():
                raise InputError(f"{key}[{i}] 的步骤名不能为空。")
    return text


def _equal(left, right):
    if isinstance(left, dict) and isinstance(right, dict):
        a = {k.casefold(): v for k, v in left.items()}
        b = {k.casefold(): v for k, v in right.items()}
        return a.keys() == b.keys() and all(_equal(a[k], b[k]) for k in a)
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(_equal(x, y) for x, y in zip(left, right))
    # Python considers True == 1. JSON booleans must not alias quantities.
    return isinstance(left, bool) == isinstance(right, bool) and left == right


def checked_extra(payload, extra, *, recursive=False, path="body_json"):
    """Compare the actual wire fields after named arguments have been mapped."""
    if not strict_inputs.get():
        return extra
    keys = {k.casefold(): k for k in payload}
    remaining = {}
    for key, value in extra.items():
        original = keys.get(key.casefold())
        if original is None:
            remaining[key] = value
            continue
        current = payload[original]
        if _equal(current, value):
            continue
        if recursive and isinstance(current, dict) and isinstance(value, dict):
            nested = checked_extra(current, value, recursive=True, path=f"{path}.{original}")
            if "name" in {k.casefold() for k in current} and any(
                k.casefold() == "instanceid" or (k.casefold() == "useror" and v is True)
                for k, v in nested.items()
            ):
                raise InputError(f"{path}.{original} 不可用 JSON 改写已指定的引用身份。")
            if nested:
                remaining[key] = nested
        else:
            raise InputError(f"{path}.{original} 与显式参数冲突，请只保留一种输入。")
    return remaining


def _page(args, alias, native, shift=0):
    if alias not in args:
        return
    value = args.pop(alias) + shift
    if native in args and (type(args[native]) is not int or args[native] != value):
        raise InputError(f"{alias} 与 {native} 分页冲突，请只传一组。")
    args[native] = value


async def _resolve_name(name, args):
    from tools.modeling_details import _has_next_link
    from tools.process_context import ReadContext

    if "key" in args or "instance_id" in args:
        raise InputError("按名称定位时请勿同时传 key 或 instance_id。")
    target = args.pop("name", None)
    if not isinstance(target, str) or not target.strip():
        raise InputError("请提供非空 name 或目标 InstanceID。")
    expected = {"Name": target}
    if name in REVISIONED:
        revision = args.pop("revision", None)
        current = args.pop("use_ror", False)
        if type(current) is not bool or (current and revision is not None):
            raise InputError("固定 revision 与 use_ror=true 不能同时使用。")
        if current:
            expected["IsRevOfRcd"] = True
        elif isinstance(revision, str) and revision.strip():
            expected["Revision"] = revision
        else:
            raise InputError("按名称查询版本对象须提供 revision 或 use_ror=true。")
    elif "revision" in args or "use_ror" in args:
        raise InputError("该对象不接受版本参数。")

    def literal(value):
        return "true" if value is True else "'" + value.replace("'", "''") + "'"

    expression = " and ".join(f"{k} eq {literal(v)}" for k, v in expected.items())
    try:
        found = await ReadContext(1).get(ENTITIES[name], params={"$filter": expression, "$top": 2})
    except ValueError as exc:
        raise InputError("名称解析失败，未获取目标。请核对名称或使用 instance_id。") from exc
    rows = found.get("value")
    if (not isinstance(rows, list) or len(rows) != 1 or _has_next_link(found)
            or found.get("@odata.count", 1) not in (1, "1")):
        raise InputError("未唯一匹配目标，请用列表工具核对名称、版本和 InstanceID。")
    row = rows[0]
    if not isinstance(row, dict) or any(not _equal(row.get(k), v) for k, v in expected.items()):
        raise InputError("返回的对象身份与查询条件不符，请核对 InstanceID。")
    identity = row.get("InstanceID")
    if not isinstance(identity, str) or not re.fullmatch(ID_PATTERN, identity):
        raise InputError("无法确定返回对象的 InstanceID。")
    args["key"] = identity


async def normalize_arguments(name, arguments, properties):
    """Translate the advertised standard inputs to the unchanged Python signature."""
    args = dict(arguments)
    for key in JSON_TYPES.keys() & properties.keys() & args.keys():
        if args[key] is not None and args[key] != "":
            args[key] = _json_argument(key, args[key])
    for k in ("offset", "limit", "choice_offset", "start_row", "container_offset", "sample_offset"):
        if k in args and (k in properties or k in {"offset", "limit"}):
            if type(args[k]) is not int or args[k] < (1 if k in {"limit", "start_row"} else 0):
                raise InputError(f"{k} 须为有效分页整数，offset 从 0 起，limit 和 start_row 从 1 起。")
    if "limit" in args and ("limit" in properties or name in PAGE_LIMITS):
        maximum = PAGE_LIMITS.get(name, 100)
        if args["limit"] > maximum:
            raise InputError(f"{name} 的 limit 范围为 1..{maximum}。")
    if "top" in properties and "skip" in properties:
        _page(args, "offset", "skip")
        _page(args, "limit", "top")
        for field in ("top", "skip"):
            value = args.get(field)
            if value is not None and (type(value) is not int or value < 0):
                raise InputError(f"{field} 须为非负整数。")
    elif "start_row" in properties:
        _page(args, "offset", "start_row", 1)
    elif "choice_offset" in properties:
        _page(args, "offset", "choice_offset")
    if "key" in properties:
        if name in ENTITIES and {"name", "revision", "use_ror"} & args.keys():
            await _resolve_name(name, args)
        if "instance_id" in args:
            identity = args.pop("instance_id")
            if not isinstance(identity, str) or not re.fullmatch(ID_PATTERN, identity):
                raise InputError("instance_id 须为 16 位十六进制 InstanceID。")
            if "key" in args and args["key"] != identity:
                raise InputError("key 与 instance_id 指向不同目标。")
            args["key"] = identity
        if not isinstance(args.get("key"), str) or not args["key"].strip():
            raise InputError("请用 key 或 instance_id 明确目标。修改时 name 表示新名称。")
    return args
