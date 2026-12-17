"""Refresh uniquely identified detail queries through the normal chat tool executor."""
import json
import re
from uuid import uuid4

_TYPES = {"spec": "spec", "工艺规范": "spec", "工艺规格": "spec", "operation": "operation",
          "工序": "operation", "workflow": "workflow", "工艺路线": "workflow", "产品": "product", "product": "product", "工单": "mfgorder", "mfgorder": "mfgorder"}
_NAMED = {
    "设备": ("get_resource_details", "name"), "容器": ("get_container_details", "container_name"),
    "质量事件": ("get_quality_object_details", "name"), "不合格报告": ("get_nonconformance_report", "name"),
    "抽样批": ("get_sampling_lot_details", "lot_name"), "设备组": ("get_resource_group_details", "name"),
}
_NAMED_QUERY = re.compile(r"(?:请|帮我|查询|查看|显示|给我|一下|\s)*(" + "|".join(_NAMED) +
                          r")\s*([a-z0-9][a-z0-9_.-]{2,})\s*的?\s*(?:详细信息|详情|完整属性|配置明细|详细配置)[。？?！! ]*", re.I)
_QUERY = re.compile(r"(?:请|帮我|查询|查看|显示|给我|一下|\s)*(?:(工艺规范|工艺规格|工艺路线|workflow|工序|产品|工单|spec|operation|product|mfgorder)\s*)?"
                    r"([a-z0-9][a-z0-9_.-]{2,})\s*的?\s*(?:详细信息|详情|完整属性|配置明细|详细配置)[。？?！! ]*", re.I)


def _payload(message):
    try:
        value = json.loads(message.get("content") or "{}")
    except (ValueError, TypeError):
        return {}
    if not isinstance(value, dict) or value.get("error") or value.get("ErrorCode"):
        return {}
    return value


def _identity(row):
    if isinstance(row, dict):
        key = row.get("InstanceID") or row.get("InstanceId") or row.get("instance_id")
        if isinstance(key, str) and re.fullmatch("[0-9a-fA-F]{16}", key):
            return key


def _objects(message):
    name = message.get("name", "").removesuffix("_details")
    body = _payload(message)
    data = body.get("data", body)
    if not isinstance(data, dict):
        return
    for kind in set(_TYPES.values()):
        if name == "get_" + kind:
            yield kind, data
            if kind == "spec":
                yield "operation", data.get("Operation")
        if name == "list_" + kind + "s" and isinstance(data.get("value"), list):
            for row in data["value"]:
                yield kind, row
    if name == "list_workflow_steps" and isinstance(data.get("steps"), list):
        yield "workflow", data.get("workflow")
        for step in data["steps"]:
            if isinstance(step, dict):
                for kind in ("spec", "operation"):
                    yield kind, step.get(kind)


def next_detail_call(messages, tools):
    index = next((i for i in reversed(range(len(messages))) if messages[i].get("role") == "user"), None)
    if index is None:
        return
    query = str(messages[index].get("content", "")).strip()
    match = _QUERY.fullmatch(query)
    named = _NAMED_QUERY.fullmatch(query)
    if not match and not named:
        return
    available = {t.get("function", {}).get("name") for t in tools}
    current = [m for m in messages[index+1:] if m.get("role") == "tool"]

    def plan(name, /, **args):
        if name in available:
            return {"id": "call_" + uuid4().hex, "type": "function",
                    "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}

    if named:
        if not current:
            fn, arg = _NAMED[named[1]]
            return plan(fn, **{arg: named[2]}, view="full")
        return
    kind = _TYPES.get((match[1] or "").lower())
    target = match[2]
    if current:
        last = current[-1]
        if last.get("name") in ("get_spec", "get_spec_details") and kind in (None, "spec"):
            data = _payload(last).get("data")
            if isinstance(data, dict) and data.get("Name") == target:
                key = _identity(data.get("Operation"))
                if key and not any(m.get("name") in ("get_operation", "get_operation_details") for m in current):
                    return plan("get_operation", key=key, view="full")
        if len(current) != 1 or not kind or last.get("name") != "list_" + kind + "s":
            return
    history = current or [m for m in messages[:index] if m.get("role") == "tool"]
    matches = {(k, _identity(row)) for m in history for k, row in _objects(m)
               if (not kind or k == kind) and _identity(row) and (row.get("Name") or row.get("name")) == target}
    if len(matches) == 1:
        obj, key = matches.pop()
        return plan("get_" + obj, key=key, view="full")
    if not matches and kind and not current:
        return plan("list_" + kind + "s", filter_expr=f"Name eq '{target}'", top=2)

