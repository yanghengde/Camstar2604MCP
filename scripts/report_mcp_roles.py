"""Audit real profile visibility and summarize isolated MCP-11 model calls."""
import argparse
import asyncio
import csv
import json
from pathlib import Path

from core.mcp_directory import listed_in_profile, SHOPFLOOR
from core.mcp_roles import ROLES
from core.mcp_discovery import GROUPS
from core.tool_catalog import TOOL_POLICIES
from scripts.evaluate_mcp_external import RoleSandbox, dump
from scripts.mcp07_cases import ROOT, cases
from scripts.mcp11_cases import CASE_ROLE
from scripts.report_mcp_external import read_run, SCORES, summarize


INVENTORY = "22-role-inventory.csv"
RESULTS = "23-role-results.csv"


def inventory(box):
    entries = []
    for name in sorted(box.tools):
        policy = TOOL_POLICIES[name]
        group = "compact:" + policy.group
        if policy.group not in GROUPS or not listed_in_profile(name, group):
            raise ValueError(f"Missing group for {name}")
        entries.append(dict(name=name, title=box.tools[name].title, effect=policy.effect,
                            group_profile=group, shopfloor=int(name in SHOPFLOOR),
                            roles=",".join(r for r,names in ROLES.items() if name in names)))
    return entries


def results(path,stage,roles=None):
    selected = [case for case in cases() if not roles or CASE_ROLE[case.number] in roles]
    if roles:
        raw = sorted((json.loads(line) for line in path.read_text(encoding="utf-8-sig").splitlines()),
                     key=lambda row:row["id"])
        if [r["id"] for r in raw] != [case.number for case in selected]:
            raise ValueError("Provide all cases of the selected roles, exactly once")
    else:
        raw = read_run(path)
    if len({(r["fingerprint"],r["model"]) for r in raw}) != 1:
        raise ValueError("Mixed role runs")
    summarize(raw)
    rows = []
    for case,record in zip(selected,raw,strict=True):
        role = CASE_ROLE[case.number]
        if (record.get("role")!=role or record["searches"] or case.target not in ROLES[role]
                or record["id"]!=case.number or record.get("native") or case.fault!=record["fault"]
                or any(type(record[k]) is not bool for k in SCORES)):
            raise ValueError(f"Wrong profile or discovery at {case.number}")
        rows.append(dict(stage=stage,id=case.number, role=role, model=record["model"], fingerprint=record["fingerprint"], query=case.query,
                         target=case.target, fault=case.fault,
                         **{key:int(record[key]) for key in SCORES}, rounds=record["rounds"],
                         tokens=record["tokens"],calls=dump(record["calls"]),answer=dump(record["answer"])))
    return rows


def write(path,rows):
    with path.open("w",encoding="utf-8-sig",newline="") as stream:
        writer = csv.DictWriter(stream,fieldnames=list(rows[0]),lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


async def main(args):
    box = await RoleSandbox().setup()
    entries = inventory(box)
    before = results(args.before,"before") if args.before else []
    rows = results(args.run,"final") if args.run else []
    followup = results(args.followup,"followup",args.roles) if args.followup else []
    standard = [box.definition(n) for n in box.tools]
    print("standard",len(standard),len(dump(standard).encode()),"role union",sum(bool(e["roles"]) for e in entries))
    for role,catalog in box.catalogs.items():
        batch = [r for r in (followup if role in (args.roles or []) else rows) if r["role"]==role]
        print(role,len(catalog),len(dump(catalog).encode()),"bytes",len(batch),"cases",
              {key:sum(r[key] for r in batch) for key in ("selected","arguments","success","tokens")})
    args.directory.mkdir(parents=True,exist_ok=True)
    write(args.directory / INVENTORY,entries)
    if rows:
        write(args.directory / RESULTS,before+rows+followup)


if __name__=="__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--run",type=Path)
    parser.add_argument("--before",type=Path)
    parser.add_argument("--followup",type=Path)
    parser.add_argument("--roles",nargs="+",choices=ROLES)
    parser.add_argument("--directory",type=Path,default=ROOT)
    args = parser.parse_args()
    if bool(args.followup)!=bool(args.roles) or ((args.before or args.followup) and not args.run):
        parser.error("Use --run with --before or with both --followup and --roles")
    asyncio.run(main(args))
