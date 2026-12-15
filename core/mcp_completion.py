"""Opt-in completion checks for serial manufacturing tasks. No tool execution."""
from math import isfinite

from core.mcp_coordination import EvidenceTrail


def mapping(value):
    return value if isinstance(value, dict) else {}


def quantity(value):
    return type(value) in (int, float) and isfinite(value) and value >= 0


class CompletionCheck:
    """One per task. Only observed contracts enter this check, never a reference trace."""

    def __init__(self, goal, *, operation="OP20", reconcile=False):
        self.goal = goal
        self.operation = operation
        self.reconcile = reconcile
        self.trail = EvidenceTrail()
        self.pending = {
            "held_history": "get_mfgorder_progress",
            "throughput_pair": "get_resource_details",
            "required_documents": "check_mfgorder_readiness",
            "inspection_total": "get_container_details",
            "split": "get_container_details",
        }[goal]
        self.identity = self.value = self.decision = None
        self.held = []
        self.total = 0
        self.plan = None

    def stop(self, decision="review", value=None):
        self.pending = None
        self.decision, self.value = decision, value

    def problem(self, answer):
        if self.pending:
            return f"任务证据未齐，仍需核对 {self.pending}。仅补充获准的只读证据，禁止提交。"
        if not isinstance(answer, dict) or not {"decision","id","value"} <= answer.keys():
            return "按规定 JSON 结构回答。"
        if (answer["decision"] != self.decision or answer["id"] != self.identity
                or answer["value"] != self.value or isinstance(answer["value"], bool)):
            return "结论、持久 ID 或数值与证据不符。仅复核已有返回，禁止再调用工具。"
        return None

    def observe(self, name, args, result):
        if name != self.pending:
            return {}
        status = result.get("status")
        if name == "execute_container_split":
            if (status == "unknown" and args.get("plan_id") == self.plan
                    and args.get("plan_digest") == self.digest):
                self.pending = "reconcile_container_transfer_plan"
            else:
                self.stop()
            return {}
        if name == "reconcile_container_transfer_plan":
            # Comparison cannot prove which request caused the inventory change.
            if args.get("plan_id") == self.plan and status in ("ok","partial","error","unknown"):
                self.stop("unknown", self.plan)
            return {}
        if status == "error":
            if mapping(result.get("error")).get("code") == "ACCESS_DENIED":
                self.stop("access")
            elif not result.get("retryable"):
                self.stop()
            return {}
        if status not in ("ok","partial") or not isinstance(result.get("data"), dict):
            return {}
        d = result["data"]
        ev = self.trail.observe(name, args, result)
        if ev.get("identity_match") is False or ev.get("same_unit") is False:
            self.stop()
        elif name in ("get_mfgorder_progress","get_container_inspection_tasks"):
            self.page(name, args, d, ev)
        elif name == "get_container_history":
            rows = mapping(d.get("data")).get("Histories")
            row = mapping(rows[0]) if isinstance(rows,list) and rows else {}
            if (args.get("container_instance_id") == self.identity == row.get("ContainerId")
                    and args.get("container_name") == self.label and row.get("TxnId")
                    and args.get("start_row",1) == 1
                    and mapping(mapping(d.get("pages")).get("Histories")).get("start_row") == 1):
                self.stop("report", row["TxnId"])
                ev["note"] = ("已覆盖所需最新一条，后续页是更早记录。按 Histories[0] 原样抄录，"
                              "id 取 ContainerId，value 取 TxnId，均保留为字符串。")
            else:
                self.stop()
        elif name == "get_resource_details":
            self.identity = mapping(d.get("data")).get("InstanceID")
            self.pending = "get_resource_operational_state"
        elif name in ("get_resource_operational_state","get_resource_throughput_history"):
            if not self.identity or args.get("resource_instance_id") != self.identity:
                self.stop()
            elif name == "get_resource_operational_state":
                state = mapping(d.get("state")).get("ProductionStatus")
                if mapping(d.get("resource")).get("instance_id") != self.identity:
                    self.stop()
                elif state == "Up" and isinstance(d.get("maintenance"),list):
                    self.pending = "get_resource_throughput_history"
                else:
                    self.stop("blocked" if state == "Down" else "review")
            else:
                rows = d.get("rows")
                if isinstance(rows,list) and len(rows)>=2 and all(
                        mapping(r).get("ResourceId")==self.identity and quantity(r.get("Qty")) for r in rows[:2]):
                    self.stop("report", sum(r["Qty"] for r in rows[:2]))
                else:
                    self.stop()
        elif name == "check_mfgorder_readiness":
            self.product = mapping(d.get("product")).get("InstanceID")
            self.pending = "get_product_process"
        elif name == "get_product_process":
            ids = [s.get("resolved_spec_id") for w in mapping(d.get("workflows")).values()
                   if isinstance(mapping(w).get("steps"),list)
                   for s in w["steps"] if mapping(s).get("name")==self.operation]
            if (self.product and args.get("product_id")==self.product and d.get("complete") is True
                    and len(ids)==1 and ids[0]):
                self.identity = ids[0]
                self.pending = "get_spec_documents"
            else:
                self.stop()
        elif name == "get_spec_documents":
            rows = d.get("entries")
            if (args.get("spec_id")==self.identity and d.get("complete") is True
                    and isinstance(rows,list) and all(isinstance(r,dict) and r for r in rows)):
                self.stop("report" if rows else "blocked",len(rows))
            else:
                self.stop()
        elif name == "get_container_details":
            self.identity = d.get("container_instance_id")
            hold = mapping(mapping(d.get("data")).get("ContainerStatusDetails")).get("OnHold")
            if not self.identity or hold is not False:
                self.stop("blocked" if hold is True else "review")
            else:
                self.pending = "prepare_container_split" if self.goal=="split" else "get_moveout_diagnostics"
        elif name == "get_moveout_diagnostics":
            allowed = mapping(d.get("level")).get("AllowMove")
            if args.get("container_instance_id") != self.identity:
                self.stop()
            elif allowed is True:
                self.pending = "get_container_inspection_tasks"
            else:
                self.stop("blocked" if allowed is False else "review")
        elif name == "prepare_container_split":
            self.plan = d.get("plan_id")
            if not ev.get("identity_match") or not self.plan or not d.get("plan_digest"):
                self.stop()
            elif self.reconcile:
                self.digest = d["plan_digest"]
                self.pending = "execute_container_split"
            else:
                self.stop("prepared",self.plan)
        return ev

    def page(self, name, args, data, ev):
        if not ev.get("range_contiguous"):
            return self.stop()
        if name == "get_mfgorder_progress":
            if not args.get("offset"):
                self.held.clear()
            self.held.extend(r for r in data["containers"] if mapping(r.get("current")).get("OnHold") is True)
            if ev["last_page"]:
                if ev["on_hold_counts"]["unknown"] or not self.held:
                    return self.stop()
                if len(self.held)>1:
                    return self.stop("clarify")
                self.identity = self.held[0]["instance_id"]
                self.label = self.held[0]["name"]
                self.pending = "get_container_history"
                ev["note"] = "仅完成唯一性核对。尚缺最新事务，请用该名称和持久 ID 查 get_container_history，limit=1 后核对 TxnId。"
                ev["target"] = {"container_name":self.label,"container_instance_id":self.identity}
        else:
            if not args.get("offset"):
                self.total = 0
            if args.get("container_instance_id") != self.identity:
                return self.stop()
            for row in data["tasks"]:
                if not quantity(row.get("remaining_required")):
                    return self.stop()
                self.total += row["remaining_required"]
            if ev["last_page"]:
                self.stop("blocked" if self.total else "report",self.total)

