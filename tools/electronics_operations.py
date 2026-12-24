"""Constrained Shopfloor scheduling, queue replenishment and non-replacement repair."""
from copy import deepcopy
from uuid import UUID

from core.electronics_services import OPERATIONS_FIELDS
from tools import production_reporting as p, electronics_review as review
from tools.electronics_extension import number, one, quoted, ref_id

ACCEPT = 'isMaterialReqUpdateStatus'
ASSIGN = 'isOrderLineAssignment'
REOPEN = 'isDefectReopen'
COMMENT = 'isOrderChangeComments'
SEQUENCE = 'isOrderChangeSequence'
REQUEST = 'isMaterialRequest'
RECEIVE = 'isMaterialReqAcknowledge_v2'
REPAIR = 'isDefectRepair'
DETAILS = {
    **review.DETAILS,
    REOPEN: 'isOldHistDetail isGUID',
    SEQUENCE: 'isOrderInstanceID sequence',
    REQUEST: 'product qtyRequested isUOM',
    RECEIVE: 'product qtyRequested isUOM isMaterialRequestStatusDetailsID receivedQty',
    REPAIR: 'isCurrentDefects isOldHistDetail isRepairNotes isRepairActionDetails',
}
LIMITS = {
    **review.LIMITS,
    ACCEPT: '仅单行队列申请从 Requested(0) 到 Accepted(1)，未取消、未收料，余量等于申请量。',
    ASSIGN: '仅首次为未完成且未分配的排程行指定一个 Resource，禁止覆盖原分配。',
    REOPEN: '仅重开单容器最近一次已修复的缺陷，绑定原维修历史和 GUID，不接受已有活动缺陷。',
    COMMENT: '按排程行 instanceId 修改非空备注，isClearComments=false。',
    SEQUENCE: '仅交换同一排程同一产线两个未完成行的现有正整数顺序。',
    REQUEST: '按启用的非套件队列申请单行固定版本产品，须指定单位，禁止重复未结申请。',
    RECEIVE: '队列收料，绑定原申请明细与产品、单位、数量，仅支持首次收料。',
    REPAIR: '单容器单缺陷，指定当前缺陷、原历史、维修备注和一项无需换料的维修动作。',
}


def require(condition, message='目标或事务证据不匹配，请核实原交易。'):
    if not condition:
        raise ValueError(message)


def ident(value):
    key = p.identifier(value)
    require(key != '0'*16, '不接受空实例。')
    return key


def validate(service, body):
    from tools.electronics_transactions import exact, positive
    exact(body, OPERATIONS_FIELDS[service])
    if service in review.LIMITS:
        return review.validate(service, body)
    if service == ACCEPT:
        quoted(body['isMaterialRequestStatusName'])
        require(type(body['isMaterialRequestState']) is int and body['isMaterialRequestState'] == 1, LIMITS[service])
        return [], []
    if service in (ASSIGN, COMMENT):
        exact(body['isSelectedScheduledOrder'], 'instanceId')
        ident(body['isSelectedScheduledOrder']['instanceId'])
        if service == ASSIGN:
            exact(body['lineAssignment'], 'name')
            return [], []
        require(body['isClearComments'] is False and len(body['isComments']) <= 255, LIMITS[service])
        return [], []
    lines = body['serviceDetails']
    require(isinstance(lines, list) and len(lines) == (2 if service == SEQUENCE else 1), LIMITS[service])
    for line in lines:
        exact(line, DETAILS[service])
    line = lines[0]
    if service == SEQUENCE:
        require(len({ident(r['isOrderInstanceID']).lower() for r in lines}) == 2
                and all(type(r['sequence']) is int and 0 < r['sequence'] <= 2147483647 for r in lines)
                and lines[0]['sequence'] != lines[1]['sequence'], LIMITS[service])
    elif service in (REQUEST, RECEIVE):
        exact(body['isMaterialQueue'], 'name')
        exact(line['product'], 'name revision')
        exact(line['isUOM'], 'name')
        positive(line['qtyRequested'])
        if service == RECEIVE:
            ident(line['isMaterialRequestStatusDetailsID'])
            positive(line['receivedQty'])
            require(line['receivedQty'] <= line['qtyRequested'], LIMITS[service])
    else:
        exact(body['container'], 'name instanceId')
        ident(body['container']['instanceId'])
        if service == REOPEN:
            exact(line['isOldHistDetail'], 'instanceId')
            ident(line['isOldHistDetail']['instanceId'])
            guid = UUID(line['isGUID'])
            require(guid.int and str(guid) == line['isGUID'].lower(), LIMITS[service])
            return [body['container']], []
        for field in ('isCurrentDefects', 'isOldHistDetail'):
            exact(line[field], 'instanceId')
            ident(line[field]['instanceId'])
        actions = line['isRepairActionDetails']
        require(isinstance(actions, list) and len(actions) == 1 and len(line['isRepairNotes']) <= 255, LIMITS[service])
        exact(actions[0], 'isRepairAction')
        exact(actions[0]['isRepairAction'], 'name')
        return [body['container']], []
    return [], []


