"""Opt-in client context for read-only MCP discovery. One instance per chat and principal."""
from collections import deque
import json
import re

from core.mcp_language import LanguageWindow
from core.tool_catalog import TOOL_POLICIES


class Conversation:
    """Retain short user context and successful read identities, never raw result payloads."""

    def __init__(self, names=None):
        self.names = frozenset(TOOL_POLICIES if names is None else names)
        self.recent = deque(maxlen=4)

    def observe(self, text, calls, answer):
        reads = []
        for call in calls:
            name = call.get("name")
            if (name not in self.names or name not in TOOL_POLICIES
                    or TOOL_POLICIES[name].effect != "read" or call.get("status") != "ok"):
                continue
            args = call.get("normalized", call.get("args"))
            if isinstance(args, dict):
                identity = {k:v for k,v in args.items() if isinstance(v, str) and len(v)<=128
                            and (k.endswith("_name") or k in ("from_uom", "to_uom"))}
                reads.append((name, identity))
        question = answer.get("ask") if isinstance(answer, dict) else None
        self.recent.append((text[:200], reads[-3:], question[:200] if isinstance(question,str) else ""))

    def history(self):
        if not self.recent:
            return []
        records = [{"原话": text, "已查": reads, "待补": question}
                   for text, reads, question in self.recent]
        return [dict(role="user", content="历史摘要（由早到晚，仅供参考）" +
                     json.dumps(records, ensure_ascii=False, separators=(",", ":")))]

    def prepare(self, text, *, receipt_mode=False):
        window = LanguageWindow(self.names, text)
        prefix = "每次仅返回本轮新查询的回执。" if receipt_mode else "只报告本轮新查询的结果。"
        guidance = "\n" + prefix + """过去成功查询仅用于理解指代。新对象或更正优先，同类追问沿用未变参数，
切换类型不沿用旧对象，除非明确指定编号不变。补充回答要接续未完成的问题。前一个指最近对象之前的那个，刚才指最近一次，回到某类对象指该类最近一次。
历史摘要只作参考，禁止仿写摘要或假装已查。本轮必须实际调用工具或提出必要问题。"""
        if not self.recent:
            if window.hint:
                guidance += "\n" + window.hint + ' 只输出 {"ask":"具体问题"}，不要输出解释或调用工具。'
            return window, guidance
        previous = [name for _,reads,_ in reversed(self.recent) for name,_ in reversed(reads)]
        pending = []
        for utterance, _, question in reversed(self.recent):
            if not question:
                break
            pending.insert(0, utterance)
        if pending:
            window = LanguageWindow(self.names, "。".join([*pending,text]))
            if window.hint:
                guidance += "\n结合已提供的字段，只追问仍缺少的内容。" + window.hint
        elif (previous and re.search("它|这张|这台|前一个|刚才|同组织|另一台|一样|编号不变|改成|打错|说错", text)
              and not re.search("不确定|没填|待定|忘记|没说|没想好|这个批次", text)):
            window.hint = ""
        # Keep the latest intent available even if the new message contains only a correction.
        preferred = []
        if re.search("任务",text) and ("工单" in text or any("mfgorder" in n for n in previous)):
            preferred.append("get_mfgorder_tasks")
        if re.search("运行状态",text) and any("resource" in n for n in previous):
            preferred.append("get_resource_operational_state")
        window.pending = list(dict.fromkeys([*preferred,*previous[:1],*window.pending,*previous[1:]]))
        return window, guidance
