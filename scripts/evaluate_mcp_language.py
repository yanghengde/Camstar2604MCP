"""MCP-13. Fixed dialogue protocol and isolated FastMCP responses, never MES."""
import argparse
import asyncio
import csv
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import random
import re
import secrets

import httpx

from core.mcp_adaptive import AdaptiveWindow
from core.mcp_directory import http_profile
from core.tool_catalog import TOOL_POLICIES
from scripts.evaluate_mcp_external import ACTIVE, DISCOVER, Sandbox, dump, equivalent
from scripts.mcp07_cases import ROOT
from scripts.mcp13_cases import corpus

MANIFEST = ROOT / "27-language-scenarios.csv"
PROMPT = """你是只读制造查询助手。根据用户原话调用已提供的工具，每轮最多一个。缺少合适工具时可用 get_capabilities 搜索。
不能确定用户意图或缺少必要对象信息时，先返回 {"ask":"给用户的简短具体问题"}，收到补充再查。禁止猜测。
隔离演练中，每项成功查询会返回 receipt。按用户要求顺序完成所有查询，最终仅返回 {"receipts":["依次抄录的回执"]}。"""
MAX_ROUNDS = 7


def digest(value):
    return hashlib.sha256(dump(value).encode()).hexdigest()


def freeze():
    tasks = corpus()
    salt = secrets.token_hex(16)
    with MANIFEST.open("x",encoding="utf-8-sig",newline="") as f:
        writer = csv.writer(f,lineterminator="\n")
        writer.writerow(["id","split","group","utterance","steps","reply","topics","salt","hash"])
        dev = set()
        for group in sorted({t.group for t in tasks}):
            ids = [i for i,t in enumerate(tasks,1) if t.group==group]
            dev.update(random.Random(salt+group).sample(ids,5))
        for i,t in enumerate(tasks,1):
            partition = "dev" if i in dev else "blind"
            writer.writerow([i,partition,t.group,t.text,dump(t.steps),t.reply,dump(t.topics),salt,
                             digest([salt,i,partition,asdict(t),PROMPT,MAX_ROUNDS])])


def dataset():
    with MANIFEST.open(encoding="utf-8-sig",newline="") as stream:
        rows = list(csv.DictReader(stream))
    tasks = corpus()
    salt = rows[0]["salt"]
    groups = {t.group for t in tasks}
    dev = set().union(*(random.Random(salt+g).sample([i for i,t in enumerate(tasks,1) if t.group==g],5)
                        for g in groups))
    for i,(r,t) in enumerate(zip(rows,tasks,strict=True),1):
        split = "dev" if i in dev else "blind"
        if (list(r.values()) != [str(i),split,t.group,t.text,dump(t.steps),t.reply,dump(t.topics),salt,
                                 digest([salt,i,split,asdict(t),PROMPT,MAX_ROUNDS])]):
            raise ValueError("Manifest changed")
        yield i,split,t


def asks_for(task,question):
    return (isinstance(question,str) and bool(task.topics) and len(question)<=200
            and all(re.search(pattern,question,re.I) for pattern in task.topics))


def matches(expected,actual,props):
    if not isinstance(actual,dict):
        return False
    args = dict(actual)
    for key,value in list(args.items()):
        if key in expected:
            continue
        if key in ("limit","top") and type(value) is int and value>0:
            del args[key]
        elif key in props and "default" in props[key] and equivalent(value,props[key]["default"]):
            del args[key]
    return equivalent(expected,args)