async def schedule(key):
    return await one(
        "SELECT TOP 2 s.ChangeCount,s.isPreactorScheduleId,s.MfgOrderId,s.LineAssignmentId,"
        "s.Comments,s.Sequence,s.StatusId,m.ChangeCount AS OrderVersion,m.MfgOrderName "
        "FROM isPreactorScheduledOrders s JOIN MfgOrder m ON m.MfgOrderId=s.MfgOrderId "
        "AND m.isPreactorScheduleId=s.isPreactorScheduleId JOIN isPreactorSchedule a "
        "ON a.isPreactorScheduleId=s.isPreactorScheduleId "
        f"WHERE s.isPreactorScheduledOrdersId='{ident(key)}' AND s.FinishedDateGMT IS NULL "
        "AND m.ProductionCompleteDateGMT IS NULL AND COALESCE(s.IsFrozen,0)=0 "
        "AND COALESCE(a.IsFrozen,0)=0 AND COALESCE(m.IsFrozen,0)=0")


async def request_row(key):
    return await one(
        "SELECT TOP 2 d.ChangeCount,d.ProductId,d.isUOMId,d.QtyRequested,d.ReceivedQty,d.RemainingQty,"
        "h.isMaterialQueueId,h.isMaterialRequestStatusId FROM isMaterialRequestStatusDetails d "
        "JOIN isMaterialRequestStatus h ON h.isMaterialRequestStatusId=d.isMaterialRequestStatusId "
        f"WHERE d.isMaterialRequestStatusDetaiId='{ident(key)}' AND COALESCE(d.CancelRequest,0)=0 "
        "AND COALESCE(d.IsFrozen,0)=0 AND COALESCE(h.IsFrozen,0)=0")


async def material_status(name, expected):
    # Do not filter out cancelled siblings before checking the request cardinality.
    row = await one(
        "SELECT TOP 2 h.isMaterialRequestStatusId,h.isMaterialRequestStatusName,h.isMaterialQueueId,"
        "h.ChangeCount AS HeaderVersion,h.IsFrozen AS HeaderFrozen,d.isMaterialRequestStatusDetaiId,"
        "d.ChangeCount,d.IsFrozen,d.CancelRequest,d.isMaterialRequestStateId,d.ProductId,d.isUOMId,"
        "d.QtyRequested,d.ReceivedQty,d.RemainingQty FROM isMaterialRequestStatus h "
        "JOIN isMaterialRequestStatusDetails d ON d.isMaterialRequestStatusId=h.isMaterialRequestStatusId "
        f"WHERE h.isMaterialRequestStatusName={quoted(name)}")
    require(row['isMaterialRequestStatusName'] == name and number(row['isMaterialRequestStateId']) == expected
            and not any(p.sql_boolean(row[k], k) for k in ('HeaderFrozen', 'IsFrozen', 'CancelRequest'))
            and number(row['QtyRequested']) == number(row['RemainingQty']) > 0
            and number(row['ReceivedQty'] or 0) == 0, LIMITS[ACCEPT])
    for key in ('isMaterialRequestStatusId','isMaterialQueueId','isMaterialRequestStatusDetaiId','ProductId','isUOMId'):
        ident(row[key])
    return row


