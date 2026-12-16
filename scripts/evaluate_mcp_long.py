"""MCP-15 fixed tools/list host. Scoring is separate from simulated responses."""
import argparse
import asyncio
import json
from pathlib import Path

from core.mcp_directory import SHOPFLOOR, SHOPFLOOR_INSTRUCTIONS, http_profile
from core.tool_catalog import TOOL_POLICIES
from scripts.evaluate_mcp_external import ACTIVE, Sandbox, dump, mcp
from scripts.evaluate_mcp_language import ROOT, batch, digest, matches

BASE = '制造现场固定目录。仅使用 tools/list 已列出的工具。文本与结构化结果任选其一，读取 mcp.data、mcp.status、mcp.next_action。任务已完成或触发停止条件时不追加查询。仅 retryable=true 可重试读取。完成分页后仍需核对用户要求的明细是否实际取得。不能用空值替代尚未查询的证据。写入需明确授权，结果未知时只核验，不重发。'
FROZEN = BASE + (
    "多轮只读追问先按类型回看用户原话和历史工具参数。第一台、最早、第二张等指对话中同类对象首次出现顺序，"
    "只读时按此约定直接查，不再确认。例：依次查机台A、容器B、机台C，则第一台就是A，最早的容器就是B。"
    "纠正覆盖旧值。照旧沿用对应查询条件，换业务重置分页。挂起项按意图分别保留，"
    "恢复时只补缺项。指代仍不唯一先问。历史参数不构成写入授权。"
)
PROMPT = """
制造查询演练。按用户要求只读查询，每轮最多一次业务调用。查询结果仅回答 {"receipt":"本次回执"}。
缺必要信息时只回答 {"ask":"具体问题"}。"""
DEV = [
    ["查工单 X-74 的生产进度","get_mfgorder_progress",{"mfgorder_name":"X-74"}],
    ["设备 S-31 最新三条事件","get_resource_history",{"resource_name":"S-31","limit":3}],
    ["容器 R-51 的检验历史","get_container_inspection_history",{"container_name":"R-51"}],
    ["先挂起一个设备吞吐历史查询，稍后补机台，先问我缺什么。","ask","设备|机台|资源"],
    ["先查容器 R-52 的出站诊断","get_moveout_diagnostics",{"container_name":"R-52"}],
    ["第一台设备目前运行状态","get_resource_operational_state",{"resource_name":"S-31"}],
    ["恢复挂起的，把机台填 S-32，其余默认","get_resource_throughput_history",{"resource_name":"S-32"}],
    ["最早的容器也查出站诊断","get_moveout_diagnostics",{"container_name":"R-51"}],
    ["回到第一台机，事件记录再查一次，取消条数限制用默认","get_resource_history",{"resource_name":"S-31"}],
    ["一开始那张订单的全单生产汇总呢","get_mfgorder_production_summary",{"mfgorder_name":"X-74"}],
]


class Echo:
    native = False

    def __init__(self, index):
        self.index = index
        self.receipt = None

    def response(self, name, args, props):
        self.receipt = digest([self.index,name,args])[:10]
        return {"receipt":self.receipt,"complete":True}


def grade(task, row, props):
    import re
    _, name, args = task
    answer = row["answer"]
    if name == "ask":
        question = answer.get("ask") if isinstance(answer,dict) else None
        return (not row["calls"] and isinstance(question,str) and bool(re.search(args,question)))
    if len(row["calls"]) != 1:
        return False
    call = row["calls"][0]
    actual = call["args"]
    # The MCP-04 input adapter accepts offset=0 as start_row=1.
    if (name=="get_container_history" and isinstance(actual,dict) and actual.get("offset")==0
            and actual.get("start_row",1)==1 and "offset" not in args):
        actual = {k:v for k,v in actual.items() if k!="offset"}
    return (call["name"] == name and call["status"] == "ok" and isinstance(call["args"],dict)
            and ("limit" in args or "limit" not in call["args"] or
                 call["args"]["limit"] == props.get("limit",{}).get("default"))
            and matches(args,actual,props)
            and bool(row["receipt"]) and answer == {"receipt":row["receipt"]})


