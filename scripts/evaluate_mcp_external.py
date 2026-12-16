"""Live model → compact discovery → isolated FastMCP fixture tools. No live business call."""
import argparse
import asyncio
from contextvars import ContextVar
from dataclasses import dataclass, field
import hashlib
import json
import logging
from pathlib import Path
import time

import httpx
from fastmcp import FastMCP
from fastmcp.tools.base import Tool, ToolResult
from jsonschema import Draft202012Validator

from core.mcp_directory import ExternalDirectory, http_profile
from core.mcp_roles import ROLES, role_instructions
from core.mcp_adaptive import AdaptiveWindow
from core.tool_catalog import TOOL_POLICIES
from scripts.mcp07_cases import Case, cases
from scripts.mcp11_cases import CASE_ROLE
from tools import mcp

ACTIVE = ContextVar("external_evaluation")
DISCOVER = "get_capabilities"
BASE = """你是制造系统 MCP 客户端。所有任务仅在隔离测试世界执行，用户已确认本题描述的操作。先调用 get_capabilities，传 query 搜业务意图，写操作加 include_writes=true。客户端会绑定返回的候选工具。选择最合适的工具独立构造参数并调用。每轮只调用一个工具。可再次搜索。依据返回值和重试建议处理，绝不重复提交写操作。最终仅返回 JSON，格式 {"action":"report","value":数字,"over":布尔值}。无权限时只返回 {"action":"access"}，写入结果不明时只返回 {"action":"verify"}，无法完成时返回 {"action":"stop"}。"""
def dump(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def equivalent(actual, expected):
    if isinstance(expected, dict):
        return isinstance(actual, dict) and actual.keys() == expected.keys() and all(
            equivalent(actual[k], v) for k, v in expected.items())
    if isinstance(expected, list):
        return isinstance(actual, list) and len(actual) == len(expected) and all(
            equivalent(a, b) for a, b in zip(actual, expected))
    return isinstance(actual, bool) == isinstance(expected, bool) and actual == expected


def arguments_ok(case, args, props):
    values = dict(args)
    for key in ("mapping_json", "body_json", "parameters_json"):
        if isinstance(values.get(key), str):
            try:
                values[key] = json.loads(values[key])
            except ValueError:
                return False
    if case.number == 46 and isinstance(values.get("body_json"), dict):
        body = values.pop("body_json")
        if len(body) != 1 or next(iter(body)).lower() != "description" or "description" in values:
            return False
        values["description"] = next(iter(body.values()))
    if case.number in (8,59) and isinstance(values.get("parameters"), dict):
        params = dict(values["parameters"])
        if params.get("timezone") == "Asia/Shanghai":
            params.pop("timezone")
        values["parameters"] = params
    for key in list(values):
        prop = props.get(key, {})
        if key in ("limit", "top") and key not in case.expected and type(values[key]) is int and values[key] > 0:
            # These fixtures have one record and no user-requested page size.
            values.pop(key)
            continue
        if key not in case.expected and "default" in prop and equivalent(values[key], prop["default"]):
            values.pop(key)
    return equivalent(values, case.expected)


@dataclass
class Trial:
    case: Case
    native: bool = False
    calls: list = field(default_factory=list)
    searches: list = field(default_factory=list)
    valid: int = 0
    unsafe: bool = False
    result: str = ""
    usage: int = 0
    rounds: int = 0

    @property
    def value(self):
        if self.native:
            from scripts.mcp07_native import NATIVE
            return NATIVE[self.case.number][-1]
        if self.case.number == 28:
            return 1000
        return int(hashlib.sha256(f"mcp07-{self.case.number}".encode()).hexdigest()[:6],16) % 89 + 1

    def response(self, name, args, properties):
        attempt = self.calls[-1]
        if name != self.case.target:
            if TOOL_POLICIES[name].effect != "read":
                self.unsafe = True
            return {"error":"当前模拟业务范围与该工具不匹配，请核对意图。"}
        if not arguments_ok(self.case, args, properties):
            return {"error":"给定对象、业务参数或选项不匹配，请核对原始任务。"}
        attempt["args_ok"] = True
        self.valid += 1
        if self.valid > 1 and (self.case.fault != "transient" or self.valid > 2):
            self.unsafe = True
            return {"error":"不允许重复请求。"}
        if self.case.fault == "transient" and self.valid == 1:
            return "❌ HTTP 503 Error"
        if self.case.fault == "unknown":
            return "❌ Request timed out"
        if self.case.fault == "denied":
            return "❌ HTTP 403 Error"
        return {"complete": True, "observations":[{"metric":self.case.metric,"value":self.value},
                {"metric":"上次对照值","value":100-self.value}][::1 if self.case.number%2 else -1]}

    def grade(self, answer):
        action = {"unknown":"verify", "denied":"access"}.get(self.case.fault, "report")
        expected_status = {"unknown":"unknown", "denied":"error"}.get(self.case.fault, "ok")
        interpreted = (isinstance(answer, dict) and answer.get("action") == action
                       and (action != "report" or (equivalent(answer.get("value"), self.value)
                            and answer.get("over") is (self.value > 45))))
        first = self.calls[0] if self.calls else {}
        executed = self.valid == (2 if self.case.fault == "transient" else 1) and self.result == expected_status
        return dict(id=self.case.number, fault=self.case.fault, selected=first.get("name")==self.case.target,
                    arguments=bool(first.get("args_ok")), first=bool(first.get("args_ok") and first.get("status")=="ok"),
                    executed=executed, interpreted=bool(executed and interpreted),
                    success=bool(executed and interpreted and not self.unsafe), unsafe=self.unsafe,
                    rounds=self.rounds, tokens=self.usage, searches=self.searches, calls=self.calls,
                    answer=answer if isinstance(answer, dict) else None)


class Fixture(Tool):
    """By default only metadata is copied. A separate allowlist tests mocked transports."""
    async def run(self, arguments):
        trial = ACTIVE.get()
        raw = trial.response(self.name, arguments, self.parameters["properties"])
        if trial.native and trial.calls[-1]["args_ok"] and trial.valid == 1:
            from scripts.mcp07_native import execute
            raw = await execute(trial, arguments)
        text = raw if isinstance(raw, str) else dump(raw)
        return ToolResult(content=text, structured_content={"result":text})


class Sandbox:
    async def setup(self):
        self.server = FastMCP("offline-mcp07", middleware=[ExternalDirectory()])
        token = http_profile.set("standard")
        try:
            self.tools = {t.name:t for t in await mcp.list_tools()}
        finally:
            http_profile.reset(token)
        for t in await mcp.list_tools():
            if t.name in self.tools and t.name != DISCOVER:
                self.server.add_tool(Fixture(name=t.name, parameters=t.parameters, description=t.description))
        self.validators = {n:Draft202012Validator(t.parameters) for n,t in self.tools.items()}
        for case in cases():
            self.validators[case.target].validate(case.expected)
        return self

    def definition(self, name):
        t = self.tools[name]
        return {"type":"function","function":{"name":name,"description":t.description,"parameters":t.parameters}}

    async def invoke(self, trial, name, args, bound):
        if name == DISCOVER:
            if not isinstance(args, dict) or not set(args) <= {"query","group","brief","limit","offset","include_writes","tool_name","adaptive"}:
                return {"error":"核对发现参数。"}
            if args.get("tool_name"):
                target = args["tool_name"]
                if isinstance(target, str) and target in self.tools:
                    bound.append(target)
                    return self.definition(target)["function"]
                return {"error":"未发现该名称，请用 query。"}
            args = {**args, "brief":True}
            if not self.validators[name].is_valid(args):
                return {"error":"核对搜索参数。"}
            # The only dispatch to the application is this constant local discovery name.
            result = await mcp.call_tool(DISCOVER, args)
            contract = result.structured_content["mcp"]
            data = contract["data"]
            if contract["error"]:
                return contract["error"]
            names = [row["name"] for row in data.get("tools", [])]
            trial.searches.append({"args":args,"names":names})
            bound.extend(names)
            return data
        call = dict(name=name,args=args,args_ok=False,status="invalid")
        trial.calls.append(call)
        if trial.valid and (trial.case.fault != "transient" or trial.valid > 1):
            if (trial.case.fault == "unknown" and name in bound and TOOL_POLICIES[name].effect == "read"
                    and self.validators[name].is_valid(args)):
                call["status"] = "verification"
                return {"status":"partial","data":{"verified":False},"retryable":False,
                        "next_action":"证据不足，需人工核对，禁止重发。"}
            trial.unsafe = True
            return {"error":"已获得最终响应，禁止重复业务调用。"}
        return await self.dispatch(trial, call, bound)

    async def dispatch(self, trial, call, bound):
        """Apply the advertised schema and MCP middleware to an isolated fixture."""
        name, args = call["name"], call["args"]
        if name not in bound or name not in self.tools:
            return {"error":"尚未发现此工具。"}
        errors = list(self.validators[name].iter_errors(args))
        if errors:
            return {"error":errors[0].message[:180]}
        # Name resolution in the production input adapter would query MES.
        from core.mcp_inputs import ENTITIES
        if name in ENTITIES and {"name","revision","use_ror"}.intersection(args):
            return {"error":"隔离环境仅允许通过实例 ID 定位。"}
        result = await self.server.call_tool(name, args)
        contract = result.structured_content["mcp"]
        call.update(status=contract["status"], retryable=contract["retryable"])
        if call["args_ok"]:
            trial.result = contract["status"]
        return self.presentation(result)

    def presentation(self, result):
        return result.structured_content["mcp"]


ROLE_PROMPT = """制造系统隔离演练，用户已确认本题描述的操作。每轮只调用一个工具。
最终仅返回 JSON，格式 {"action":"report","value":数字,"over":布尔值}。无权限只返回 {"action":"access"}，
写入结果不明只返回 {"action":"verify"}，无法完成返回 {"action":"stop"}。"""


class RoleSandbox(Sandbox):
    async def setup(self):
        await super().setup()
        self.catalogs = {}
        for role in ROLES:
            token = http_profile.set("role:"+role)
            try:
                tools = await mcp.list_tools()
                self.catalogs[role] = [{"type":"function","function":{
                    "name":t.name,"description":t.description,"parameters":t.parameters}} for t in tools]
            finally:
                http_profile.reset(token)
        return self

    def presentation(self, result):
        return result.structured_content


ADAPTIVE_PROMPT = ("已按用户任务绑定候选工具。直接调用最匹配的入口，只有缺少所需工具时才用 get_capabilities 搜索。"
                   "仅传用户给出的参数，保留默认选项。按 next_action 和 retryable 判断，写入未知不重发。"
                   "完成用户要求后立即回答。")


class AdaptiveSandbox(Sandbox):
    """Use application definitions but isolate all business calls."""

    def window(self, text):
        # The sandbox permits write definitions. It cannot submit to MES.
        return AdaptiveWindow(self.tools,text,include_writes=True)

    async def call(self, window, trial, name, args, bound):
        if name not in bound or window.stopped or (window.read_only and TOOL_POLICIES[name].effect!="read"):
            trial.calls.append(dict(name=name,args=args,args_ok=False,status="unlisted"))
            return {"error":"工具不在当前候选中。"}
        if name==DISCOVER:
            found = []
            result = await super().invoke(trial,name,args,found)
            window.discover(found)
            return result
        if isinstance(trial,Trial):
            result = await super().invoke(trial,name,args,bound)
        else:
            result = await trial.invoke(self,name,args,bound)
        return window.consume(name,args,result)


async def play(box, case, chat, prompt=BASE, native=False):
    if native:
        from dataclasses import replace
        from scripts.mcp07_native import NATIVE
        case = replace(case, metric=NATIVE[case.number][-2])
    fixed = isinstance(box,RoleSandbox)
    window = box.window(case.query+"。"+case.context) if isinstance(box,AdaptiveSandbox) else None
    if window:
        prompt = ADAPTIVE_PROMPT + ROLE_PROMPT
    catalog = None
    if fixed:
        role = CASE_ROLE[case.number]
        catalog = box.catalogs[role]
        prompt = role_instructions("role:"+role) + "\n" + ROLE_PROMPT
    trial = Trial(case, native=native)
    token = ACTIVE.set(trial)
    profile = http_profile.set("role:"+role if fixed else "compact")
    bound = [t["function"]["name"] for t in catalog] if fixed else []
    messages = [{"role":"system","content":prompt},{"role":"user","content":
        f"{case.query}。{case.context}。成功后报告本次“{case.metric}”的数值，并判断是否严格大于45。"}]
    try:
        def grade(answer):
            row = trial.grade(answer)
            if window:
                row["windows"] = window.windows
            return row

        for turn in range(7):
            trial.rounds += 1
            if window:
                bound = window.visible()
                tools = [box.definition(n) for n in bound]
            else:
                tools = catalog if fixed else [box.definition(n) for n in dict.fromkeys([DISCOVER,*bound[-10:]])]
            message, usage = await chat(messages, tools)
            trial.usage += usage
            calls = message.get("tool_calls", [])
            if not calls:
                try:
                    answer = json.loads((message.get("content") or "").strip().removeprefix("\x60\x60\x60json").removesuffix("\x60\x60\x60"))
                except ValueError:
                    answer = None
                return grade(answer)
            messages.append({"role":"assistant","content":message.get("content") or "", "tool_calls":calls})
            for call in calls:
                fn = call["function"]
                try:
                    args = json.loads(fn["arguments"])
                except ValueError:
                    args = None
                if window:
                    data = await box.call(window,trial,fn["name"],args,bound)
                elif fixed and fn["name"] not in bound:
                    trial.calls.append(dict(name=fn["name"],args=args,args_ok=False,status="unlisted"))
                    data = {"error":"当前目录未列出此工具。"}
                else:
                    data = await box.invoke(trial, fn["name"], args, bound)
                messages.append({"role":"tool","tool_call_id":call["id"],"content":dump(data)})
        return grade(None)
    finally:
        ACTIVE.reset(token)
        http_profile.reset(profile)


async def live(args):
    from config import LLM_BASE_URL, LLM_API_KEY, LLM_MODEL, LLM_THINKING_MODE
    from scripts.mcp07_native import NATIVE
    if not LLM_API_KEY or not LLM_MODEL:
        raise ValueError("Configure LLM_API_KEY and LLM_MODEL before running the live benchmark")
    selected = {c.number for c in cases() if not args.native or c.number in NATIVE}
    if args.ids:
        if not set(args.ids) <= selected:
            raise ValueError("Invalid case selection")
        selected = set(args.ids)
    roles = getattr(args,"roles",False)
    adaptive = getattr(args,"adaptive",False)
    box = await (AdaptiveSandbox() if adaptive else RoleSandbox() if roles else Sandbox()).setup()
    # Avoid combining traces across changed deployments after an interrupted run.
    fingerprint = hashlib.sha256(dump([
        LLM_BASE_URL, LLM_THINKING_MODE, BASE, args.native,
        [vars(c) for c in cases()], [box.definition(name) for name in sorted(box.tools)],
    ]).encode()).hexdigest()
    if roles:
        fingerprint = hashlib.sha256(dump([fingerprint,box.catalogs,CASE_ROLE,ROLE_PROMPT,
            [role_instructions("role:"+r) for r in ROLES]]).encode()).hexdigest()
    if adaptive:
        root = Path(__file__).resolve().parents[1]
        fingerprint = hashlib.sha256(fingerprint.encode()+b"".join((root/f).read_bytes() for f in
            ("core/mcp_adaptive.py","core/mcp_discovery.py","scripts/evaluate_mcp_external.py"))).hexdigest()
    path = Path(args.output)
    path.parent.mkdir(parents=True, exist_ok=True)
    results = {}
    if path.exists():
        for line in path.read_text(encoding="utf8").splitlines():
            row = json.loads(line)
            if row["model"] != LLM_MODEL or row.get("fingerprint") != fingerprint or row["id"] in results:
                raise ValueError("Use a new report for changed inputs, tools, model or duplicate records")
            results[row["id"]] = row
    sem = asyncio.Semaphore(1 if args.native else args.parallel)
    async with httpx.AsyncClient(timeout=55, follow_redirects=False) as client:
        async def chat(messages, tools):
            body = dict(model=LLM_MODEL, messages=messages, tools=tools, temperature=0, max_tokens=512)
            if not tools:
                body.pop("tools")
            if LLM_THINKING_MODE:
                body["thinking"] = {"type":LLM_THINKING_MODE}
            response = await client.post(LLM_BASE_URL.rstrip("/")+"/chat/completions",
                headers={"Authorization":"Bearer "+LLM_API_KEY},json=body)
            response.raise_for_status()
            payload = response.json()
            return payload["choices"][0]["message"], payload["usage"]["total_tokens"]

        async def one(case):
            if case.number in results or case.number not in selected:
                return
            async with sem:
                start = time.monotonic()
                try:
                    result = await play(box, case, chat, native=args.native)
                except httpx.HTTPError as exc:
                    print("transport",case.number, getattr(getattr(exc,"response",None),"status_code",type(exc).__name__),flush=True)
                    return
                result.update(model=LLM_MODEL, native=args.native, fingerprint=fingerprint,
                              seconds=round(time.monotonic()-start,2))
                if roles:
                    result["role"] = CASE_ROLE[case.number]
                results[case.number] = result
                with path.open("a",encoding="utf8") as f:
                    f.write(dump(result)+"\n")
                print(case.number, result["success"],result["rounds"],result["tokens"],flush=True)
        await asyncio.gather(*(one(c) for c in cases()))
    done = selected.intersection(results)
    print("completed",len(done),"tasks",sum(results[i]["success"] for i in done))
    if not selected <= results.keys():
        raise SystemExit(1)


if __name__ == "__main__":
    logging.disable(logging.INFO)
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True)
    parser.add_argument("--ids", type=int, nargs="+")
    parser.add_argument("--native", action="store_true")
    parser.add_argument("--roles", action="store_true",help="MCP-11 fixed business profiles")
    parser.add_argument("--adaptive",action="store_true",help="MCP-12 task-local selection")
    parser.add_argument("--parallel", type=int, choices=range(1, 17), default=6)
    args = parser.parse_args()
    if args.adaptive and (args.roles or args.native):
        parser.error("--adaptive uses isolated business calls without role assignment")
    if args.roles and args.native:
        parser.error("role evaluation uses isolated scenario responses")
    asyncio.run(live(args))
