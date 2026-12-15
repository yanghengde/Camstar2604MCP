"""Refresh the MCP-03 snapshot locally with python -m scripts.export_mcp_descriptions."""
import asyncio
import csv
import io
from pathlib import Path

from core.mcp_directory import COMPATIBILITY_TARGETS, http_profile, listed_in_profile
from core.tool_descriptions import PLAN_EXECUTORS
from tools import mcp

ROOT = Path(__file__).resolve().parents[1] / "docs/mcp-optimization"
SNAPSHOT = ROOT / "07-external-tool-definitions.csv"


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


if __name__ == "__main__":
    asyncio.run(export())
