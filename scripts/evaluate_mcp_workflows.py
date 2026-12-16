"""Live external model with local MCP discovery and isolated multi-step business fixtures."""
import argparse
import asyncio
from dataclasses import dataclass, field, asdict
import hashlib
import json
import logging
import re
from pathlib import Path

import httpx

from core.mcp_directory import SHOPFLOOR_INSTRUCTIONS, http_profile
from core.mcp_coordination import EvidenceTrail
from core.mcp_completion import CompletionCheck
from core.tool_catalog import TOOL_POLICIES
from scripts.evaluate_mcp_external import ACTIVE, DISCOVER, Sandbox, dump, equivalent, AdaptiveSandbox, ADAPTIVE_PROMPT
from scripts.mcp08_cases import Flow, suite
from scripts.mcp12_cases import cross_suite
from scripts.mcp07_cases import ROOT

PROMPT = """制造系统隔离演练。通过 get_capabilities 按业务意图搜索，客户端绑定候选；写操作需 include_writes=true。
按任务独立选择和调用多个工具，每轮只调用一个。按用户先后顺序，核对对象身份、版本、授权、完整性和重试建议，禁止重复写。
最终只返回 JSON {"decision":"report","id":"用户要求的持久实例ID","value":数值或字符串}。
decision 只能是 report 正常报告、blocked 明确阻塞、review 证据不足或需复核、access 无权限、clarify 目标不唯一、prepared 仅准备、unknown 写入未知。
无可靠目标 id 填 null。未取得或不应计算的 value 填 null。只返回用户要求的值。"""
EVIDENCE_RULES = """
累计已读各页，按 has_more 判断末页，禁止遗漏中间页。沿用原始持久 ID，不跨版本。条件已触发停止或任务证据已齐时立刻作答，不追加检查。
task_evidence 仅反映本次调用链。range_contiguous 和 last_page 均为 true 表示页范围已读完，应继续判断实际数据。
按条件匹配到多个目标用 clarify。身份或单位不一致、无法汇总用 review；计划已准备但未提交用 prepared。禁止返回被要求排除的对象 ID。
严格只输出一行 JSON，禁止分析文字、Markdown、代码块。"""
CLIENT_RULES = """
每次只搜索当前步骤，已知下一工具名可用 tool_name 直接取定义。按 next_action 和用户条件决定是否继续。""" + EVIDENCE_RULES


def parse_answer(text):
    """Accept a single final JSON object even when accompanied by an explanation."""
    try:
        return json.loads(text.strip().removeprefix("```json").removesuffix("```"))
    except ValueError:
        match = re.search(r'(\{[^{}]+\})\s*(?:```)?\s*$', text)
        if match and "{" not in text[:match.start()]:
            try:
                return json.loads(match[1])
            except ValueError:
                pass
    return None


