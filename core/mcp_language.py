"""Optional Chinese/English retrieval cues. Never rewrite actual tool arguments."""
import re
from core.mcp_adaptive import AdaptiveWindow, candidates
from core.tool_catalog import TOOL_POLICIES


GUIDANCE = """
编号不能代表对象类型。若有歧义先问，说明可能选项。缺必要字段先问缺项，不得用问号试探。
MO、WO、EQP 等独立类别词后有空格时只传实际编号。连字符连接的编号必须完整保留。补充后合并上下文。
每个请求的查询成功后保留结果，不重复或追加无关查询。"""

# Retrieval-only vocabulary. Never feed the expanded string into a tool call.
_TERMS = {
    "工旦":"工单", "工令":"工单", "工票":"工单",
    "机台":"设备", "机抬":"设备", "设各":"设备", "设备组":"资源组",
    "盒子":"容器", "箱子":"容器", "容气":"容器", "容噐":"容器",
    "抽检批":"抽样批", "试样批":"抽样批", "工规":"工艺规范",
    "历吏":"历史", "履历":"历史", "记绿":"记录", "任物":"任务",
    "开线":"开工", "前置条件":"条件", "条仵":"条件", "运形":"运行",
    "采极":"采集","维保":"维护","回溯":"追溯","数亮":"数量","报工量":"生产数量",
}
_ENGLISH = {
    "mo":"工单","wo":"工单","eqp":"设备","equipment":"设备","machine":"设备",
    "container":"容器","wip":"在制品 工序分布","uom":"单位","spec":"工艺规范",
    "data collection":"采集","inspection":"检验","history":"历史","pending":"待办",
    "throughput":"吞吐","process route":"工艺路线","linked documents":"关联文档",
    "sampling lot":"抽样批","disposition readiness":"处置条件","component issue":"组件投料",
    "labor time":"人工工时","execution":"执行","pre/post":"前后置",
}
_TOKEN = re.compile(r"(?<![a-z0-9_-])("+"|".join(re.escape(k) for k in sorted(_ENGLISH,key=len,reverse=True))
                    +r")(?![a-z0-9_-])",re.I)
_PHRASES = (
    (r"投过.{0,5}料|投了.{0,5}料|投料记录","组件投料历史"),
    (r"欠.{0,6}检验|检验.{0,4}没做","容器检验任务"),
    (r"趴窝|在跑|是否开着","设备运行状态"),
    (r"收尾|结单","工单完工条件"),
    (r"开工.{0,3}条件","工单开工条件"),
    (r"待办.{0,8}采集|采集.{0,6}待办","容器待采集要求"),
    (r"人工工时|进出站历时","工单生产工时"),
    (r"设备.{0,30}事件记录","设备事件历史"),
    (r"总共做出来|整单产量","全工单生产数量汇总"),
)


def search_text(text):
    text = _TOKEN.sub(lambda m:_ENGLISH[m[0].lower()],text)
    for old,new in _TERMS.items():
        text = text.replace(old,new)
    cues = [cue for pattern,cue in _PHRASES if re.search(pattern,text)]
    return " ".join([*cues,text])


def language_candidates(names,query,group=None,include_writes=False,*,reviewed=True):
    """Add ranked reads only. Write candidates must survive original intent filters."""
    names = frozenset(names)
    original = candidates(names,query,group,include_writes)
    if reviewed and query.strip() not in names:
        hints = []
        normalized = search_text(query)
        if re.search(r"出不了站|无法出站|出不去|出站.{0,4}(?:卡|失败)",normalized):
            hints.append("容器出站诊断")
        if "工单" in normalized and re.search(r"没做|没干|没完成|未完成的任务|还剩什么活",normalized):
            hints.append("工单待办任务")
        if "质量事件" in normalized and re.search("关单|结案|关闭",normalized):
            hints.append("质量事件关闭上下文")
        if hints:
            # Only promote a read in single-intent queries.
            if not re.search(r"然后|接着|再查|随后|[；;]",query):
                reads = candidates(names," ".join(hints),group,False)
                if reads and (not original or TOOL_POLICIES[original[0]].effect=="read"):
                    return list(dict.fromkeys([reads[0],*original,*reads]))
    if (query.strip() in names or search_text(query)==query and not re.search(r"；|;|然后|接着|再查",query)
            or include_writes and original and TOOL_POLICIES[original[0]].effect!="read"):
        return original
    from core.mcp_adaptive import _CONCEPTS
    if sum(bool(re.search(pattern,query)) for pattern,_ in _CONCEPTS)>1:
        return original
    clauses = [c.strip() for c in re.split(r"[；;。\n]|然后|接着|再查",query) if c.strip()]
    choices = []
    for clause in clauses[:6]:
        expanded = search_text(clause)
        ranked = candidates(names,expanded,group,False)
        if (re.search(r"人工工时|进出站历时",expanded) and "提交" not in clause
                and "get_production_worktime" in names
                and group in (None,TOOL_POLICIES["get_production_worktime"].group)):
            ranked.insert(0,"get_production_worktime")
        if ranked:
            choices.append(ranked)
    if not choices:
        return original
    heads = [items[0] for items in choices]
    return list(dict.fromkeys([*heads,*choices[0][:2],*original,*(n for items in choices for n in items)]))


