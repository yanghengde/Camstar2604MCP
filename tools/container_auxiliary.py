"""Container shipping, label operations and read-only history."""
import asyncio
import json
import time
import uuid
from typing import Literal

from core.modeling_payload import normalize_modeling_payload
from core.http_client import request
from tools import mcp, production_reporting as p, container_changes as changes
from tools.collection_validation import timestamp_ticks
from tools.component_corrections import native_contract
from tools.container_lifecycle import persistent_state
from tools.modeling_details import raw_json, _has_next_link
from tools.process_context import ReadContext


SERVICES = {**changes.SERVICES, 'attach_xshare':'XShareAttachDocument', 'ship': 'Ship', 'print_label': 'PrintContainerLabel', 'reprint_label': 'ReprintContainerLabel',
            'stop_timer': 'StopTimer', 'pause_task_timer': 'PauseTaskTimer',
            'attach_document': 'AttachDocument', 'detach_document': 'DetachDocument'}
ATTACHMENT_SERVICES = frozenset({'XShareAttachDocument','AttachDocument', 'DetachDocument'})
LABEL_COUNT_FIELD = {'PrintContainerLabel': ('7309', '17185'), 'ReprintContainerLabel': ('7313', '21194')}


def label_request_schema(service, schema):
    field_ids = LABEL_COUNT_FIELD.get(service)
    if field_ids is None:
        return schema
    properties = schema.get('properties', {})
    count = properties.get('labelCount', {})
    cdo_id, field_id = field_ids
    # The deployed EDM marks these two exact fields Required. The Swagger
    # generator also sets readOnly on their request properties.
    if (count.get('readOnly') is True and count.get('type') == 'integer'
            and 'labelCount' in schema.get('required', ())
            and count.get('description', '').startswith(
                f'CdoId: {cdo_id}; FieldId: {field_id}; Workspace: csi; Flags: Required;'
            )):
        return {**schema, 'properties': {**properties, 'labelCount': {**count, 'readOnly': False}}}
    return schema


SHARE_KEYS = ('XShareURN','XShareContainerId','XShareCollabspaceId','XShareContainerName','XShareContainerType','XShareParentFolder')


def share_fields(body):
    return {'x'+key[1:]:body['x'+key[1:]] for key in SHARE_KEYS}


async def xshare_fields(document,urn):
    from uuid import UUID
    from tools.component_defects import identifier
    did = identifier(document['instanceId'])
    rows = await p.query_rows("SELECT TOP 2 DocumentId,DocumentRevision,Status,IsFrozen,"+
                              ','.join(SHARE_KEYS)+f" FROM Document WHERE DocumentId='{did}'")
    if len(rows)!=1:
        raise ValueError('未定位唯一 XShare 文档。')
    row = rows[0]
    if (row['DocumentId']!=did or row['DocumentRevision']!=document['revision']
            or p.sql_number(row['Status'],'状态',integer=True)!=1 or p.sql_boolean(row['IsFrozen'],'冻结')
            or row['XShareURN']!=urn or any(not isinstance(row[k],str) or not row[k].strip()
                or any(ord(ch)<32 for ch in row[k]) for k in SHARE_KEYS)):
        raise ValueError('文档版本、URN 或协作空间元数据不匹配。')
    for key in ('XShareContainerId','XShareCollabspaceId'):
        if not UUID(row[key]).int:
            raise ValueError('无效的协作空间或容器 GUID。')
    return {'x'+k[1:]:row[k] for k in SHARE_KEYS}


async def named_reference(ctx, entity, name, revision=None):
    if not isinstance(name, str) or not name.strip():
        raise ValueError(f'{entity} 需要明确名称。')
    ref = {'Name': name.strip()}
    if revision is not None:
        if not revision.strip():
            raise ValueError('请明确提供打印标签定义版本。')
        ref['Revision'] = revision.strip()
    row = await ctx.resolve(entity, ref, revisioned=revision is not None)
    if row.get('IsFrozen') is True:
        raise ValueError(f'{entity} 已冻结。')
    wire = {'name': row['Name'], 'instanceId': p.identifier(row['InstanceID'])}
    if revision is not None:
        wire.update(revision=row['Revision'], useROR=False)
    return wire, row


async def label_history(cid, summary_id=None, limit=20):
    condition = f" AND l.LabelHistorySummaryId='{p.identifier(summary_id)}'" if summary_id else ''
    return await p.query_rows(
        f'SELECT TOP {limit} l.LabelHistorySummaryId,l.HistoryMainlineId,l.TxnId,'
        'l.LabelCount,l.PrinterLabelDefinitionId,l.PrintQueueId,h.TxnDateGMT,h.ReversalStatus '
        'FROM LabelHistorySummary l JOIN HistoryMainline h ON h.HistoryMainlineId=l.HistoryMainlineId '
        f"WHERE h.ContainerId='{p.identifier(cid)}'{condition} ORDER BY h.TxnDateGMT DESC,l.LabelHistorySummaryId"
    )


