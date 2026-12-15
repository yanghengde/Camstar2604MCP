"""Native Close and MoveNonStd adapters for the shared production plan."""
import json

from tools import production_reporting as production
from tools.modeling_details import _has_next_link, raw_json
from tools.process_context import ReadContext
from tools.quantity_loss_complex import MAX_SCOPE, carrier_tracking_identity, scope_view


SERVICES = {'close': 'Close', 'nonstandard_move': 'MoveNonStd'}


def object_id(ref):
    return production.identifier((ref or {}).get('InstanceId') or (ref or {}).get('InstanceID'))


def validate_active(row, action):
    if (production.sql_number(row.get('Status'), '容器状态', integer=True) != 1
            or production.sql_boolean(row.get('InProcess'), '持久进站状态')
            or production.sql_boolean(row.get('InRework'), '返工状态')
            or row.get('IssuedToContainerId')
            or production.sql_number(row.get('CurrentHoldCount'), '冻结数', integer=True) != 0
            or action == 'nonstandard_move' and production.sql_boolean(row.get('ProductionComplete'), '生产完成状态')):
        raise ValueError('范围内容器须为活动、未进站、无冻结/返工/物料占用；非标准移站还须未生产完成。')


def has_relations(row):
    return (row.get('ParentContainerId') or row.get('CarrierId') or row.get('isTrackedCarrierId')
            or production.sql_boolean(row.get('isCarrier'), '载具标志')
            or production.sql_number(row.get('ChildCount'), '子容器数', integer=True) != 0)


async def related_scope(cid, row, args):
    supplied = args.get('related_container_ids')
    if not has_relations(row):
        if supplied:
            raise ValueError('独立容器没有待确认的关联成员。')
        return None
    if supplied and len(supplied) >= MAX_SCOPE:
        raise ValueError('层级/载具事务须提供完整关联容器 ID，含目标最多 8 个。')
    ids = {production.identifier(value) for value in (supplied or [])}
    if cid in ids or supplied and len(ids) != len(supplied):
        raise ValueError('关联容器 ID 不得重复或包含当前目标。')
    view = await scope_view(cid)
    members = set(view['containers']) | {
        member['ContainerId'] for carrier in view['carriers'].values() for member in carrier['members']
    }
    if members != ids | {cid}:
        raise ValueError('确认范围须与 MES 完整层级和载具成员完全匹配。关联 ID：' + ', '.join(sorted(members - {cid})))
    if view['children'][cid] and cid != view['root_id']:
        raise ValueError('含子容器的操作须选择整个层级根，或明确选择一个叶容器。')
    affected = set(view['containers']) if view['children'][cid] else {cid}
    tracking = set()
    for carrier_id, carrier in view['carriers'].items():
        link = carrier['tracking_identity']
        if (link['ResourceId'] != carrier_id or link['isCarrier'] != 'true'
                or link['isAssociatedCarrierId'] != carrier_id
                or link['isTrackingContainerId'] not in view['containers']):
            raise ValueError('载具须有可双向核实且在本层级中的跟踪根。')
        tracking.add(link['isTrackingContainerId'])
    if args['action'] == 'close' and tracking.intersection(affected):
        raise ValueError('关闭载具跟踪根须先通过原生载具流程解除装载和跟踪关系。')
    records = {key: row if key == cid else await persistent_state(key) for key in sorted(members)}
    for key, record in records.items():
        validate_active(record, args['action'])
        topology = view['containers'].get(key)
        if topology and (any((record.get(field) or '') != (topology.get(field) or '') for field in
                            ('ContainerId', 'CurrentStatusId', 'ParentContainerId', 'CarrierId', 'WorkflowStepId'))
                         or production.sql_number(record.get('ChildCount'), '子容器数', integer=True) != len(view['children'][key])):
            raise ValueError('读取期间关联容器拓扑或状态发生变化。')
        if (production.sql_number(record.get('CDOTypeId'), '容器类型', integer=True) != 1040
                or record.get('SamplingLotId') or record.get('ActivityWorkflowStatusId')
                or (record.get('CarrierId') or record.get('isTrackedCarrierId')
                    or production.sql_boolean(record.get('isCarrier'), '载具标志')) and not view['carriers']):
            raise ValueError('关联执行限可完整核实的基础容器，抽样批和活动流程组合须单独处理。')
        if key in affected and record['WorkflowStepId'] != row['WorkflowStepId']:
            raise ValueError('同一移站或关闭范围须处于相同原步骤。')
    # Moving a shared CurrentStatus could also move another container.
    if args['action'] == 'nonstandard_move':
        sid = production.identifier(row['CurrentStatusId'])
        if any(records[key]['CurrentStatusId'] != sid for key in affected):
            raise ValueError('整层级移站限全部受影响容器共享同一个原生状态。')
        linked = await production.query_rows(
            f"SELECT TOP {MAX_SCOPE + 1} ContainerId FROM Container WHERE CurrentStatusId='{sid}' ORDER BY ContainerId")
        if len(linked) != len(affected) or {match['ContainerId'] for match in linked} != affected:
            raise ValueError('共享状态容器与确认移站范围不符，须先按原生流程整理关系。')
    return {'records': records, 'affected': sorted(affected), 'children': view['children'],
            'carriers': {key: {'members': sorted(m['ContainerId'] for m in value['members']),
                               'tracking_identity': value['tracking_identity']}
                         for key, value in view['carriers'].items()}}


