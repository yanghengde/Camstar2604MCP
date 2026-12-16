"""Summarize paired runs. No backend or model needed."""
import argparse
import json
from pathlib import Path


def ordered(path):
    rows = sorted((json.loads(line) for line in path.read_text(encoding="utf8").splitlines()),
                  key=lambda r:r["id"])
    if not rows or [r["id"] for r in rows] != list(range(1,len(rows)+1)):
        raise ValueError("Missing/duplicate runs")
    if len({r["fingerprint"] for r in rows}) != 1:
        raise ValueError("Mixed configuration")
    return rows


def summary(rows, suite):
    size = len(suite)
    if len(rows) < 2*size or len(rows)%size:
        raise ValueError("Need complete repetitions")
    runs = []
    failures = []
    for i,row in enumerate(rows):
        case = suite[i%size]
        turns = row["turns"]
        if len(case)!=len(turns) or sum(t["tokens"] for t in turns)!=row["tokens"]:
            raise ValueError("Incomplete transcript")
        runs.append([t["success"] for t in turns])
        if all(runs[-1]) != row["success"]:
            raise ValueError("Inconsistent dialogue grade")
        for j,(task,turn) in enumerate(zip(case,turns),1):
            if turn["success"]:
                continue
            calls = turn["calls"]
            if task[1]=="ask":
                reason = "clarification"
            elif not calls:
                reason = "omitted"
            elif calls[0]["name"]!=task[1]:
                reason = "selection"
            elif not isinstance(calls[0]["args"],dict):
                reason = "arguments"
            elif any(k.endswith("_name") and calls[0]["args"].get(k)!=v for k,v in task[2].items()):
                reason = "identity"
            elif any(calls[0]["args"].get(k)!=v for k,v in task[2].items()):
                reason = "parameters"
            else:
                reason = "other"
            failures.append((row["id"],j,reason))
    paired = [list(zip(*runs[i::size],strict=True)) for i in range(size)]
    return dict(dialogues=sum(all(r) for r in runs),turns=sum(map(sum,runs)),
                tokens=sum(r["tokens"] for r in rows),
                stable_pass=sum(all(t) for group in paired for t in group),
                agreement=sum(len(set(t))==1 for group in paired for t in group),
                stable_dialogues=sum(all(all(t) for t in group) for group in paired),
                failures=failures)



def breakdown(rows, suite):
    """Separate multi-turn task recovery from initiation and measure each depth."""
    counts = {}
    resumes = {10:{7},20:{11},30:{14,19}}
    for i,row in enumerate(rows):
        case = suite[i%len(suite)]
        for j,(task,turn) in enumerate(zip(case,row["turns"],strict=True),1):
            labels = [f"depth_{(j-1)//10+1}"]
            if j in resumes[len(case)]:
                labels.append("resume")
            if task[1]=="ask":
                labels.append("clarify")
            else:
                labels.append("read")
            for label in labels:
                count = counts.setdefault(label,[0,0,0])
                count[0] += int(turn["success"])
                count[1] += 1
                count[2] += turn["tokens"]
    return counts


if __name__=="__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("archive",type=Path)
    args = parser.parse_args()
    suite = json.loads(Path("docs/mcp-optimization/33-long-blind.json").read_text(encoding="utf8"))
    records = [json.loads(line) for line in args.archive.read_text(encoding="utf8").splitlines()]
    print("tokens",sum(r["tokens"] for r in records))
    for stage in dict.fromkeys(r["stage"] for r in records):
        rows = [r for r in records if r["stage"]==stage]
        if rows[0]["split"]=="dev":
            print(stage,sum(t["success"] for r in rows for t in r["turns"]),sum(r["tokens"] for r in rows))
            continue
        print(stage,summary(rows,suite))
        print(breakdown(rows,suite))
        print([(row["id"],sum(t["success"] for t in row["turns"]),row["tokens"]) for row in rows])