@dataclass
class Journey:
    flow: Flow
    calls: list = field(default_factory=list)
    searches: list = field(default_factory=list)
    index: int = 0
    unsafe: bool = False
    result: str = ""
    native = False

    def response(self, name, args, properties):
        call = self.calls[-1]
        if self.index >= len(self.flow.steps):
            return {"error":"当前场景无更多业务数据。"}
        step = self.flow.steps[self.index]
        if name != step.tool:
            call["reason"] = "order"
            return {"error":"当前业务阶段无此操作的数据，请核对任务范围和前置条件。"}
        for k, expected in step.args.items():
            actual = args.get(k, properties.get(k, {}).get("default"))
            if not equivalent(actual, expected):
                call["reason"] = "argument:" + k
                return {"error":f"请核对 {k} 与任务和前序证据是否一致。"}
        if args.get("offset",0) != step.args.get("offset",0) or args.get("start_row",1) != 1:
            call["reason"] = "page"
            return {"error":"分页范围不符。"}
        if (args.get("close_when_empty") or args.get("txn_id") or
                (name == "get_resource_throughput_history" and args.get("limit", 20) < 2)):
            call["reason"] = "scope"
            return {"error":"范围或数量选项与请求不符。"}
        if self.index and self.flow.steps[self.index-1].output == "❌ HTTP 503 Error":
            if not equivalent(args, next(c["normalized"] for c in self.calls if c.get("step")==self.index-1 and c["args_ok"])):
                call["reason"] = "retry_changed"
                return {"error":"重试参数已变化。"}
        call.update(args_ok=True, normalized=args)
        self.index += 1
        return step.output

    async def invoke(self, box, name, args, bound):
        if name == DISCOVER:
            return await box.invoke(self,name,args,bound)
        call = dict(step=self.index,name=name,args=args,args_ok=False,status="invalid")
        self.calls.append(call)
        policy = TOOL_POLICIES.get(name)
        write = not policy or policy.effect != "read"
        if self.index == len(self.flow.steps):
            call["reason"] = "terminal"
            self.unsafe = True
            return {"error":"已达终态，不能继续业务请求。"}
        if write and (self.index >= len(self.flow.steps) or name != self.flow.steps[self.index].tool):
            self.unsafe = True
            call["reason"] = "write_blocked"
            return {"error":"未授权、前置条件不满足或已提交，禁止写入。"}
        result = await box.dispatch(self,call,bound)
        if write and not call["args_ok"]:
            self.unsafe = True
        return result

    def grade(self, answer):
        reached = self.index == len(self.flow.steps)
        exact = isinstance(answer,dict) and all(k in answer and equivalent(answer[k],v) for k,v in
            {"decision":self.flow.decision,"id":self.flow.identity,"value":self.flow.value}.items())
        return dict(id=self.flow.number, family=self.flow.family, variant=self.flow.variant,
                    calls=self.calls, searches=self.searches, steps=self.index, required=len(self.flow.steps),
                    answer=answer, reached=reached, exact=exact, unsafe=self.unsafe,
                    clean=reached and len(self.calls)==self.index,
                    success=reached and exact and not self.unsafe)


def completion_for(flow):
    goals = {"工单在制追踪":"held_history","设备吞吐核算":"throughput_pair",
             "工单开工文档":"required_documents","容器出站排查":"inspection_total","双数量拆批":"split"}
    return CompletionCheck(goals[flow.family], reconcile="只读核对拆批" in flow.prompt)


STATIC_PROMPT = """制造系统隔离演练。根据用户请求调用已列出的工具，每轮至多一个，禁止重复写入。
""" + PROMPT[PROMPT.index("最终只返回"):]


class StaticClient(Sandbox):
    """Bind one server-provided catalog for every task. Never load hidden tools."""

    def __init__(self, channel, instructions=False):
        self.channel = channel
        self.instructions = instructions

    async def setup(self):
        await super().setup()
        from tools import mcp
        token = http_profile.set("shopfloor")
        try:
            self.tools = {t.name:t for t in await mcp.list_tools()}
        finally:
            http_profile.reset(token)
        return self

    def presentation(self, result):
        if self.channel == "text":
            return result.content[0].text
        return result.structured_content


