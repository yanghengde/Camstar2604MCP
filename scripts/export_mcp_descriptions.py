"""Refresh MCP-03/04 snapshots locally with python -m scripts.export_mcp_descriptions."""
import asyncio
import csv
import io
from pathlib import Path

from core.mcp_directory import COMPATIBILITY_TARGETS, http_profile, listed_in_profile
from core.tool_descriptions import PLAN_EXECUTORS
from tools import mcp

ROOT = Path(__file__).resolve().parents[1] / "docs/mcp-optimization"
SNAPSHOT = ROOT / "07-external-tool-definitions.csv"
INPUT_SNAPSHOT = ROOT / "08-standard-input-contracts.csv"


def render_inputs(definitions):
    output = io.StringIO()
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(["name", "required", "identity_alternatives", "json_inputs", "paging", "limit_max"])
    for name, tool in sorted(definitions.items()):
        schema = tool["inputSchema"]
        props = schema["properties"]
        alternatives = [" + ".join(option["required"]).replace("use_ror", "use_ror=true")
                        for option in schema.get("anyOf", []) if "required" in option]
        fields = [key + " (" + "/".join(v["type"] for v in prop.get("anyOf", [])) + ")"
                  for key, prop in sorted(props.items()) if key.endswith("_json")]
        paging = [key for key in ("offset", "limit", "skip", "top", "start_row", "choice_offset",
                  "container_offset", "sample_offset", "before_header_id", "after_delegation_id") if key in props]
        writer.writerow([name, ", ".join(schema.get("required", [])), " / ".join(alternatives),
                         ", ".join(fields), ", ".join(paging), props.get("limit", {}).get("maximum", "")])
    return output.getvalue()


def render(definitions):
    with (ROOT / "03-ambiguity-analysis.csv").open(encoding="utf-8-sig", newline="") as stream:
        review = {row["tool"]: row for row in csv.DictReader(stream)}
    output = io.StringIO()
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(["name", "title", "standard", "MCP01_priority", "relations", "first_line",
                     "required_by_schema", "preferred_name", "plan_executor"])
    for name, tool in sorted(definitions.items()):
        row = review.get(name, {})
        visible = listed_in_profile(name, "standard")
        writer.writerow([name, tool["title"], visible, row.get("priority", ""), row.get("relations", ""),
                         tool["description"].splitlines()[0], ", ".join(tool["inputSchema"].get("required", [])),
                         COMPATIBILITY_TARGETS.get(name, name if visible else ""), PLAN_EXECUTORS.get(name, "")])
    return output.getvalue()


async def export():
    token = http_profile.set("full")
    try:
        tools = await mcp.list_tools()
        rows = {t.name: {"title": t.title, "description": t.description, "inputSchema": t.parameters}
                for t in tools}
        if len(rows) != len(tools) or not all(t.title for t in tools):
            raise ValueError("Check duplicate names or missing MCP titles before exporting.")
        SNAPSHOT.write_text(render(rows), encoding="utf-8-sig", newline="")
    finally:
        http_profile.reset(token)
    token = http_profile.set("standard")
    try:
        rows = {t.name: {"inputSchema": t.parameters} for t in await mcp.list_tools()}
        INPUT_SNAPSHOT.write_text(render_inputs(rows), encoding="utf-8-sig", newline="")
    finally:
        http_profile.reset(token)


if __name__ == "__main__":
    asyncio.run(export())
