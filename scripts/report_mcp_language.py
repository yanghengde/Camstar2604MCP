"""MCP-13 report from complete paired runs only. No model access."""
import argparse
import asyncio
from functools import lru_cache
import json
from pathlib import Path

from scripts.evaluate_mcp_language import partition, Dialogue, ROOT, dump
from scripts.evaluate_mcp_external import Sandbox
from scripts.report_mcp_workflows import write_table

REPORT = "28-language-results.csv"


@lru_cache(maxsize=1)
def properties():
    box = asyncio.run(Sandbox().setup())
    return {n:t.parameters["properties"] for n,t in box.tools.items()}


def load_run(path,split,tuned,stage,reviewed=False):
    batch = sorted([json.loads(line) for line in path.read_text(encoding="utf-8-sig").splitlines()],
                   key=lambda r:r["id"])
    expected = partition(split)
    if [r["id"] for r in batch]!=[i for i,_ in expected]:
        raise ValueError("Expected one complete partition")
    if len({(r["fingerprint"],r["model"]) for r in batch})!=1:
        raise ValueError("Mixed configurations")
    rows = []
    for (i,t),r in zip(expected,batch,strict=True):
        if r["tuned"]!=tuned or r["split"]!=split or bool(r.get("reviewed"))!=reviewed:
            raise ValueError("Wrong variant")
        audit = Dialogue(t)
        for q in r["questions"]:
            audit.ask(q)
        if r["premature"]:
            audit.premature = True
        for call in r["calls"]:
            audit.calls.append(call.copy())
            if call["args_ok"]:
                if not audit.response(call["name"],call["normalized"],properties()[call["name"]]).get("receipt"):
                    raise ValueError("Incorrect receipt evidence")
        grade = audit.grade(r["answer"])
        for key in ("selected","arguments","success","completed","clarified"):
            if grade[key]!=r[key]:
                raise ValueError((i,key))
        rows.append(dict(stage=stage,split=split,reviewed=int(reviewed),id=i,group=t.group,model=r["model"],
                         selected=int(r["selected"]),arguments=int(r["arguments"]),
                         needs_question=int(bool(t.reply)),clarified=int(r["clarified"]),
                         premature=int(r["premature"]),extra_question=int(not t.reply and bool(r["questions"])),
                         completed=r["completed"],required=len(t.steps),success=int(r["success"]),
                         tokens=r["tokens"],rounds=len(r["windows"]),questions=dump(r["questions"]),
                         calls=dump(r["calls"]),answer=dump(r["answer"]),windows=dump(r["windows"]),
                         searches=dump(r["searches"]),fingerprint=r["fingerprint"]))
    return rows


def metrics(rows):
    return {key:sum(int(r[key]) for r in rows) for key in
            ("selected","arguments","clarified","premature","extra_question","success","rounds","tokens")}


if __name__=="__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--runs",nargs="+",required=True,help="stage:dev|blind|variants:baseline|tuned|reviewed=file.jsonl")
    parser.add_argument("--directory",type=Path,default=ROOT)
    args = parser.parse_args()
    records = []
    for spec in args.runs:
        label,path = spec.split("=",1)
        stage,split,variant = label.split(":")
        if variant not in ("baseline","tuned","reviewed") or split not in ("dev","blind","variants") or any(r["stage"]==stage for r in records):
            raise ValueError("Invalid stage")
        rows = load_run(Path(path),split,variant!="baseline",stage,variant=="reviewed")
        print(stage,metrics(rows))
        records.extend(rows)
    args.directory.mkdir(parents=True,exist_ok=True)
    write_table(args.directory/REPORT,records)
