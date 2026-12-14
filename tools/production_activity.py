"""Native transitions on the current production activity only."""
from typing import Literal

from core.modeling_payload import normalize_modeling_payload
from tools import mcp, production_reporting as p, container_lifecycle as life, container_batch as batch
from tools.component_corrections import native_contract
from tools.container_changes import check_row, native, text
from tools.modeling_details import raw_json
from tools.quality_plans import wire_matches
from tools.shopfloor_relocation import prepare

FLOW_SERVICES = {'next':'ActivityNext','set_pending':'ActivitySetStatus'}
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


async def target_status(activity, step_id):
    step_id = p.identifier(step_id)
    workflow = p.identifier(activity['ActivityWorkflowStatusId'])
    if step_id==activity['ActivityStepId']:
        raise ValueError('下一活动必须是不同步骤。')
    rows = await p.query_rows('SELECT TOP 2 ActivityStatusId,ActivityWorkflowStatusId,ActivityStepId,'
        'ActivityState,ChangeCount,LastCompletedTaskId FROM ActivityStatus '
        f"WHERE ActivityWorkflowStatusId='{workflow}' AND ActivityStepId='{step_id}'")
    if (len(rows)!=1 or rows[0]['ActivityWorkflowStatusId']!=workflow or rows[0]['ActivityStepId']!=step_id
            or rows[0]['ActivityStatusId']==activity['ActivityStatusId'] or rows[0]['LastCompletedTaskId']
            or p.sql_number(rows[0]['ActivityState'],'下一状态',integer=True) not in (1,2)):
        raise ValueError('目标活动未唯一匹配同一流程中的未执行节点。')
    p.identifier(rows[0]['ActivityStatusId'])
    return rows[0]


async def snapshot(args):
    action = args['action']
    service = (SERVICES | FLOW_SERVICES)[action]
    cid = p.identifier(args['container_instance_id'])
    ref = dict(name=text(args['container_name'],'容器名'),instanceId=cid)
    batch.ensure_no_unresolved_material(cid)
    p.ensure_no_unresolved_throughput(cid)
    p.ensure_no_unresolved_quality(cid)
    p.ensure_no_unresolved_collection(cid)
    row, activity = await current(ref)
    if action!='next' and args.get('next_step_id') is not None:
        raise ValueError('仅 next 接受下一活动步骤 ID。')
    destination = None
    if action=='next':
        source,target = (4,True),(2,False)
        destination = await target_status(activity,args['next_step_id'])
    elif action=='set_pending':
        source,target = (1,False),(2,False)
        if activity['LastCompletedTaskId']:
            raise ValueError('存在已完成任务，不重置活动。')
    else:
        source, target = TRANSITIONS[action]
    if (service!=args['service'] or activity['ActivityStepId']!=p.identifier(args['activity_step_id'])
            or activity['ActivityStatusId']!=p.identifier(args['activity_status_id']) or state(activity)!=source):
        raise ValueError('当前活动、步骤或加工状态与指定动作不符。')
    body = dict(container=ref, comments=p.receipt_comments(args), doPreValidate=True, printLabels=False,
                activityStatus=dict(instanceId=activity['ActivityStatusId']),
                activityWorkflowStatus=dict(instanceId=activity['ActivityWorkflowStatusId']),
                currentStep=dict(instanceId=activity['ActivityStepId']))
    if action=='next':
        body['completeActivity']=False
    elif action=='set_pending':
        body['activityState']=2
    schema, schemas = await native_contract(service)
    if (set(schema.get('required',[]))-body.keys()
            or normalize_modeling_payload(service,body,schema,schemas,strict=True)!=body):
        raise ValueError('活动请求契约不匹配。')
    fields = [key[0].upper()+key[1:] for key in body]
    fields += ['ActivityState','StepIsAutoParallel','ProcessESignatures','ESigRequirement','AdditionalESigReqs']
    if action=='next':
        fields.extend(['NextStep','NextActivityStatus','StepIsLastStep'])
    echo = await native(service,body,{'execute':'false','$select':','.join(dict.fromkeys(fields))})
    if destination and (p.sql_boolean(echo['StepIsLastStep'],'末步骤')
            or not wire_matches(dict(nextStep=dict(instanceId=destination['ActivityStepId']),
                                     nextActivityStatus=dict(instanceId=destination['ActivityStatusId'])),echo)
            or await target_status(activity,args['next_step_id'])!=destination):
        raise ValueError('原生下一活动与指定目标或状态不符。')
    def validate(reply):
        if (not wire_matches(body,reply)
                or p.sql_number(reply['ActivityState'],'活动状态',integer=True)!=body.get('activityState',source[0])
                or p.sql_boolean(reply['StepIsAutoParallel'],'自动并行')
                or destination and p.sql_boolean(reply['StepIsLastStep'],'末步骤')
                or not p.sql_boolean(reply['ProcessESignatures'],'签名校验')
                or reply['ESigRequirement'] is not None or reply['AdditionalESigReqs'] not in (None,[])):
            raise ValueError('活动预检未核实原节点、状态、非并行或签名要求。')
    validate(echo)
    if destination:
        # Resolve independently first, then preview exactly what will be submitted.
        body.update(nextStep=dict(instanceId=destination['ActivityStepId']),
                    nextActivityStatus=dict(instanceId=destination['ActivityStatusId']))
        if normalize_modeling_payload(service,body,schema,schemas,strict=True)!=body:
            raise ValueError('下一活动引用不符合原生契约。')
        validate(await native(service,body,{'execute':'false','$select':','.join(dict.fromkeys(fields))}))
        if await target_status(activity,args['next_step_id'])!=destination:
            raise ValueError('预检期间下一节点发生变化。')
    if await current(ref)!=(row,activity):
        raise ValueError('活动预检期间容器或节点发生变化。')
    return dict(action=action,service=service,container_id=cid,body=body,before=row,activity=activity,
                impact=dict(from_state=list(source),to_state=list(target),
                            **({'next_step_id':destination['ActivityStepId']} if destination else {})),created_names=[],
                **({'destination':destination} if destination else {}),
                receipt_marker=args['_receipt_marker'],environment=p.CAMSTAR_SHOPFLOOR_BASE_URL.rstrip('/'),
                query_environment=p.CAMSTAR_QUERY_BASE_URL.rstrip('/'))


