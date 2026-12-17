"""Opt-in live Flash evaluation via standard FastMCP definitions and read-only allowlist."""
import asyncio
import json
from openai import AsyncOpenAI
from fastmcp import Client
from config import LLM_API_KEY, LLM_BASE_URL, LLM_MODEL
from core.mcp_directory import http_profile
from core.tool_catalog import TOOL_POLICIES
from tools import mcp
from tools.detail_views import LABELS
from tools.modeling_details import raw_json
from core.http_client import request


async def run():
    token = http_profile.set("standard")
    try:
        async with Client(mcp) as client, AsyncOpenAI(api_key=LLM_API_KEY, base_url=LLM_BASE_URL,
                                                      max_retries=1, timeout=60) as model:
            tools = [{"type": "function", "function": {"name": t.name, "description": t.description,
                       "parameters": t.inputSchema}} for t in await client.list_tools()
                     if t.name in LABELS and TOOL_POLICIES[t.name].effect == "read"]
            scores = []
            for entity, name in (("Specs", "get_spec"), ("Operations", "get_operation"),
                                 ("Products", "get_product"), ("MfgOrders", "get_mfgorder"),
                                 ("BOMs", "get_bom_details"), ("Workflows", "get_workflow"),
                                 ("Resources", "get_resource_details")):
                page = json.loads(await request("GET", "/api/" + entity, params={"$top": 1}, response_formatter=raw_json))
                if not page.get("value"):
                    print(entity, "no sample")
                    continue
                key = page["value"][0]["InstanceID"]
                for view, task in (("full", "实时读取完整详情"), ("deep", "深入查询跨对象关联及明细")):
                    prompt = f"{LABELS[name]} InstanceID {key}，{task}。"
                    score = {"domain": entity, "target": view, "selection": False, "execution": False,
                             "understanding": False, "tokens": 0}
                    scores.append(score)
                    try:
                        result = await model.chat.completions.create(model=LLM_MODEL, tools=tools,
                            messages=[{"role": "user", "content": prompt}], max_tokens=500)
                        score["tokens"] += result.usage.total_tokens
                        call = result.choices[0].message.tool_calls[0].function
                        score["selected_tool"] = call.name
                        args = json.loads(call.arguments)
                        score["selection"] = call.name == name
                        score["view"] = args.get("view")
                        if (call.name == name and args.get("view") == view and
                                args.get("key", args.get("instance_id")) == key):
                            response = await client.call_tool(name, args, raise_on_error=False)
                            if response.is_error:
                                score["failure"] = "tool_error"
                                score["parameters"] = sorted(args)
                                raise ValueError("tool_error")
                            data = json.loads(response.content[0].text)
                            score["execution"] = not response.is_error and bool(data.get("data"))
                            if score["execution"]:
                                evidence = {k: data.get(k) for k in ("scope_note", "note", "complete", "coverage", "pages", "warnings")}
                                answer = await model.chat.completions.create(model=LLM_MODEL, max_tokens=200,
                                    messages=[{"role": "user", "content": "依据本次请求的视图范围，服务是否标记本次取数完整？只回答YES或NO。"
                                               + json.dumps(evidence, ensure_ascii=False)}])
                                score["tokens"] += answer.usage.total_tokens
                                score["understanding"] = answer.choices[0].message.content.strip().upper() == (
                                    "YES" if data.get("complete") is True else "NO")
                    except Exception as exc:
                        score.setdefault("failure", type(exc).__name__)
                    print(json.dumps(score), flush=True)
            print("attempts", len(scores), "verified", sum(s["understanding"] for s in scores),
                  "tokens", sum(s["tokens"] for s in scores))
    finally:
        http_profile.reset(token)


if __name__ == "__main__":
    asyncio.run(run())

