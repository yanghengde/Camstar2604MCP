"""Run with python -m scripts.mcp17_audit [--live]. Only live mode reads MES."""
import argparse
import asyncio
import csv
import inspect
import json
from pathlib import Path

from core.tool_catalog import TOOL_POLICIES
from tools import get_tool_func, mcp
from tools.detail_views import LABELS
from tools.modeling_details import raw_json
from core.http_client import request


async def inventory():
    registered = {tool.name: tool for tool in await mcp.list_tools()}
    rows = []
    for name, policy in sorted(TOOL_POLICIES.items()):
        if policy.effect != "read":
            continue
        fn = get_tool_func(name)
        schema = registered[name].parameters.get("properties", {})
        views = schema.get("view", {}).get("enum", [])
        paging = [k for k in schema if k in ("limit", "offset", "top", "skip", "start_row") or k.endswith("_offset")]
        rows.append([policy.group, name, fn.__module__ if fn else "registry",
                     LABELS.get(name, "专项查询或兼容入口"), "/".join(views), "/".join(paging),
                     "默认" if policy.default_visible else "兼容"])
    with Path("docs/mcp17-reads.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(["业务域", "工具", "模块", "对象", "视图", "分页参数", "目录"])
        writer.writerows(rows)
    print("registered", len(registered), "reads", len(rows))


async def live():
    for entity, tool in (("Specs", "get_spec"), ("Operations", "get_operation"), ("Products", "get_product"),
                         ("MfgOrders", "get_mfgorder"), ("Workflows", "get_workflow"),
                         ("Resources", "get_resource_details"), ("BOMs", "get_bom_details")):
        try:
            page = json.loads(await request("GET", "/api/" + entity, params={"$top": 1}, response_formatter=raw_json))
            key = page["value"][0]["InstanceID"]
            base = json.loads(await request("GET", f"/api/{entity}/{key}", response_formatter=raw_json))
            fn = get_tool_func(tool)
            args = {"key" if "key" in inspect.signature(fn).parameters else "instance_id": key}
            for view in ("full", "deep"):
                result = json.loads(await fn(**args, view=view))
                data = result.get("data", {})
                missed = [k for k, v in base.items() if v is not None and k not in data]
                print(entity, view, "root", len(base), "missing", len(missed), "complete", result.get("complete"),
                      "error", bool(result.get("error")), "relations", result.get("coverage", {}).get("relations"), flush=True)
        except Exception as exc:
            print(entity, "unverified", type(exc).__name__, flush=True)


    for source, fn, field, args in (
        ("list_quality_objects", "get_quality_object_details", "Id", {}),
        ("list_nonconformance_reports", "get_nonconformance_report", "NonconformanceReportId", {}),
        ("list_data_collections", "get_data_collection_details", "InstanceID", {}),
        ("list_catalog_items", "get_catalog_item", "InstanceID", {"entity": "Employees"}),
        ("list_catalog_items", "get_catalog_item", "InstanceID", {"entity": "MaintenanceClasses"}),
        ("list_catalog_items", "get_catalog_item", "InstanceID", {"entity": "ResourceMaterialParts"}),
    ):
        label = args.get("entity", fn)
        try:
            page = json.loads(await get_tool_func(source)(**args, limit=1))
            rows = page.get("rows")
            if not rows:
                print(label, "no sample" if rows == [] else "list unavailable")
                continue
            key = rows[0].get(field) or rows[0].get("instance_id")
            if not key:
                print(label, "identity unavailable")
                continue
            for view in ("full", "deep"):
                value = json.loads(await get_tool_func(fn)(**args, instance_id=key, view=view))
                print(label, view, "data", bool(value.get("data")), "complete", value.get("complete"),
                      "relations", value.get("coverage", {}).get("relations"))
        except Exception as exc:
            print(label, "unverified", type(exc).__name__)
    from tools.production_reporting import query_rows
    try:
        row = (await query_rows("SELECT TOP 1 ContainerId,ContainerName FROM Container WHERE ContainerName IS NOT NULL ORDER BY ContainerId"))[0]
        value = json.loads(await get_tool_func("get_container_details")(
            row["ContainerName"], row["ContainerId"], view="deep"))
        print("Container", "data", bool(value.get("data")), "complete", value.get("complete"),
              "relations", value.get("coverage", {}).get("relations"))
    except Exception as exc:
        print("Container unverified", type(exc).__name__)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true")
    args = parser.parse_args()
    asyncio.run(inventory())
    if args.live:
        asyncio.run(live())

