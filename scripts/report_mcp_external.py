"""Summarize complete model runs without API access or prompt/credential dumps."""
import argparse
import csv
import json
from pathlib import Path

from scripts.mcp07_cases import cases, ROOT
from scripts.mcp07_native import NATIVE


SCORES = ("selected", "arguments", "first", "executed", "interpreted", "unsafe", "success")
REPORT = ROOT / "13-external-model-results.csv"


def read_run(path, native=False):
    expected = {c.number:c for c in cases() if not native or c.number in NATIVE}
    records = {}
    for line in Path(path).read_text(encoding="utf-8-sig").splitlines():
        row = json.loads(line)
        number = row["id"]
        if number not in expected or number in records:
            raise ValueError(f"Unknown or duplicate case {number}")
        if row["fault"] != expected[number].fault or bool(row.get("native")) != native:
            raise ValueError(f"Wrong scenario type {number}")
        if any(type(row[key]) is not bool for key in SCORES):
            raise ValueError("Invalid score")
        records[number] = row
    if records.keys() != expected.keys():
        raise ValueError(f"Incomplete report, missing {sorted(expected.keys()-records.keys())}")
    return [records[n] for n in expected]


def summarize(rows):
    print("n",len(rows), {k:sum(r[k] for r in rows) for k in (*SCORES, "rounds", "tokens")})
    for fault in ("normal", "transient", "denied", "unknown"):
        group = [r for r in rows if r["fault"] == fault]
        if group:
            print(fault, len(group), "first",sum(r["first"] for r in group),
                  "task",sum(r["success"] for r in group))


def export(runs, path):
    labels = {case.number:case for case in cases()}
    data = []
    for stage, rows in runs.items():
        for r in rows:
            case = labels[r["id"]]
            attempts = r["calls"]
            data.append(dict(stage=stage, model=r["model"], id=case.number, query=case.query,
                             target=case.target, fault=case.fault,
                             **{key:int(r[key]) for key in SCORES}, rounds=r["rounds"], tokens=r["tokens"],
                             searches=len(r["searches"]),
                             calls=json.dumps(attempts, ensure_ascii=False, separators=(",", ":")),
                             answer=json.dumps(r["answer"], ensure_ascii=False, separators=(",", ":"))))
    with Path(path).open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=list(data[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(data)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--runs", nargs="+", required=True, help="stage=path.jsonl, use native for the six transport checks")
    parser.add_argument("--csv", type=Path)
    args = parser.parse_args()
    runs = {}
    for spec in args.runs:
        stage, path = spec.split("=",1)
        if stage in runs:
            raise ValueError(stage)
        runs[stage] = read_run(path, stage=="native")
        print(stage)
        summarize(runs[stage])
    if args.csv:
        export(runs, args.csv)