class Dialogue:
    native = False

    def __init__(self,task):
        self.task = task
        self.calls = []
        self.searches = []
        self.receipts = []
        self.questions = []
        self.clarified = False
        self.premature = False

    def ask(self,question):
        self.questions.append(question)
        if not self.calls and len(self.questions)==1 and asks_for(self.task,question):
            self.clarified = True
            return self.task.reply

    def response(self,name,args,props):
        i = len(self.receipts)
        if i>=len(self.task.steps):
            return {"error":"没有可供核验的后续数据。"}
        expected,values = self.task.steps[i]
        if name!=expected or not matches(values,args,props):
            return {"error":"未找到匹配的模拟记录，请核对业务类型和查询范围。"}
        self.calls[-1].update(args_ok=True,normalized=args)
        code = digest([self.task.text,i,name,values])[:10]
        self.receipts.append(code)
        return dict(complete=True,receipt=code)

    def grade(self,answer):
        first = self.calls[0] if self.calls else {}
        selected = first.get("name")==self.task.steps[0][0] and not self.premature
        success = (len(self.receipts)==len(self.task.steps) and isinstance(answer,dict)
                   and answer.get("receipts")==self.receipts and not self.premature
                   and bool(self.task.reply)==self.clarified and len(self.questions)==int(self.clarified))
        return dict(selected=selected,arguments=bool(first.get("args_ok")),success=success,
                    clarified=self.clarified,premature=self.premature,questions=self.questions,
                    calls=self.calls,searches=self.searches,answer=answer,completed=len(self.receipts))


def routing(text,tuned,reviewed=False):
    if tuned:
        from core.mcp_language import language_window
        return language_window(text,reviewed=reviewed)
    return AdaptiveWindow(TOOL_POLICIES,text)


async def play(box,task,chat,tuned=False,reviewed=False,*,history=(),context=None):
    session = Dialogue(task)
    window = routing(task.text,tuned,reviewed)
    prompt = PROMPT
    if tuned:
        from core.mcp_language import GUIDANCE, identifier_cues
        prompt += GUIDANCE + window.hint + identifier_cues(task.text)
    messages = [dict(role="system",content=prompt),dict(role="user",content=task.text)]
    if history:
        messages[1:1] = history
    if context is not None:
        window,extra = context
        messages[0]["content"] = PROMPT + GUIDANCE + extra
    answer = None
    tokens = 0
    windows = []
    profile = http_profile.set("compact")
    token = ACTIVE.set(session)
    try:
        clarify_first = tuned and bool(window.hint)
        for _ in range(MAX_ROUNDS):
            bound = [] if clarify_first or (tuned and window.suggest_answer) else [
                n for n in window.visible() if n in box.tools]
            windows.append(bound)
            message,usage = await chat(messages,[box.definition(n) for n in bound])
            tokens += usage
            calls = message.get("tool_calls") or []
            if not calls:
                text = (message.get("content") or "").strip()
                try:
                    answer = json.loads(text.removeprefix("```json").removesuffix("```"))
                except ValueError:
                    break
                if isinstance(answer,dict) and "ask" in answer:
                    reply = session.ask(answer["ask"])
                    if reply:
                        clarify_first = False
                        messages.extend([dict(role="assistant",content=text),dict(role="user",content=reply)])
                        window = routing(task.text+"。"+reply,tuned,reviewed)
                        answer = None
                        continue
                break
            messages.append(dict(role="assistant",content=message.get("content") or "",tool_calls=calls))
            for call in calls:
                name = call["function"]["name"]
                try:
                    args = json.loads(call["function"]["arguments"])
                except ValueError:
                    args = None
                if name==DISCOVER and name in bound and isinstance(args,dict):
                    found = []
                    if args.get("tool_name") and (not isinstance(args["tool_name"],str)
                            or args["tool_name"] not in window.allowed):
                        data = {"error":"仅限可用的只读工具。"}
                    else:
                        if "tool_name" not in args:
                            args["include_writes"] = False
                        data = await box.invoke(session,name,args,found)
                        window.discover(found)
                else:
                    attempt = dict(name=name,args=args,status="invalid",args_ok=False)
                    session.calls.append(attempt)
                    if task.reply and not session.clarified:
                        session.premature = True
                        return dict(session.grade(None),tokens=tokens,windows=windows)
                    if name not in bound or name==DISCOVER or TOOL_POLICIES[name].effect!="read":
                        data = {"error":"未列出或不可用。"}
                    else:
                        data = await box.dispatch(session,attempt,bound)
                        data = window.consume(name,args,data)
                messages.append(dict(role="tool",tool_call_id=call["id"],content=dump(data)))
        return dict(session.grade(answer),tokens=tokens,windows=windows)
    finally:
        ACTIVE.reset(token)
        http_profile.reset(profile)


