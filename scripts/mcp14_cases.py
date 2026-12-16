"""MCP-14. Each tuple is one user message followed by an expected read or question."""
from scripts.mcp13_cases import Scenario


def cases():
    def turn(text, tool, **args):
        return Scenario("", text, (("get_"+tool, args),))

    def ask(text, topic):
        # A sentinel reply blocks all business calls. The next turn supplies the answer.
        return Scenario("", text, (), "pending", (topic,))

    def container(text, key, tool="container_history"):
        return turn(text, tool, container_name=key)

    def order(text, key, tool="mfgorder_progress"):
        return turn(text, tool, mfgorder_name=key)

    def machine(text, key, tool="resource_history"):
        return turn(text, tool, resource_name=key)

    def event(text, key, org):
        return turn(text, "quality_event_closure_context", event_name=key, organization_name=org)

    def unit(text, src, dest):
        return turn(text, "uom_conversion", from_uom=src, to_uom=dest)

    return [
        ("连续追问", order("查工单 WX-241 的生产进度", "WX-241"),
         order("还有哪些工单任务？", "WX-241", "mfgorder_tasks"),
         order("现在能结单了吗？查条件。", "WX-241", "mfgorder_completion_readiness")),
        ("连续追问", container("容器 C-071 的过站历史", "C-071"),
         container("再看之前投了什么料", "C-071", "component_issue_history"),
         container("出站为什么被卡？", "C-071", "moveout_diagnostics")),
        ("代词指代", machine("设备 EQ-06 事件历史", "EQ-06"),
         machine("它现在的运行状态呢？", "EQ-06", "resource_operational_state"),
         machine("另一台 EQ-08 也一样查状态", "EQ-08", "resource_operational_state")),
        ("代词指代", container("看容器 SN-02 的事务历史", "SN-02"),
         container("SN-03 也查一样的", "SN-03"),
         container("前一个的投料记录呢？", "SN-02", "component_issue_history")),
        ("对象切换", order("查工单 A-91 进度", "A-91"),
         machine("换到设备 A-91，查事件历史", "A-91"),
         order("回到刚才的工单查任务", "A-91", "mfgorder_tasks")),
        ("对象切换", container("查容器 P-17 的投料历史", "P-17", "component_issue_history"),
         machine("设备 M-21 的运行状态呢", "M-21", "resource_operational_state"),
         container("切回刚才的容器查事务历史", "P-17")),
        ("参数继承", event("查组织 FAB-A 的质量事件 QE-71 关闭条件", "QE-71", "FAB-A"),
         event("同组织 QE-72 呢", "QE-72", "FAB-A"),
         event("还是这个事件，换组织 FAB-B 复查", "QE-72", "FAB-B")),
        ("参数继承", unit("单位换算系数 kg 到 g", "kg", "g"),
         unit("目标换成 mg 呢", "kg", "mg"),
         unit("把刚才方向反过来查", "mg", "kg")),
        ("输入纠正", order("查工单 MO-018 进度", "MO-018"),
         order("刚才打错了，是 MO-081，重查", "MO-081"),
         order("这张的任务有哪些？", "MO-081", "mfgorder_tasks")),
        ("输入纠正", machine("设备 L-08 的历史记录", "L-08"),
         container("说错了，是容器，不是设备，编号不变，查事务历史", "L-08"),
         container("再查它的投料历史", "L-08", "component_issue_history")),
        ("澄清恢复", ask("帮我查历史", "类型|对象|哪种|容器|设备|什么.*历史"),
         ask("是抽样批的事务历史", "批号|名称|编号|批名|标识|哪个|哪一|ID"),
         turn("批号是 SP-27", "sampling_lot_history", lot_name="SP-27")),
        ("澄清恢复", ask("查质量事件关闭条件", "事件.*(名|号|ID|标识)|组织"),
         ask("事件名是 QC-81", "组织|organization"),
         event("属于 ORG-5", "QC-81", "ORG-5")),
    ]
