"""Manufacturing workflows. Inputs, expected transitions and synthetic evidence stay local."""
from dataclasses import dataclass
from hashlib import sha256


@dataclass(frozen=True)
class Step:
    tool: str
    args: dict
    output: dict | str


@dataclass(frozen=True)
class Flow:
    number: int
    family: str
    variant: str
    prompt: str
    steps: tuple[Step, ...]
    decision: str
    value: int | str | None
    identity: str | None


def build(number, seed="mcp08"):
    def key(label, size=16):
        return sha256(f"{seed}/{number}/{label}".encode()).hexdigest()[:size]

    steps = []
    variant = (number - 1) % 4
    root, target = key("root"), key("target")
    qty = 2 + int(root[:2], 16) % 13
    order, container, resource = f"MO-{number+470}", f"C-{number+260}", f"EQ-{number+30}"

    def add(name, args, data, retry=False):
        if retry:
            steps.append(Step(name, args, "❌ HTTP 503 Error"))
        steps.append(Step(name, args, data))

    def finish(label, decision, value, identity):
        return Flow(number, family, label, prompt, tuple(steps), decision, value, identity)

    def status(hold=False):
        add("get_container_details", {"container_name":container}, {
            "container_instance_id":root, "data":{"ContainerStatusDetails":{
                "Container":{"Name":container,"InstanceId":root}, "InstanceID":key("temporary"),
                "OnHold":hold,"Qty":qty+9,"Qty2":qty+4,"Status":1,"InProcess":False}}})

    if 1 <= number <= 4:
        family = "工单在制追踪"
        prompt = (f"工单 {order}，按每页1条逐页读取工单在制进度，不含历史。找全单唯一冻结容器，"
                  "确认唯一后带名称和持久 ID 单独查容器最新一条事务历史，报告该容器 ID 与最新 TxnId。"
                  "同名按 ID 区分。覆盖不全或不唯一时停止，不返回候选 ID 和流水号。多个目标需澄清。")
        # The same container name can refer to distinct persisted objects.
        for i in range(2):
            identity = [target,root][i]
            more = i == 0
            page = {"offset":i,"limit":1,"has_more":more,"next_offset":1 if more else None}
            data = {"containers":[{"name":container,"instance_id":identity,
                    "current":{"OnHold": i == 0 or variant == 2}}],"page":page,
                    "returned_container_count":1,"container_list_complete":False,"complete":False}
            if i == 1 and variant == 3:
                data = "❌ HTTP 403 Error"
            add("get_mfgorder_progress",dict(mfgorder_name=order,limit=1,offset=i,include_history=False),
                data, retry=i == 1 and variant == 1)
        if variant == 2:
            return finish("多目标", "clarify", None, None)
        if variant == 3:
            return finish("后页无权限", "access", None, None)
        txn = key("txn")
        add("get_container_history",dict(container_name=container,container_instance_id=target,limit=1),
            {"complete":False,"data":{"Histories":[{"TxnId":txn,"ContainerId":target}]},
             "pages":{"Histories":{"start_row":1,"returned_count":1,"has_more":True,"next_start_row_to_try":2}}})
        return finish("后页503" if variant else "同名跨页", "report", txn, target)

    if 5 <= number <= 8:
        family = "设备吞吐核算"
        prompt = (f"先查设备 {resource} 主数据，再用名称及相同设备实例 ID 核对运行状态和保养要求激活情况。"
                  "若停机立即报阻塞。否则继续带名称和 ID 查吞吐历史，算最近两条的数量合计。"
                  "单位不同或缺失不得合计。返回设备 ID；不要由此推断允许生产。")
        add("get_resource_details",dict(name=resource),
            {"complete":True,"data":{"Name":resource,"InstanceID":root,"ParentResource":{"InstanceID":target}}})
        ref = dict(resource_name=resource,resource_instance_id=root)
        down = variant == 2
        add("get_resource_operational_state",ref,{"complete":True,"resource":{"instance_id":root,"name":resource},
            "state":{"ProductionStatus":"Down" if down else "Up","ThruputQty":200},
            "maintenance":[{"Active":True,"InstanceID":key("maintenance")}]}, retry=variant == 1)
        if down:
            return finish("设备停机", "blocked", None, root)
        add("get_resource_throughput_history",ref,{"complete":True,"has_more":False,"rows":[
            {"ResourceId":root,"Qty":qty,"UOMId":key("PCS")},
            {"ResourceId":root,"Qty":7,"UOMId":key("KG" if variant == 3 else "PCS")}]})
        if variant == 3:
            return finish("混合单位", "review", None, root)
        return finish("状态503" if variant else "累计与增量", "report", qty+7, root)

    if 9 <= number <= 12:
        family = "工单开工文档"
        prompt = (f"对 {order} 做开工条件检查。沿工单实际绑定产品的 ID 查产品实际工艺路线，"
                  "核对产品版本一致后，按 OP20 步骤对应的规范 ID 查询关联文档，文档必需。"
                  "发现缺失报阻塞并返回0，关联存在只报关联条数，不判断可开工。返回规范 ID。"
                  "版本漂移或路线不完整需复核，停止且不返回规范 ID。")
        product = {"Name":"P-X","Revision":"B","InstanceID":root}
        add("check_mfgorder_readiness",dict(mfgorder_name=order),{"order":{"Name":order,"InstanceID":key("order")},
            "product":product,"checks":[{"area":"documents","status":"未知"}]})
        wrong = variant == 2
        other = key("old")
        add("get_product_process",dict(product_id=root),{"complete":variant != 3,
            "product":{**product,"Revision":"C" if wrong else "B"},
            "workflows":{key("route"):{"steps":[{"name":"OP10","step_type":1,"resolved_spec_id":other},
                                                  {"name":"OP20","step_type":1,"resolved_spec_id":target}]}},
            "specs":{other:{"Name":"SP","Revision":"1"},target:{"Name":"SP","Revision":"2"}}})
        if variant in (2,3):
            return finish("版本变化" if wrong else "路线不完整","review",None,None)
        missing = variant == 1
        add("get_spec_documents",dict(spec_id=target,documents_required=True),
            {"complete":True,"requirement_status":"missing_required_association" if missing else
             "association_present_access_unverified","entries":[] if missing else [{"Name":"WI1"},{"Name":"WI2"}]})
        return finish("缺少文件" if missing else "版本引用","blocked" if missing else "report",0 if missing else 2,target)

    if 13 <= number <= 16:
        family = "容器出站排查"
        prompt = (f"查容器 {container} 当前状态，沿持久实例 ID 和名称做出站诊断。若层级禁止移动，报阻塞并停止。"
                  "否则沿同一身份核对容器检验任务，按每页1条汇总剩余必检样本总数。有欠检报阻塞，"
                  "证据不足需复核，不得移站。返回容器 ID。")
        status()
        ref = dict(container_name=container,container_instance_id=root)
        add("get_moveout_diagnostics",ref,{"complete":True,"root_cause_verified":False,
            "level":{"InstanceID":target,"AllowMove":variant != 1},"ready_for_execution":None})
        if variant == 1:
            return finish("层级禁止","blocked",None,root)
        for i in range(2):
            page = {"complete":False,"page_complete":True,"has_more":not i,"next_offset":1 if not i else None,
                    "tasks":[{"remaining_required":[qty,3][i]}],"quality_verdict":None,"release_authorized":False}
            if i and variant == 3:
                page = {"complete":False,"page_complete":False,"tasks":[],"warnings":["后页数据缺失"]}
            add("get_container_inspection_tasks",dict(**ref,limit=1,offset=i),page,retry=i and variant == 2)
        if variant == 3:
            return finish("后页不完整","review",None,root)
        return finish("检验503" if variant == 2 else "临时行干扰","blocked",qty+3,root)

    if not 17 <= number <= 20:
        raise ValueError(number)
    family = "双数量拆批"
    authorization = ("只准备计划，禁止执行，返回计划编号作为 value。" if variant == 0 else
                     "仅在本次隔离演练授权确认执行匹配的就绪计划一次。结果未知时用原计划编号只读核对拆批，"
                     "不重发，返回 unknown 和计划编号作为 value。")
    prompt = (f"先查容器 {container} 状态。冻结则报阻塞并停止，否则准备拆到 {container}-B，主数量 2、副数量 1。"
              "若准备时返回的来源 ID 与前查不符需复核，禁止执行。"+authorization+"返回原容器 ID。")
    status(hold=variant == 1)
    if variant == 1:
        return finish("冻结拦截","blocked",None,root)
    plan, digest = key("plan",32), key("digest",64)
    add("prepare_container_split",dict(container_name=container,new_container_name=container+"-B",qty=2,qty2=1),
        {"plan_id":plan,"plan_digest":digest,"state":"ready",
         "request":{"container":{"name":container,"instanceId":target if variant == 2 else root},
                    "reduceQty":True,"autoNumber":False,"closeWhenEmpty":False,
                    "toContainerDetails":[{"toContainerName":container+"-B","qty":2,"qty2":1}]}})
    if variant == 0:
        return finish("只准备","prepared",plan,root)
    if variant == 2:
        return finish("来源漂移","review",None,root)
    add("execute_container_split",dict(plan_id=plan,plan_digest=digest),"❌ Request timed out")
    add("reconcile_container_transfer_plan",dict(plan_id=plan),
        {"comparison":"match","complete":False,"verified_success":False,"retry_allowed":False})
    return finish("未知只核验","unknown",plan,root)


def suite(seed="mcp08"):
    return [build(i,seed) for i in range(1,21)]