async def active_timers(cid, limit, timer_id=None, *, include_requirements=False):
    exact_timer = f" AND t.TimerId='{p.identifier(timer_id)}'" if timer_id is not None else ''
    requirement_fields = (',task.IsFrozen AS TaskIsFrozen,task.ESigRequirementId,task.TrainingReqGroupId,'
                          'task.TaskListId,task_timer.StartTimerId AS TaskProcessTimerId' if include_requirements else '')
    return await p.query_rows(
        f'SELECT TOP {limit} t.TimerId,t.ParentId AS CurrentStatusId,t.ProcessTimerId,'
        't.ProcessTimerName,t.ProcessTimerRevision,t.StartTimeGMT,t.EndTimeGMT,t.IsStoped,'
        't.SpecStartTimerID,t.TaskStartTimerID,t.ChangeCount,task.TaskItemId,task.TaskItemName' + requirement_fields + ' '
        'FROM Container c JOIN Timer t ON t.ParentId=c.CurrentStatusId '
        'LEFT JOIN StartTimerTaskDtl task_timer ON task_timer.StartTimerTaskDtlId=t.TaskStartTimerID '
        'LEFT JOIN TaskItem task ON task.TaskItemId=task_timer.ParentId '
        f"WHERE c.ContainerId='{p.identifier(cid)}' AND t.IsStoped=0{exact_timer} "
        'ORDER BY t.StartTimeGMT DESC,t.TimerId'
    )


def attachment_context(container, object_type_id):
    return {'containerInstance': container,
            'objectInstance': {'instanceId': container['instanceId'], 'cdoTypeName': 'Container'},
            'objectTypeId': object_type_id, 'instanceName': container['name'], 'isContainer': True}


async def current_attachments(container, object_type_id):
    body = attachment_context(container, object_type_id)
    body.update(includeAttached=True, includeDetached=False)
    raw = await request('POST', '/api/GetAttachedDocuments', base_url=p.CAMSTAR_QUERY_BASE_URL, body=body,
                        params={'execute': 'true', '$expand': 'AttachedDocuments,ContainerInstance,ObjectInstance'},
                        response_formatter=raw_json, retry_read_only=True)
    result = json.loads(raw.split('Response: ', 1)[-1])
    rows = result.get('AttachedDocuments')
    ref = result.get('ContainerInstance') or {}
    obj = result.get('ObjectInstance') or {}
    cid = container['instanceId']
    if (result.get('error') or result.get('ErrorCode') or _has_next_link(result)
            or (ref.get('InstanceId') or ref.get('InstanceID')) != cid or ref.get('Name') != container['name']
            or (obj.get('InstanceId') or obj.get('InstanceID')) != cid
            or not isinstance(rows, list) or len(rows) > 100):
        raise ValueError('原生附件查询未完整确认目标容器或返回结果。')
    entries = []
    identities = set()
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError('附件结果包含无效记录。')
        document = row.get('Document') or row.get('AttachedDocumentInHistory') or {}
        object_ids = {row[key] for key in ('ObjectInstanceID', 'ObjectInstanceId') if key in row}
        if object_ids != {cid} or p.sql_boolean(row.get('IsDetached'), '附件移除状态'):
            raise ValueError('附件结果包含其他对象或已移除附件。')
        document_id = p.identifier(document.get('InstanceId') or document.get('InstanceID'))
        name = document.get('Name') or row.get('DocumentName')
        revision = document.get('Revision') or row.get('DocumentRevision')
        use_ror = p.sql_boolean(row.get('UseROR'), '附件当前记录版本标志')
        identity = (document_id, use_ror)
        if (not isinstance(name, str) or not name.strip() or not isinstance(revision, str) or not revision.strip()
                or identity in identities):
            raise ValueError('附件结果缺少文档名称/版本，或包含重复身份。')
        identities.add(identity)
        entries.append({'document_id': document_id, 'name': name, 'revision': revision, 'use_ror': use_ror})
    return sorted(entries, key=lambda entry: (entry['document_id'], entry['use_ror']))


async def task_timer_binding(timer, requested_task_id):
    detail_id = p.identifier(timer.get('TaskStartTimerID'))
    rows = await p.query_rows(
        'SELECT TOP 2 s.StartTimerTaskDtlId,s.StartTimerId,t.TaskItemId,t.TaskItemName,t.TaskListId,'
        't.ChangeCount,t.IsFrozen,t.ESigRequirementId,t.TrainingReqGroupId '
        'FROM StartTimerTaskDtl s JOIN TaskItem t ON t.TaskItemId=s.ParentId '
        f"WHERE s.StartTimerTaskDtlId='{detail_id}'"
    )
    if len(rows) != 1:
        raise ValueError('当前计时器的任务配置未唯一匹配。')
    task = rows[0]
    if (task.get('StartTimerTaskDtlId') != detail_id or task.get('StartTimerId') != timer.get('ProcessTimerId')
            or task.get('TaskItemId') != requested_task_id or not task.get('TaskItemName')):
        raise ValueError('当前计时器未匹配到明确的原任务和计时定义。')
    blockers = task_timer_blockers(task, 'IsFrozen')
    if blockers:
        raise ValueError('任务计时操作受限。' + '、'.join(blockers))
    p.identifier(task['TaskListId'])
    return task