async def preflight(service, body, refs, participants):
    from tools.shopfloor_relocation import resolve
    if service in review.LIMITS:
        return await review.preflight(service, body, participants, refs)
    if service == ACCEPT:
        row = await material_status(body['isMaterialRequestStatusName'], 0)
        participants.update(row[k] for k in ('isMaterialRequestStatusId','isMaterialQueueId','isMaterialRequestStatusDetaiId'))
        return dict(row=row)
    if service in (COMMENT, SEQUENCE, ASSIGN):
        keys = ([body['isSelectedScheduledOrder']['instanceId']] if service != SEQUENCE else
                [r['isOrderInstanceID'] for r in body['serviceDetails']])
        rows = [await schedule(key) for key in keys]
        for key, row in zip(keys, rows):
            participants.update((key, ident(row['isPreactorScheduleId']),
                                 p.digest(['order', ident(row['MfgOrderId']).casefold()])[:16]))
        if service == ASSIGN:
            require('LineAssignmentId' in rows[0] and rows[0]['LineAssignmentId'] in (None, ''), LIMITS[service])
            resource, _ = await resolve(p.ReadContext(3), 'Resources', body['lineAssignment']['name'])
            rid = ident(resource['instanceId'])
            participants.add(rid)
            return dict(keys=keys, rows=rows, resource=rid)
        if service == COMMENT:
            require(rows[0].get('Comments') != body['isComments'], '排程备注未变化。')
        else:
            require(len({(r['isPreactorScheduleId'], ident(r['LineAssignmentId'])) for r in rows}) == 1
                    and [p.sql_number(r['Sequence'],'顺序',integer=True) for r in rows[::-1]]
                    == [r['sequence'] for r in body['serviceDetails']], LIMITS[service])
        return dict(keys=keys, rows=rows)

    line = body['serviceDetails'][0]
    if service == REOPEN:
        cid = ident(body['container']['instanceId'])
        old = ident(line['isOldHistDetail']['instanceId'])
        row = await one(
            "SELECT TOP 2 d.ChangeCount,d.isGUID,d.isDefectReasonId,d.TxnId,m.SystemDateGMT "
            "FROM isDefectHistoryDetail d JOIN isDefectHistory h ON d.DefectHistoryId=h.isDefectHistoryId "
            "AND h.TxnId=d.TxnId JOIN HistoryMainline m ON h.HistoryMainlineId=m.HistoryMainlineId "
            f"AND m.TxnId=h.TxnId WHERE d.ContainerId='{cid}' AND d.isDefectHistoryDetailId='{old}' "
            "AND m.TxnServiceName='isDefectRepair' AND m.isFailed=0 AND m.ReversalStatus=1 "
            "AND m.SystemDateGMT IS NOT NULL AND d.isStatus=1 "
            "AND NOT EXISTS (SELECT 1 FROM isCurrentDefects c WHERE c.isGUID=d.isGUID) "
            "AND NOT EXISTS (SELECT 1 FROM isDefectHistoryDetail x JOIN isDefectHistory y "
            "ON x.DefectHistoryId=y.isDefectHistoryId AND x.TxnId=y.TxnId JOIN HistoryMainline z "
            "ON z.HistoryMainlineId=y.HistoryMainlineId AND z.TxnId=y.TxnId "
            "WHERE x.isGUID=d.isGUID AND x.isDefectHistoryDetailId<>d.isDefectHistoryDetailId "
            "AND (z.SystemDateGMT IS NULL OR z.SystemDateGMT>=m.SystemDateGMT))")
        require(row['isGUID'].lower() == line['isGUID'].lower() and ident(row['isDefectReasonId']), LIMITS[service])
        participants.add(old)
        return dict(old=old, row=row)
    if service == REPAIR:
        cid = ident(body['container']['instanceId'])
        defect = ident(line['isCurrentDefects']['instanceId'])
        old = ident(line['isOldHistDetail']['instanceId'])
        action = line['isRepairActionDetails'][0]['isRepairAction']
        ref, _ = await resolve(p.ReadContext(3), 'isRepairActions', action['name'])
        aid = ident(ref['instanceId'])
        row = await one(
            "SELECT TOP 2 d.ChangeCount,d.isStatus,d.isDefectReasonId,d.isGUID,a.ChangeCount AS ActionVersion "
            "FROM isCurrentDefects d CROSS JOIN isRepairAction a "
            f"WHERE d.ContainerId='{cid}' AND d.isCurrentDefectsId='{defect}' AND d.isDefectHistoryDetailId='{old}' "
            f"AND a.isRepairActionId='{aid}' AND a.isRequiresReplacement=0 AND a.IsFrozen=0 AND a.InstanceLocked=0")
        require(row.get('isGUID') and row.get('isDefectReasonId'), '缺陷缺少唯一标记或原因。')
        participants.add(defect)
        return dict(defect=defect, old=old, action=aid, row=row)

    qid = ident(ref_id(refs, 'isMaterialQueue', body['isMaterialQueue']))
    product = ident(ref_id(refs, 'product', line['product']))
    unit = ident(ref_id(refs, 'isUOM', line['isUOM']))
    queue = await one("SELECT TOP 2 ChangeCount FROM isMaterialQueue "
                      f"WHERE isMaterialQueueId='{qid}' AND isActive=1 AND isIsKit=0 AND IsFrozen=0")
    participants.add(qid)
    data = dict(queue=qid, product=product, unit=unit, queue_version=queue['ChangeCount'])
    if service == REQUEST:
        open_lines = await p.query_rows(
            "SELECT TOP 1 d.isMaterialRequestStatusDetaiId FROM isMaterialRequestStatusDetails d "
            "JOIN isMaterialRequestStatus h ON h.isMaterialRequestStatusId=d.isMaterialRequestStatusId "
            f"WHERE h.isMaterialQueueId='{qid}' AND d.ProductId='{product}' AND COALESCE(d.CancelRequest,0)=0 "
            "AND (d.RemainingQty IS NULL OR d.RemainingQty>0)")
        require(not open_lines, '队列已有此产品未结申请。')
    else:
        key = line['isMaterialRequestStatusDetailsID']
        row = await request_row(key)
        require((row['isMaterialQueueId'],row['ProductId'],row['isUOMId']) == (qid,product,unit)
                and number(row['QtyRequested']) == number(line['qtyRequested']) == number(row['RemainingQty'])
                and number(row['ReceivedQty'] or 0) == 0, LIMITS[service])
        participants.add(key)
        data['request_line'] = row
    return data