async def receipt(snap,header):
    before, old = snap['before'], snap['activity']
    row, activity = await current(snap['body']['container'])
    destination = snap.get('destination',old)
    expected = (2,False) if snap['action'] in FLOW_SERVICES else TRANSITIONS[snap['action']][1]
    if (header['WorkflowStepId']!=before['WorkflowStepId']
            or p.sql_number(header['StepPass'],'历史步骤次数',integer=True)!=p.sql_number(before['CurrentStepPass'],'原步骤次数',integer=True)
            or any(row[k]!=before[k] for k in ('WorkflowStepId','CurrentStatusId','Qty','Qty2','UOMId','UOM2Id'))
            or any(destination[k]!=activity[k] for k in ('ActivityWorkflowStatusId','ActivityStepId','ActivityStatusId'))
            or state(activity)!=expected):
        raise ValueError('原节点、目标状态或容器余额未核实。')
    field = 'ChangeCount' if snap['action'] in ('end_processing','next') else 'ActivityChangeCount'
    if p.sql_number(activity[field],field,integer=True)<=p.sql_number(old[field],field,integer=True):
        raise ValueError('活动版本未推进。')
    return dict(activity=activity)


@mcp.tool
async def prepare_production_activity(action:Literal['start','end_processing','complete','next','set_pending'], container_name:str,
        container_instance_id:str, activity_step_id:str, activity_status_id:str, comments:str='', next_step_id:str|None=None)->str:
    """按 get_production_activity 的原步骤和状态实例 ID 准备开始、结束加工或完成当前活动。
    set_pending 仅允许未设置转待开始。next 要求原活动已完成、指定 next_step_id 与原生自动选出的下一步一致，不联动完成。确认后 execute_production_station_transition，
    再 verify_production_transaction 核实。"""
    return await prepare(dict(service=(SERVICES|FLOW_SERVICES).get(action),**locals()))
