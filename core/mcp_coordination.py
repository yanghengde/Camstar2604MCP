"""Evidence-sensitive next steps for standard external results. Never dispatch calls."""
from core.mcp_inputs import page_default_limit
from core.tool_descriptions import PLAN_EXECUTORS


def continuation(name, data, pages, status, error, original):
    if status == "unknown":
        if name == "execute_container_split":
            return original + "用原 plan_id 调 reconcile_container_transfer_plan 只读比对，不得认定成功。"
        return original
    if status == "error":
        if error["code"] == "ACCESS_DENIED":
            return original + "停止本次查询，不重试或换入口，不能用前页代替缺失数据。"
        return original

    if name in ("get_mfgorder_progress", "get_container_inspection_tasks"):
        page = pages.get("default", {})
        if data.get("page_complete") is False or data.get("error") or data.get("truncated"):
            return "当前页证据缺失，停止汇总并复核。不可视为空页或从其他口径补数。"
        if page.get("next"):
            return original + "需要全量时保留已读页，连续读取到 has_more=false。"
        if page.get("has_more") is False:
            if name == "get_mfgorder_progress":
                return ("已到末页。complete=false 不代表还有下页。仅当从首项连续读完、无缺项或身份冲突时，"
                        "可合并本轮各页；跨页不是一致快照。多目标先澄清。查历史用 get_container_history，"
                        "按 containers[].name 和 instance_id 成对传 container_name 和 container_instance_id。")
            if data.get("page_complete") is True:
                return ("已到末页。核对同一容器、从首项连续读完且各页 page_complete=true 后，"
                        "可汇总 tasks[].remaining_required。单页 complete=false 不否定连续覆盖，欠检不得放行。")
    if name == "get_container_history" and status == "partial":
        return original + "只需最新一条且本页已覆盖时即可停止，不能称为全部历史。"
    if name == "get_product_process" and status == "partial":
        return "路线未完整解析，需复核。不能把缺失规范当成未配置，也不能推测其他版本。"
    if name == "check_mfgorder_readiness" and isinstance(data.get("product"), dict):
        return ("静态检查不授权开工。沿实际产品查路线时将 product.InstanceID 传给 get_product_process 的 product_id，"
                "保留产品名称和 Revision 用于复核。")
    if name == "reconcile_container_transfer_plan" and data.get("verified_success") is not True:
        return "只读比对已结束。即使当前数量匹配仍不能证明提交成功，保留未知状态和原计划，停止并人工核验。"
    if status != "ok":
        return original

    if name == "get_container_details":
        details = (data.get("data") or {}).get("ContainerStatusDetails") if isinstance(data.get("data"), dict) else None
        if isinstance(details, dict) and details.get("OnHold") is True:
            return "容器冻结，停止移动或拆合批，不自动解冻。"
        return ("后续使用顶层 container_instance_id，严禁使用临时状态行 ID。出站条件用 "
                "get_moveout_diagnostics 核对，持久 ID 缺失或冲突时先澄清。")
    if name == "get_moveout_diagnostics":
        level = data.get("level")
        if not isinstance(level, dict) or level.get("AllowMove") is not True:
            return "层级未明确允许移动。false 表示已阻塞，缺值需核实。停止流转，不自动改配置。"
        return "层级允许不等于可以出站。核对欠检时沿用原容器名与持久 ID 调 get_container_inspection_tasks。"
    if name == "get_resource_details":
        return "查运行状态或保养激活用 get_resource_operational_state，传 data.Name 和 data.InstanceID，不能用父设备 ID。"
    if name == "get_resource_operational_state":
        return ("核对原设备身份和停机条件。查吞吐明细用 get_resource_throughput_history，沿用 resource_name 和 "
                "resource_instance_id。状态累计值不能替代明细。")
    if name == "get_resource_throughput_history":
        return "只在所需记录覆盖、设备 ID 相同且 UOMId 明确一致时合计 Qty，不能混加主副数量。"
    if name == "get_product_process":
        return ("先比对前序产品 ID、名称与 Revision，漂移则停止。查规范文档用 get_spec_documents，"
                "spec_id 取目标步骤的 resolved_spec_id，不能用步骤或产品 ID。")
    if name in PLAN_EXECUTORS and data.get("state") == "ready":
        extra = "先比对 request.container.instanceId 和原容器 ID，来源不同立即停止复核。" if name == "prepare_container_split" else ""
        return extra + "当前仅准备，未提交。只要求准备则到此停止。明确授权且内容一致才可使用同次 plan_id 和 plan_digest 单次执行。"
    return original