async def activity_context(cid, row):
    aid = production.identifier(row.get('ActivityWorkflowStatusId'))
    rows = await production.query_rows(
        'SELECT w.ActivityWorkflowStatusId,w.ContainerId,w.CurrentStatusId,w.ActivityStatusId,'
        'w.ChangeCount,w.ActivityEndProcessing,a.ActivityStepId,a.ActivityState,a.LastCompletedTaskId,'
        'a.ChangeCount AS ActivityChangeCount FROM ActivityWorkflowStatus w JOIN ActivityStatus a '
        'ON a.ActivityStatusId=w.ActivityStatusId AND a.ActivityWorkflowStatusId=w.ActivityWorkflowStatusId '
        f"WHERE w.ActivityWorkflowStatusId='{aid}'")
    if (len(rows) != 1 or rows[0].get('ContainerId') != cid
            or rows[0].get('ActivityWorkflowStatusId') != aid
            or rows[0].get('CurrentStatusId') != row.get('CurrentStatusId')):
        raise ValueError('无法核实活动流程的容器、状态及当前活动。')
    production.identifier(rows[0].get('ActivityStepId'))
    return rows[0]


async def native_preview(service, body, row, scope, activity):
    from tools.quality_plans import wire_matches

    select = [key[0].upper() + key[1:] for key in body] + [
        'ProcessESignatures', 'ESigRequirement', 'AdditionalESigReqs']
    if scope:
        select += ['IncludeChildren' if service == 'Close' else 'ChildCount']
        if row.get('CarrierId'):
            select += ['Carrier']
    if activity:
        select += ['ActivityWorkflowAllowed', 'ActivityWorkflowValidation', 'CurrentActivity']
    raw = await production.request('POST', '/api/' + service,
        base_url=production.CAMSTAR_SHOPFLOOR_BASE_URL, body=body,
        params={'execute': 'false', '$select': ','.join(select)}, response_formatter=raw_json)
    try:
        outer = json.loads(raw)
    except (ValueError, TypeError):
        raise ValueError('MES 未返回可核实的关闭/移站非执行预检。') from None
    if not isinstance(outer, dict):
        raise ValueError('关闭/移站非执行预检响应无效。')
    data = outer.get('data', outer)
    expected = body
    if service == 'MoveNonStd':
        # The request accepts useROR; the live OData response serializes UseRor.
        workflow = dict(body['toWorkflow'])
        workflow['useRor'] = workflow.pop('useROR')
        expected = {**body, 'toWorkflow': workflow}
    if (not isinstance(data, dict) or any(value.get('error') or value.get('ErrorCode') for value in (outer, data))
            or not wire_matches(expected, data)):
        raise ValueError('原生预检未完整回显原请求。')
    if ((data.get('ProcessESignatures') is not True and data.get('ProcessESignatures') != 'true')
            or data.get('ESigRequirement') is not None or data.get('AdditionalESigReqs') not in (None, [])):
        raise ValueError('原生签名校验未明确开启，或 MES 已返回需要签名。')
    # This deployment omits unset requirement fields even with $expand. Keep
    # native checks enabled and report omitted fields separately from explicit nulls.
    omitted_signatures = [key for key in ('ESigRequirement', 'AdditionalESigReqs') if key not in data]
    if scope:
        count = len(scope['children'].get(row['ContainerId'], []))
        if service == 'Close' and count and not production.sql_boolean(data.get('IncludeChildren'), '原生关闭子容器选项'):
            raise ValueError('原生关闭子容器范围与确认范围不符。')
        if (service == 'MoveNonStd' and (count or 'ChildCount' in data)
                and production.sql_number(data.get('ChildCount'), '原生子容器数', integer=True) != count):
            raise ValueError('原生移站回显的子容器数与确认范围不符。')
        if row.get('CarrierId') and object_id(data.get('Carrier')) != row['CarrierId']:
            raise ValueError('原生预检载具身份不符。')
    if activity and (not production.sql_boolean(data.get('ActivityWorkflowAllowed'), '活动流程允许标志')
                     or not production.sql_boolean(data.get('ActivityWorkflowValidation'), '活动流程校验标志')
                     or object_id(data.get('CurrentActivity')) != activity['ActivityStepId']):
        raise ValueError('原生预检未明确允许当前活动流程，或活动身份/校验状态不符。')
    return {**{key: data[key] for key in select if key in data}, 'unreported_signature_fields': omitted_signatures}


