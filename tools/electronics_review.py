"""Restricted actions from the Designer review. Shared plan, recheck and receipt machinery."""
from uuid import UUID

from tools import production_reporting as p
from tools.electronics_extension import number, one, quoted, ref_id

DETACH = 'FeederContainer'
RELEASE = 'isAssignUnassignLocation'
START = 'isOrderStatusChange'
ADD = 'isDefect'
EDIT = 'isDefectUpdate'
DELETE = 'isDefectDelete'
CONVERT = 'ProductConversion'
CARRIER_CLEAR = 'isLoadUnloadCarrier'
UNLOAD_COMPONENT = 'ResourceComponentSetup'
DEFECT_ACTIONS = (ADD, EDIT, DELETE)
DETAILS = {
    ADD: 'isGUID isDefectReason isInspectNote isStatus',
    EDIT: 'isGUID isDefectReason isInspectNote isStatus isCurrentDefects isOldHistDetail',
    DELETE: 'isGUID isDefectReason isCurrentDefects isOldHistDetail',
    UNLOAD_COMPONENT: 'issueControl fromContainer',
}
LIMITS = {
    DETACH: '仅解除现有供料器绑定。resource.name 指定供料器，currentContainer 的名称及 ID 仅用于核对，不回传。',
    RELEASE: '仅释放已有位置并归还一个容量单位，确认原库位和位置。禁止混用库存移除、转移。',
    START: '仅将未完成且已分配的排程行 isSelectedOrder 按工厂模型转为 Started，禁止完工或清空顺序。',
    ADD: '单容器登记一条非致败电子缺陷。传唯一 GUID、原因名称、检查备注、状态 0，不触发原因邮件。',
    EDIT: 'isTransactionType=Update，只改一条开放缺陷的检查备注，绑定当前缺陷及旧历史，不解决或合并。',
    DELETE: '单容器删除一条开放的非致败电子缺陷，绑定当前缺陷及旧历史，禁止批量删除或删除已维修、关联组件缺陷。',
    CONVERT: '单独立无子容器仅按工单或产品已绑定转换计划转换产品，必须 skipMove=true，禁止换工艺路线或批量转换子容器。',
    CARRIER_CLEAR: '仅支持 isCarrierLoadType=4 清除空闲载具已绑定的工序和设备设置，禁止创建载具、装卸容器或覆盖槽位。',
    UNLOAD_COMPONENT: '仅单容器局部卸载（allowPartialSetup=true、isUnload=true、eS_ValidateOnly=false），限非供料器直挂 Bulk(1) 或 Serialized(2) 组件。',
}


def validate(service, body):
    from tools.electronics_transactions import exact
    from tools.electronics_operations import ident, require
    if service == START:
        ident(body['isSelectedOrder'])
        require(body['resourceStatusCode'] == {'name': 'Started'}, LIMITS[service])
        return [], []
    if service == CARRIER_CLEAR:
        exact(body['isCarrier'], 'name')
        require(type(body['isCarrierLoadType']) is int and body['isCarrierLoadType'] == 4, LIMITS[service])
        return [], []
    if service == UNLOAD_COMPONENT:
        exact(body['resource'], 'name')
        require(body['allowPartialSetup'] is True and body['isUnload'] is True
                and body['eS_ValidateOnly'] is False, LIMITS[service])
        lines = body['serviceDetails']
        require(isinstance(lines, list) and len(lines) == 1, LIMITS[service])
        line = lines[0]
        exact(line, DETAILS[service])
        require(type(line['issueControl']) is int and line['issueControl'] in (1, 2), LIMITS[service])
        ref = line['fromContainer']
        exact(ref, 'name instanceId')
        ident(ref['instanceId'])
        return [ref], []
    ref = body['currentContainer' if service == DETACH else 'container']
    exact(ref, 'name instanceId')
    ident(ref['instanceId'])
    if service == DETACH:
        exact(body['resource'], 'name')
    elif service == CONVERT:
        exact(body['productConversionPlan'], 'name')
        exact(body['toProduct'], 'name revision')
        require(body['skipMove'] is True, LIMITS[service])
    elif service in DEFECT_ACTIONS:
        lines = body['serviceDetails']
        require(isinstance(lines, list) and len(lines) == 1, LIMITS[service])
        line = lines[0]
        exact(line, DETAILS[service])
        exact(line['isDefectReason'], 'name')
        guid = UUID(line['isGUID'])
        require(guid.int and str(guid) == line['isGUID'].lower(), LIMITS[service])
        if service in (ADD, EDIT):
            require(type(line['isStatus']) is int and line['isStatus'] == 0
                    and len(line['isInspectNote']) <= 255, LIMITS[service])
        if service == EDIT:
            require(body['isTransactionType'] == 'Update', LIMITS[service])
        if service in (EDIT, DELETE):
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