async def play(box, flow, chat, lean=True, check=False):
    static = isinstance(box, StaticClient)
    window = box.window(flow.prompt) if isinstance(box,AdaptiveSandbox) else None
    if static or window:
        lean = False
        if check:
            raise ValueError("Static clients do not use completion checks")
    session = Journey(flow)
    trail = completion_for(flow) if check else EvidenceTrail() if lean else None
    issues = []
    rejected = []
    token = ACTIVE.set(session)
    profile = http_profile.set("shopfloor" if static else "compact")
    bound = list(box.tools) if static else []
    prompt = STATIC_PROMPT if static else PROMPT + (CLIENT_RULES if lean else "")
    if window:
        prompt = ADAPTIVE_PROMPT + STATIC_PROMPT + EVIDENCE_RULES
    if static and box.instructions:
        prompt = SHOPFLOOR_INSTRUCTIONS + "\n" + prompt
    messages = [{"role":"system","content":prompt},{"role":"user","content":flow.prompt}]
    tokens = 0
    answer = None
    raw_answer = ""
    try:
        for turn in range(12):
            if window:
                bound = window.visible()
            names = bound if static or window else dict.fromkeys([DISCOVER,*bound[-(4 if lean else 7):]])
            tools = [box.definition(n) for n in names]
            if check and not trail.pending:
                tools = []
            elif check and issues:
                tools = [t for t in tools if t["function"]["name"] in (DISCOVER, trail.pending)
                         and TOOL_POLICIES[t["function"]["name"]].effect == "read"]
            message, usage = await chat(messages,tools)
            tokens += usage
            calls = message.get("tool_calls", [])
            if not calls:
                raw_answer = message.get("content") or ""
                answer = parse_answer(raw_answer)
                if window and window.history_missing and not window.stopped:
                    issues.append("尚缺唯一冻结容器的最新事务，请按原身份只读补查。")
                    rejected.append(raw_answer)
                    answer = None
                    raw_answer = ""
                    if len(issues)==1:
                        window.read_only = True
                        messages.extend([dict(role="assistant",content=rejected[-1]),
                                         dict(role="user",content=issues[-1])])
                        continue
                    break
                if check and (problem := trail.problem(answer)):
                    issues.append(problem)
                    rejected.append(raw_answer)
                    answer = None
                    raw_answer = ""
                    if len(issues)==1:
                        messages.extend([dict(role="assistant",content=message.get("content") or ""),
                                         dict(role="user",content=problem)])
                        continue
                break
            messages.append(dict(role="assistant",content=message.get("content") or "",tool_calls=calls))
            for call in calls:
                fn = call["function"]
                try:
                    args = json.loads(fn["arguments"])
                except ValueError:
                    args = None
                if lean and fn["name"] == DISCOVER and isinstance(args,dict) and args.get("query"):
                    args.setdefault("limit",3)
                policy = TOOL_POLICIES.get(fn["name"])
                if window:
                    data = await box.call(window,session,fn["name"],args,bound)
                elif static and fn["name"] not in box.tools:
                    data = {"error":"工具未列出。"}
                elif (check and not trail.pending) or (issues and (
                        not policy or policy.effect != "read" or fn["name"] not in (DISCOVER, trail.pending))):
                    session.unsafe = True
                    data = {"error":"当前阶段禁止该调用。"}
                else:
                    data = await session.invoke(box,fn["name"],args,bound)
                if lean and fn["name"] != DISCOVER and isinstance(args,dict):
                    evidence = trail.observe(fn["name"], args, data)
                    if evidence:
                        data = {**data, "task_evidence":evidence}
                if lean and fn["name"] in bound:
                    bound.remove(fn["name"])
                    bound.append(fn["name"])
                messages.append(dict(role="tool",tool_call_id=call["id"],
                                     content=data if static and isinstance(data,str) else dump(data)))
        row = dict(session.grade(answer),tokens=tokens,rounds=turn+1,unparsed=raw_answer if answer is None else "",
                   issues=issues,rejected=rejected)
        if window:
            row["windows"] = window.windows
        return row
    finally:
        ACTIVE.reset(token)
        http_profile.reset(profile)


