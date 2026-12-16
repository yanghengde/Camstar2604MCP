"""Generate one additional set of unseen phrasings after freezing the selector."""
import asyncio
import csv
from dataclasses import replace
import hashlib
import json
import re
import sys
import httpx
from scripts.mcp07_cases import ROOT

VARIANTS = ROOT / "29-language-variants.csv"
GUIDE = """请把五条制造现场问句逐条换成另一种真实用户说法。保留原始对象类型、具体查询目的、否定范围、任务顺序和所有实际编号、版本、单位、大小写。不添加对象或参数，不解答。问题不明确时必须同样不明确。保持所指定的语言现象。错别字类改用新的同音或近形错字但不能改变编号。简称类保留简称，混合类必须中英混用。不要使用工具名。返回JSON对象 {"items":["...", "...", "...", "...", "..."]}，顺序不变。"""


def variants(original):
    with VARIANTS.open(encoding="utf-8-sig",newline="") as stream:
        rows = list(csv.DictReader(stream))
    for (i,split,t),row in zip(original,rows,strict=True):
        if (split!="blind" or int(row["id"])!=i or row["group"]!=t.group
                or row["source"]!=hashlib.sha256(t.text.encode()).hexdigest()
                or not row["utterance"].strip() or row["utterance"]==t.text):
            raise ValueError("Changed held-out wording or order")
        yield i,"variants",replace(t,text=row["utterance"])


def distinct(task,item):
    clean = lambda s:re.sub(r"[\W_]", "",s).casefold()
    ids = re.findall(r"[a-zA-Z0-9-]*[0-9][a-zA-Z0-9-]*",task.text)
    return (isinstance(item,str) and clean(task.text)!=clean(item) and 4<=len(item)<=160
            and all(identifier in item for identifier in ids))


async def generate(refine=False):
    from config import LLM_BASE_URL, LLM_API_KEY, LLM_MODEL, LLM_THINKING_MODE
    from scripts.evaluate_mcp_language import dataset
    if VARIANTS.exists() and not refine:
        raise FileExistsError("Frozen wording already exists")
    held = [(i,t) for i,s,t in dataset() if s=="blind"]
    groups = list(dict.fromkeys(t.group for i,t in held))
    async with httpx.AsyncClient(timeout=65,follow_redirects=False) as client:
        async def one(group):
            tasks = [(i,t) for i,t in held if t.group==group]
            prompt = json.dumps([t.text for _,t in tasks],ensure_ascii=False)
            body = dict(model=LLM_MODEL,temperature=0.8,max_tokens=900,
                        messages=[dict(role="system",content=GUIDE),dict(role="user",content=group+"\n"+prompt)])
            if LLM_THINKING_MODE:
                body["thinking"] = {"type":LLM_THINKING_MODE}
            r = await client.post(LLM_BASE_URL.rstrip("/")+"/chat/completions",json=body,
                                  headers={"Authorization":"Bearer "+LLM_API_KEY})
            r.raise_for_status()
            data = r.json()
            text = data["choices"][0]["message"]["content"].strip().removeprefix("```json").removesuffix("```")
            items = json.loads(text)["items"]
            return [(i,t.group,item,hashlib.sha256(t.text.encode()).hexdigest(),LLM_MODEL,
                     data["usage"]["total_tokens"] if j==0 else 0)
                    for j,((i,t),item) in enumerate(zip(tasks,items,strict=True))]
        if refine:
            with VARIANTS.open(encoding="utf-8-sig",newline="") as f:
                rows = [(int(r["id"]),r["group"],r["utterance"],r["source"],r["model"],int(r["group_tokens"]))
                        for r in csv.DictReader(f)]
        else:
            rows = [row for block in await asyncio.gather(*(one(g) for g in groups)) for row in block]
        sem = asyncio.Semaphore(5)
        async def ensure(row):
            i,group,item,source,model,tokens = row
            task = dict(held)[i]
            for _ in range(3):
                if distinct(task,item):
                    break
                body = dict(model=LLM_MODEL,temperature=0.9,max_tokens=200,messages=[
                    dict(role="system",content="写一句工厂同事间的即时消息。必须换词和改变语序，不能照抄，保留所有编号、单位、大小写和任务先后顺序。只改表达，不增加信息或回答，保留歧义、缺参和指定语言风格。直接输出一句，不要加引号。"),
                    dict(role="user",content=group+"风格，原话："+task.text)])
                if LLM_THINKING_MODE:
                    body["thinking"] = {"type":LLM_THINKING_MODE}
                async with sem:
                    response = await client.post(LLM_BASE_URL.rstrip("/")+"/chat/completions",json=body,
                                                 headers={"Authorization":"Bearer "+LLM_API_KEY})
                    response.raise_for_status()
                    data = response.json()
                    item = data["choices"][0]["message"]["content"].strip()
                    tokens += data["usage"]["total_tokens"]
            if not distinct(task,item):
                raise ValueError(f"No distinct text at {i}")
            return i,group,item,source,model,tokens
        rows = await asyncio.gather(*(ensure(row) for row in rows))
    with VARIANTS.open("w" if refine else "x",encoding="utf-8-sig",newline="") as f:
        writer = csv.writer(f,lineterminator="\n")
        writer.writerow(["id","group","utterance","source","model","group_tokens"])
        writer.writerows(sorted(rows))
    print(len(rows),sum(r[-1] for r in rows))


if __name__=="__main__":
    asyncio.run(generate("--refine" in sys.argv))