async def preflight(service, body, participants, refs=None):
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
    if service == CARRIER_CLEAR:
        ref, row = await resolve(p.ReadContext(3), 'Carriers', body['isCarrier']['name'])
        require(ref['name'] == body['isCarrier']['name']
                and row.get('IsFrozen') is False and row.get('InstanceLocked') is False)
        carrier = ident(ref['instanceId'])
        state = await one(
            "SELECT TOP 2 r.ChangeCount,r.isResourceId,r.isSpecId,r.ProductionStatusId,ps.isTrackingContainerId "
            "FROM ResourceDef r JOIN ProductionStatus ps ON ps.ProductionStatusId=r.ProductionStatusId "
            f"WHERE r.ResourceId='{carrier}' AND r.IsFrozen=0 AND ps.isTrackingContainerId IS NOT NULL "
            "AND (r.isResourceId IS NOT NULL OR r.isSpecId IS NOT NULL) "
            "AND NOT EXISTS (SELECT 1 FROM Container ch WHERE ch.ParentContainerId=ps.isTrackingContainerId)")
        tracking = ident(state['isTrackingContainerId'])
        participants.update((carrier, tracking))
        return dict(carrier=carrier, tracking=tracking, before=state)
    if service == UNLOAD_COMPONENT:
        rid = ident(ref_id(refs or {}, 'resource', body['resource']))
        line, = body['serviceDetails']
        cid = ident(line['fromContainer']['instanceId'])
        res_row = await one(
            "SELECT TOP 2 r.ResourceId,r.CDOTypeId,r.ChangeCount,"
            "(SELECT COUNT_BIG(*) FROM A_ResourceComponents rc WHERE rc.ResourceId=r.ResourceId) AS ComponentCount "
            f"FROM ResourceDef r WHERE r.ResourceId='{rid}' AND r.IsFrozen=0 "
            "AND r.CDOTypeId NOT IN (7902,7964,4792322,4792323)")
        cont_row = await one(
            "SELECT TOP 2 ChangeCount,Qty,COALESCE(isCarrier,0) AS IsCarrier FROM Container "
            f"WHERE ContainerId='{cid}' AND COALESCE(isCarrier,0)=0 AND Qty>0")
        comp = await one(
            "SELECT TOP 2 ResourceComponentsId,ChangeCount,IssueControl,FromFeederId,ResourceSlotId "
            f"FROM A_ResourceComponents WHERE ResourceId='{rid}' AND FromContainerId='{cid}' "
            "AND IsFrozen=0 AND FromFeederId IS NULL")
        require(number(comp['IssueControl']) == line['issueControl'], LIMITS[service])
        comp_id = ident(comp['ResourceComponentsId'])
        participants.add(comp_id)
        return dict(resource=rid, cid=cid, component=comp_id,
                    resource_before=res_row, container_before=cont_row, component_before=comp)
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
    if service == CONVERT:
        ctx = p.ReadContext(4)
        plan_ref, plan_row = await resolve(ctx, 'ProductConversionPlans', body['productConversionPlan']['name'])
        require(plan_ref['name'] == body['productConversionPlan']['name']
                and plan_row.get('IsFrozen') is False and plan_row.get('InstanceLocked') is False)
        plan_id = ident(plan_ref['instanceId'])
        prod_ref, prod_row = await resolve(ctx, 'Products', body['toProduct']['name'], body['toProduct']['revision'])
        require(prod_ref['name'] == body['toProduct']['name']
                and prod_ref.get('revision') == body['toProduct']['revision']
                and prod_row.get('IsFrozen') is False and prod_row.get('InstanceLocked') is False)
        to_pid = ident(prod_ref['instanceId'])
        before = await one(
            "SELECT TOP 2 c.ChangeCount,c.ProductId,c.Qty,c.MfgOrderId,cs.CurrentStatusId,cs.SpecId,cs.WorkflowStepId,"
            "p.ProductConversionPlanId AS ProductPlanId,m.ProductConversionPlanId AS OrderPlanId,sp.ProductConversionRequirement "
            "FROM Container c JOIN CurrentStatus cs ON cs.CurrentStatusId=c.CurrentStatusId "
            "JOIN Product p ON p.ProductId=c.ProductId JOIN Spec sp ON sp.SpecId=cs.SpecId "
            "LEFT JOIN MfgOrder m ON m.MfgOrderId=c.MfgOrderId "
            f"WHERE c.ContainerId='{cid}' AND c.ParentContainerId IS NULL AND c.IssuedToContainerId IS NULL "
            "AND NOT EXISTS (SELECT 1 FROM Container ch WHERE ch.ParentContainerId=c.ContainerId)")
        effective = before.get('OrderPlanId') or before.get('ProductPlanId')
        from_pid = ident(before['ProductId'])
        spec_id = ident(before['SpecId'])
        require(effective == plan_id and from_pid != to_pid, LIMITS[service])
        detail = await one(
            "SELECT TOP 2 pl.ChangeCount AS PlanVersion,d.ProductConversionPlanDetailsId,d.ChangeCount,"
            "d.FromProductId,d.FromSpecId,d.ToProductId "
            "FROM A_ProductConversionPlan pl JOIN A_ProductConversionPlanDetails d "
            "ON d.ProductConversionPlanId=pl.ProductConversionPlanId "
            f"WHERE pl.ProductConversionPlanId='{plan_id}' AND pl.IsFrozen=0 AND d.IsFrozen=0 "
            f"AND d.FromProductId='{from_pid}' AND d.ToProductId='{to_pid}' AND d.ToProductForChildId IS NULL "
            f"AND (d.FromSpecId='{spec_id}' OR d.FromSpecId IS NULL)")
        require(detail.get('FromSpecId') == spec_id
                or (not detail.get('FromSpecId')
                    and p.sql_boolean(before.get('ProductConversionRequirement'), 'ProductConversionRequirement')),
                LIMITS[service])
        detail_id = ident(detail['ProductConversionPlanDetailsId'])
        participants.update((plan_id, to_pid, detail_id))
        return dict(cid=cid, plan=plan_id, to_product=to_pid, before=before, detail=detail)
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
    # Limit updates and deletes to simple standalone defects. No panel, repair, or component changes.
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
                and number(current['isStatus']) == 0
                and (service == DELETE or current.get('isInspectNote') != line['isInspectNote'])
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
    elif service == CARRIER_CLEAR:
        wire['isCarrier']['instanceId'] = deps['carrier']
    elif service == UNLOAD_COMPONENT:
        wire['resource']['instanceId'] = deps['resource']
    elif service == CONVERT:
        wire['productConversionPlan']['instanceId'] = deps['plan']
        wire['toProduct']['instanceId'] = deps['to_product']
    elif service in DEFECT_ACTIONS:
        line, = wire['serviceDetails']
        line['isDefectReason']['instanceId'] = deps['reason']['isDefectReasonId']
        if service in (EDIT, DELETE):
            wire['isCurrentDefectsToDelete'] = [line['isCurrentDefects']]
            wire['isOldDefectHistoryDetail'] = [line['isOldHistDetail']]
            if service == EDIT:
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
    if service == CARRIER_CLEAR:
        require(root.get('ContainerId') == deps['tracking'])
        row = await one("SELECT TOP 2 isCarrierId,isCarrierLoadType FROM isLoadUnloadCarrierHistory "
                        f"WHERE ParentId='{hid}' AND TxnId='{txn}'")
        require(row['isCarrierId'] == deps['carrier'] and number(row['isCarrierLoadType']) == 4)
        require(not await p.query_rows(
            f"SELECT TOP 1 isLoadUnloadCarrierHistoryDtId FROM isLoadUnloadCarrierHistoryDtl WHERE TxnId='{txn}'"))
        after = await one("SELECT TOP 2 ChangeCount,isResourceId,isSpecId,ProductionStatusId "
                          f"FROM ResourceDef WHERE ResourceId='{deps['carrier']}'")
        before = deps['before']
        require(not after.get('isResourceId') and not after.get('isSpecId')
                and after['ProductionStatusId'] == before['ProductionStatusId']
                and number(after['ChangeCount']) > number(before['ChangeCount']))
        return dict(history=row, carrier=after)
    if service == UNLOAD_COMPONENT:
        require(root.get('ResourceId') == deps['resource'])
        line, = body['serviceDetails']
        row = await one(
            "SELECT TOP 2 h.IsUnload,d.FromContainerId,d.IssueControl "
            "FROM A_ResourceComponentSetupHist h JOIN A_ResourceComponentSetupHistD d "
            "ON d.ResourceComponentSetupHistId=h.ResourceComponentSetupHistId "
            f"WHERE h.HistoryMainlineId='{hid}' AND h.TxnId='{txn}' AND d.TxnId='{txn}'")
        require(p.sql_boolean(row['IsUnload'], 'IsUnload') is True
                and row['FromContainerId'] == deps['cid']
                and number(row['IssueControl']) == line['issueControl'])
        require(not await p.query_rows(
            "SELECT TOP 1 ResourceComponentsId FROM A_ResourceComponents "
            f"WHERE ResourceComponentsId='{deps['component']}'"))
        count_row = await one("SELECT COUNT_BIG(*) AS ComponentCount FROM A_ResourceComponents "
                              f"WHERE ResourceId='{deps['resource']}'")
        require(p.sql_number(count_row['ComponentCount'], 'ComponentCount', integer=True)
                == p.sql_number(deps['resource_before']['ComponentCount'], 'ComponentCount', integer=True) - 1)
        return dict(history=row, remaining_components=count_row['ComponentCount'])
    cid = ident(deps['cid'])
    if service == DETACH:
        from tools.electronics_inventory import state
        require(root.get('ResourceId') == deps['fid'] and root.get('ContainerId') in (None, '', cid))
        row = await one("SELECT OldContainerId,NewContainerId FROM A_ContainerFeederHistory" + where)
        require(row['OldContainerId'] == cid and not row['NewContainerId'])
        return dict(history=row, free=await state('ContainerFeeder', cid, {'newFeeder':deps['fid']}))
    require(root.get('ContainerId') == cid)
    if service == CONVERT:
        before = deps['before']
        row = await one(
            "SELECT TOP 2 ProductConversionPlanId,FromProductId,ToProductId,ToProductForChildId,"
            "FromWorkflowId,ToWorkflowId FROM A_ProductConversionHistory" + where)
        require(row['ProductConversionPlanId'] == deps['plan']
                and row['FromProductId'] == before['ProductId']
                and row['ToProductId'] == deps['to_product']
                and not row.get('ToProductForChildId'))
        require(not await p.query_rows(
            f"SELECT TOP 1 HistoryMainlineId FROM HistoryMainline WHERE TxnId='{txn}' AND TxnServiceName='MoveNonStd'"))
        after = await one(
            "SELECT TOP 2 c.ChangeCount,c.ProductId,c.Qty,c.MfgOrderId,cs.CurrentStatusId,cs.SpecId,cs.WorkflowStepId "
            "FROM Container c JOIN CurrentStatus cs ON cs.CurrentStatusId=c.CurrentStatusId "
            f"WHERE c.ContainerId='{cid}'")
        require(after['ProductId'] == deps['to_product']
                and number(after['ChangeCount']) > number(before['ChangeCount'])
                and number(after['Qty']) == number(before['Qty'])
                and all(after.get(k) == before.get(k) for k in ('MfgOrderId','CurrentStatusId','SpecId','WorkflowStepId')))
        return dict(history=row, container=after)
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
    if service == DELETE:
        row = await one(
            "SELECT TOP 2 d.isDefectHistoryDetailId,d.isGUID,d.isDefectReasonId,o.isDefectHistoryDetailId AS OldDetailId "
            "FROM isDefectHistory h JOIN isDefectHistoryDetail d ON d.DefectHistoryId=h.isDefectHistoryId "
            "JOIN isDefectOldValue o ON o.ParentId=d.isDefectHistoryDetailId "
            f"WHERE h.HistoryMainlineId='{hid}' AND h.TxnId='{txn}' AND d.TxnId='{txn}' AND d.ContainerId='{cid}'")
        require(ident(row['isDefectHistoryDetailId']) != line['isOldHistDetail']['instanceId']
                and row['OldDetailId'] == line['isOldHistDetail']['instanceId']
                and row['isGUID'].lower() == line['isGUID'].lower()
                and row['isDefectReasonId'] == deps['reason']['isDefectReasonId'])
        require(not await p.query_rows(
            "SELECT TOP 1 isCurrentDefectsId FROM isCurrentDefects "
            f"WHERE isCurrentDefectsId='{ident(line['isCurrentDefects']['instanceId'])}'"))
        return dict(deleted_defect=row)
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
