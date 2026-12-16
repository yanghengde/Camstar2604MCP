"""Original utterances. Split membership lives only in the frozen corpus file."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Scenario:
    group: str
    text: str
    steps: tuple
    reply: str = ""
    topics: tuple = ()


def corpus():
    data = []

    def step(tool, **args):
        return ("get_"+tool if tool!="start" else "check_mfgorder_readiness",args)

    def order(tool,key):
        return step(tool,mfgorder_name=key)

    def carrier(tool,key):
        return step(tool,container_name=key)

    def machine(tool,key):
        return step(tool,resource_name=key)

    def lot(tool,key):
        return step(tool,lot_name=key)

    def add(text,*steps):
        data.append(Scenario(group,text,steps))

    def ask(text,reply,action,*topics):
        data.append(Scenario(group,text,(action,),reply,topics))

    group = "口语"
    add("单子 WX-581，线上的货都跑到哪道工序啦？",order("mfgorder_progress","WX-581"))
    add("箱子 BX-64 卡在这儿死活出不了站，帮瞅瞅为啥。",carrier("moveout_diagnostics","BX-64"))
    add("机台钻一号眼下在跑还是趴窝了？",machine("resource_operational_state","钻一号"))
    add("这张工单 JH-703 还有啥活儿没做，列给我瞧瞧。",order("mfgorder_tasks","JH-703"))
    add("小批号 SY-68 是抽样批，翻翻以前都做过哪些交易呗。",lot("sampling_lot_history","SY-68"))
    add("帮看下容器 RC-212，先前往里投过啥料？",carrier("component_issue_history","RC-212"))
    add("工单 PZ-42 想收尾了，帮看看还差啥才好结单。",order("mfgorder_completion_readiness","PZ-42"))
    add("机台 LC-93 之前发生过啥事儿？翻下设备的事件记录。",machine("resource_history","LC-93"))
    add("我手里这个盒子 CT-711 还欠哪些检验啊？",carrier("container_inspection_tasks","CT-711"))
    add("别光看眼前这页，工单 DH-83 总共做出来多少了？",order("mfgorder_production_summary","DH-83"))

    group = "简称"
    add("MO ZX-31 的 WIP 按站分布。",order("mfgorder_progress","ZX-31"))
    add("EQP M-6 设备档案调一下。",step("resource_details",name="M-6"))
    add("查 SN 箱 K-85 的过站流水。",carrier("container_history","K-85"))
    add("UOM 换算，g 转 mg。",step("uom_conversion",from_uom="g",to_uom="mg"))
    add("查工规 SP-3 版次 D 的被引处。",step("spec_usage",spec_name="SP-3",spec_revision="D"))
    add("抽检批 AL-72，查报废前提。",lot("sampling_lot_scrap_readiness","AL-72"))
    add("工令 MX-781，开线前置条件过一下。",order("start","MX-781"))
    add("设备组 RG-77 看组档。",step("resource_group_details",name="RG-77"))
    add("工单 WO-34 查报工 OK/NG 台账。",order("production_reports","WO-34"))
    add("容器 TN-37 的 QA 检验履历。",carrier("container_inspection_history","TN-37"))

    group = "错别字"
    add("麻烦看看工旦 WO-731 的开工条仵。",order("start","WO-731"))
    add("容气 KK-5 的检验任物还剩哪些？",carrier("container_inspection_tasks","KK-5"))
    add("设各 EQ-882 的运形状态。",machine("resource_operational_state","EQ-882"))
    add("查下抽样皮 LY-8 的维户历史。",lot("sampling_lot_maintenance_history","LY-8"))
    add("机抬 MZ-01 的吞吐历吏，别给累计。",machine("resource_throughput_history","MZ-01"))
    add("工单 GO-162，帮查以执行的任务记绿。",order("mfgorder_task_history","GO-162"))
    add("查容器 CX-041 的谱系，递归追朔上游。",carrier("container_genealogy","CX-041"))
    add("查看工单 HT-38 的完工数亮汇总。",order("mfgorder_production_summary","HT-38"))
    add("容噐 QP-62 的普通采极历史。",carrier("container_collection_history","QP-62"))
    add("抽样批 LN-94 能否报费？只做条件检察。",lot("sampling_lot_scrap_readiness","LN-94"))

    group = "混合"
    add("Show machine F-711 的 data collection history。",machine("resource_collection_history","F-711"))
    add("查 sampling lot QA-832 的 disposition readiness。",lot("sampling_lot_readiness","QA-832"))
    add("MO P-885 的 labor time 和进出站历时 please。",order("production_worktime","P-885"))
    add("What's pending for data collection on 容器 AX-60？",carrier("container_collection_requirements","AX-60"))
    add("container HT-25 的 inspection history 拉出来。",carrier("container_inspection_history","HT-25"))
    add("spec ID 0000abcdaaaaaaa1 的 linked documents 有哪些？",step("spec_documents",spec_id="0000abcdaaaaaaa1"))
    add("查 equipment RM-40 的 throughput history 明细。",machine("resource_throughput_history","RM-40"))
    add("工单 ZT-72 的 pre/post process execution 怎么样？",order("mfgorder_execution","ZT-72"))
    add("容器 W-638，show component issue history。",carrier("component_issue_history","W-638"))
    add("Product ID 0000abcdaaaaaaa2 的实际 process route 给我一下。",step("product_process",product_id="0000abcdaaaaaaa2"))

    group = "歧义"
    ask("看下 R-53 状态。","R-53 是设备，查当前运行状态。",machine("resource_operational_state","R-53"),"设备|机台|资源|容器|工单|对象|类型")
    ask("查历史，编号 BK-93。","编号 BK-93 是容器，要看事务历史。",carrier("container_history","BK-93"),"对象|设备|容器|工单|类型|哪种|哪类")
    ask("给我看工单 ML-008 的进度，是看分布还是产量我还没说清。","要全单生产总量汇总。",order("mfgorder_production_summary","ML-008"),"分布|工序|在制","数量|产量|汇总")
    ask("设备 EM-117 吞吐给我看下，累计还是流水待定。","只查设备吞吐历史明细。",machine("resource_throughput_history","EM-117"),"累计|总量","明细|流水|历史")
    ask("看看容器 GT-77 的检验，是查待办还是过去记录还没确定。","查当前检验任务。",carrier("container_inspection_tasks","GT-77"),"待办|任务|待检","历史|过去|记录|已")
    ask("单子 A109 查一下。","它是工单，查能否开工。",order("start","A109"),"对象|哪|工单|类型|内容|什么")
    ask("B-17 是个批，帮我看一下处理情况。","是抽样批，想查处置条件。",lot("sampling_lot_readiness","B-17"),"抽样|类型|哪|容器|什么")
    ask("查 ZX9 的采集记录。","是设备 ZX9，查设备采集历史。",machine("resource_collection_history","ZX9"),"设备|容器|对象|类型|资源")
    ask("工单 H-92 的任务情况，没说要当前还是已办。","只需要已执行任务历史。",order("mfgorder_task_history","H-92"),"当前|待办|待执行","历史|已办|已执行|完成")
    ask("容器 TT-49 的追溯想看看，不知道该看流水还是血缘。","要多层上下游谱系。",carrier("container_genealogy","TT-49"),"流水|事务|历史","谱系|关系|血缘|上下游")

    group = "缺参"
    ask("查一下设备吞吐历史，刚忘记贴机台号了。","设备名为 LINE-5。",machine("resource_throughput_history","LINE-5"),"机台|设备|资源|编号|名称")
    ask("这张工单的开工条件帮检查一下。","工单号是 OD-87。",order("start","OD-87"),"工单|编号|单号")
    ask("按规范实例 ID 给我调出关联文档。","规范实例 ID 是 0000abcf12345678。",step("spec_documents",spec_id="0000abcf12345678"),"ID|标识|实例")
    ask("想查当前容器的检验任务。","容器名为 T-225。",carrier("container_inspection_tasks","T-225"),"容器|编号|名称")
    ask("帮算下从 kg 换算的单位系数。","目标单位是 g。",step("uom_conversion",from_uom="kg",to_uom="g"),"目标|换成|转换为|到|哪.*单位|什么单位")
    ask("看一下抽样批的事务历史。","抽样批名为 Y-54。",lot("sampling_lot_history","Y-54"),"批|编号|名称")
    ask("质量事件 Q-733 的关单前置条件给我看下。","组织名称为 ORG-N。",step("quality_event_closure_context",event_name="Q-733",organization_name="ORG-N"),"组织|organization")
    ask("查工艺规范 SP-12 哪些地方在引用，版次我没填。","版次为 C。",step("spec_usage",spec_name="SP-12",spec_revision="C"),"版|revision")
    ask("我要看设备组的详情。","组名 RACK-X。",step("resource_group_details",name="RACK-X"),"组|名称|编号")
    ask("反查这个产品实例的实际工艺路线。","产品实例 ID 为 0000abcddcba0001。",step("product_process",product_id="0000abcddcba0001"),"ID|标识|实例")

    group = "多任务"
    add("先看机台 A-8 运行状态，再查工单 MB-4 的开工条件。",machine("resource_operational_state","A-8"),order("start","MB-4"))
    add("先看工单 PR-13 还没做的任务，接着查容器 W-18 的检验历史。",order("mfgorder_tasks","PR-13"),carrier("container_inspection_history","W-18"))
    add("先查抽样批 LL-2 的处置条件，然后查设备 FT-28 的吞吐历史。",lot("sampling_lot_readiness","LL-2"),machine("resource_throughput_history","FT-28"))
    add("查容器 CT-830 当前状态；然后查它的投料历史。",carrier("container_details","CT-830"),carrier("component_issue_history","CT-830"))
    add("先查设备 MK-29 的主数据，再查该设备的采集历史。",step("resource_details",name="MK-29"),machine("resource_collection_history","MK-29"))
    add("先查容器 J-39 的普通采集历史，然后查工单 OO-6 的人工工时。",carrier("container_collection_history","J-39"),order("production_worktime","OO-6"))
    add("先核对工单 MO-62 的收尾条件；再查工单 MO-62 的生产数量汇总。",order("mfgorder_completion_readiness","MO-62"),order("mfgorder_production_summary","MO-62"))
    add("先列出机台 Q-3 的事件历史，接着看容器 KK-4 的出站诊断。",machine("resource_history","Q-3"),carrier("moveout_diagnostics","KK-4"))
    add("先查设备 GR-118 的运行状态，然后查抽样批 SS-3 的维护历史。",machine("resource_operational_state","GR-118"),lot("sampling_lot_maintenance_history","SS-3"))
    add("先查容器 BB-53 的待采集要求，再查这只容器的检验任务。",carrier("container_collection_requirements","BB-53"),carrier("container_inspection_tasks","BB-53"))
    return data
