"""Restricted actions from the Designer review. Shared plan, recheck and receipt machinery."""
from uuid import UUID

from tools import production_reporting as p
from tools.electronics_extension import number, one, quoted

DETACH = 'FeederContainer'
RELEASE = 'isAssignUnassignLocation'
START = 'isOrderStatusChange'
ADD = 'isDefect'
EDIT = 'isDefectUpdate'
DETAILS = {
    ADD: 'isGUID isDefectReason isInspectNote isStatus',
    EDIT: 'isGUID isDefectReason isInspectNote isStatus isCurrentDefects isOldHistDetail',
}
LIMITS = {
    DETACH: '仅解除现有供料器绑定。resource.name 指定供料器，currentContainer 的名称及 ID 仅用于核对，不回传。',
    RELEASE: '仅释放已有位置并归还一个容量单位，确认原库位和位置。禁止混用库存移除、转移。',
    START: '仅将未完成且已分配的排程行 isSelectedOrder 按工厂模型转为 Started，禁止完工或清空顺序。',
    ADD: '单容器登记一条非致败电子缺陷。传唯一 GUID、原因名称、检查备注、状态 0，不触发原因邮件。',
    EDIT: 'isTransactionType=Update，只改一条开放缺陷的检查备注，绑定当前缺陷及旧历史，不解决或合并。',
}


def validate(service, body):
    from tools.electronics_transactions import exact
    from tools.electronics_operations import ident, require
    if service == START:
        ident(body['isSelectedOrder'])
        require(body['resourceStatusCode'] == {'name': 'Started'}, LIMITS[service])
        return [], []
    ref = body['currentContainer' if service == DETACH else 'container']
    exact(ref, 'name instanceId')
    ident(ref['instanceId'])
    if service == DETACH:
        exact(body['resource'], 'name')
    if service in DETAILS:
        line, = body['serviceDetails']
        exact(line, DETAILS[service])
        exact(line['isDefectReason'], 'name')
        guid = UUID(line['isGUID'])
        require(guid.int and str(guid) == line['isGUID'].lower()
                and type(line['isStatus']) is int and line['isStatus'] == 0
                and len(line['isInspectNote']) <= 255, LIMITS[service])
        if service == EDIT:
            require(body['isTransactionType'] == 'Update', LIMITS[service])
            for key in ('isCurrentDefects', 'isOldHistDetail'):
                exact(line[key], 'instanceId')
                ident(line[key]['instanceId'])
    return [ref], []


async def location(cid, detail=None):
    from tools.electronics_operations import ident
    join = "d.isInventoryDetailsId=c.isInventoryDetailsId AND d.isInventoryLocationId=c.isInventoryLocationId"
    if detail:
        join = f"d.isInventoryDetailsId='{ident(detail)}' AND c.isInventoryLocationId IS NULL AND c.isInventoryDetailsId IS NULL"
    return await one(
        "SELECT TOP 2 c.ChangeCount AS ContainerVersion,d.ChangeCount,d.isLocationCapacity,d.isLocationName,"
        "d.isInventoryDetailsId,d.isInventoryLocationId,l.isInventoryLocationName "
        "FROM Container c JOIN isInventoryDetails d ON " + join +
        " JOIN isInventoryLocation l ON l.isInventoryLocationId=d.isInventoryLocationId "
        f"WHERE c.ContainerId='{ident(cid)}' AND d.IsFrozen=0 AND l.IsFrozen=0 AND d.isContainerId IS NULL "
        "AND d.isLocationCapacity>=0 AND d.isLocationName IS NOT NULL")


