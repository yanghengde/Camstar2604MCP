"""Restricted ES-04 request profiles and evidence for single-use production plans."""
from decimal import Decimal

from tools import production_reporting as p

DETAILS = {
    'ES_MaterialRequestAcknowledge': 'isMaterialRequestStatusDetailsID product qtyRequested receivedQty',
    'ES_ComponentReplace': 'issueActualHistory product referenceDesignator removalDetail',
    'ES_DefectNoFaultFound': 'isCurrentDefects isOldHistDetail reasonCode',
    'ES_MultiBoardToTestIdTxn': 'container eS_TestId executeMove',
    'ES_MultiContainerChangeQty': 'container reasonCode changeQtyType qtyMultiplier qty',
}
LIMITS = {
    'ES_MaterialRequestAcknowledge': '单行首次收料，核对资源、产品、原申请量、剩余量，拒绝重复确认。',
    'ES_ComponentReplace': '单条旧料历史、原产品和位号。removalDetail 传 qtyRemoved、replaceQtyIssued、removalReason，仅等量替换。',
    'ES_ParentChildIssue': '单板位单来源。eS_ChildIssues 行传 eS_PCBNumber，eS_ParentIssueActualDetails 行传 fromContainer、product、qtyIssued。禁止联动过站。',
    'ES_VerifyPanelPCB': '传拼板容器及非重复板位，两项移动标志均为 false。按交易确认。',
    'ES_DefectNoFaultFound': '单条当前缺陷，指定当前缺陷及原历史的 instanceId 和原因名称。',
    'ES_BulkStart': '序列号逐个唯一，每个一件，数量等于序列号数。固定产品、工作流版本。',
    'ES_AddressAssign': '仅 MAC 地址池，禁止忽略已分配地址。',
    'ES_MultiContainerChangeQty': '仅单单位部分损失，类型 2、乘数 -1、正数量，不关闭父容器。',
    'ES_MultiBoardToTestIdTxn': '逐板指定测试 ID，executeMove=false。',
    'ES_ConfirmInstructionTxn': '固定产品版本、明确指令 ID、同一工序，签名由现场规则控制。',
    'ES_Moves': '普通批量过站，eS_PerformMove=true。',
}


def unique(values):
    if not values or len(values) > 50 or len(set(values)) != len(values):
        raise ValueError('一次须指定 1 至 50 个互不重复的目标。')


def validate(service, body):
    from tools.electronics_transactions import exact, positive
    containers = list(body.get('containers', []))
    names = []
    for k in ('container', 'eS_PanelContainer'):
        if k in body:
            containers.append(body[k])
    details = body.get('serviceDetails', [])
    if service in DETAILS:
        if not details or len(details) > 50:
            raise ValueError('须提供 1 至 50 行明细。')
        for row in details:
            exact(row, DETAILS[service])
            if 'container' in row:
                containers.append(row['container'])
        if 'container' not in details[0] and len(details) != 1:
            raise ValueError('此交易一次只接受一条来源记录。')
    if service == 'ES_MaterialRequestAcknowledge':
        line = details[0]
        p.identifier(line['isMaterialRequestStatusDetailsID'])
        positive(line['receivedQty'])
        positive(line['qtyRequested'])
        if line['receivedQty'] > line['qtyRequested']:
            raise ValueError('收料量不能超过申请量。')
    elif service == 'ES_VerifyPanelPCB':
        unique(body['eS_PCBNumbers'])
        if min(body['eS_PCBNumbers']) < 0 or body['eS_PerformMove'] is not False or body['eS_PerformMoveIn'] is not False:
            raise ValueError('板位须非负且禁止联动移动。')
    elif service == 'ES_ComponentReplace':
        line = details[0]
        exact(line['issueActualHistory'], 'instanceId')
        p.identifier(line['issueActualHistory']['instanceId'])
        change = line['removalDetail']
        exact(change, 'qtyRemoved replaceQtyIssued removalReason')
        exact(change['removalReason'], 'name')
        positive(change['qtyRemoved'])
        if change['replaceQtyIssued'] != change['qtyRemoved'] or line['product'] == body['eS_Product']:
            raise ValueError('仅支持不同产品的一对一等量替换。')
    elif service == 'ES_ParentChildIssue':
        if len(body['eS_ChildIssues']) != 1 or len(body['eS_ParentIssueActualDetails']) != 1 or body['eS_PerformMove'] is not False:
            raise ValueError('仅支持单板位、单来源且不移动。')
        child = body['eS_ChildIssues'][0]
        exact(child, 'eS_PCBNumber')
        if child['eS_PCBNumber'] < 0:
            raise ValueError('无效板位。')
        issue = body['eS_ParentIssueActualDetails'][0]
        exact(issue, 'fromContainer product qtyIssued')
        positive(issue['qtyIssued'])
        containers.append(issue['fromContainer'])
    elif service == 'ES_DefectNoFaultFound':
        for key in ('isCurrentDefects', 'isOldHistDetail'):
            exact(details[0][key], 'instanceId')
            p.identifier(details[0][key]['instanceId'])
        exact(details[0]['reasonCode'], 'name')
    elif service == 'ES_BulkStart':
        names = body['eS_SerialNumbers']
        unique([n.casefold() for n in names])
        if any(not n.strip() or n != n.strip() for n in names) or len(names) != body['qty']:
            raise ValueError('开工数量和序列号清单不一致。')
    elif service == 'ES_MultiBoardToTestIdTxn':
        if any(row['executeMove'] is not False for row in details):
            raise ValueError('测试绑定禁止同时过站。')
    elif service == 'ES_AddressAssign':
        positive(body['eS_MACAddressQty'])
        if body['ignoreAlreadyAssigned'] is not False:
            raise ValueError('不得忽略已分配地址。')
    elif service == 'ES_MultiContainerChangeQty':
        for row in details:
            exact(row['reasonCode'], 'name')
            positive(row['qty'])
            if row['changeQtyType'] != 2 or row['qtyMultiplier'] != -1 or body['eS_CloseParent'] is not False:
                raise ValueError('只允许部分损失，不联动关闭父容器。')
    elif service == 'ES_Moves' and body['eS_PerformMove'] is not True:
        raise ValueError('请明确执行过站。')
    for ref in containers:
        exact(ref, 'name instanceId')
        p.identifier(ref['instanceId'])
    if service not in ('ES_MaterialRequestAcknowledge', 'ES_BulkStart'):
        unique([ref['instanceId'].lower() for ref in containers])
        unique([ref['name'].casefold() for ref in containers])
    return containers, names