def task_timer_blockers(task, frozen_field):
    blockers = []
    if frozen_field not in task or task[frozen_field] is None:
        blockers.append('任务冻结状态未知')
    elif p.sql_boolean(task[frozen_field], '任务冻结状态'):
        blockers.append('任务已冻结')
    for key, label in (('ESigRequirementId', '电子签名'), ('TrainingReqGroupId', '培训')):
        if key not in task:
            blockers.append(f'任务{label}配置未知')
        elif task[key]:
            blockers.append(f'任务配置了{label}要求')
    return blockers


async def unsigned_process_timer(process_id):
    rows = await p.query_rows(
        'SELECT TOP 2 t.ProcessTimerId,t.TimerType,t.ChangeCount,'
        'lo.ProcessTimerDtlId AS MinId,lo.TimerAction AS MinAction,lo.ESigRequirementId AS MinSignature,'
        'hi.ProcessTimerDtlId AS MaxId,hi.TimerAction AS MaxAction,hi.ESigRequirementId AS MaxSignature '
        'FROM ProcessTimer t LEFT JOIN ProcessTimerDtl lo ON lo.ProcessTimerDtlId=t.ProcessTimerMinTimeDtlId '
        'LEFT JOIN ProcessTimerDtl hi ON hi.ProcessTimerDtlId=t.ProcessTimerMaxTimeDtlId '
        f"WHERE t.ProcessTimerId='{p.identifier(process_id)}'"
    )
    if len(rows) != 1 or rows[0].get('ProcessTimerId') != process_id:
        raise ValueError('未唯一核实原过程计时定义。')
    record = rows[0]
    bounds = {1: ('Min',), 2: ('Max',), 3: ('Min', 'Max')}.get(
        p.sql_number(record.get('TimerType'), '过程计时类型', integer=True))
    if not bounds:
        raise ValueError('过程计时阈值类型未知。')
    for bound in bounds:
        p.identifier(record.get(bound + 'Id'))
        if (p.sql_number(record.get(bound + 'Action'), '计时阈值动作', integer=True) not in (1, 2)
                or bound + 'Signature' not in record or record[bound + 'Signature']):
            raise ValueError('过程计时阈值的签名要求非空或动作未知。')
    return record


def timer_readiness(rows, limit):
    result = []
    for row in rows[:limit]:
        spec_origin, task_origin = bool(row.get('SpecStartTimerID')), bool(row.get('TaskStartTimerID'))
        common = []
        pause = []
        if spec_origin == task_origin or row.get('EndTimeGMT'):
            common.append('当前计时来源或运行状态不明确')
        elif task_origin:
            if not row.get('TaskItemId') or row.get('TaskProcessTimerId') != row.get('ProcessTimerId'):
                common.append('任务或过程计时定义未匹配')
            common.extend(task_timer_blockers(row, 'TaskIsFrozen'))
            if len(rows) > 1:
                pause.append('存在并行计时器，暂停目标尚未核实')
        else:
            pause.append('Spec 启动的计时器使用停止操作')
        result.append({'timer_id': row.get('TimerId'), 'task_id': row.get('TaskItemId'),
                       'origin': 'task' if task_origin and not spec_origin else 'spec' if spec_origin and not task_origin else 'unknown',
                       'stop_blockers': common, 'pause_blockers': common + pause})
    return result


@mcp.tool
async def get_container_auxiliary_history(
    container_name: str, kind: Literal['labels', 'timers', 'shipping', 'attachments', 'current_attachments',
                                      'current_attribute'],
    container_instance_id: str | None = None,
    limit: int = 20, include_active_timers: bool = False, include_timer_readiness: bool = False,
    attribute_name: str | None = None,
) -> str:
    """current_attribute 按 attribute_name 读取一项非表达式字符串属性当前值。其他类别读取标签、计时、发运或附件历史。计时可附带原生运行计时器，include_timer_readiness 另外列出任务冻结、签名、培训及并行暂停限制。"""
    try:
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError('limit 应为 1..100。')
        if include_active_timers and kind != 'timers':
            raise ValueError('include_active_timers 仅适用于 timers。')
        if include_timer_readiness and not include_active_timers:
            raise ValueError('include_timer_readiness 须配合 include_active_timers。')
        if (kind == 'current_attribute') != (attribute_name is not None):
            raise ValueError('current_attribute 必须单独指定 attribute_name。')
        _, cid = await p.container_state(container_name, container_instance_id)
        extra = {}
        if kind == 'current_attribute':
            ref, value = await changes.read_attribute(
                {'name':container_name.strip(),'instanceId':cid}, changes.text(attribute_name,'属性名'))
            rows = [{'attribute':ref, 'value':value, 'data_type':4}]
        elif kind == 'labels':
            rows = await label_history(cid, limit=limit + 1)
        elif kind == 'timers':
            rows = await p.query_rows(
                f'SELECT TOP {limit + 1} d.ProcessTimerHistoryDetailId,d.ProcessTimerName,d.StartTimeGMT,'
                'd.EndTimeGMT,d.TimerCompletionStatusName,d.TxnId '
                f"FROM ProcessTimerHistoryDetail d WHERE d.HistoryId='{cid}' "
                'ORDER BY d.StartTimeGMT DESC,d.ProcessTimerHistoryDetailId'
            )
            if include_active_timers:
                active = await (active_timers(cid, limit + 1, include_requirements=True)
                                if include_timer_readiness else active_timers(cid, limit + 1))
                extra.update(active_timers=active[:limit], active_timers_truncated=len(active) > limit,
                             active_scope='容器当前状态下未停止的原生计时器')
                if include_timer_readiness:
                    extra['timer_readiness'] = timer_readiness(active, limit)
                    extra['timer_readiness_scope'] = '只读配置诊断，执行权限及原生签名校验仍由事务核实。'
        elif kind == 'shipping':
            rows = await p.query_rows(
                f'SELECT TOP {limit + 1} h.HistoryMainlineId,h.TxnId,h.TxnDateGMT,h.ReversalStatus,'
                'm.ShipmentDestinationId,m.Qty,m.UOMId,m.CloseFlag '
                'FROM HistoryMainline h JOIN MoveHistory m ON m.HistoryMainlineId=h.HistoryMainlineId '
                f"WHERE h.ContainerId='{cid}' AND h.TxnTypeName='Ship' ORDER BY h.TxnDateGMT DESC,m.MoveHistoryId"
            )
        elif kind == 'current_attachments':
            state = await persistent_state(cid)
            rows = await current_attachments({'name': container_name.strip(), 'instanceId': cid},
                                             p.sql_number(state['CDOTypeId'], '容器类型', integer=True))
        elif kind == 'attachments':
            rows = await p.query_rows(
                f'SELECT TOP {limit + 1} a.AttachDocumentHistoryId,a.ObjectInstanceId,a.AttachedDocumentId,'
                'a.DocumentName,a.DocumentRevision,a.AttachAsROR,a.UseROR,a.IsDetached,a.DocTransactionDate,'
                'a.HistoryMainlineId,a.TxnId FROM AttachDocumentHistory a '
                f"WHERE a.ObjectInstanceId='{p.identifier(cid)}' "
                'ORDER BY a.DocTransactionDate DESC,a.AttachDocumentHistoryId'
            )
            if any(row.get('ObjectInstanceId') != cid for row in rows):
                raise ValueError('附件历史包含其他对象。')
            extra['history_scope'] = '附件挂接与移除历史，当前有效附件及权限须另外核对。'
        else:
            raise ValueError('未知历史类别。')
        return raw_json({'container_id': cid, 'kind': kind, 'rows': rows[:limit], 'truncated': len(rows) > limit, **extra})
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        return raw_json({'error': str(exc)})


