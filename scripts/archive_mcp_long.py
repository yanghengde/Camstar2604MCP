"""Regenerate archive from raw model transcripts after verifying inputs and receipts."""
import asyncio
import argparse
import json
from pathlib import Path

from scripts.evaluate_mcp_long import ROOT, DEV, grade, setup, Echo, ACTIVE, SHOPFLOOR, http_profile
from scripts.report_mcp_long import ordered, summary


async def archive(stages, output):
    suite = json.loads((ROOT/"33-long-blind.json").read_text(encoding="utf8"))
    box = await setup()
    records = []
    profile = http_profile.set("shopfloor")
    try:
        for pair in stages:
            stage, path = pair.split("=",1)
            rows = ordered(Path(path))
            scripts = [DEV] if rows[0]["split"]=="dev" else suite
            for row in rows:
                row["stage"] = stage
                case = scripts[(row["id"]-1)%len(scripts)]
                for i,(task,turn) in enumerate(zip(case,row["turns"],strict=True),1):
                    trial = Echo(i)
                    token = ACTIVE.set(trial)
                    try:
                        for call in turn["calls"]:
                            # Sandbox placeholder belongs to the older single-turn grader.
                            call.pop("args_ok",None)
                            if call["status"]=="invalid":
                                continue
                            attempt = dict(name=call["name"],args=call["args"],status="invalid",args_ok=False)
                            await box.dispatch(trial,attempt,SHOPFLOOR)
                            attempt.pop("args_ok")
                            if attempt!=call:
                                raise ValueError("Execution drift")
                        if turn["receipt"]!=trial.receipt:
                            raise ValueError("Receipt drift")
                    finally:
                        ACTIVE.reset(token)
                    props = box.tools[task[1]].parameters["properties"] if task[1]!="ask" else {}
                    turn["success"] = grade(task,turn,props)
                row["success"] = all(t["success"] for t in row["turns"])
            print(stage,summary(rows,scripts))
            records.extend(rows)
    finally:
        http_profile.reset(profile)
    output.write_text("".join(json.dumps(r,ensure_ascii=False,separators=(",",":"))+"\n"
                              for r in records),encoding="utf8")


if __name__=="__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("stages",nargs="+")
    parser.add_argument("--output",type=Path,required=True)
    args = parser.parse_args()
    asyncio.run(archive(args.stages,args.output))