def number(value):
    p.sql_number(value, '交易数量')
    return Decimal(str(value))


def quoted(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 256 or '\x00' in value:
        raise ValueError('无效业务标识。')
    return "N'" + value.replace("'", "''") + "'"


async def one(sql):
    rows = await p.query_rows(sql)
    if len(rows) != 1:
        raise ValueError('来源记录不存在或不唯一。')
    return rows[0]


def ref_id(refs, field, value):
    return p.identifier(refs[field + ':' + p.digest(value)]['instanceId'])


async def request_line(line):
    key = p.identifier(line['isMaterialRequestStatusDetailsID'])
    return await one(
        'SELECT TOP 2 d.ChangeCount,d.ProductId,d.QtyRequested,d.ReceivedQty,d.RemainingQty,d.isUOMId,'
        'd.isMaterialRequestStatusId,h.ResourceId FROM isMaterialRequestStatusDetails d '
        'JOIN isMaterialRequestStatus h ON h.isMaterialRequestStatusId=d.isMaterialRequestStatusId '
        f"WHERE d.isMaterialRequestStatusDetaiId='{key}' AND COALESCE(d.CancelRequest,0)=0 "
        'AND COALESCE(d.IsFrozen,0)=0 AND COALESCE(h.IsFrozen,0)=0')


async def preflight(service, body, refs, states, participants):
    """Include dependencies in the plan digest, then re-read them under execution locks."""
    data = {}
    line = body.get('serviceDetails', [None])[0]
    cid = p.identifier(body['container']['instanceId']) if 'container' in body else None
    if service == 'ES_MaterialRequestAcknowledge':
        row = await request_line(line)
        p.identifier(row['isMaterialRequestStatusId'])
        if (row['ResourceId'] != ref_id(refs,'resource',body['resource'])
                or row['ProductId'] != ref_id(refs,'product',line['product'])
                or number(row['QtyRequested']) != number(line['qtyRequested'])
                or number(row['RemainingQty']) != number(row['QtyRequested'])
                or number(row['ReceivedQty'] or 0) != 0 or not row['isUOMId']):
            raise ValueError('原请求的资源、产品、单位或未收数量不匹配。')
        data['request_line'] = row
        participants.add(line['isMaterialRequestStatusDetailsID'])
    elif service in ('ES_VerifyPanelPCB', 'ES_ParentChildIssue'):
        panel = cid or p.identifier(body['eS_PanelContainer']['instanceId'])
        numbers = body.get('eS_PCBNumbers') or [body['eS_ChildIssues'][0]['eS_PCBNumber']]
        if any(type(n) is not int or n < 0 for n in numbers):
            raise ValueError('无效板位。')
        rows = await p.query_rows(
            'SELECT TOP 51 ContainerId,ContainerName,ES_PCBNumber,ChangeCount FROM Container '
            f"WHERE ParentContainerId='{panel}' AND Status=1 AND COALESCE(CurrentHoldCount,0)=0 "
            "AND ES_PCBNumber IN (" + ','.join(map(str,numbers)) + ') ORDER BY ES_PCBNumber')
        if len({p.identifier(r['ContainerId']) for r in rows}) != len(numbers) or len(rows) != len(numbers) or {number(r['ES_PCBNumber']) for r in rows} != set(numbers):
            raise ValueError('拼板子容器与目标板位未唯一对应。')
        from tools.component_issue_plans import ensure_no_unresolved_material
        for child in rows:
            key = p.identifier(child['ContainerId'])
            ensure_no_unresolved_material(key)
            p.ensure_no_unresolved_throughput(key)
            p.ensure_no_unresolved_collection(key)
            p.ensure_no_unresolved_quality(key)
        data['children'] = rows
        participants.update(p.identifier(r['ContainerId']) for r in rows)
        if cid:
            issue = body['eS_ParentIssueActualDetails'][0]
            src = states[issue['fromContainer']['instanceId']]
            if (number(src['persistent']['Qty']) < number(issue['qtyIssued'])
                    or (src['Product'] or {}).get('Name') != issue['product']['name']
                    or (src['Product'] or {}).get('Revision') != issue['product']['revision']
                    or issue['fromContainer']['instanceId'] == rows[0]['ContainerId']):
                raise ValueError('来源批次、产品版本或可用数量不符。')
    elif service == 'ES_ComponentReplace':
        key = p.identifier(line['issueActualHistory']['instanceId'])
        row = await one('SELECT TOP 2 a.ProductId,a.ReferenceDesignator,a.Qty,a.ChangeCount FROM IssueActualsHistory a '
                        f"WHERE a.IssueActualsHistoryId='{key}' AND a.ToContainerId='{cid}' "
                        'AND NOT EXISTS (SELECT 1 FROM RemoveHistoryDetail r WHERE r.IssueActualsHistoryId=a.IssueActualsHistoryId)')
        if (row['ProductId'] == ref_id(refs,'eS_Product',body['eS_Product'])
                or row['ProductId'] != ref_id(refs,'product',line['product'])
                or row['ReferenceDesignator'] != line['referenceDesignator']
                or number(row['Qty']) != number(line['removalDetail']['qtyRemoved'])):
            raise ValueError('原投料产品、数量或位号不匹配。')
        participants.add(key)
        data['original_issue'] = row
    elif service == 'ES_DefectNoFaultFound':
        key = p.identifier(line['isCurrentDefects']['instanceId'])
        history = p.identifier(line['isOldHistDetail']['instanceId'])
        data['defect'] = await one('SELECT TOP 2 ChangeCount,isStatus,isDefectReasonId FROM isCurrentDefects '
            f"WHERE ContainerId='{cid}' AND isCurrentDefectsId='{key}' AND isDefectHistoryDetailId='{history}'")
        participants.add(key)
    elif service == 'ES_BulkStart':
        order = ref_id(refs,'mfgOrder',body['mfgOrder'])
        row = await one('SELECT TOP 2 Qty,QtyStarted,UOMId,OrderStatusId FROM MfgOrder '
                        f"WHERE MfgOrderId='{order}' AND ProductionCompleteDateGMT IS NULL")
        if (row['UOMId'] != ref_id(refs,'uom',body['uom'])
                or number(row['QtyStarted']) + number(body['qty']) > number(row['Qty'])):
            raise ValueError('工单剩余数量或单位不符。')
        data['order'] = row
    elif service in ('ES_BoardToTestIdTxn','ES_MultiBoardToTestIdTxn'):
        for entry in body.get('serviceDetails', [body]):
            board = p.identifier(entry['container']['instanceId'])
            test = quoted(entry['eS_TestId'])
            if await p.query_rows(f"SELECT TOP 1 ContainerId FROM ES_BoardToTestId WHERE ContainerId='{board}' AND ES_TestId={test}"):
                raise ValueError('存在相同的板号和测试 ID 绑定。')
    elif service == 'ES_AddressAssign':
        pool = ref_id(refs,'eS_MACAddressPool',body['eS_MACAddressPool'])
        row = await one('SELECT TOP 2 ChangeCount,Qty FROM ES_AddressPool '
                        f"WHERE ES_AddressPoolId='{pool}' AND ES_AddressType=1 AND COALESCE(IsFrozen,0)=0")
        supply = await one('SELECT COUNT_BIG(*) AS AvailableQty FROM ES_PhysicalAddress '
                          f"WHERE ES_AddressPoolId='{pool}' AND Assigned=0 AND ContainerId IS NULL AND COALESCE(IsFrozen,0)=0")
        if number(supply['AvailableQty']) < number(body['eS_MACAddressQty']) or await p.query_rows(
                f"SELECT TOP 1 ContainerId FROM ES_PhysicalAddress WHERE ContainerId='{cid}' AND ES_AddressPoolId='{pool}'"):
            raise ValueError('地址不足或此容器已从该地址池分配。')
        data.update(pool=row, supply=supply)
        participants.add(pool)
    elif service == 'ES_ConfirmInstructionTxn':
        product = ref_id(refs, 'product', body['product'])
        steps = {p.identifier(st['persistent']['WorkflowStepId']) for st in states.values()}
        if len(steps) != 1:
            raise ValueError('指令确认须处于同一工序。')
        step = steps.pop()
        for key, st in states.items():
            if any((st['Product'] or {}).get(k.title()) != v for k,v in body['product'].items()):
                raise ValueError('容器产品版本不匹配。')
            if await p.query_rows('SELECT TOP 1 ContainerId FROM ES_ConfirmInstruction '
                f"WHERE ContainerId='{p.identifier(key)}' AND ProductId='{product}' AND WorkflowStepId='{step}' "
                f"AND InstructionID={quoted(body['instructionID'])}"):
                raise ValueError('此指令已有确认记录。')
    elif service == 'ES_MultiContainerChangeQty':
        for item in body['serviceDetails']:
            row = states[item['container']['instanceId']]['persistent']
            if row['UOM2Id'] or not row['UOMId'] or number(row['Qty']) <= number(item['qty']):
                raise ValueError('仅允许单单位部分损失。')
    return data


async def receipt(snap, roots):
    """Require row evidence as well as marker attribution before releasing a plan."""
    from tools.container_lifecycle import persistent_state
    service, body = snap['service'], snap['body']
    refs, deps = snap['references'], snap['dependencies']
    txn = p.identifier(roots[0]['TxnId'])
    line = body.get('serviceDetails', [None])[0]
    cid = body.get('container', {}).get('instanceId')
    evidence = {}
    if len(roots) != len({r['ContainerId'] for r in roots}):
        raise ValueError('主事务存在重复目标，请人工核对。')
    if service == 'ES_MaterialRequestAcknowledge':
        before = deps['request_line']
        row = await request_line(line)
        if (any(row[k] != before[k] for k in ('ResourceId','ProductId','isMaterialRequestStatusId','isUOMId'))
                or number(row['QtyRequested']) != number(line['qtyRequested'])
                or number(row['ReceivedQty']) != number(line['receivedQty'])
                or number(row['RemainingQty']) + number(row['ReceivedQty']) != number(line['qtyRequested'])):
            raise ValueError('收料明细与请求余量不匹配。')
        evidence['request_line'] = row
    elif service in ('ES_BoardToTestIdTxn','ES_MultiBoardToTestIdTxn'):
        for entry in body.get('serviceDetails', [body]):
            board = p.identifier(entry['container']['instanceId'])
            row = await one('SELECT TOP 2 ES_TestId,ES_TestProgram FROM ES_BoardToTestId '
                            f"WHERE TxnId='{txn}' AND ContainerId='{board}'")
            if row['ES_TestId'] != entry['eS_TestId'] or ('eS_TestProgram' in entry and
                    row['ES_TestProgram'] != entry['eS_TestProgram']):
                raise ValueError('测试绑定回读不匹配。')
            evidence[board] = row
    elif service == 'ES_AddressAssign':
        pool = ref_id(refs,'eS_MACAddressPool',body['eS_MACAddressPool'])
        row = await one('SELECT COUNT(DISTINCT h.ES_PhysicalAddressId) AS Total FROM ES_AddressAssignHistoryDetail h '
                        'JOIN ES_PhysicalAddress a ON h.ES_PhysicalAddressId=a.ES_PhysicalAddressId '
                        f"WHERE h.TxnId='{txn}' AND h.ES_AddressPoolId='{pool}' "
                        f"AND a.ContainerId='{p.identifier(cid)}' AND a.Assigned=1")
        if number(row['Total']) != body['eS_MACAddressQty']:
            raise ValueError('地址分配数量与所属容器不符。')
        evidence['addresses'] = row
    elif service == 'ES_ConfirmInstructionTxn':
        for key, st in snap['states'].items():
            row = await one('SELECT TOP 2 InstructionID,ProductId,WorkflowStepId,EmployeeId '
                            f"FROM ES_ConfirmInstructionHistory WHERE TxnId='{txn}' AND ContainerId='{p.identifier(key)}'")
            if (row['InstructionID'] != body['instructionID'] or not row['EmployeeId']
                    or row['ProductId'] != ref_id(refs,'product',body['product'])
                    or row['WorkflowStepId'] != st['persistent']['WorkflowStepId']):
                raise ValueError('指令确认历史不匹配。')
            evidence[key] = row
    elif service == 'ES_ComponentReplace':
        key = p.identifier(line['issueActualHistory']['instanceId'])
        old = await one('SELECT TOP 2 QtyRemoved FROM RemoveHistoryDetail '
                        f"WHERE IssueActualsHistoryId='{key}' AND TxnId='{txn}'")
        new = await one('SELECT TOP 2 ProductId,Qty,ReferenceDesignator FROM IssueActualsHistory '
                        f"WHERE TxnId='{txn}' AND ToContainerId='{p.identifier(cid)}'")
        if (number(old['QtyRemoved']) != number(line['removalDetail']['qtyRemoved'])
                or number(new['Qty']) != number(old['QtyRemoved'])
                or new['ReferenceDesignator'] != line['referenceDesignator']
                or new['ProductId'] != ref_id(refs,'eS_Product',body['eS_Product'])):
            raise ValueError('原料移除和新料投料历史不匹配。')
        evidence.update(removed=old, replacement=new)
    elif service == 'ES_ParentChildIssue':
        child = p.identifier(deps['children'][0]['ContainerId'])
        item = body['eS_ParentIssueActualDetails'][0]
        row = await one('SELECT TOP 2 ProductId,Qty,FromContainerId FROM IssueActualsHistory '
                        f"WHERE TxnId='{txn}' AND ToContainerId='{child}'")
        if (row['FromContainerId'] != item['fromContainer']['instanceId']
                or row['ProductId'] != ref_id(refs,'product',item['product'])
                or number(row['Qty']) != number(item['qtyIssued'])):
            raise ValueError('子板投料来源、产品或数量不符。')
        evidence[child] = row
    elif service == 'ES_DefectNoFaultFound':
        key = p.identifier(line['isCurrentDefects']['instanceId'])
        if await p.query_rows(f"SELECT TOP 1 isCurrentDefectsId FROM isCurrentDefects WHERE isCurrentDefectsId='{key}'"):
            raise ValueError('原缺陷仍存在，须人工核对处置状态。')
        evidence['cleared'] = key
    elif service == 'ES_BulkStart':
        for root in roots:
            key = p.identifier(root['ContainerId'])
            row = await one('SELECT TOP 2 ContainerName,ProductId,MfgOrderId FROM Container '
                            f"WHERE ContainerId='{key}'")
            if (row['ContainerName'] not in body['eS_SerialNumbers']
                    or row['ProductId'] != ref_id(refs,'product',body['product'])
                    or row['MfgOrderId'] != ref_id(refs,'mfgOrder',body['mfgOrder'])):
                raise ValueError('开工序列号、产品或工单不符。')
            evidence[key] = row
    else:
        for key, st in snap['states'].items():
            before = st['persistent']
            after = await persistent_state(key)
            if before['ContainerName'] != after['ContainerName']:
                raise ValueError('容器身份已变化。')
            if service == 'ES_MultiContainerChangeQty':
                item = next(d for d in body['serviceDetails'] if d['container']['instanceId'] == key)
                if (after['UOMId'] != before['UOMId'] or
                        number(after['Qty']) + number(item['qty']) != number(before['Qty'])):
                    raise ValueError('容器数量或单位不符。')
            elif service == 'ES_VerifyPanelPCB':
                if after['WorkflowStepId'] != before['WorkflowStepId'] or after['InProcess'] != before['InProcess']:
                    raise ValueError('校验后发生了非预期的工序变化。')
            elif service in ('ES_Suspend','ES_Suspends'):
                if all(after[k] == before[k] for k in ('Status','InProcess','WorkflowStepId')):
                    raise ValueError('暂停状态变化未核实。')
            elif after['WorkflowStepId'] == before['WorkflowStepId']:
                raise ValueError('未核实全部容器的过站结果。')
            evidence[key] = after
    return dict(verified=True, header=roots, details=evidence, snapshot_digest=p.digest(snap),
                receipt_marker=snap['receipt_marker'])
