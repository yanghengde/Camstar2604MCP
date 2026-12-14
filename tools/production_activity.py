"""Native transitions on the current production activity only."""
from typing import Literal

from core.modeling_payload import normalize_modeling_payload
from tools import mcp, production_reporting as p, container_lifecycle as life, container_batch as batch
from tools.component_corrections import native_contract
from tools.container_changes import check_row, native, text
from tools.modeling_details import raw_json
from tools.quality_plans import wire_matches
from tools.shopfloor_relocation import prepare

SERVICES = {'start':'ActivityStart','end_processing':'ActivityEndProcessing','complete':'ActivityComplete'}
# (activity state, end-processing flag) for the explicit three-step path.
TRANSITIONS = {'start':((2,False),(3,False)), 'end_processing':((3,False),(3,True)),
               'complete':((3,True),(4,True))}


def state(activity):
    return (p.sql_number(activity['ActivityState'],'活动状态',integer=True),
            p.sql_boolean(activity['ActivityEndProcessing'],'加工结束'))


async def current(ref):
    cid = ref['instanceId']
    row = await batch.read_member(ref)
    # check_row normally excludes any activity workflow. Bind it explicitly here.
    check_row(dict(row,ActivityWorkflowStatusId=None),ref,1)
    if p.sql_boolean(row['ProductionComplete'],'完工') or p.sql_number(row['Qty'],'数量')<=0:
        raise ValueError('要求未完工且有正余额的活动容器。')
    activity = await life.activity_context(cid,row)
    p.identifier(activity['ActivityStatusId'])
    p.identifier(activity['CurrentStatusId'])
    return row,activity


@mcp.tool
async def get_production_activity(container_name:str, container_instance_id:str)->str:
    """按原容器名称和 ID 读取当前独立容器的生产活动步骤、状态与加工结束标志，不执行事务。"""
    try:
        ref = dict(name=text(container_name,'容器名'),instanceId=p.identifier(container_instance_id))
        row, activity = await current(ref)
        value, ended = state(activity)
        return raw_json(dict(complete=True,container=ref,activity=activity,activity_state=value,
                             end_processing=ended,qty=row['Qty'],execution_authorized=False))
    except (ValueError,TypeError,KeyError,AttributeError,TimeoutError) as exc:
        return raw_json(dict(complete=False,error=str(exc)))


async def snapshot(args):
    action = args['action']
    service = SERVICES[action]
    cid = p.identifier(args['container_instance_id'])
    ref = dict(name=text(args['container_name'],'容器名'),instanceId=cid)
    batch.ensure_no_unresolved_material(cid)
    p.ensure_no_unresolved_throughput(cid)
    p.ensure_no_unresolved_quality(cid)
    p.ensure_no_unresolved_collection(cid)
    row, activity = await current(ref)
    source, target = TRANSITIONS[action]
    if (service!=args['service'] or activity['ActivityStepId']!=p.identifier(args['activity_step_id'])
            or activity['ActivityStatusId']!=p.identifier(args['activity_status_id']) or state(activity)!=source):
        raise ValueError('当前活动、步骤或加工状态与指定动作不符。')
    body = dict(container=ref, comments=p.receipt_comments(args), doPreValidate=True, printLabels=False,
                activityStatus=dict(instanceId=activity['ActivityStatusId']),
                activityWorkflowStatus=dict(instanceId=activity['ActivityWorkflowStatusId']),
                currentStep=dict(instanceId=activity['ActivityStepId']))
    schema, schemas = await native_contract(service)
    if (set(schema.get('required',[]))-body.keys()
            or normalize_modeling_payload(service,body,schema,schemas,strict=True)!=body):
        raise ValueError('活动请求契约不匹配。')
    fields = [key[0].upper()+key[1:] for key in body]
    fields += ['ActivityState','StepIsAutoParallel','ProcessESignatures','ESigRequirement','AdditionalESigReqs']
    echo = await native(service,body,{'execute':'false','$select':','.join(fields)})
    if (not wire_matches(body,echo) or p.sql_number(echo['ActivityState'],'活动状态',integer=True)!=source[0]
            or p.sql_boolean(echo['StepIsAutoParallel'],'自动并行')
            or not p.sql_boolean(echo['ProcessESignatures'],'签名校验')
            or echo['ESigRequirement'] is not None or echo['AdditionalESigReqs'] not in (None,[])):
        raise ValueError('活动预检未核实原节点、状态、非并行或签名要求。')
    if await current(ref)!=(row,activity):
        raise ValueError('活动预检期间容器或节点发生变化。')
    return dict(action=action,service=service,container_id=cid,body=body,before=row,activity=activity,
                impact=dict(from_state=list(source),to_state=list(target)),created_names=[],
                receipt_marker=args['_receipt_marker'],environment=p.CAMSTAR_SHOPFLOOR_BASE_URL.rstrip('/'),
                query_environment=p.CAMSTAR_QUERY_BASE_URL.rstrip('/'))


async def receipt(snap,header):
    before, old = snap['before'], snap['activity']
    row, activity = await current(snap['body']['container'])
    if (header['WorkflowStepId']!=before['WorkflowStepId']
            or p.sql_number(header['StepPass'],'历史步骤次数',integer=True)!=p.sql_number(before['CurrentStepPass'],'原步骤次数',integer=True)
            or any(row[k]!=before[k] for k in ('WorkflowStepId','CurrentStatusId','Qty','Qty2','UOMId','UOM2Id'))
            or any(old[k]!=activity[k] for k in ('ActivityWorkflowStatusId','ActivityStepId','ActivityStatusId'))
            or state(activity)!=TRANSITIONS[snap['action']][1]):
        raise ValueError('原节点、目标状态或容器余额未核实。')
    field = 'ChangeCount' if snap['action']=='end_processing' else 'ActivityChangeCount'
    if p.sql_number(activity[field],field,integer=True)<=p.sql_number(old[field],field,integer=True):
        raise ValueError('活动版本未推进。')
    return dict(activity=activity)


@mcp.tool
async def prepare_production_activity(action:Literal['start','end_processing','complete'], container_name:str,
        container_instance_id:str, activity_step_id:str, activity_status_id:str, comments:str='')->str:
    """按 get_production_activity 的原步骤和状态实例 ID 准备开始、结束加工或完成当前活动。
    限独立非并行三步流程，不自动推进下一活动。确认后 execute_production_station_transition，
    再 verify_production_transaction 核实。"""
    return await prepare(dict(service=SERVICES.get(action),**locals()))