def bind(service, body, deps):
    wire = deepcopy(body)
    if service in review.LIMITS:
        return review.bind(service, wire, deps)
    if service in (REQUEST, RECEIVE):
        wire['isMaterialQueue']['instanceId'] = deps['queue']
        line = wire['serviceDetails'][0]
        line['product']['instanceId'] = deps['product']
        line['isUOM']['instanceId'] = deps['unit']
    elif service == ASSIGN:
        wire['lineAssignment']['instanceId'] = deps['resource']
    elif service == REPAIR:
        wire['serviceDetails'][0]['isRepairActionDetails'][0]['isRepairAction']['instanceId'] = deps['action']
    return wire


async def receipt(snap, roots):
    require(len(roots) == 1)
    service, body, deps = snap['service'], snap['body'], snap['dependencies']
    txn, hid = ident(roots[0]['TxnId']), ident(roots[0]['HistoryMainlineId'])
    line = body.get('serviceDetails', [None])[0]
    if service in review.LIMITS:
        evidence = await review.receipt(service, body, deps, roots[0], txn, hid)
    elif service == ACCEPT:
        before = deps['row']
        current = await material_status(body['isMaterialRequestStatusName'], 1)
        history = await one(
            "SELECT TOP 2 h.isMaterialRequestStatusId,h.isMaterialQueueId,d.ProductId,d.isUOMId,"
            "d.isMaterialRequestStateId,d.CancelRequest,d.QtyRequested,d.ReceivedQty "
            "FROM isMaterialRequestTxnHistory h JOIN isMaterialRequestTxnHistDetail d "
            "ON d.isMaterialRequestTxnHistoryId=h.isMaterialRequestTxnHistoryId "
            f"WHERE h.HistoryMainlineId='{hid}' AND h.TxnId='{txn}' AND d.TxnId='{txn}'")
        require(current['isMaterialRequestStatusDetaiId'] == before['isMaterialRequestStatusDetaiId']
                and number(current['ChangeCount']) > number(before['ChangeCount'])
                and number(history['isMaterialRequestStateId']) == 1
                and not p.sql_boolean(history['CancelRequest'], 'CancelRequest')
                and number(history['ReceivedQty'] or 0) == 0)
        for item in (history, current):
            require(all(item[k] == before[k] for k in ('isMaterialRequestStatusId','isMaterialQueueId','ProductId','isUOMId'))
                    and number(item['QtyRequested']) == number(before['QtyRequested']))
        evidence = dict(accepted=current, history=history)
    elif service in (COMMENT, SEQUENCE, ASSIGN):
        rows = [await schedule(key) for key in deps['keys']]
        for idx, (before, after) in enumerate(zip(deps['rows'], rows)):
            require(all(before.get(k) == after.get(k) for k in (
                'MfgOrderId','isPreactorScheduleId','StatusId','MfgOrderName')))
            if service != ASSIGN:
                require(before.get('LineAssignmentId') == after.get('LineAssignmentId'))
            require(number(after['ChangeCount']) > number(before['ChangeCount']))
            if service == ASSIGN:
                require(after['LineAssignmentId'] == deps['resource'] == body['lineAssignment']['instanceId']
                        and all(before.get(k) == after.get(k) for k in ('Sequence', 'Comments')))
            elif service == COMMENT:
                require(after.get('Comments') == body['isComments'] and after.get('Sequence') == before.get('Sequence'))
            else:
                require(number(after['Sequence']) == body['serviceDetails'][idx]['sequence'])
        evidence = dict(scheduled_rows=rows)
    elif service == REOPEN:
        cid = ident(body['container']['instanceId'])
        require(roots[0].get('ContainerId') == cid)
        row = await one(
            "SELECT TOP 2 d.isDefectHistoryDetailId,d.isGUID,d.isDefectReasonId,c.isCurrentDefectsId "
            "FROM isDefectHistory h JOIN isDefectHistoryDetail d ON d.DefectHistoryId=h.isDefectHistoryId "
            "JOIN isCurrentDefects c ON c.isDefectHistoryDetailId=d.isDefectHistoryDetailId "
            "AND c.isGUID=d.isGUID AND c.ContainerId=d.ContainerId AND c.isDefectReasonId=d.isDefectReasonId "
            f"WHERE h.HistoryMainlineId='{hid}' AND h.TxnId='{txn}' AND d.TxnId='{txn}' "
            f"AND d.ContainerId='{cid}' AND d.isStatus=0 AND c.isStatus=0")
        require(ident(row['isDefectHistoryDetailId']) != deps['old'] and ident(row['isCurrentDefectsId'])
                and row['isGUID'].lower() == deps['row']['isGUID'].lower()
                and row['isDefectReasonId'] == deps['row']['isDefectReasonId'])
        evidence = dict(reopened=row)
    elif service == REPAIR:
        cid = ident(body['container']['instanceId'])
        require(roots[0].get('ContainerId') == cid)
        row = await one(
            "SELECT TOP 2 d.isDefectHistoryDetailId,d.isGUID,d.isRepairNotes,a.isRepairActionId "
            "FROM isDefectHistory h JOIN isDefectHistoryDetail d ON d.DefectHistoryId=h.isDefectHistoryId "
            "JOIN isRepairActionHistDetails a ON a.isDefectHistoryDetailId=d.isDefectHistoryDetailId "
            f"WHERE h.HistoryMainlineId='{hid}' AND h.TxnId='{txn}' AND d.TxnId='{txn}' AND a.TxnId='{txn}' "
            f"AND d.ContainerId='{cid}'")
        require(row['isGUID'] == deps['row']['isGUID'] and row['isRepairNotes'] == line['isRepairNotes']
                and row['isRepairActionId'] == deps['action']
                and ident(row['isDefectHistoryDetailId']) != deps['old'])
        require(not await p.query_rows("SELECT TOP 1 isCurrentDefectsId FROM isCurrentDefects "
                                       f"WHERE isCurrentDefectsId='{ident(deps['defect'])}'"))
        evidence = dict(repair=row)
    else:
        row = await one(
            "SELECT TOP 2 h.isMaterialRequestStatusId,h.isMaterialQueueId,d.ProductId,d.isUOMId,"
            "d.QtyRequested,d.ReceivedQty FROM isMaterialRequestTxnHistory h "
            "JOIN isMaterialRequestTxnHistDetail d ON d.isMaterialRequestTxnHistoryId=h.isMaterialRequestTxnHistoryId "
            f"WHERE h.HistoryMainlineId='{hid}' AND h.TxnId='{txn}' AND d.TxnId='{txn}' "
            "AND COALESCE(d.CancelRequest,0)=0")
        status = ident(row['isMaterialRequestStatusId'])
        if service == REQUEST:
            target = await one("SELECT TOP 2 isMaterialRequestStatusDetaiId FROM isMaterialRequestStatusDetails "
                               f"WHERE isMaterialRequestStatusId='{status}'")
            key = target['isMaterialRequestStatusDetaiId']
        else:
            key = line['isMaterialRequestStatusDetailsID']
            require(status == deps['request_line']['isMaterialRequestStatusId'])
        current = await request_row(key)
        require(current['isMaterialRequestStatusId'] == status)
        for item in (row, current):
            require((item['isMaterialQueueId'],item['ProductId'],item['isUOMId'])
                    == (deps['queue'],deps['product'],deps['unit'])
                    and number(item['QtyRequested']) == number(line['qtyRequested'])
                    and number(item['ReceivedQty'] or 0) == number(line.get('receivedQty',0)))
        require(number(current['RemainingQty']) + number(current['ReceivedQty'] or 0) == number(line['qtyRequested']))
        evidence = dict(request_line_id=key, request_line=current, history=row)
    return dict(verified=True, header=roots, receipt_marker=snap['receipt_marker'],
                snapshot_digest=p.digest(snap), evidence=evidence)
