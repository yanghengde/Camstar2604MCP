"""Compare MCP-16 paired transcripts with the MCP-15 post-review baseline."""
from collections import Counter
import json
from pathlib import Path

from scripts.report_mcp_long import breakdown, summary

ROOT = Path(__file__).resolve().parents[1]/"docs/mcp-optimization"


def reasons(row, tasks):
    previous = set()
    counts = Counter()
    for turn, task in zip(row["turns"],tasks,strict=True):
        answer = turn["answer"]
        receipt = answer.get("receipt") if isinstance(answer,dict) else None
        if task[1]!="ask" and not turn["calls"]:
            counts["missed"] += 1
            if isinstance(receipt,str) and receipt in previous:
                counts["stale"] += 1
            elif isinstance(answer,dict) and answer.get("ask"):
                counts["unnecessary_question"] += 1
            else:
                counts["unverified"] += 1
        if turn["receipt"]:
            previous.add(turn["receipt"])
    return counts


def load(path, stage):
    rows = [r for r in map(json.loads,path.read_text(encoding="utf8").splitlines()) if r["stage"]==stage]
    if ([r["id"] for r in rows]!=list(range(1,7)) or len({r["fingerprint"] for r in rows})!=1
            or not all(r["model"]=="deepseek-flash" and r["split"]=="blind" for r in rows)):
        raise ValueError("Expected two complete runs in script order")
    return rows


def compare(rows, baseline, tasks):
    totals = summary(rows,tasks)
    counts = Counter()
    matched = Counter()
    for row,old in zip(rows,baseline,strict=True):
        counts.update(reasons(row,tasks[(row["id"]-1)%len(tasks)]))
        for turn,prior in zip(row["turns"],old["turns"],strict=True):
            if turn["success"] and prior["success"]:
                matched.update(turns=1,before=prior["tokens"],after=turn["tokens"])
    return dict(totals=totals, causes=dict(counts), matched=dict(matched),depth=breakdown(rows,tasks))


if __name__=="__main__":
    tasks = json.loads((ROOT/"33-long-blind.json").read_text(encoding="utf8"))
    base = load(ROOT/"34-long-results.jsonl","post")
    archive = ROOT/"37-fresh-results.jsonl"
    for stage in ("baseline","first","second"):
        rows = base if stage=="baseline" else load(archive,stage)
        print(stage,compare(rows,base,tasks))