async def persistent_state(cid):
    rows = await production.query_rows(
        'SELECT c.ContainerId,c.ContainerName,c.CDOTypeId,c.ChangeCount,c.Status,c.Qty,c.Qty2,c.UOMId,c.UOM2Id,'
        'c.CurrentStatusId,c.ParentContainerId,c.ChildCount,COALESCE(c.CurrentHoldCount,0) CurrentHoldCount,'
        'c.ProductionComplete,c.isCarrier,c.isTrackedCarrierId,c.IssuedToContainerId,c.SamplingLotId,'
        's.WorkflowStepId,s.SpecId,s.CurrentStepPass,s.InProcess,s.InRework,s.CarrierId,s.ActivityWorkflowStatusId '
        'FROM Container c LEFT JOIN CurrentStatus s ON s.CurrentStatusId=c.CurrentStatusId '
        f"WHERE c.ContainerId='{production.identifier(cid)}'"
    )
    if len(rows) != 1 or rows[0].get('ContainerId') != cid:
        raise ValueError('容器持久身份未唯一核实。')
    return rows[0]


async def persistent_step(step_id):
    rows = await production.query_rows(
        'SELECT WorkflowStepId,WorkflowId,WorkflowStepName,StepType,IsLastStep,IsFrozen,'
        f"SpecId,SpecBaseId,ChangeCount FROM WorkflowStep WHERE WorkflowStepId='{production.identifier(step_id)}'"
    )
    if len(rows) != 1 or rows[0].get('WorkflowStepId') != step_id:
        raise ValueError('工艺步骤的持久身份未唯一核实。')
    return rows[0]


