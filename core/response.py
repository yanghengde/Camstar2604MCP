"""
智能响应裁剪
=============
当 API 返回的 JSON 过长时，自动提取关键字段以免超出 LLM 上下文窗口。
"""

import json
from config import MAX_RESPONSE_LENGTH, MAX_SINGLE_OBJECT_LENGTH

# Fields we consider "key" (lowercase for case-insensitive match)
KEY_FIELDS = {
    "instanceid",
    "displayname",
    "name",
    "revision",
    "status",
    "description",
    "isfrozen",
    "isrevofrcd",
    "lastchangedate",
    "lastchangedategmt",
    "creationdate",
    "creationdategmt",
    "creationusername",
    "currentstatus",
    "control",
    "eco",
    "operation",
    "useror",
}


def extract_key_fields(obj):
    """
    Recursively extract only KEY_FIELDS from an object or list.
    Supports case-insensitive key matching and OData 'value' arrays.
    """
    if isinstance(obj, list):
        return [extract_key_fields(item) for item in obj]

    if isinstance(obj, dict):
        trimmed = {}
        for key, value in obj.items():
            lkey = key.lower()
            if lkey in KEY_FIELDS:
                trimmed[key] = value
            elif lkey == "value" and isinstance(value, list):
                trimmed[key] = [extract_key_fields(item) for item in value]

        # Always keep 'operation' sub-object if present (it's a ref)
        for k, v in obj.items():
            if k.lower() == "operation" and isinstance(v, dict):
                trimmed[k] = v
        return trimmed

    return obj


def _omit_nulls(value):
    """Recursively omit None fields from dicts while keeping booleans, zeros, and empty lists."""
    if isinstance(value, dict):
        return {k: _omit_nulls(v) for k, v in value.items() if v is not None}
    if isinstance(value, list):
        return [_omit_nulls(item) for item in value]
    return value


def smart_response(data) -> str:
    """
    Return the JSON string of *data*.
    For OData collection lists exceeding MAX_RESPONSE_LENGTH, re-serialize with
    only key fields and attach a note that the response was truncated.
    For single objects exceeding MAX_RESPONSE_LENGTH, preserve all attributes via
    compact JSON (and omit nulls if needed) up to MAX_SINGLE_OBJECT_LENGTH.
    """
    is_odata_list = isinstance(data, dict) and isinstance(data.get("value"), list)
    payload = (
        {**data, "returned_count": len(data["value"])}
        if is_odata_list and "returned_count" not in data
        else data
    )
    full_text = json.dumps(payload, ensure_ascii=False, indent=2)

    if len(full_text) <= MAX_RESPONSE_LENGTH:
        return full_text

    if isinstance(data, dict) and not is_odata_list:
        single_limit = max(MAX_RESPONSE_LENGTH, MAX_SINGLE_OBJECT_LENGTH)
        compact_text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        if len(compact_text) <= single_limit:
            return compact_text

        compacted_text = json.dumps(_omit_nulls(payload), ensure_ascii=False, separators=(",", ":"))
        if len(compacted_text) <= single_limit:
            return compacted_text

        trimmed = extract_key_fields(data)
        trimmed_text = json.dumps(trimmed, ensure_ascii=False, indent=2)
        return (
            "⚠️ Single-object response exceeded the maximum size limit and has been trimmed to key fields.\n"
            "For Spec/Product/Operation/MfgOrder use get_*(key, view=...) with offset/limit, otherwise use the available get_*_details(key) "
            "to inspect sub-tables.\n\n"
            + trimmed_text
        )

    trimmed = extract_key_fields(data)
    if is_odata_list and isinstance(trimmed, dict) and "returned_count" not in trimmed:
        trimmed["returned_count"] = len(data["value"])
    trimmed_text = json.dumps(trimmed, ensure_ascii=False, indent=2)
    return (
        "⚠️ Collection response was too large and has been trimmed to key fields "
        "(collection endpoints also omit/null most detail attributes like Operation, switches, and references).\n"
        "Do NOT answer single-object detail queries from this list summary alone: call get_spec/get_product/get_operation/get_mfgorder "
        "with the returned InstanceID (view=summary or raw) to retrieve full attributes, or use get_*_details(key) "
        "(or get_*(key) when no *_details tool exists).\n\n"
        + trimmed_text
    )


def smart_query_response(data) -> str:
    """
    Serialize Query API results while preserving arbitrary result columns.

    Modeling responses have known key fields, but Query rows can use any
    configured column names. For large Query results, retain complete leading
    rows instead of applying the Modeling key-field filter.
    """
    full_text = json.dumps(data, ensure_ascii=False, indent=2)
    if len(full_text) <= MAX_RESPONSE_LENGTH:
        return full_text

    for row_limit in (20, 10, 5, 2, 1):
        preview = _limit_query_rows(data, row_limit)
        preview_text = json.dumps(preview, ensure_ascii=False, indent=2)
        if len(preview_text) <= MAX_RESPONSE_LENGTH:
            return (
                "⚠️ Query response was too large. The result below preserves "
                f"up to {row_limit} leading row(s) from each result list. "
                "Narrow the Query or its selected fields for complete data.\n\n"
                + preview_text
            )

    return (
        "⚠️ Query response was too large even for a one-row preview. Narrow "
        "the Query or its selected fields. The text below is truncated.\n\n"
        + full_text[:MAX_RESPONSE_LENGTH]
    )


def _limit_query_rows(value, row_limit: int):
    """Recursively limit lists while preserving every field in kept rows."""
    if isinstance(value, list):
        return [
            _limit_query_rows(item, row_limit)
            for item in value[:row_limit]
        ]
    if isinstance(value, dict):
        return {
            key: _limit_query_rows(child, row_limit)
            for key, child in value.items()
        }
    return value
