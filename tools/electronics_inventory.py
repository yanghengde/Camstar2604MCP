"""Single-container electronics inventory actions, sharing the production plan lifecycle."""
from core.electronics_services import INVENTORY_FIELDS as FIELDS
from tools import production_reporting as p

REFERENCES = {'newFeeder':'Feeders', 'isInventoryLocation':'isInventoryLocations',
              'isToInventoryLocation':'isInventoryLocations', 'isMaterialQueue':'isMaterialQueues'}
QUEUE = {'isLoadMaterialQueue', 'isUnloadMaterialQueue'}


def validate(service, body):
    from tools.electronics_transactions import exact
    exact(body, FIELDS[service])
    ref = body['container' if service == 'ContainerFeeder' else 'isContainer']
    exact(ref, 'name instanceId')
    p.identifier(ref['instanceId'])
    for field in REFERENCES.keys() & body.keys():
        exact(body[field], 'name')
    return [ref], []


def check(ok):
    if not ok:
        raise ValueError('库存、队列或供料器状态与目标不符，不能确认本次操作。')


async def one(sql):
    rows = await p.query_rows(sql)
    check(len(rows) == 1)
    return rows[0]


async def state(service, cid, targets, *, after=False):
    cid = p.identifier(cid)
    ids = {k:p.identifier(v) for k,v in targets.items()}
    if service == 'ContainerFeeder':
        # Both ends must be free. Never replace a feeder or displace a different container.
        fid = ids['newFeeder']
        row = await one(
            "SELECT COALESCE(c.FeederId,'-') AS BoundFeeder,COALESCE(r.FeederContainerId,'-') AS BoundContainer,"
            "c.ChangeCount AS ContainerVersion,r.ChangeCount AS FeederVersion,"
            "(SELECT COUNT(*) FROM Container WHERE FeederId=r.ResourceId) AS Links "
            f"FROM Container c CROSS JOIN ResourceDef r WHERE c.ContainerId='{cid}' AND r.ResourceId='{fid}'")
        check(row['BoundFeeder'] == (fid if after else '-') and row['BoundContainer'] == (cid if after else '-')
              and p.sql_number(row['Links'],'绑定数',integer=True) == int(after))
        return row

    if service in QUEUE:
        qid = ids['isMaterialQueue']
        row = await one("SELECT ChangeCount,isActive,isIsKit FROM isMaterialQueue "
                        f"WHERE isMaterialQueueId='{qid}'")
        check(p.sql_boolean(row['isActive'],'队列启用') and not p.sql_boolean(row['isIsKit'],'套件'))
        entries = await p.query_rows(
            "SELECT TOP 2 isMaterialQueueId,isMaterialQueueDetailsId,ChangeCount,isConsumedQty,IsFrozen "
            f"FROM isMaterialQueueDetails WHERE isContainerId='{cid}'")
        if (service == 'isUnloadMaterialQueue') != after:
            check(len(entries) == 1 and entries[0]['isMaterialQueueId'] == qid
                  and not p.sql_boolean(entries[0]['IsFrozen'],'明细冻结')
                  and p.sql_number(entries[0]['isConsumedQty'],'已消耗量') == 0)
            p.identifier(entries[0]['isMaterialQueueDetailsId'])
        else:
            check(not entries)
        return dict(queue=row, entries=entries)

    location = ids.get('isToInventoryLocation') if after else ids['isInventoryLocation']
    row = await one(
        "SELECT COALESCE(isInventoryLocationId,'-') AS LocationId,COALESCE(isInventoryDetailsId,'-') AS DetailId,"
        f"ChangeCount FROM Container WHERE ContainerId='{cid}'")
    entries = await p.query_rows(
        "SELECT TOP 2 isInventoryLocationId,isInventoryDetailsId,ChangeCount,IsFrozen "
        f"FROM isInventoryDetails WHERE isContainerId='{cid}'")
    if location:
        check(row['LocationId'] == location and len(entries) == 1
              and entries[0]['isInventoryLocationId'] == location
              and entries[0]['isInventoryDetailsId'] == p.identifier(row['DetailId'])
              and not p.sql_boolean(entries[0]['IsFrozen'],'库存冻结'))
    else:
        check(row['LocationId'] == row['DetailId'] == '-' and not entries)
    return dict(container=row, entries=entries)


async def preflight(service, body, participants):
    from tools.shopfloor_relocation import resolve
    ctx = p.ReadContext(6)
    targets = {}
    for field in sorted(REFERENCES.keys() & body.keys()):
        name = body[field]['name']
        ref, row = await resolve(ctx, REFERENCES[field], name)
        check(ref['name'] == name and row.get('IsFrozen') is False and row.get('InstanceLocked') is False)
        targets[field] = p.identifier(ref['instanceId'])
    check(len({v.lower() for v in targets.values()}) == len(targets))
    cid = body['container' if service == 'ContainerFeeder' else 'isContainer']['instanceId']
    participants.update(targets.values())
    return dict(targets=targets, before=await state(service, cid, targets))


async def receipt(snap, roots):
    check(len(roots) == 1)
    service = snap['service']
    cid, = snap['states']
    cid = p.identifier(cid)
    targets = snap['dependencies']['targets']
    hid = p.identifier(roots[0]['HistoryMainlineId'])
    txn = p.identifier(roots[0]['TxnId'])
    where = f" WHERE HistoryMainlineId='{hid}' AND TxnId='{txn}'"
    if service == 'ContainerFeeder':
        row = await one("SELECT NewFeederId,OldFeederId FROM A_ContainerFeederHistory"+where)
        check(row['NewFeederId'] == targets['newFeeder'] and not row.get('OldFeederId'))
    elif service in QUEUE:
        row = await one("SELECT isMaterialQueueId FROM isManageMaterialQueueHistory"+where)
        check(row['isMaterialQueueId'] == targets['isMaterialQueue'])
    else:
        row = await one("SELECT isInventoryLocationId,isToInventoryLocationId FROM isManageInventoryHistory"+where)
        check(row['isInventoryLocationId'] == targets['isInventoryLocation']
              and (row.get('isToInventoryLocationId') or None) == targets.get('isToInventoryLocation'))
    after = await state(service, cid, targets, after=True)
    return dict(verified=True, header=roots, receipt_marker=snap['receipt_marker'], snapshot_digest=p.digest(snap),
                detail=row, after=after, note='已核实唯一主事务、目标历史和容器关联，不证明数量或成本变化。')