async def destination(ctx, name, revision, step_name, current_step_id):
    workflow = await ctx.resolve('Workflows', {'Name': name, 'Revision': revision})
    wid = production.identifier(workflow['InstanceID'])
    # WorkflowStep supplies the persistent identity. Expanded Modeling Steps can have transient IDs.
    text = step_name.replace("'", "''")
    rows = await production.query_rows(
        'SELECT TOP 2 WorkflowStepId,WorkflowId,WorkflowStepName,StepType,IsLastStep,IsFrozen,'
        f"SpecId,SpecBaseId,ChangeCount FROM WorkflowStep WHERE WorkflowId='{wid}' AND WorkflowStepName=N'{text}'"
    )
    if len(rows) != 1 or rows[0].get('WorkflowId') != wid or rows[0].get('WorkflowStepName') != step_name:
        raise ValueError('目标步骤在指定路线版本内未唯一核实。')
    row = rows[0]
    sid = production.identifier(row.get('WorkflowStepId'))
    if sid == current_step_id or production.sql_number(row.get('StepType'), '目标步骤类型', integer=True) != 1:
        raise ValueError('目标须为不同的实际 Spec 步骤。')
    if (production.sql_boolean(row.get('IsFrozen'), '目标冻结状态') or
            production.sql_boolean(row.get('IsLastStep'), '末步骤状态')):
        raise ValueError('目标已冻结或是生产完成节点。')
    expanded = await ctx.get('Workflows', wid, {'$expand': 'Steps'})
    items = expanded.get('Steps')
    if (expanded.get('Name') != name or expanded.get('Revision') != revision or _has_next_link(expanded)
            or not isinstance(items, list)):
        raise ValueError('目标路线步骤无法完整核实。')
    steps = [s for s in items if isinstance(s, dict) and s.get('Name') == step_name]
    if len(steps) != 1 or steps[0].get('StepType') != 1 or steps[0].get('IsLastStep') is not False:
        raise ValueError('目标步骤类型及完成状态在展开数据中不一致。')
    spec = await ctx.resolve('Specs', steps[0].get('Spec'))
    if spec.get('Status') != 1 or spec.get('IsFrozen') is True:
        raise ValueError('目标 Spec 须为活动且未冻结。')
    spec_id = production.identifier(spec.get('InstanceID'))
    if row.get('SpecId') and not row.get('SpecBaseId') and row['SpecId'] != spec_id:
        raise ValueError('持久步骤绑定与展开 Spec 不符。')
    operation = await ctx.resolve('Operations', spec.get('Operation'), revisioned=False)
    return {'workflow': {'name': name, 'revision': revision, 'instanceId': wid, 'useROR': False},
            'step': row, 'spec': {'name': spec['Name'], 'revision': spec['Revision'], 'instanceId': spec_id,
                                   'IsRevOfRcd': spec.get('IsRevOfRcd')},
            'operation': {'name': operation['Name'], 'instanceId': production.identifier(operation['InstanceID'])}}


async def snapshot(args):
    action = args['action']
    if SERVICES.get(action) != args.get('service') and not (action == 'close' and args['service'] == 'DBClose'):
        raise ValueError('容器生命周期计划与原生服务不匹配。')
    status, cid = await production.container_state(args['container_name'], args.get('container_instance_id'))
    row = await persistent_state(cid)
    if status.get('Status') != 1:
        raise ValueError('状态查询未证实容器为活动状态。')
    validate_active(row, action)
    scope = await related_scope(cid, row, args)
    activity = None
    if row.get('ActivityWorkflowStatusId'):
        if args.get('preserve_activity_workflow') is not True:
            raise ValueError('容器有活动流程，须明确确认保持当前流程与活动，并通过 MES 原生校验。')
        activity = await activity_context(cid, row)
    elif args.get('preserve_activity_workflow'):
        raise ValueError('容器当前无可确认保留的活动流程。')
    from tools.component_issue_plans import ensure_no_unresolved_material
    for key in scope['records'] if scope else (cid,):
        production.ensure_no_unresolved_throughput(key)
        production.ensure_no_unresolved_quality(key)
        production.ensure_no_unresolved_collection(key)
        ensure_no_unresolved_material(key)
    step_id = object_id(status.get('Step'))
    if row.get('WorkflowStepId') != step_id:
        raise ValueError('容器持久步骤与状态查询不符。')
    source = await persistent_step(step_id)
    if source.get('WorkflowId') != object_id(status.get('Workflow')):
        raise ValueError('容器持久步骤所属路线不符。')
    ctx = ReadContext(10)
    body = {'container': {'name': args['container_name'].strip(), 'instanceId': cid},
            'comments': production.receipt_comments(args)}
    selected = args.get('target_workflow_name'), args.get('target_workflow_revision'), args.get('target_step_name')
    target = None
    if action == 'close':
        if any(selected):
            raise ValueError('独立关闭不接收移站目标。')
        if args.get('change_status_reason'):
            reason = await ctx.resolve('ChangeStatusReasons', {'Name': args['change_status_reason']}, revisioned=False)
            if reason.get('IsFrozen') is not False:
                raise ValueError('关闭原因已冻结或冻结状态未知。')
            body['changeStatusReason'] = {'name': reason['Name'], 'instanceId': production.identifier(reason['InstanceID'])}
    else:
        if not all(isinstance(v, str) and v.strip() and '\x00' not in v for v in selected) or args.get('change_status_reason'):
            raise ValueError('非标准移站须明确目标路线、固定版本和步骤。')
        for key in scope['affected'] if scope else (cid,):
            affected_status = status
            if key != cid:
                affected_status, _ = await production.container_state(scope['records'][key]['ContainerName'], key)
                if affected_status.get('Status') != 1 or object_id(affected_status.get('Step')) != step_id:
                    raise ValueError('关联容器状态或原步骤与持久范围不符。')
            level = await ctx.resolve('ContainerLevels', affected_status.get('ContainerLevel'), revisioned=False)
            if level.get('AllowMove') is not True:
                raise ValueError('范围内容器层级未明确允许移站。')
        target = await destination(ctx, *(v.strip() for v in selected), step_id)
        body.update(moveAllQty=True, close=False, toWorkflow=target['workflow'],
                    toSpecStep={'name': target['step']['WorkflowStepName'],
                                'instanceId': target['step']['WorkflowStepId'],
                                'parent': {'instanceId': target['workflow']['instanceId']}})
    result = {'service': args['service'], 'action': action, 'environment': production.CAMSTAR_SHOPFLOOR_BASE_URL.rstrip('/'),
            'query_environment': production.CAMSTAR_QUERY_BASE_URL.rstrip('/'), 'container_id': cid, 'body': body,
            'receipt_marker': args['_receipt_marker'],
            'status': {k: status.get(k) for k in ('Step', 'Workflow', 'InProcess')},
            'counters': row, 'workflow_step': source, 'destination': target, 'history_baseline': []}
    if args['service'] == 'DBClose':
        from tools.shopfloor_hpe import guard
        if scope or activity or row.get('SamplingLotId') or 'changeStatusReason' not in body:
            raise ValueError('DBClose 不支持关联对象、抽样批、活动流程或缺少原因。')
        body['printLabels'] = False
        await guard(args['service'], body)
    if scope or activity:
        result['native_preview'] = await native_preview(args['service'], body, row, scope, activity)
        result['related_scope'] = scope
        result['activity_context'] = activity
    else:
        # Keep the persisted shape of existing independent plans.
        result['counters'] = {key: value for key, value in row.items() if key != 'SamplingLotId'}
    return result


