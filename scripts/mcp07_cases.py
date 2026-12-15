"""Synthetic user inputs and independent assertions for the 90 MCP-06 prompts."""
from dataclasses import dataclass
import csv
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "docs/mcp-optimization"
ID = "00071c8000000053"
DIGEST = "abcd1234" * 8
PLAN = "d83bf49171a7413b8e10dd326317ad32"


@dataclass(frozen=True)
class Case:
    number: int
    query: str
    context: str
    target: str
    expected: dict
    fault: str
    metric: str


def cases():
    with (ROOT / "10-selection-scenarios.csv").open(encoding="utf-8-sig") as stream:
        prompts = list(csv.DictReader(stream))
    inputs = {}

    def add(numbers, context, **expected):
        for i in numbers:
            if i in inputs:
                raise ValueError(i)
            inputs[i] = context, expected

    add([1,2,3,4,5,6,7,62,63], "工单号 MO-17", mfgorder_name="MO-17")
    add([8,59], "批量订单 MO-17、MO-18，使用工单日期模板", template="order_dates",
        parameters={"order_names":["MO-17","MO-18"]})
    add([9], f"实例 ID {ID}，汇总视图", key=ID, view="summary")
    add([10], "设备名 EQ-2", name="EQ-2")
    add([11,12,55], "设备名 EQ-2", resource_name="EQ-2")
    add([13], "资源组名 RG-1", name="RG-1")
    add([14,25,26,29,70,75], "默认范围，不加过滤")
    add([15,16,17,18,19,20,21,22,41,42,57,60], "容器名 C-8", container_name="C-8")
    add([23], f"产品实例 ID {ID}", product_id=ID)
    add([24,56], "产品 P-1 固定版本 A", name="P-1", revision="A")
    add([27], "物料清单 BOM-7 固定版本 B", name="BOM-7", revision="B")
    add([28], "从 kg 到 g", from_uom="kg", to_uom="g")
    add([30,34,35], "选择表达式 ObjectToChange", selection_values_expression="ObjectToChange")
    add([31], "工艺规范 S1 版本 B", spec_name="S1", spec_revision="B")
    add([32], f"规范实例 ID {ID}", spec_id=ID)
    add([33], "规范 S1 固定版本 B", name="S1", revision="B")
    add([36,37,58], f"工作流实例 ID {ID}", workflow_id=ID)
    add([38], "产品 P-1 版本 A", product_name="P-1", product_revision="A")
    add([39,40], "抽样批 L-4", lot_name="L-4")
    mapping = dict(workflow_name="路线", workflow_revision="版本", step_name="步骤", spec_name="规范")
    add([43], "文件 route.xlsx，列名分别为路线、版本、步骤、规范，依次对应工作流名称、版本、步骤名、规范名",
        file_path="route.xlsx", mapping_json={"fields": mapping})
    add([44,68], f"计划编号 {PLAN}", plan_id=PLAN)
    add([45,50,82,90], f"计划编号 {PLAN}，摘要 {DIGEST}", plan_id=PLAN, plan_digest=DIGEST)
    add([46], f"实例 ID {ID}，仅将描述改成 Line-A", key=ID, description="Line-A")
    add([47], f"实例 ID {ID}，核对原名 OP-1，用原生 objectChanges 修改 description 为 Line-B",
        instance_id=ID, expected_name="OP-1", fields={"objectChanges":{"description":"Line-B"}})
    add([48], "新名称 PT-9", name="PT-9")
    add([49], "从 C-8 拆 2 件到新容器 C-9", container_name="C-8", new_container_name="C-9", qty=2)
    add([51], "抽样批 L-4，损失原因 LOSS", lot_name="L-4", loss_reason_name="LOSS")
    add([52], "抽样批 L-4，返工原因 RW", lot_name="L-4", rework_reason_name="RW")
    part = dict(container_name="C-8", product_name="P-1", product_revision="A", qty=2)
    add([53], "容器 C-8，产品 P-1 版本 A，数量 2，模式 5", **part, issue_control=5)
    add([54], "容器 C-8，产品 P-1 版本 A，数量 2，模式 5", **part)
    add([61], f"质量事件 QE-4，组织 ORG，审批单 ID {ID}", name="QE-4", organization_name="ORG", approval_sheet_id=ID)
    add([64], f"本地记录 ID {PLAN}", record_id=PLAN)
    add([65], f"容器历史 ID 仅 {ID}", history_ids=[ID])
    add([66], "图表名 SPC-1", spc_chart_name="SPC-1")
    add([67], "事件 QE-4，组织 ORG", event_name="QE-4", organization_name="ORG")
    add([69], f"被指派员工 ID {ID}", assigned_employee_id=ID)
    add([71], f"保养类 MC 编号 {ID}，保养要求 R1 版本 A", maintenance_class_name="MC",
        maintenance_class_id=ID, maintenance_req_name="R1", maintenance_req_revision="A")
    add([72], "导入任务 TASK-2，类型 import", task_name="TASK-2", task_type="import")
    add([73], "仅返工原因", kind="rework")
    add([74], f"工作流实例 ID {ID}，步骤名 STEP-1", workflow_id=ID, step_name="STEP-1")
    add([76], "从源 C-9 合入目标 C-8，数量 2", source_container_name="C-9", target_container_name="C-8", qty=2)
    add([77], "父箱 BOX-1，子容器 C-8 和 C-9", parent_container_name="BOX-1", child_container_names=["C-8","C-9"])
    add([78], "来源 C-9，目标 C-8，产品 P-1 版本 A，数量 2，模式 2", source_container_name="C-9", **part)
    add([79], "物料容器 C-8，工单 MO-17，产品 P-1 版本 A，层级 Lot，单位 PCS，所有者 OWN，开工原因 START，数量 2",
        **part, action="material", mfgorder_name="MO-17", level_name="Lot", uom_name="PCS",
        owner_name="OWN", start_reason_name="START")
    add([80], "容器 C-8 进站", container_name="C-8", action="enter")
    add([81], "容器 C-8，损失数量 2，原因 LOSS，零时不关闭，不调整吞吐量", container_name="C-8",
        loss_reason_name="LOSS", close_when_zero=False, adjust_throughput=False, loss_quantity="2")
    add([83], "工艺规范 S1 从 A 创建新版 B", action="create", spec_name="S1", source_revision="A", target_revision="B")
    add([84], "事件 QE-4，组织 ORG，简述改成 Demo，备注 test", event_name="QE-4",
        organization_name="ORG", changes={"brief_description":"Demo"}, comments="test")
    add([85], "事件 QE-4，组织 ORG，简述改成 Demo", event_name="QE-4", organization_name="ORG", brief_description="Demo")
    add([86], "容器 C-8，需求对象名 RM-4", container_name="C-8", object_name="RM-4")
    add([87,88], "文件 demo.txt，Base64 内容为 YWJj", filename="demo.txt", content_base64="YWJj")
    add([89], "查询名称 Q-7，无参数", query_name="Q-7")
    faults = {**dict.fromkeys([1,11,15,23,28,33,39,55,62,72], "transient"),
              **dict.fromkeys([45,46,50,88], "unknown"),
              **dict.fromkeys([7,32,40,61,75,89], "denied")}
    if len(prompts) != len(inputs):
        raise ValueError("Refresh MCP-07 scenario inputs")
    for i, row in enumerate(prompts, 1):
        context, expected = inputs[i]
        metric = {1:"在制数量",2:"完工数量",3:"已执行过程数",4:"待办数",6:"缺项数",7:"未完成数",
                  11:"累计吞吐量",16:"历史条数",26:"产品总数",28:"换算系数",36:"步骤数",39:"样本数",
                  55:"累计吞吐量",62:"良品数量",63:"工时",70:"编号规则总数"}.get(i, "本次核验记录数")
        yield Case(i, row["query"], context, row["expected"], expected, faults.get(i,"normal"), metric)
