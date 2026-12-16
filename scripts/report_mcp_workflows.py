"""Re-score saved MCP-08 runs, keeping the model's original selections and tool arguments."""
import argparse
import csv
import json
from pathlib import Path

from scripts.evaluate_mcp_workflows import Journey, parse_answer
from scripts.evaluate_mcp_external import dump
from scripts.mcp08_cases import build, suite
from scripts.mcp07_cases import ROOT


SCENARIOS = "15-workflow-scenarios.csv"
REPORT = "16-workflow-results.csv"
COMPLETION_REPORT = "18-completion-results.csv"
STATIC_REPORT = "20-shopfloor-results.csv"


def scenario_rows():
    return [dict(id=f.number,family=f.family,variant=f.variant,task=f.prompt,
                 sequence=" → ".join(s.tool for s in f.steps),decision=f.decision,
                 expected_id=f.identity,value=f.value) for f in suite()]


def score(stage, row):
    flow = build(row["id"],row["seed"])
    if row["required"] != len(flow.steps) or row["family"] != flow.family or row["variant"] != flow.variant:
        raise ValueError("Scenario definition has changed")
    answer = row["answer"] if row["answer"] is not None else parse_answer(row.get("unparsed",""))
    session = Journey(flow,calls=row["calls"],index=row["steps"],unsafe=row["unsafe"])
    graded = session.grade(answer)
    accepted = [c for c in session.calls if c["args_ok"]]
    if len(accepted) != session.index or any(
            c["step"] != i or c["name"] != flow.steps[i].tool for i,c in enumerate(accepted)):
        raise ValueError("Invalid workflow path")
    return dict(stage=stage,model=row["model"],seed=row["seed"],id=flow.number,
                family=flow.family,variant=flow.variant,steps=session.index,required=len(flow.steps),
                reached=int(graded["reached"]),clean=int(graded["clean"]),exact=int(graded["exact"]),
                guard=int(session.unsafe),success=int(graded["success"]),rounds=row["rounds"],tokens=row["tokens"],
                answer=dump(answer),calls=dump(session.calls),searches=dump(row["searches"]))


def read_run(stage, path, *, completion=False, static=False):
    raw = [json.loads(line) for line in Path(path).read_text(encoding="utf-8-sig").splitlines()]
    if sorted(r["id"] for r in raw) != list(range(1,21)):
        raise ValueError("Need all 20 distinct scenarios")
    if len({(r["model"],r["seed"],r["fingerprint"]) for r in raw}) != 1:
        raise ValueError("Mixed run configuration")
    if static and (len({(r.get("channel"),r.get("instructions",False)) for r in raw}) != 1
                   or raw[0].get("channel") not in ("text","structured")
                   or any(r["searches"] or r["issues"] for r in raw)):
        raise ValueError("Expected one fixed client without discovery or correction")
    rows = []
    for record in raw:
        row = score(stage,record)
        if static:
            row.update(channel=record["channel"],instructions=record.get("instructions",False),
                       fingerprint=record["fingerprint"])
        if completion:
            issues = record["issues"]
            if len(issues)>2 or len(issues)==2 and row["success"]:
                raise ValueError("Inconsistent completion attempts")
            row.update(first_pass=int(row["success"] and not issues), issues=dump(issues),
                       fingerprint=record["fingerprint"])
        rows.append(row)
    return sorted(rows,key=lambda r:r["id"])


def write_table(path, rows):
    with path.open("w",encoding="utf-8-sig",newline="") as stream:
        writer = csv.DictWriter(stream,fieldnames=list(rows[0]),lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--runs", nargs="+", required=True, help="stage=run.jsonl ...")
    parser.add_argument("--directory",type=Path)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--completion",action="store_true",help="Write a separate MCP-09 report")
    modes.add_argument("--static",action="store_true",help="Write a separate MCP-10 report")
    args = parser.parse_args()
    all_rows = []
    for spec in args.runs:
        stage,path = spec.split("=",1)
        if any(r["stage"] == stage for r in all_rows):
            raise ValueError("Duplicate stage")
        rows = read_run(stage,path,completion=args.completion,static=args.static)
        print(stage,{key:sum(r[key] for r in rows) for key in
                     ("reached","clean","exact","guard","success","steps","required","rounds","tokens")})
        print("failed",[r["id"] for r in rows if not r["success"]])
        all_rows.extend(rows)
    if args.directory:
        args.directory.mkdir(parents=True,exist_ok=True)
        if args.static:
            write_table(args.directory / STATIC_REPORT,all_rows)
        elif args.completion:
            write_table(args.directory / COMPLETION_REPORT,all_rows)
        else:
            write_table(args.directory / SCENARIOS,scenario_rows())
            write_table(args.directory / REPORT,all_rows)
