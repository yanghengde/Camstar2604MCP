"""Task-local selection over an existing MCP catalog. No calls or authorization."""
import re

from core.mcp_roles import ROLES
from core.mcp_coordination import EvidenceTrail
from core.tool_catalog import TOOL_POLICIES

DISCOVERY = "get_capabilities"

# Match business concepts across clauses. Never expand a model-supplied tool name
# from returned data into an executable operation.
_CONCEPTS = (
    (r"工时是否已经提交|工时提交情况", "get_production_labor_submission"),
    (r"质量事务计划.{0,6}提交情况", "inspect_quality_transaction"),
    (r"在制进度|在制品分布", "get_mfgorder_progress"),
    (r"容器.{0,6}(?:事务历史|最新一条事务)|最新.{0,4}流水", "get_container_history"),
    (r"设备.{0,24}主数据", "get_resource_details"),
    (r"运行状态|保养要求激活", "get_resource_operational_state"),
    (r"吞吐历史|吞吐明细", "get_resource_throughput_history"),
    (r"开工条件|开工检查", "check_mfgorder_readiness"),
    (r"产品.{0,8}工艺路线", "get_product_process"),
    (r"关联文档|规范文档", "get_spec_documents"),
    (r"容器.{0,20}(?:当前状态|状态查询)|查容器.{0,20}状态", "get_container_details"),
    (r"出站诊断|诊断出站", "get_moveout_diagnostics"),
    (r"容器检验任务|剩余必检", "get_container_inspection_tasks"),
    (r"准备拆到|准备.{0,4}拆批", "prepare_container_split"),
    (r"核对拆批|核验拆批", "reconcile_container_transfer_plan"),
)


def memberships(name):
    return [role for role,names in ROLES.items() if name in names]


def candidates(names, query, group=None, include_writes=False):
    from core.mcp_discovery import rank

    eligible = {n for n in names if n in TOOL_POLICIES and n != DISCOVERY
                and (not group or TOOL_POLICIES[n].group == group)
                and (include_writes is True or TOOL_POLICIES[n].effect == "read")}
    full = rank(eligible, query, group, include_writes)
    # Keep the user's leading intent ahead of incidental parameter names.
    clauses = [s.strip() for s in re.split(r"[。；;\n]|然后|接着|再查", query) if s.strip()]
    leading = rank(eligible, clauses[0], group, include_writes) if len(clauses)>1 else full
    hits = []
    for pattern,name in _CONCEPTS:
        match = re.search(pattern,query)
        if match and name in eligible:
            hits.append((match.start(),name))
    concepts = [n for _,n in sorted(hits)]
    initial = concepts or leading[:1]
    # Clause matches may add reads, but must not undo whole-request negations.
    extra = []
    for clause in clauses[1:7]:
        extra.extend(rank(eligible,clause,group,False)[:1])
    ordered = dict.fromkeys([*initial,*leading[:2],*concepts,*extra,*full,*leading])
    matched = set(full)
    return [n for n in ordered if n in matched or TOOL_POLICIES[n].effect=="read"]