def gmt_timestamp(value):
    # A timezone-less value comes from a native GMT column. Preserve all seven fractional digits.
    if not isinstance(value, str):
        raise ValueError('原生计时 GMT 时间缺失。')
    value = value.replace(' ', 'T', 1)
    if len(value) >= 19 and not any(marker in value[19:] for marker in ('Z', '+', '-')):
        value += 'Z'
    return timestamp_ticks(value)


async def snapshot(args):
    service = SERVICES.get(args['action'])
    if service is None or service != args['service']:
        raise ValueError('计划服务和动作不匹配。')
    if service in changes.SERVICES.values():
        return await changes.snapshot(args)
    status, cid = await p.container_state(args['container_name'], args.get('container_instance_id'))
    from tools.component_issue_plans import ensure_no_unresolved_material
    ensure_no_unresolved_material(cid)
    p.ensure_no_unresolved_throughput(cid)
    p.ensure_no_unresolved_quality(cid)
    p.ensure_no_unresolved_collection(cid)
    row = await persistent_state(cid)
    ctx = ReadContext(8)
    dependencies = {}
    body = {'container': {'name': args['container_name'].strip(), 'instanceId': cid},
            'comments': p.receipt_comments(args)}
    if service == 'Ship':
        if (status.get('Status') != 1 or p.sql_number(row['Status'], '容器状态', integer=True) != 1
                or p.sql_boolean(row['InProcess'], '持久进站状态') or p.sql_boolean(row['InRework'], '返工状态')
                or p.sql_number(row['CurrentHoldCount'], '冻结数', integer=True) != 0
                or p.sql_number(row['ChildCount'], '子容器数', integer=True) != 0
                or any(row.get(k) for k in ('ParentContainerId', 'CarrierId', 'isTrackedCarrierId',
                                            'IssuedToContainerId', 'ActivityWorkflowStatusId'))
                or p.sql_boolean(row['isCarrier'], '载具状态')
                or not p.sql_boolean(row['ProductionComplete'], '生产完成')):
            raise ValueError('发运范围为生产已完成、活动、未进站且无冻结、返工及层级关系的独立容器。')
        body['shipmentDestination'], dependencies['destination'] = await named_reference(
            ctx, 'ShipmentDestinations', args.get('shipment_destination'),
        )
        body['moveAllQty'] = True
    elif service == 'StopTimer':
        timer_id = p.identifier(args.get('timer_instance_id'))
        if (status.get('Status') != 1 or p.sql_number(row['Status'], '容器状态', integer=True) != 1
                or p.sql_boolean(row['InRework'], '返工状态')
                or p.sql_number(row['CurrentHoldCount'], '冻结数', integer=True) != 0):
            raise ValueError('停止计时须使用活动且无冻结及返工的容器。')
        rows = await active_timers(cid, 2, timer_id)
        current_status = p.identifier(row['CurrentStatusId'])
        if len(rows) != 1 or rows[0].get('TimerId') != timer_id or rows[0].get('CurrentStatusId') != current_status:
            raise ValueError('该计时器不属于容器当前状态，或已停止。')
        timer = rows[0]
        p.identifier(timer.get('ProcessTimerId'))
        spec_start, task_start = timer.get('SpecStartTimerID'), timer.get('TaskStartTimerID')
        if (bool(spec_start) == bool(task_start) or not timer.get('ProcessTimerName')
                or not timer.get('ProcessTimerRevision') or timer.get('EndTimeGMT')):
            raise ValueError('须使用有唯一 Spec 或任务来源且尚未结束的过程计时器。')
        if task_start:
            if not p.sql_boolean(row.get('InProcess'), '进站状态'):
                raise ValueError('停止任务启动的过程计时器须处于进站状态。')
            dependencies['task'] = await task_timer_binding(timer, p.identifier(args.get('task_instance_id')))
            dependencies['process_timer_definition'] = await unsigned_process_timer(timer['ProcessTimerId'])
        else:
            p.identifier(spec_start)
            if args.get('task_instance_id') is not None:
                raise ValueError('Spec 计时器应省略 task_instance_id。')
        gmt_timestamp(timer['StartTimeGMT'])
        same_start = await p.query_rows(
            'SELECT TOP 2 peer.TimerId FROM Timer t JOIN Timer peer ON peer.ParentId=t.ParentId '
            'AND peer.ProcessTimerName=t.ProcessTimerName AND peer.StartTimeGMT=t.StartTimeGMT '
            f"WHERE t.TimerId='{timer_id}' AND peer.IsStoped=0"
        )
        if len(same_start) != 1 or same_start[0].get('TimerId') != timer_id:
            raise ValueError('同名同起始时间的计时器未唯一匹配，无法归因结束历史。')
        body['timerId'] = timer_id
        dependencies['timer'] = timer
    elif service == 'PauseTaskTimer':
        timer_id = p.identifier(args.get('timer_instance_id'))
        task_id = p.identifier(args.get('task_instance_id'))
        if (status.get('Status') != 1 or p.sql_number(row['Status'], '容器状态', integer=True) != 1
                or not p.sql_boolean(row['InProcess'], '进站状态') or p.sql_boolean(row['InRework'], '返工状态')
                or p.sql_number(row['CurrentHoldCount'], '冻结数', integer=True) != 0):
            raise ValueError('暂停任务计时限已进站、活动且未冻结、未返工的容器。')
        rows = await active_timers(cid, 2)
        if len(rows) > 1:
            raise ValueError('当前有多个运行计时器，PauseTaskTimer 的目标无法按计时器 ID 精确指定。')
        if (len(rows) != 1 or rows[0].get('TimerId') != timer_id
                or rows[0].get('CurrentStatusId') != row.get('CurrentStatusId') or rows[0].get('EndTimeGMT')
                or rows[0].get('SpecStartTimerID')):
            raise ValueError('当前仅支持有唯一明确运行任务计时器的容器。')
        timer = rows[0]
        gmt_timestamp(timer['StartTimeGMT'])
        task = await task_timer_binding(timer, task_id)
        pause_reason, reason = await named_reference(ctx, 'PauseReasons', args.get('pause_reason'))
        if reason.get('IsFrozen') is not False:
            raise ValueError('暂停原因冻结状态须明确为未冻结。')
        body.update(task={'name': task['TaskItemName'], 'instanceId': task_id,
                          'parent': {'instanceId': task['TaskListId']}}, pauseReason=pause_reason)
        dependencies.update(timer=timer, task=task, pause_reason=reason)
    elif service in ATTACHMENT_SERVICES:
        if (status.get('Status') != 1 or p.sql_number(row['Status'], '容器状态', integer=True) != 1
                or p.sql_number(row['CurrentHoldCount'], '冻结数', integer=True) != 0):
            raise ValueError('附件维护限活动且未冻结的容器。')
        if not args.get('document_revision'):
            raise ValueError('须指定明确文档版本。')
        document, definition = await named_reference(ctx, 'Documents', args.get('document_name'), args['document_revision'])
        if definition.get('Status') != 1 or definition.get('IsFrozen') is not False:
            raise ValueError('文档版本须明确为活动且未冻结。')
        container = body.pop('container')
        object_type = p.sql_number(row['CDOTypeId'], '容器类型', integer=True)
        current = await current_attachments(container, object_type)
        matches = [entry for entry in current if entry['name'] == document['name'] or entry['document_id'] == document['instanceId']]
        target = {'document_id': document['instanceId'], 'name': document['name'],
                  'revision': document['revision'], 'use_ror': False}
        if (service != 'DetachDocument' and matches) or (service == 'DetachDocument' and matches != [target]):
            raise ValueError('同文档已挂接，或当前附件未唯一匹配指定固定版本。')
        body.update(attachment_context(container, object_type))
        body.update(attachmentType=3, attachedDocument=document, attachAsROR=False)
        if service=='XShareAttachDocument':
            if not args.get('container_instance_id') or object_type!=1040:
                raise ValueError('XShare 须提供普通容器实例 ID。')
            body.update(await xshare_fields(document,args['xshare_urn']))
        dependencies.update(attachments=current, target_document=target, document_change_count=definition.get('ChangeCount'))
    else:
        count = args.get('label_count')
        if type(count) is not int or not 1 <= count <= 2147483647:
            raise ValueError('label_count 须为正的 32 位整数。')
        body['labelCount'] = count
        if service == 'PrintContainerLabel':
            if not args.get('label_revision'):
                raise ValueError('打印须明确提供标签定义版本。')
            body['printerLabelDefinition'], dependencies['label'] = await named_reference(
                ctx, 'PrinterLabelDefinitions', args.get('label_definition'), args['label_revision'],
            )
            body['printQueue'], dependencies['queue'] = await named_reference(ctx, 'PrintQueues', args.get('print_queue'))
        else:
            summary_id = p.identifier(args.get('label_history_id'))
            labels = await label_history(cid, summary_id, limit=2)
            if (len(labels) != 1 or labels[0].get('LabelHistorySummaryId') != summary_id
                    or p.sql_number(labels[0].get('ReversalStatus'), '原打印状态', integer=True) != 1):
                raise ValueError('原标签历史须属于此容器且未冲销。')
            body['labelHistorySummary'] = {'instanceId': summary_id}
            dependencies['original_label'] = labels[0]
            if args.get('reprint_reason'):
                body['reprintReason'], dependencies['reason'] = await named_reference(
                    ctx, 'ReprintReasons', args['reprint_reason'],
                )
    schema, schemas = await native_contract(service)
    body = normalize_modeling_payload(service, body, label_request_schema(service, schema), schemas, strict=True)
    if missing := set(schema.get('required', ())) - body.keys():
        raise ValueError('现场契约增加了未提供的必填字段 ' + ', '.join(sorted(missing)))
    if service=='XShareAttachDocument':
        from tools.quality_plans import wire_matches
        fields = [k[0].upper()+k[1:] for k in body]
        extras = ['ESigRequirement','AdditionalESigReqs','ESigDetails','DataCollectionDef','EmailGroup']
        fields += ['ProcessESignatures','IsDetached',*extras]
        echo = await changes.native(service,body,{'execute':'false','$select':','.join(fields)})
        if (not wire_matches(body,echo) or not p.sql_boolean(echo['ProcessESignatures'],'签名')
                or p.sql_boolean(echo['IsDetached'],'解绑')
                or any(echo[k] not in (None,[]) for k in extras)
                or await current_attachments(container,object_type)!=current
                or await xshare_fields(document,args['xshare_urn'])!=share_fields(body)):
            raise ValueError('XShare 文档、挂接状态或签名预检不符。')
    return {'service': service, 'action': args['action'], 'container_id': cid, 'body': body,
            'counters': row, 'dependencies': dependencies, 'receipt_marker': args['_receipt_marker'],
            'environment': p.CAMSTAR_SHOPFLOOR_BASE_URL.rstrip('/'),
            'query_environment': p.CAMSTAR_QUERY_BASE_URL.rstrip('/')}


