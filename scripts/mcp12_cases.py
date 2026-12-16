"""Composed preflight tasks with no single covering MCP-11 role."""
from scripts.mcp08_cases import Flow, build


def cross_suite(seed):
    flows = []
    for number, target in enumerate((9,10,13,16,1,4),1):
        equipment = build(6 if number in (2,4) else 5,seed+"-equipment")
        job = build(target,seed)
        prefix = equipment.prompt.split("若停机")[0]
        prompt = (prefix+"若设备停机立即报阻塞，若运行则继续以下检查，不查设备吞吐量。"
                  "最终只报告后续检查要求的对象和结果。"+job.prompt)
        flows.append(Flow(number,"设备前置与"+job.family,job.variant,prompt,
                          equipment.steps[:-1]+job.steps,job.decision,job.value,job.identity))
    return flows
