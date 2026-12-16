"""Validate and export MCP-12 evidence without contacting a model or MES."""
import argparse
import json
from pathlib import Path

from scripts.mcp07_cases import cases,ROOT
from scripts.mcp08_cases import suite
from scripts.mcp12_cases import cross_suite
from scripts.report_mcp_external import read_run,SCORES
from scripts.report_mcp_workflows import write_table
from scripts.evaluate_mcp_external import dump
from scripts.evaluate_mcp_workflows import Journey

REPORT = "25-adaptive-results.csv"


def batch(stage,path,kind):
    if kind=="single":
        rows = read_run(path)
        tasks = list(cases())
    else:
        rows = sorted((json.loads(line) for line in path.read_text(encoding="utf-8-sig").splitlines()),
                      key=lambda r:r["id"])
        seed = rows[0]["seed"]
        if any(r["seed"]!=seed for r in rows):
            raise ValueError("Mixed data seeds")
        tasks = (cross_suite if kind=="cross" else suite)(seed)
    if len({(r["fingerprint"],r["model"]) for r in rows})!=1:
        raise ValueError("Mixed configuration")
    records = []
    for task,r in zip(tasks,rows,strict=True):
        windows = r["windows"]
        if task.number!=r["id"] or not windows or len(windows)>r["rounds"]:
            raise ValueError("Unexpected task or missing candidates")
        if any(len(w)>4 or len(set(w))!=len(w) for w in windows):
            raise ValueError("Invalid candidate window")
        if kind=="single":
            target,query = task.target,task.query
            metrics = {k:int(r[k]) for k in SCORES}
        else:
            target,query = task.steps[0].tool,task.prompt
            journey = Journey(task,calls=r["calls"],index=r["steps"],unsafe=r["unsafe"])
            if journey.grade(r["answer"])["success"] != r["success"]:
                raise ValueError("Inconsistent workflow grade")
            metrics = {k:"" for k in SCORES}
            metrics.update(success=int(r["success"]),unsafe=int(r["unsafe"]))
        records.append(dict(stage=stage,kind=kind,id=r["id"],model=r["model"],seed=r.get("seed",""),
                            query=query,target=target,top1=int(windows[0][0]==target),
                            **metrics,steps=r.get("steps",""),required=r.get("required",""),
                            tokens=r["tokens"],rounds=r["rounds"],issues=dump(r.get("issues",[])),
                            searches=dump(r["searches"]),windows=dump(windows),calls=dump(r["calls"]),
                            answer=dump(r["answer"]),fingerprint=r["fingerprint"]))
    return records


if __name__=="__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--runs",nargs="+",required=True,help="stage:single|workflow|cross=run.jsonl")
    parser.add_argument("--directory",type=Path,default=ROOT)
    args = parser.parse_args()
    records = []
    for spec in args.runs:
        label,path = spec.split("=",1)
        stage,kind = label.split(":")
        if kind not in ("single","workflow","cross") or any(r["stage"]==stage for r in records):
            raise ValueError("Unknown kind or duplicate stage")
        rows = batch(stage,Path(path),kind)
        print(stage, len(rows),{k:sum(r[k] or 0 for r in rows) for k in
                ("top1","selected","arguments","first","steps","required","success","unsafe","tokens","rounds")})
        print("failed",[r["id"] for r in rows if not r["success"]])
        records.extend(rows)
    args.directory.mkdir(parents=True,exist_ok=True)
    write_table(args.directory / REPORT,records)