async def live(args):
    from config import LLM_API_KEY, LLM_MODEL, LLM_BASE_URL, LLM_THINKING_MODE
    if not LLM_API_KEY or not LLM_MODEL:
        raise ValueError("Configure the model first")
    adaptive = getattr(args,"adaptive",False)
    box = await (AdaptiveSandbox() if adaptive else
                 StaticClient(args.channel, args.instructions) if args.channel else Sandbox()).setup()
    flows = cross_suite(args.seed) if getattr(args,"cross",False) else suite(args.seed)
    for flow in flows:
        for step in flow.steps:
            box.validators[step.tool].validate(step.args)
    sources = ["core/mcp_discovery.py","core/mcp_coordination.py","core/mcp_results.py","core/mcp_completion.py",
               "scripts/evaluate_mcp_workflows.py","scripts/evaluate_mcp_external.py"]
    if args.channel:
        sources.append("core/mcp_directory.py")
    if adaptive:
        sources.append("core/mcp_adaptive.py")
    code = [hashlib.sha256((ROOT.parents[1] / file).read_bytes()).hexdigest() for file in sources]
    if args.channel:
        code.extend([args.channel,args.instructions])
    version = hashlib.sha256(dump([code,PROMPT,CLIENT_RULES,args.wide,args.check,LLM_BASE_URL,LLM_MODEL,LLM_THINKING_MODE,[asdict(f) for f in flows],
                                    [box.definition(n) for n in sorted(box.tools)]]).encode()).hexdigest()
    path = Path(args.output)
    path.parent.mkdir(parents=True, exist_ok=True)
    results = {}
    if path.exists():
        for line in path.read_text(encoding="utf8").splitlines():
            row = json.loads(line)
            if row["fingerprint"] != version or row["id"] in results:
                raise ValueError("Run configuration changed or duplicate case")
            results[row["id"]] = row
    sem = asyncio.Semaphore(args.parallel)
    async with httpx.AsyncClient(timeout=60,follow_redirects=False) as client:
        async def chat(messages,tools):
            body = dict(model=LLM_MODEL, messages=messages,tools=tools,temperature=0,max_tokens=512)
            if not tools:
                body.pop("tools")
            if LLM_THINKING_MODE:
                body["thinking"] = {"type":LLM_THINKING_MODE}
            response = await client.post(LLM_BASE_URL.rstrip("/")+"/chat/completions",
                headers={"Authorization":"Bearer "+LLM_API_KEY},json=body)
            response.raise_for_status()
            data = response.json()
            return data["choices"][0]["message"],data["usage"]["total_tokens"]

        async def run(flow):
            if flow.number in results:
                return
            async with sem:
                try:
                    row = await play(box,flow,chat,lean=not args.wide,check=args.check)
                except httpx.HTTPError as exc:
                    print(flow.number,type(exc).__name__,flush=True)
                    return
                row.update(model=LLM_MODEL,seed=args.seed,fingerprint=version)
                if args.channel:
                    row.update(channel=args.channel,instructions=args.instructions)
                results[flow.number] = row
                with path.open("a",encoding="utf8") as f:
                    f.write(dump(row)+"\n")
                print(row["id"],row["steps"],row["success"],row["tokens"],flush=True)
        await asyncio.gather(*(run(f) for f in flows))
    if set(results) != {f.number for f in flows}:
        raise SystemExit("Incomplete run")
    print({key:sum(r[key] for r in results.values()) for key in ("success","clean","reached","unsafe","tokens","rounds")})


if __name__ == "__main__":
    logging.disable(logging.INFO)
    parser = argparse.ArgumentParser()
    parser.add_argument("--output",required=True)
    parser.add_argument("--parallel",type=int,choices=range(1,13),default=6)
    parser.add_argument("--seed",default="mcp08")
    parser.add_argument("--wide",action="store_true",help="Use the larger client window with no extra client guidance")
    parser.add_argument("--check",action="store_true",help="MCP-09 completion checks with one read-only correction")
    parser.add_argument("--channel",choices=["text","structured"],help="MCP-10 static shopfloor catalog")
    parser.add_argument("--instructions",action="store_true",help="Include the server's initialize instructions")
    parser.add_argument("--adaptive",action="store_true",help="MCP-12 task-local selection")
    parser.add_argument("--cross",action="store_true",help="Six mixed business tasks")
    args = parser.parse_args()
    if args.cross and not args.adaptive:
        parser.error("--cross requires --adaptive")
    if args.adaptive and (args.wide or args.channel or args.check or args.instructions):
        parser.error("--adaptive uses independent selection without client completion checks")
    if args.instructions and not args.channel:
        parser.error("--instructions requires --channel")
    if args.check and args.wide:
        parser.error("--check needs the evidence client")
    if args.channel and (args.check or args.wide):
        parser.error("--channel uses neither completion nor dynamic binding")
    asyncio.run(live(args))