class EvidenceTrail:
    """Optional client-side evidence, one instance per serial task and connection.

    Never changes MCP content or completeness and never executes a tool.
    Do not share across users, environments or concurrent branches.
    """

    def __init__(self):
        self._pages = {}
        self._products = {}
        self._containers = {}

    def observe(self, name, args, contract):
        data = contract.get("data")
        if contract.get("status") not in ("ok", "partial") or not isinstance(data, dict):
            if not contract.get("retryable"):
                self._pages.pop(name, None)
            return {}
        if name in ("get_mfgorder_progress", "get_container_inspection_tasks"):
            return self._page(name, args, data)
        if name == "check_mfgorder_readiness":
            product = data.get("product")
            if isinstance(product, dict) and isinstance(product.get("InstanceID"), str):
                self._products[product["InstanceID"]] = (product.get("Name"), product.get("Revision"))
        elif name == "get_product_process" and args.get("product_id") in self._products:
            expected = self._products[args["product_id"]]
            product = data.get("product")
            if (not isinstance(product, dict) or product.get("InstanceID") != args["product_id"]
                    or not all(expected) or (product.get("Name"),product.get("Revision")) != expected):
                return {"identity_match":False,"note":"产品 ID、名称或版本未通过前序核对，停止传递下游对象 ID。"}
        elif name == "get_container_details":
            key = args.get("container_name")
            identifier = data.get("container_instance_id")
            self._containers[key] = identifier if isinstance(identifier,str) else None
        elif name == "prepare_container_split" and data.get("state") == "ready":
            source = data.get("request")
            ref = source.get("container") if isinstance(source,dict) else None
            key = args.get("container_name")
            identifier = self._containers.get(key)
            if not identifier or not isinstance(ref,dict) or ref.get("name") != key or ref.get("instanceId") != identifier:
                return {"identity_match":False, "note":"来源身份未通过前序核对，不得提交。"}
            return {"identity_match":True, "submitted":False, "note":"仅准备计划；来源一致不代表授权。"}
        elif name == "get_resource_throughput_history":
            rows = data.get("rows")
            if isinstance(rows,list) and rows:
                ids = [r.get("UOMId") if isinstance(r,dict) else None for r in rows]
                if not ids[0] or any(u != ids[0] for u in ids):
                    return {"same_unit":False, "note":"当前页单位不一致或缺失，不得跨单位累计；请复核。"}
        return {}

    def _page(self, name, args, data):
        orders = name == "get_mfgorder_progress"
        rows = data.get("containers" if orders else "tasks")
        page = data.get("page") if orders else data
        offset = args.get("offset",0)
        limit = args.get("limit",page_default_limit(name))
        scope = {k:v for k,v in args.items() if k != "offset"}
        ref = data.get("order" if orders else "container")
        if isinstance(ref,dict):
            scope["_ref"] = ref.get("InstanceID") or ref.get("instanceId")
        previous = self._pages.pop(name,None)
        if offset == 0:
            previous = None
        incomplete = {"range_contiguous":False,"note":"存在缺页、重复对象、身份或范围变化。不能汇总或推断唯一目标。"}
        if (not isinstance(page,dict) or not isinstance(rows,list) or data.get("error")
                or data.get("truncated") or type(offset) is not int or offset < 0
                or type(limit) is not int or limit < 1 or len(rows) > limit
                or type(page.get("has_more")) is not bool
                or (not orders and data.get("page_complete") is not True)
                or (orders and (page.get("offset") != offset or page.get("limit") != limit))
                or (offset and (not previous or previous[0] != scope or previous[1] != offset))):
            return incomplete
        seen = previous[2] if previous else set()
        holds = previous[3] if previous else {"held":0, "clear":0, "unknown":0}
        for row in rows:
            if not isinstance(row,dict) or row.get("error"):
                return incomplete
            if orders:
                identifier = row.get("instance_id")
                if not identifier or not row.get("name"):
                    return incomplete
                current = row.get("current")
                hold = current.get("OnHold") if isinstance(current,dict) else None
                holds["held" if hold is True else "clear" if hold is False else "unknown"] += 1
            else:
                task = row.get("task")
                identifier = task.get("ContainerSampleDataId") if isinstance(task,dict) else None
            if identifier is not None:
                if not isinstance(identifier,str) or identifier.casefold() in seen:
                    return incomplete
                seen.add(identifier.casefold())
        end = offset + len(rows)
        if page["has_more"]:
            if not rows or type(page.get("next_offset")) is not int or page["next_offset"] != end:
                return incomplete
            self._pages[name] = (scope,end,seen,holds)
            return {"range_contiguous":True,"last_page":False,"rows_seen":end}
        if page.get("next_offset") is not None:
            return incomplete
        result = {"range_contiguous":True,"last_page":True,"rows_seen":end,
                  "note":"本次已从首条连续读到末页。单页 complete=false 不妨碍按已覆盖记录判断；仍须检查业务字段，不保证事务快照。"}
        if orders:
            result.update(on_hold_counts=holds, distinct_container_ids=len(seen))
            result["note"] += "同名不同 ID 是不同容器。按冻结条件找目标时，状态缺失需复核；已知且唯一可继续查该 ID，多个需澄清。"
        return result