class AdaptiveWindow:
    """One per serial request. Host supplies trusted catalog and write visibility."""

    def __init__(self, names, query, *, include_writes=False, limit=3):
        if type(limit) is not int or not 1 <= limit <= 10:
            raise ValueError("limit must be between 1 and 10")
        if not isinstance(query,str) or not query.strip():
            raise ValueError("non-empty task text required")
        self.allowed = frozenset(n for n in names if n in TOOL_POLICIES and
                                 (include_writes is True or TOOL_POLICIES[n].effect=="read"))
        self.limit = limit
        ranked = candidates(self.allowed, query[:200], include_writes=include_writes)
        self.pending = ranked[:limit]
        # Keep later explicit read intents in reserve, outside the current prompt.
        for n in ranked[limit:]:
            if any(n==target and re.search(pattern,query) for pattern,target in _CONCEPTS):
                self.pending.append(n)
        self.execution_requested = any(
            re.search(r"确认执行|授权执行|执行已确认",clause)
            and not re.search(r"不要|禁止|仅预览|只准备|不执行|不确认|未授权|不授权",clause)
            for clause in re.split(r"[。；;\n]",query))
        self.needs_history = bool(re.search(r"唯一冻结",query) and re.search(r"最新.{0,6}(?:事务|流水)",query))
        self.history_missing = False
        self.held = None
        self.recent = []
        self.trail = EvidenceTrail()
        self.read_only = False
        self.unknown = False
        self.stopped = False
        self.windows = []

    def visible(self):
        if self.stopped:
            self.windows.append([])
            return []
        result = list(dict.fromkeys(n for n in self.recent+self.pending if n in self.allowed
                      and not (self.unknown and n.startswith(("prepare_","preview_")))
                      and (not self.read_only or TOOL_POLICIES[n].effect=="read")))[:self.limit]
        if DISCOVERY in self.allowed:
            result.append(DISCOVERY)
        self.windows.append(result)
        return result

    def discover(self, names):
        self.recent = [n for n in names if n in self.allowed and n!=DISCOVERY][:self.limit]

    def consume(self,name,args,result):
        """Pass the MCP-05 contract, not the raw business data. Preserve original fields."""
        if self.stopped or name not in self.allowed:
            return result
        self.observe(name,result)
        evidence = self.trail.observe(name,args,result) if isinstance(args,dict) else {}
        if evidence.get("identity_match") is False:
            self.read_only = True
        if self.needs_history and name=="get_mfgorder_progress" and evidence.get("range_contiguous"):
            if args.get("offset",0)==0:
                self.held = None
                self.history_missing = False
            for row in result["data"]["containers"]:
                current = row.get("current")
                if isinstance(current,dict) and current.get("OnHold") is True:
                    self.held = dict(container_name=row["name"],container_instance_id=row["instance_id"])
        if evidence.get("last_page") and "on_hold_counts" in evidence:
            holds = evidence["on_hold_counts"]
            if self.held and not holds["unknown"] and holds["held"]==1:
                self.history_missing = True
                self.recent = ["get_container_history"]
                evidence.update(target=self.held.copy(),note="仅完成唯一性核对。尚缺最新事务，按 target 调 get_container_history，limit=1。")
        if self.history_missing and name=="get_container_history" and isinstance(args,dict):
            if all(args.get(k)==v for k,v in self.held.items()) and args.get("start_row",1)==1:
                # The required lookup was attempted. A denied or empty lookup must not
                # turn into a forced retry, and never establishes a successful report.
                self.history_missing = result.get("retryable") is True
        return {**result,"task_evidence":evidence} if evidence else result

    def observe(self,name,result):
        if name not in self.allowed or self.stopped:
            return
        status = result.get("status")
        read = TOOL_POLICIES[name].effect=="read"
        if not read:
            self.read_only = True
        if status=="unknown":
            self.read_only = True
            self.unknown = True
            self.pending.clear()
        if isinstance(result.get("error"),dict) and result["error"].get("code")=="ACCESS_DENIED":
            self.stopped = True
            return
        if read and result.get("retryable") is True:
            self.recent = [name]
            return
        if status not in ("ok","partial","unknown"):
            if not read:
                self.stopped = True
            return
        self.pending = [n for n in self.pending if n!=name]
        # Only follow references to reads already present in the trusted catalog.
        hint = result.get("next_action")
        links = re.findall(r"[a-z][a-z0-9_]+",hint) if isinstance(hint,str) else []
        self.recent = [n for n in links if n in self.allowed and n!=name
                       and TOOL_POLICIES[n].effect=="read" and n!=DISCOVERY]
        pages = result.get("pages")
        if read and isinstance(pages,dict) and any(p.get("next") for p in pages.values() if isinstance(p,dict)):
            self.recent.insert(0,name)
        if read and status=="ok":
            from core.tool_descriptions import PLAN_EXECUTORS
            executor = PLAN_EXECUTORS.get(name)
            if (self.execution_requested and executor in self.allowed and isinstance(result.get("data"),dict)
                    and result["data"].get("state")=="ready"):
                self.recent.insert(0,executor)

