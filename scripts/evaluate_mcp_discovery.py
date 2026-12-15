"""Offline catalog measurements. Run python -m scripts.evaluate_mcp_discovery."""
import asyncio
import csv
import io
import json
from pathlib import Path

from core.mcp_directory import http_profile
from core.mcp_discovery import rank
from tools import mcp
from tools.read_orchestration import legacy_rank


ROOT = Path(__file__).resolve().parents[1] / "docs/mcp-optimization"
REPORT = ROOT / "11-selection-results.csv"


def rows(filename):
    with (ROOT / filename).open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def size(value):
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def evaluate(standard):
    inventory = {r["tool_name"]: r["description"] for r in rows("01-tool-inventory.csv")}
    descriptions = {name: t["description"] for name, t in standard.items()}
    results = []
    for case in rows("10-selection-scenarios.csv"):
        target, query = case["expected"], case["query"]
        if target not in standard:
            raise ValueError(target)
        writes = case["include_writes"] == "1"
        rankings = {"inventory": [], "standard_old": []}
        if not writes:
            rankings = {key: legacy_rank(corpus, query) for key, corpus in
                        (("inventory", inventory), ("standard_old", descriptions))}
        names = rank(standard, query, include_writes=writes)
        rankings["current"] = names
        positions = {key: (items.index(target) + 1 if target in items else 0)
                     for key, items in rankings.items()}
        if writes:
            positions.update(inventory="", standard_old="")
        results.append({**case, **positions, "top3": " | ".join(names[:3])})
    return results


def render(results):
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=list(results[0]), lineterminator="\n")
    writer.writeheader()
    writer.writerows(results)
    return out.getvalue()


async def main():
    catalogs = {}
    for profile in ("full", "standard", "compact", "compact:product,workflow"):
        token = http_profile.set(profile)
        try:
            definitions = [t.to_mcp_tool().model_dump(by_alias=True, exclude_none=True, mode="json")
                           for t in await mcp.list_tools()]
        finally:
            http_profile.reset(token)
        catalogs[profile] = {t["name"]: t for t in definitions}
        model = [{k: t[k] for k in ("name", "description", "inputSchema")} for t in definitions]
        print(profile, len(definitions), "tools,", size(definitions), "UTF-8 bytes,", size(model), "input only")
    results = evaluate(catalogs["standard"])
    for cohort in ("development", "holdout", "combined"):
        subset = [r for r in results if cohort == "combined" or (r["domain"] == "留出") == (cohort == "holdout")]
        for key in ("inventory", "standard_old", "current", "all"):
            ranks = [r["current" if key == "all" else key] for r in subset
                     if key == "all" or r["include_writes"] == "0"]
            print(cohort, key, len(ranks), "Top1", ranks.count(1), "Top3", sum(1 <= n <= 3 for n in ranks))
    REPORT.write_text(render(results), encoding="utf-8-sig", newline="")


if __name__ == "__main__":
    asyncio.run(main())