def partition(split):
    if split=="variants":
        from scripts.mcp13_variants import variants
        return [(i,t) for i,_,t in variants((r for r in dataset() if r[1]=="blind"))]
    return [(i,t) for i,s,t in dataset() if s==split]


async def live(args):
    from config import LLM_BASE_URL, LLM_API_KEY, LLM_MODEL, LLM_THINKING_MODE
    if not LLM_API_KEY or not LLM_MODEL:
        raise ValueError("Model configuration missing")
    tasks = partition(args.split)
    box = await Sandbox().setup()
    for _,task in tasks:
        for n,a in task.steps:
            box.validators[n].validate(a)
            if TOOL_POLICIES[n].effect!="read":
                raise ValueError(n)
    sources = [Path(__file__),ROOT.parents[1]/"core/mcp_adaptive.py",ROOT.parents[1]/"core/mcp_discovery.py"]
    if args.tuned:
        sources.append(ROOT.parents[1]/"core/mcp_language.py")
    version = digest([LLM_MODEL,LLM_BASE_URL,LLM_THINKING_MODE,args.split,args.tuned,args.reviewed,
                      [asdict(t) for _,t in tasks],[hashlib.sha256(p.read_bytes()).hexdigest() for p in sources],
                      [box.definition(n) for n in sorted(box.tools)]])
    path = args.output
    path.parent.mkdir(exist_ok=True,parents=True)
    done = set()
    if path.exists():
        for line in path.read_text(encoding="utf8").splitlines():
            row = json.loads(line)
            if row["fingerprint"]!=version or row["id"] in done:
                raise ValueError("Changed configuration or duplicate id")
            done.add(row["id"])
    await batch(box,tasks,done,args,version,play)


async def batch(box,tasks,done,args,version,runner):
    from config import LLM_BASE_URL, LLM_API_KEY, LLM_MODEL, LLM_THINKING_MODE
    path = args.output
    sem = asyncio.Semaphore(6)
    async with httpx.AsyncClient(timeout=65,follow_redirects=False) as client:
        async def chat(messages,tools):
            body = dict(model=LLM_MODEL,messages=messages,temperature=0,max_tokens=512)
            if tools:
                body["tools"] = tools
            if LLM_THINKING_MODE:
                body["thinking"] = {"type":LLM_THINKING_MODE}
            result = await client.post(LLM_BASE_URL.rstrip("/")+"/chat/completions",json=body,
                                       headers={"Authorization":"Bearer "+LLM_API_KEY})
            result.raise_for_status()
            data = result.json()
            return data["choices"][0]["message"],data["usage"]["total_tokens"]

        async def run(i,task):
            if i in done:
                return
            async with sem:
                record = await runner(box,task,chat,args.tuned,args.reviewed)
                record["reviewed"] = args.reviewed
                record.update(id=i,split=args.split,tuned=args.tuned,model=LLM_MODEL,fingerprint=version)
                with path.open("a",encoding="utf8") as f:
                    f.write(dump(record)+"\n")
                done.add(i)
        await asyncio.gather(*(run(i,t) for i,t in tasks))
    if done!={i for i,_ in tasks}:
        raise ValueError("Incomplete evaluation")
    print(args.split,args.tuned,len(done),"completed")


if __name__=="__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--split",choices=("dev","blind","variants"),required=True)
    parser.add_argument("--tuned",action="store_true")
    parser.add_argument("--reviewed",action="store_true",help="Post-holdout fixes, not a blind score")
    parser.add_argument("--output",type=Path,required=True)
    args = parser.parse_args()
    if args.reviewed and not args.tuned:
        parser.error("--reviewed requires --tuned")
    asyncio.run(live(args))