async def preflight(service, body, participants):
    from tools.electronics_operations import ident, require, schedule
    from tools.shopfloor_relocation import resolve
    if service == START:
        key = ident(body['isSelectedOrder'])
        row = await schedule(key)
        old, order = ident(row['StatusId']), ident(row['MfgOrderId'])
        transition = await one(
            "SELECT TOP 2 f.FactoryId,f.ChangeCount AS FactoryVersion,m.ResourceStatusModelId,"
            "m.ChangeCount AS ModelVersion,d.StatusModelDetailId,d.ChangeCount,d.ToStatusId,"
            "t.ChangeCount AS TargetVersion,s.ResourceStatusCodeName AS OldStatus "
            "FROM MfgOrder o JOIN Factory f ON o.ReportingFactoryId=f.FactoryId "
            "JOIN ResourceStatusModel m ON m.ResourceStatusModelId=f.isJobScheduleStatusModelId "
            "JOIN A_StatusModelDetail d ON d.ResourceStatusModelId=m.ResourceStatusModelId "
            "JOIN ResourceStatusCode t ON t.ResourceStatusCodeId=d.ToStatusId "
            "JOIN ResourceStatusCode s ON s.ResourceStatusCodeId=d.StatusId "
            f"WHERE o.MfgOrderId='{order}' AND d.StatusId='{old}' AND d.ToStatusId<>d.StatusId "
            "AND t.ResourceStatusCodeName='Started' AND t.isOrder=1 AND t.IsFrozen=0 AND s.IsFrozen=0 "
            "AND m.IsFrozen=0 AND f.IsFrozen=0 AND d.IsFrozen=0")
        require(transition['OldStatus'] not in ('Finished','Started') and ident(transition['ToStatusId']))
        participants.update((key, ident(row['LineAssignmentId']), ident(row['isPreactorScheduleId']),
                             p.digest(['order', order.casefold()])[:16]))
        return dict(row=row, transition=transition)
    if service == DETACH:
        from tools.electronics_inventory import state
        cid = ident(body['currentContainer']['instanceId'])
        ref, row = await resolve(p.ReadContext(3), 'Feeders', body['resource']['name'])
        require(ref['name'] == body['resource']['name'] and row.get('IsFrozen') is False and row.get('InstanceLocked') is False)
        fid = ident(ref['instanceId'])
        participants.add(fid)
        # Inverse of the existing ContainerFeeder association. Verify both sides.
        bound = await state('ContainerFeeder', cid, {'newFeeder':fid}, after=True)
        return dict(cid=cid, fid=fid, bound=bound, expected=body['currentContainer'])
    cid = ident(body['container']['instanceId'])
    if service == RELEASE:
        row = await location(cid)
        participants.update((ident(row['isInventoryDetailsId']), ident(row['isInventoryLocationId'])))
        return dict(cid=cid, row=row)
    line, = body['serviceDetails']
    reason = await one(
        "SELECT TOP 2 r.isDefectReasonId,r.isDefectReasonName,r.ChangeCount,r.isSeverityId,s.ChangeCount AS SeverityVersion "
        "FROM isDefectReason r JOIN isDefectSeverity s ON r.isSeverityId=s.isDefectSeverityId "
        f"WHERE r.isDefectReasonName={quoted(line['isDefectReason']['name'])} AND r.InstanceLocked=0 "
        "AND r.IsFrozen=0 AND s.IsFrozen=0 AND s.isContainerFail=0 AND r.isEMailDistributionId IS NULL "
        "AND r.isEMailMessageId IS NULL")
    require(reason['isDefectReasonName'] == line['isDefectReason']['name'])
    rid = ident(reason['isDefectReasonId'])
    guid = quoted(line['isGUID'])
    participants.add(p.digest(['defect', line['isGUID'].lower()])[:16])
    # Limit updates to simple standalone defects. No panel, repair, or component changes.
    active = await p.query_rows(
        "SELECT TOP 2 d.ContainerId,d.isCurrentDefectsId,d.ChangeCount,d.isDefectHistoryDetailId,d.isGUID,d.isInspectNote,"
        "d.isDefectReasonId,d.isStatus,d.isRepairDate,d.isRefDes,d.ES_IssueActualsHistoryId "
        f"FROM isCurrentDefects d WHERE d.ContainerId='{cid}' OR d.isGUID={guid}")
    host = await one("SELECT TOP 2 ChangeCount FROM Container "
                     f"WHERE ContainerId='{cid}' AND ParentContainerId IS NULL AND IssuedToContainerId IS NULL")
    if service == ADD:
        require(not active and not await p.query_rows(
            f"SELECT TOP 1 isGUID FROM isDefectHistoryDetail WHERE isGUID={guid}"), LIMITS[service])
    else:
        current, = active
        key = ident(line['isCurrentDefects']['instanceId'])
        old = ident(line['isOldHistDetail']['instanceId'])
        require(current['ContainerId'] == cid and current['isCurrentDefectsId'] == key and current['isDefectHistoryDetailId'] == old
                and current['isGUID'].lower() == line['isGUID'].lower() and current['isDefectReasonId'] == rid
                and number(current['isStatus']) == 0 and current.get('isInspectNote') != line['isInspectNote']
                and not any(current.get(k) for k in ('isRepairDate','isRefDes','ES_IssueActualsHistoryId')), LIMITS[service])
        await one("SELECT TOP 2 isDefectHistoryDetailId FROM isDefectHistoryDetail "
                  f"WHERE isDefectHistoryDetailId='{old}' AND ContainerId='{cid}' AND isGUID={guid} "
                  f"AND isDefectReasonId='{rid}' AND isStatus=0")
        participants.update((key, old))
    return dict(cid=cid, reason=reason, active=active, host=host)