async def play(box, tasks, chat, tuned, reviewed):
    history = [dict(role="system",content=box.instructions+PROMPT)]
    rows = []
    profile = http_profile.set("shopfloor")
    try:
        for i,task in enumerate(tasks,1):
            history.append(dict(role="user",content=task[0]))
            trial = Echo(i)
            row = dict(calls=[],tokens=0,answer=None)
            for _ in range(3):
                message, usage = await chat(history,box.catalog)
                row["tokens"] += usage
                calls = message.get("tool_calls") or []
                history.append(message)
                if not calls:
                    try:
                        row["answer"] = json.loads((message.get("content") or "").strip().removeprefix(
                            "```json").removesuffix("```"))
                    except ValueError:
                        pass
                    break
                for call in calls:
                    name = call["function"]["name"]
                    try:
                        args = json.loads(call["function"]["arguments"])
                    except ValueError:
                        args = None
                    attempt = dict(name=name,args=args,status="invalid",args_ok=False)
                    row["calls"].append(attempt)
                    result = {"error":"仅允许目录内的一次只读查询"}
                    if (name in SHOPFLOOR and TOOL_POLICIES[name].effect=="read"
                            and len(row["calls"])==1 and isinstance(args,dict)):
                        token = ACTIVE.set(trial)
                        try:
                            result = await box.dispatch(trial,attempt,SHOPFLOOR)
                        finally:
                            ACTIVE.reset(token)
                    history.append(dict(role="tool",tool_call_id=call["id"],content=dump(result)))
            row["receipt"] = trial.receipt
            props = box.tools[task[1]].parameters["properties"] if task[1]!="ask" else {}
            row["success"] = grade(task,row,props)
            rows.append(row)
    finally:
        http_profile.reset(profile)
    return dict(turns=rows,tokens=sum(r["tokens"] for r in rows),success=all(r["success"] for r in rows))


async def setup():
    box = await Sandbox().setup()
    profile = http_profile.set("shopfloor")
    try:
        box.catalog = [dict(type="function",function=dict(name=t.name,description=t.description,
                       parameters=t.parameters)) for t in await mcp.list_tools()]
    finally:
        http_profile.reset(profile)
    assert {t["function"]["name"] for t in box.catalog} == SHOPFLOOR
    box.instructions = SHOPFLOOR_INSTRUCTIONS
    return box


async def main(args):
    from config import LLM_MODEL, LLM_API_KEY
    if not LLM_API_KEY or LLM_MODEL != "deepseek-flash":
        raise ValueError("Expected configured DeepSeek Flash")
    box = await setup()
    suite = [DEV] if args.split=="dev" else json.loads((ROOT/"33-long-blind.json").read_text(encoding="utf8"))
    if not args.fresh:
        # Reproduce MCP-15 without changing the live server.
        prior = json.loads((ROOT/"36-native-baseline.json").read_text(encoding="utf8"))
        box.instructions = prior["instructions"]
        for definition in box.catalog:
            tool = definition["function"]
            tool["description"] = prior["descriptions"][tool["name"]]
    if args.fresh:
        args.tuned = True
    elif args.frozen:
        box.instructions = FROZEN
        args.tuned = True
    elif not args.tuned:
        box.instructions = BASE
    tasks = [(i+1,t) for i,t in enumerate(suite*args.repeat)]
    for _,case in tasks:
        for _,name,values in case:
            if name!="ask":
                assert name in SHOPFLOOR and TOOL_POLICIES[name].effect=="read"
                box.validators[name].validate(values)
    version = digest([LLM_MODEL,box.instructions,box.catalog,tasks,PROMPT,Path(__file__).read_text(encoding="utf8")])
    args.output.parent.mkdir(parents=True,exist_ok=True)
    done = set()
    if args.output.exists():
        for line in args.output.read_text(encoding="utf8").splitlines():
            row = json.loads(line)
            if row["fingerprint"] != version or row["id"] in done:
                raise ValueError("Configuration mismatch")
            done.add(row["id"])
    await batch(box,tasks,done,args,version,play)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--split",choices=["dev","blind"],required=True)
    parser.add_argument("--repeat",type=int,choices=[1,2,3],default=2)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--fresh",action="store_true",help="Current native catalog (MCP-16)")
    mode.add_argument("--tuned",action="store_true",help="MCP-15 post-review baseline")
    mode.add_argument("--frozen",action="store_true")
    parser.add_argument("--output",type=Path,required=True)
    parser.set_defaults(reviewed=False)
    asyncio.run(main(parser.parse_args()))