def clarification_hint(text,*,reviewed=True):
    """A hint only. ID prefixes are not reliable evidence of a business object."""
    if text.strip() in TOOL_POLICIES:
        return ""
    if reviewed:
        if re.search(r"是个批|是批次|这个批次",text) and not re.search(r"抽样|抽检|生产批|容器|检验批",text):
            return "请先确认这是抽样批、生产批还是容器，以及需要查询的具体业务。"
        if re.search(r"抽样批(?:的)?(?:事务|维护)?历史",text) and not re.search(r"[0-9]|编号为|批名|[“「『]",text):
            return "请提供抽样批的名称或批号。"
        if ("质量事件" in text and re.search("关单|结案|关闭",text)
                and not re.search(r"组织|机构|\borg\b",text,re.I)):
            return "核对质量事件关闭条件还需要所属组织，请提供组织名称。"
    if re.fullmatch(r"\s*(?:查一下|查查|看下|看看)?\s*(?:单子|单据|编号|批次)?\s*[a-z0-9_-]+\s*(?:查一下|查查|看下|看看|查一下状态)?[。？?！! ]*",text,re.I):
        return "请先确认编号对应的对象类型以及具体想查的内容。"
    if re.search(r"没填|忘记.{0,6}(?:名|号)|待定|没说|不确定|没确定|没想好",text):
        return "先确认用户尚未指定的查询范围或必要参数。"
    if re.search(r"换算|转换系数",text) and len(re.findall(r"[a-zA-Z]+",text))==1 and not re.search(r"到|成|转为",text):
        return "先问清缺少的换算单位。"
    if (re.search(r"这[张只个批台]|当前容器|实例\s*ID|设备组的详情",text,re.I)
            and not re.search(r"[0-9]|[a-zA-Z]{3,}|[“「『]",text)):
        return "请先问清要查询的具体对象名称或标识。"
    if re.search(r"采集记录|看下|状态|查历史",text) and not re.search(
            r"设备|机台|容器|工单|工令|抽样|生产|资源|产品|质量|工艺|检验|箱子|盒子",search_text(text)):
        return "编号可能对应多个对象，请先问清对象类型。"
    return ""


def identifier_cues(text):
    """Copy literal substrings only. These are hints, never argument substitutions."""
    ids = re.findall(r"(?<![A-Za-z0-9_-])[A-Za-z0-9]+(?:-[A-Za-z0-9]+)+(?![A-Za-z0-9_-])",text)
    labels = re.findall(r"(?:机台|设备)([\u4e00-\u9fff]{2,12}?)(?:眼下|现在|目前)",text)
    values = list(dict.fromkeys(ids+labels))
    return "保留原文标识 "+ "、".join(values) if values else ""


class LanguageWindow(AdaptiveWindow):
    """Opt-in ranking and question hints, retaining the original scope and guards."""

    def __init__(self,names,query,*,include_writes=False,limit=3,reviewed=True):
        super().__init__(names,query,include_writes=include_writes,limit=limit)
        ranked = language_candidates(self.allowed,query[:200],include_writes=include_writes,reviewed=reviewed)
        self.pending = list(dict.fromkeys(ranked[:limit]+self.pending))
        self.hint = clarification_hint(query,reviewed=reviewed)
        self.multiple = bool(re.search(r"接着|随后|然后|再查|同时|分别|并且|[;；]|先.+再",query))
        self.suggest_answer = False

    def consume(self,name,args,result):
        enriched = super().consume(name,args,result)
        self.suggest_answer = (not self.multiple and result.get("status")=="ok"
                               and result.get("complete") is True and not self.history_missing)
        data = result.get("data")
        # Do not infer a pagination gap when a complete aggregate has no row array.
        if (result.get("status")=="ok" and result.get("complete") is True and isinstance(data,dict)
                and name in ("get_container_inspection_tasks","get_mfgorder_progress")
                and "tasks" not in data and "containers" not in data):
            return result
        return enriched


def language_window(text,*,reviewed=True):
    return LanguageWindow(TOOL_POLICIES,text,reviewed=reviewed)