def confirmation_scope(snap):
    scope = snap.get('related_scope')
    if scope:
        result = {'participants': [{'name': row['ContainerName'], 'instanceId': key,
                                    'expected': snap['action'] if key in scope['affected'] else 'unchanged'}
                                   for key, row in scope['records'].items()],
                  'carrier_ids': sorted(scope['carriers'])}
        if snap['action'] == 'close':
            result['note'] = 'MES 关闭时可能清除被关闭成员的原父容器或载具绑定。其他成员保持原有绑定。'
        return result
    if snap.get('activity_context'):
        activity = snap['activity_context']
        return {'preserve_activity_workflow': activity['ActivityWorkflowStatusId'],
                'preserve_activity_step': activity['ActivityStepId']}
    return None


async def scope_receipt(snap, actual):
    activity = snap.get('activity_context')
    if activity:
        current = await activity_context(snap['container_id'], actual)
        preserved = ('ActivityWorkflowStatusId', 'ContainerId', 'ActivityStatusId', 'ActivityStepId',
                     'ActivityEndProcessing', 'ActivityState', 'LastCompletedTaskId')
        if any(current[k] != activity[k] for k in preserved):
            raise ValueError('当前活动流程或活动状态发生变化，保留原事务待核实。')
    scope = snap.get('related_scope')
    if not scope:
        return {'preserved_activity_workflow': current} if activity else {}
    cid = snap['container_id']
    closed = set(scope['affected']) if snap['service'] in ('Close','DBClose') else set()
    moved = set(scope['affected']) if snap['service'] == 'MoveNonStd' else set()
    records = {}
    for key, before in scope['records'].items():
        after = actual if key == cid else await persistent_state(key)
        records[key] = after
        expected_step = snap['destination']['step']['WorkflowStepId'] if key in moved else before['WorkflowStepId']
        expected_spec = snap['destination']['spec']['instanceId'] if key in moved else before['SpecId']
        if (any(after.get(k) != before.get(k) for k in ('ContainerId', 'ContainerName', 'CDOTypeId', 'Qty',
                'Qty2', 'UOMId', 'UOM2Id', 'ActivityWorkflowStatusId', 'ProductionComplete', 'InRework',
                'CurrentHoldCount', 'isCarrier', 'isTrackedCarrierId', 'IssuedToContainerId', 'SamplingLotId'))
                or (after.get('ParentContainerId') or '') not in ({before.get('ParentContainerId') or '', ''} if key in closed
                                                                  else {before.get('ParentContainerId') or ''})
                or (after.get('CarrierId') or '') not in ({before.get('CarrierId') or '', ''} if key in closed
                                                         else {before.get('CarrierId') or ''})
                or production.sql_number(after.get('Status'), '关联容器当前状态', integer=True) != (2 if key in closed else 1)
                or key not in closed and (after.get('WorkflowStepId') != expected_step or after.get('SpecId') != expected_spec)
                or key not in closed | moved and any(after.get(k) != before.get(k) for k in ('CurrentStatusId', 'InProcess'))):
            raise ValueError('关联容器实际状态、位置、数量或绑定与计划不符：' + key)
        if key in scope['children']:
            children = await production.query_rows(
                f"SELECT TOP {MAX_SCOPE + 1} ContainerId FROM Container WHERE ParentContainerId='{key}' AND Status=1 ORDER BY ContainerId")
            expected_children = set(scope['children'][key]) - closed
            if (len(children) != len(expected_children) or {v['ContainerId'] for v in children} != expected_children
                    or production.sql_number(after.get('ChildCount'), '关联容器当前子容器数', integer=True) != len(expected_children)):
                raise ValueError('关联容器的活动层级与计划不一致：' + key)
    for key, carrier in scope['carriers'].items():
        if await carrier_tracking_identity(key) != carrier['tracking_identity']:
            raise ValueError('载具跟踪身份与原计划不符。')
        members = await production.query_rows(
            'SELECT TOP 9 c.ContainerId FROM Container c JOIN CurrentStatus s ON s.CurrentStatusId=c.CurrentStatusId '
            f"WHERE s.CarrierId='{key}' ORDER BY c.ContainerId")
        expected = {m for m in carrier['members'] if records[m].get('CarrierId') == key}
        if len(members) != len(expected) or {m['ContainerId'] for m in members} != expected:
            raise ValueError('载具成员实际范围与计划不一致。')
    return {'related_containers': records, 'scope_verified': True}


