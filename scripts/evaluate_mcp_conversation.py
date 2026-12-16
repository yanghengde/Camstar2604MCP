"""MCP-14. Replay scripted users against a real model and isolated read-only tools."""
import argparse
import asyncio
from dataclasses import asdict, replace
import json
from pathlib import Path

from core.tool_catalog import TOOL_POLICIES
from scripts.evaluate_mcp_language import Sandbox, asks_for, batch, digest, play
from scripts.mcp14_cases import cases


async def conversation(box, case, chat, tuned=False, reviewed=True):
    history = []
    turns = []
    if tuned:
        from core.mcp_conversation import Conversation
        state = Conversation()
    for task in case[1:]:
        transcript = []

        async def capture(messages, tools):
            message, usage = await chat(messages, tools)
            transcript[:] = messages[1:] + [message]
            return message, usage

        # The runner never supplies the next user answer inside a single turn.
        probe = replace(task, steps=(("", {}),), reply="", topics=()) if task.topics else task
        context = state.prepare(task.text, receipt_mode=True) if tuned else None
        result = await play(box, probe, capture, True, True, history=state.history() if tuned else history, context=context)
        if task.topics:
            result["success"] = (not result["calls"] and len(result["questions"]) == 1
                                 and asks_for(task, result["questions"][0]))
        else:
            result["success"] &= len(result["calls"]) == len(task.steps)
        if tuned:
            state.observe(task.text, result["calls"], result["answer"])
        else:
            history = transcript
        turns.append(result)
    return dict(group=case[0], turns=turns, success=all(t["success"] for t in turns),
                tokens=sum(t["tokens"] for t in turns))


async def live(args):
    from config import LLM_API_KEY, LLM_MODEL
    if not LLM_API_KEY or LLM_MODEL != "deepseek-flash":
        raise ValueError("Expected configured DeepSeek Flash")
    tasks = list(enumerate(cases(), 1))
    box = await Sandbox().setup()
    for _, case in tasks:
        for task in case[1:]:
            for name, values in task.steps:
                if TOOL_POLICIES[name].effect != "read":
                    raise ValueError(name)
                box.validators[name].validate(values)
    files = [Path(__file__), Path("scripts/evaluate_mcp_language.py"), Path("core/mcp_language.py")]
    if args.tuned:
        files.append(Path("core/mcp_conversation.py"))
    version = digest([LLM_MODEL, args.tuned, [p.read_text(encoding="utf8") for p in files],
                      [[group, *map(asdict, turns)] for _, (group, *turns) in tasks]])
    args.output.parent.mkdir(exist_ok=True, parents=True)
    done = set()
    if args.output.exists():
        for line in args.output.read_text(encoding="utf8").splitlines():
            row = json.loads(line)
            if row["fingerprint"] != version or row["id"] in done:
                raise ValueError("Changed configuration or duplicate id")
            done.add(row["id"])
    await batch(box, tasks, done, args, version, conversation)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--tuned", action="store_true")
    parser.set_defaults(split="conversation", reviewed=True)
    asyncio.run(live(parser.parse_args()))
