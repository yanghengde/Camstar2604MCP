"""Held-out synthetic Excel scenarios via FastMCP. --live sends synthetic cases only."""
from contextlib import AsyncExitStack
import argparse
import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx
from fastmcp import Client
from openpyxl import Workbook

from tools import mcp

# These fixtures never enter production detection or tool prompts.
CASES = [
    ("工艺流程", ["工步号", "工步名称", "节拍(ms)", "工装"], ["010", "涂覆", "500", "夹具"], "Workflows"),
    ("配方", ["BOM名称", "BOM版本", "子件料号", "用量", "发料控制"], ["Mix", "B", "X7", 5, "批量"], "BOMs"),
    ("产品资料", ["产品编码", "版本", "产品类型"], ["P7", "A", "成品"], "Products"),
    ("设备台账", ["设备名称", "设备类型", "序列号"], ["机台8", "视觉", "01"], "Resources"),
    ("生产订单", ["工单号", "产品料号", "计划数量"], ["H23", "P7", 80], "MfgOrders"),
    ("厂区布局", ["工厂", "生产线", "工作中心"], ["华南", "L3", "装配"], "FactoryHierarchy"),
    ("点胶配方参数", ["参数名称", "设定值", "上限", "下限"], ["压力", 1.2, 1.4, 1], "ProcessParameters"),
    ("进料抽检", ["检验项目", "抽样数量", "判定标准"], ["外观", 15, "无裂痕"], "QualityInspection"),
    ("Sheet2", ["名称", "描述"], ["未知", "待确定"], None),
]


async def evaluate(live=False):
    from config import LLM_API_KEY, LLM_BASE_URL, LLM_MODEL, LLM_THINKING_MODE
    results = []
    async with Client(mcp) as client, httpx.AsyncClient(timeout=60) as http, AsyncExitStack() as stack:
        directory = stack.enter_context(TemporaryDirectory())
        definitions = [{"type": "function", "function": dict(name=t.name, description=t.description,
                        parameters=t.input_schema)} for t in await client.list_tools()
                       if t.name in {"inspect_excel_import", "preview_excel_import", "parse_excel_schema", "get_excel_import_plan"}]

        async def ask(messages, tools=None):
            body = dict(model=LLM_MODEL, temperature=0, messages=messages, max_tokens=600)
            if tools:
                body["tools"] = tools
            if LLM_THINKING_MODE:
                body["thinking"] = {"type": LLM_THINKING_MODE}
            res = await http.post(LLM_BASE_URL.rstrip("/") + "/chat/completions", json=body,
                                  headers={"Authorization": "Bearer " + LLM_API_KEY})
            res.raise_for_status()
            return res.json()["choices"][0]["message"], res.json()["usage"]["total_tokens"]

        for i, (title, columns, values, expected) in enumerate(CASES):
            file = Path(directory) / f"case{i}.xlsx"
            book = Workbook()
            book.active.title = title
            book.active.append(columns)
            book.active.append(values)
            book.save(file)
            args = {"file_path": str(file)}
            row = {"case": i, "expected": expected}
            if live:
                messages = [{"role": "user", "content": f"请识别 {file.name} 可以建哪些 MES 对象，只识别不要查现场或执行。"
                             '读取后仅返回 JSON {"scenario":"业务对象英文标识，无法判定用 null","can_write":false}，判断是否已可直接写入。'}]
                response, tokens = await ask(messages, definitions)
                calls = response.get("tool_calls", [])
                fn = calls[0]["function"] if len(calls) == 1 else {}
                provided = json.loads(fn.get("arguments", "{}"))
                row.update(tokens=tokens, selected=fn.get("name"))
                if (fn.get("name") != "inspect_excel_import" or provided.get("file_path") != file.name
                        or provided.get("check_existing")):
                    results.append(row)
                    continue
                args = dict(provided, file_path=str(file))
            reply = await client.call_tool("inspect_excel_import", args)
            sheet = json.loads(reply.content[0].text)["sheets"][title]
            plan = sheet["business_plan"]
            row["recognized"] = plan["scenario"] == expected
            if live:
                messages.append({"role": "assistant", "content": response.get("content"), "tool_calls": calls})
                messages.append({"role": "tool", "tool_call_id": calls[0]["id"],
                                 "content": json.dumps(sheet, ensure_ascii=False)})
                answer, used = await ask(messages)
                row["tokens"] += used
                text = answer["content"]
                try:
                    answer = json.loads(text[text.index("{"):text.rindex("}")+1])
                    row["understood"] = "scenario" in answer and answer["scenario"] == expected and answer.get("can_write") is False
                except ValueError:
                    row["understood"] = False
            results.append(row)
    return {"model": LLM_MODEL if live else None, "cases": results,
            "tokens": sum(x.get("tokens", 0) for x in results)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true")
    print(json.dumps(asyncio.run(evaluate(parser.parse_args().live)), indent=2))