async def receipt(snap, mainline):
    cid = snap['container_id']
    actual = await persistent_state(cid)
    before = snap['counters']
    if any(actual.get(k) != before.get(k) for k in ('Qty', 'Qty2', 'UOMId', 'UOM2Id')):
        raise ValueError('当前原容器数量或单位与原计划不符。')
    if snap['service'] in ('Close','DBClose'):
        if production.sql_number(actual.get('Status'), '当前关闭状态', integer=True) != 2:
            raise ValueError('原容器尚未证实为关闭状态。')
        return {'persisted_container': actual, **await scope_receipt(snap, actual)}
    mid = production.identifier(mainline['HistoryMainlineId'])
    rows = await production.query_rows(
        'SELECT TOP 2 MoveHistoryId,HistoryMainlineId,HistoryId,TxnId,StepId,ToStepId,ToSpecId,'
        f"Qty,Qty2,UOMId,UOM2Id,CloseFlag,MoveAllQty FROM MoveHistory WHERE HistoryMainlineId='{mid}'"
    )
    if len(rows) != 1:
        raise ValueError('非标准移站的持久明细未唯一匹配。')
    move = rows[0]
    production.identifier(move.get('MoveHistoryId'))
    target = snap['destination']
    if (any(move.get(k) != mainline.get(k) for k in ('HistoryMainlineId', 'HistoryId', 'TxnId'))
            or move.get('StepId') != before['WorkflowStepId'] or move.get('ToStepId') != target['step']['WorkflowStepId']
            or move.get('ToSpecId') != target['spec']['instanceId'] or actual.get('WorkflowStepId') != move.get('ToStepId')
            or production.sql_number(actual.get('Status'), '当前容器状态', integer=True) != 1
            or production.sql_boolean(move.get('CloseFlag'), '移站关闭标志')
            or not production.sql_boolean(move.get('MoveAllQty'), '移站全部数量标志')
            or any(move.get(k) != before.get(k) for k in ('Qty', 'Qty2', 'UOMId', 'UOM2Id'))):
        raise ValueError('原生移站明细、实际去向、数量或状态与计划不符。')
    return {'movement': move, 'persisted_container': actual, **await scope_receipt(snap, actual)}