async def receipt(snap, header):
    service, body = snap['service'], snap['body']
    if service in changes.SERVICES.values():
        if service=='ContainerMaint':
            await changes.verify_comments_history(snap,header)
        return await changes.receipt(snap)
    mid = p.identifier(header['HistoryMainlineId'])
    if service == 'PauseTaskTimer':
        cid = p.identifier(snap['container_id'])
        tid = p.identifier(snap['dependencies']['timer']['TimerId'])
        rows = await p.query_rows(
            'SELECT TOP 2 PauseTaskHistoryId,ContainerId,HistoryMainlineId,TxnId,TaskId,PauseReasonId,StepId,ElapsedTaskTime '
            f"FROM PauseTaskHistory WHERE HistoryMainlineId='{mid}'"
        )
        if len(rows) != 1:
            raise ValueError('未找到唯一原生任务暂停历史。')
        detail = rows[0]
        p.identifier(detail.get('PauseTaskHistoryId'))
        if (detail.get('HistoryMainlineId') != mid or detail.get('TxnId') != header['TxnId']
                or detail.get('ContainerId') != cid or detail.get('TaskId') != body['task']['instanceId']
                or detail.get('PauseReasonId') != body['pauseReason']['instanceId']
                or detail.get('StepId') != p.identifier(snap['counters']['WorkflowStepId'])
                or p.sql_number(detail.get('ElapsedTaskTime'), '任务已用时间') < 0
                or await p.query_rows(f"SELECT TOP 1 TimerId FROM Timer WHERE TimerId='{tid}' AND IsStoped=0")):
            raise ValueError('任务暂停历史的原任务、步骤、原因或当前计时状态未匹配。')
        return {'effect': 'mes_task_timer_paused', 'timer_id': tid, 'native_detail': detail}
    if service in ATTACHMENT_SERVICES:
        cid = p.identifier(snap['container_id'])
        txn = p.identifier(header['TxnId'])
        expected = snap['dependencies']['target_document']
        rows = await p.query_rows(
            'SELECT TOP 2 AttachDocumentHistoryId,HistoryMainlineId,TxnId,ObjectInstanceId,AttachedDocumentId,'
            'DocumentName,DocumentRevision,AttachmentType,IsDetached,UseROR,Comments FROM AttachDocumentHistory '
            f"WHERE HistoryMainlineId='{mid}' AND ObjectInstanceId='{cid}'"
        )
        detached = service == 'DetachDocument'
        if len(rows) != 1:
            raise ValueError('未找到唯一原生附件事务明细。')
        detail = rows[0]
        p.identifier(detail.get('AttachDocumentHistoryId'))
        if (detail.get('TxnId') != txn or detail.get('HistoryMainlineId') != mid or detail.get('ObjectInstanceId') != cid
                or detail.get('AttachedDocumentId') != expected['document_id'] or detail.get('DocumentName') != expected['name']
                or detail.get('DocumentRevision') != expected['revision'] or detail.get('Comments') != body['comments']
                or p.sql_number(detail.get('AttachmentType'), '原生附件类型', integer=True) != 3
                or p.sql_boolean(detail.get('UseROR'), '附件版本规则')
                or p.sql_boolean(detail.get('IsDetached'), '附件移除状态') != detached):
            raise ValueError('原生附件事务和计划的容器、文档版本或动作不匹配。')
        if service=='XShareAttachDocument' and await xshare_fields(body['attachedDocument'],body['xShareURN'])!=share_fields(body):
            raise ValueError('XShare 文档元数据已变化。')
        current = await current_attachments(body['containerInstance'], body['objectTypeId'])
        expected_current = sorted([entry for entry in snap['dependencies']['attachments'] if entry != expected]
                                  if detached else [*snap['dependencies']['attachments'], expected],
                                  key=lambda entry: (entry['document_id'], entry['use_ror']))
        if current != expected_current:
            raise ValueError('当前有效附件与事务预计结果不符。')
        return {'effect': 'mes_document_detached' if detached else 'mes_document_attached', 'native_detail': detail}
    if service == 'StopTimer':
        timer = snap['dependencies']['timer']
        tid = p.identifier(body['timerId'])
        txn = p.identifier(header['TxnId'])
        history_id = p.identifier(header['HistoryId'])
        history = await p.query_rows(
            'SELECT TOP 2 ProcessTimerHistoryDetailId,HistoryId,TxnId,ProcessTimerName,StartTimeGMT,'
            'EndTimeGMT,TimerCompletionStatusName FROM ProcessTimerHistoryDetail '
            f"WHERE TxnId='{txn}' AND HistoryId='{history_id}'"
        )
        start = gmt_timestamp(timer['StartTimeGMT'])
        if len(history) != 1:
            raise ValueError('缺少同一事务的唯一原生计时历史。')
        detail = history[0]
        p.identifier(detail.get('ProcessTimerHistoryDetailId'))
        if (detail.get('TxnId') != txn or detail.get('HistoryId') != history_id
                or detail.get('ProcessTimerName') != timer['ProcessTimerName']
                or not detail.get('TimerCompletionStatusName') or gmt_timestamp(detail['StartTimeGMT']) != start
                or gmt_timestamp(detail['EndTimeGMT']) < start):
            raise ValueError('原生计时结束记录与原计时器不符。')
        remaining = await p.query_rows(
            "SELECT TOP 2 TimerId,ParentId,IsStoped,EndTimeGMT FROM Timer "
            f"WHERE TimerId='{tid}'"
        )
        if len(remaining) > 1 or remaining and (
                remaining[0].get('TimerId') != tid or remaining[0].get('ParentId') != timer['CurrentStatusId']
                or not p.sql_boolean(remaining[0].get('IsStoped'), '计时器停止状态')
                or gmt_timestamp(remaining[0]['EndTimeGMT']) != gmt_timestamp(detail['EndTimeGMT'])):
            raise ValueError('原计时器仍在运行或最终状态与历史不符。')
        return {'effect': 'mes_process_timer_stopped', 'timer_id': tid, 'native_detail': detail}
    if service == 'Ship':
        candidates = await p.query_rows(
            'SELECT TOP 2 MoveHistoryId,HistoryMainlineId,HistoryId,TxnId,ShipmentDestinationId,'
            f"MoveAllQty,Qty,Qty2,UOMId,UOM2Id FROM MoveHistory WHERE HistoryMainlineId='{mid}'"
        )
        expected = {'ShipmentDestinationId': body['shipmentDestination']['instanceId'],
                    **{k: snap['counters'][k] for k in ('Qty', 'Qty2', 'UOMId', 'UOM2Id')}}
        effect = 'mes_shipment_recorded'
    else:
        candidates = await p.query_rows(
            'SELECT TOP 2 LabelHistorySummaryId,HistoryMainlineId,HistoryId,TxnId,LabelCount,'
            f"PrinterLabelDefinitionId,PrintQueueId FROM LabelHistorySummary WHERE HistoryMainlineId='{mid}'"
        )
        original = snap['dependencies'].get('original_label')
        expected = (
            {key: original[key] for key in ('PrinterLabelDefinitionId', 'PrintQueueId')}
            if original else {'PrinterLabelDefinitionId': body['printerLabelDefinition']['instanceId'],
                              'PrintQueueId': body['printQueue']['instanceId']}
        )
        effect = 'mes_label_request_recorded'
    if len(candidates) != 1:
        raise ValueError('原生事务明细未唯一匹配，保留未知状态。')
    detail = candidates[0]
    if any(detail.get(k) != v for k, v in expected.items()) or any(
        detail.get(k) != header[k] for k in ('HistoryMainlineId', 'HistoryId', 'TxnId')
    ):
        raise ValueError('原生明细身份、来源或目的地不符。')
    if service == 'Ship':
        p.identifier(detail.get('MoveHistoryId'))
        if not p.sql_boolean(detail.get('MoveAllQty'), '是否整份发运'):
            raise ValueError('发运历史未核实为全量。')
    else:
        p.identifier(detail.get('LabelHistorySummaryId'))
        if p.sql_number(detail.get('LabelCount'), '标签数', integer=True) != body['labelCount']:
            raise ValueError('原生标签数与本次请求不符。')
    result = {'effect': effect, 'native_detail': detail}
    if service != 'Ship':
        result['physical_print_verified'] = False
    return result


