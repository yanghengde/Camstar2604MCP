"""Common evidence semantics for model, inquiry and specialist reads."""
import json


def state(value):
    if value is None:
        return "null"
    if value == []:
        return "empty"
    return "returned"


def pending(value):
    if isinstance(value, list):
        return any(map(pending, value))
    if not isinstance(value, dict):
        return False
    for k, v in value.items():
        if (k.lower().endswith("nextlink") and v or
                k in ("next_offset", "next_start_row", "next_row") and v is not None or
                k in ("has_more", "truncated", "more_available") and v is True or
                k in ("complete", "page_complete", "requested_sections_complete") and v is False):
            return True
        if isinstance(v, (dict, list)) and pending(v):
            return True
    return False


def references(data, cap=80):
    """Keep paths, exact identity and ROR flags. Never resolve through a guessed name."""
    result = []

    def visit(value, path):
        if len(result) > cap:
            return
        if isinstance(value, list):
            for i, item in enumerate(value):
                visit(item, f"{path}[{i}]")
        elif isinstance(value, dict):
            if path and (value.get("InstanceId") or value.get("InstanceID") or
                         value.get("instance_id") or value.get("Name") and "UseROR" in value):
                result.append({"path": path, **{k: value[k] for k in (
                    "Name", "name", "Revision", "revision", "InstanceId", "InstanceID",
                    "instance_id", "UseROR", "CDOTypeName") if k in value}})
            for k, v in value.items():
                if isinstance(v, (dict, list)):
                    visit(v, f"{path}.{k}" if path else k)
    visit(data, "")
    return result[:cap], len(result) > cap


def read_state(obj, failed, complete):
    if failed:
        return "failed"
    if complete is False or pending(obj):
        return "partial"
    if isinstance(obj, dict) and "data" in obj:
        return state(obj["data"])
    return state(obj)


def decode(raw):
    try:
        value = json.loads(raw)
    except (ValueError, TypeError):
        return {"error": "未取得可解析的详情，请核对对象身份或缩小查询范围。", "complete": False}
    if not isinstance(value, dict) or not value:
        return {"error": "未返回主对象", "complete": False}
    return value