def bind(service, wire, deps):
    if service == DETACH:
        wire.pop('currentContainer')
        wire['resource']['instanceId'] = deps['fid']
    elif service == START:
        wire['resourceStatusCode']['instanceId'] = deps['transition']['ToStatusId']
    elif service in DETAILS:
        line, = wire['serviceDetails']
        line['isDefectReason']['instanceId'] = deps['reason']['isDefectReasonId']
        if service == EDIT:
            wire['isCurrentDefectsToDelete'] = [line['isCurrentDefects']]
            wire['isOldDefectHistoryDetail'] = [line['isOldHistDetail']]
            line['isNewDefectReason'] = line['isDefectReason']
    return wire


async def receipt(service, body, deps, root, txn, hid):
    from tools.electronics_operations import ident, require, schedule
    where = f" WHERE HistoryMainlineId='{hid}' AND TxnId='{txn}'"
    if service == START:
        before = deps['row']
        row = await schedule(body['isSelectedOrder'])
        require(row['StatusId'] == deps['transition']['ToStatusId'] and number(row['ChangeCount']) > number(before['ChangeCount'])
                and all(row.get(k) == before.get(k) for k in ('isPreactorScheduleId','MfgOrderId','LineAssignmentId','Sequence','Comments')))
        return dict(scheduled_row=row)
    cid = ident(deps['cid'])
    if service == DETACH:
        from tools.electronics_inventory import state
        require(root.get('ResourceId') == deps['fid'] and root.get('ContainerId') in (None, '', cid))
        row = await one("SELECT OldContainerId,NewContainerId FROM A_ContainerFeederHistory" + where)
        require(row['OldContainerId'] == cid and not row['NewContainerId'])
        return dict(history=row, free=await state('ContainerFeeder', cid, {'newFeeder':deps['fid']}))
    require(root.get('ContainerId') == cid)
    if service == RELEASE:
        row = await one("SELECT isAssignment,isContainerName FROM isInventoryLocationHistory" + where)
        before = deps['row']
        after = await location(cid, before['isInventoryDetailsId'])
        require(row['isAssignment'] == 'LocationUnassigned' and row['isContainerName'] == body['container']['name']
                and all(after[k] == before[k] for k in ('isLocationName','isInventoryLocationId','isInventoryDetailsId'))
                and number(after['isLocationCapacity']) == number(before['isLocationCapacity']) + 1
                and number(after['ChangeCount']) > number(before['ChangeCount']))
        return dict(history=row, released=after)
    line, = body['serviceDetails']
    row = await one(
        "SELECT TOP 2 d.isDefectHistoryDetailId,d.isGUID,d.isDefectReasonId,c.isCurrentDefectsId,d.isInspectNote "
        "FROM isDefectHistory h JOIN isDefectHistoryDetail d ON d.DefectHistoryId=h.isDefectHistoryId "
        "JOIN isCurrentDefects c ON c.isDefectHistoryDetailId=d.isDefectHistoryDetailId "
        "AND c.isGUID=d.isGUID AND c.ContainerId=d.ContainerId AND c.isDefectReasonId=d.isDefectReasonId "
        f"WHERE h.HistoryMainlineId='{hid}' AND h.TxnId='{txn}' AND d.TxnId='{txn}' "
        f"AND d.ContainerId='{cid}' AND d.isStatus=0 AND c.isStatus=0 AND c.isInspectNote=d.isInspectNote")
    require(ident(row['isCurrentDefectsId']) and ident(row['isDefectHistoryDetailId'])
            and row['isGUID'].lower() == line['isGUID'].lower() and row['isInspectNote'] == line['isInspectNote']
            and row['isDefectReasonId'] == deps['reason']['isDefectReasonId'])
    if service == EDIT:
        require(row['isDefectHistoryDetailId'] != line['isOldHistDetail']['instanceId'])
    current = await one(f"SELECT TOP 2 isCurrentDefectsId FROM isCurrentDefects WHERE ContainerId='{cid}'")
    require(current['isCurrentDefectsId'] == row['isCurrentDefectsId'])
    return dict(defect=row)