@mcp.tool
async def prepare_container_auxiliary_action(
    action: Literal['ship', 'print_label', 'reprint_label', 'stop_timer', 'pause_task_timer',
                    'update_comments', 'attach_xshare', 'attach_document', 'detach_document', 'reopen', 'rename', 'update_attribute'], container_name: str,
    container_instance_id: str | None = None, shipment_destination: str | None = None,
    label_count: int | None = None, label_definition: str | None = None, label_revision: str | None = None,
    print_queue: str | None = None, label_history_id: str | None = None, reprint_reason: str | None = None,
    comments: str = '', timer_instance_id: str | None = None,
    document_name: str | None = None, document_revision: str | None = None,
    task_instance_id: str | None = None, pause_reason: str | None = None,
    change_status_reason: str | None = None, new_name: str | None = None,
    attribute_name: str | None = None, expected_value: str | None = None, new_value: str | None = None,
    xshare_urn: str | None = None,
) -> str:
    """update_comments 传原备注 expected_value（无备注传空串）和新备注 new_value。attach_xshare 传已有文档名、固定版本和 xshare_urn。两者都需容器 ID。重开 reopen 可传 change_status_reason，改名 rename 传 new_name，更新已有字符串属性 update_attribute 传 attribute_name、expected_value、new_value。三者均须原名和容器 ID。准备发运、标签、停止过程计时、暂停明确任务计时或固定版本文档附件计划。stop_timer 须指定计时器ID，任务启动的计时器还须指定对应任务ID。使用execute_production_station_transition提交。"""
    try:
        inputs = dict(shipment_destination=shipment_destination, label_count=label_count,
                      label_definition=label_definition, label_revision=label_revision, print_queue=print_queue,
                      label_history_id=label_history_id, reprint_reason=reprint_reason,
                      timer_instance_id=timer_instance_id, document_name=document_name, document_revision=document_revision,
                      task_instance_id=task_instance_id, pause_reason=pause_reason,
                      change_status_reason=change_status_reason, new_name=new_name, attribute_name=attribute_name,
                      expected_value=expected_value, new_value=new_value, xshare_urn=xshare_urn)
        allowed = {'update_comments': {'expected_value','new_value'},
                   'attach_xshare': {'document_name','document_revision','xshare_urn'},
                   'reopen': {'change_status_reason'}, 'rename': {'new_name'},
                   'update_attribute': {'attribute_name','expected_value','new_value'},
                   'ship': {'shipment_destination'},
                   'print_label': {'label_count', 'label_definition', 'label_revision', 'print_queue'},
                   'reprint_label': {'label_count', 'label_history_id', 'reprint_reason'},
                   'stop_timer': {'timer_instance_id', 'task_instance_id'}, 'pause_task_timer': {'timer_instance_id', 'task_instance_id', 'pause_reason'},
                   'attach_document': {'document_name', 'document_revision'},
                   'detach_document': {'document_name', 'document_revision'}}
        if action not in allowed or any(v is not None and k not in allowed[action] for k, v in inputs.items()):
            raise ValueError('动作与参数不匹配。')
        args = dict(action=action, service=SERVICES[action], container_name=container_name,
                    container_instance_id=container_instance_id, comments=comments,
                    _receipt_marker='MCP-PROD:' + uuid.uuid4().hex, **inputs)
        snap = await asyncio.wait_for(snapshot(args), 60)
        args['container_instance_id'] = snap['container_id']
        key, signature = uuid.uuid4().hex, p.digest(snap)
        with p.db_connect() as db:
            db.execute('INSERT INTO plans VALUES (?,?,?,?,?,NULL)', (key, signature,
                       raw_json({'arguments': args, 'snapshot': snap}), 'ready', time.time()))
        result = {'plan_id': key, 'plan_digest': signature, 'state': 'ready', 'request': snap['body'],
                  'service': snap['service'], 'execute_tool': 'execute_production_station_transition',
                  'verify_tool': 'verify_production_transaction',
                  'outcome_review_tool': 'review_container_throughput', 'writes_executed': False}
        if action in ('stop_timer', 'pause_task_timer'):
            timer = snap['dependencies']['timer']
            result['timer_context'] = {'timer_id': timer['TimerId'], 'start_gmt': timer.get('StartTimeGMT'),
                                       'origin': 'task' if timer.get('TaskStartTimerID') else 'spec',
                                       'task_id': snap['dependencies'].get('task', {}).get('TaskItemId')}
        return raw_json(result)
    except (ValueError, TypeError, KeyError, AttributeError, asyncio.TimeoutError) as exc:
        return raw_json({'executable': False, 'error': str(exc) or '准备超时。'})
