"""One native CP status batch. Require positive evidence for every member."""
import re
from collections import Counter

from core.modeling_payload import normalize_modeling_payload
from tools import resource_operations as r, package_status as cp
from tools.component_corrections import native_contract
from tools.quality import literal
from tools.quality_plans import wire_matches

SERVICES = {'reopen':'OpenCPStatuses','close':'CloseCPStatuses','void':'VoidCPStatuses'}


def members(a):
    items = a['packages']
    if not isinstance(items,list) or not 2<=len(items)<=10:
        raise ValueError('每批限定 2 至 10 个变更包。')
    names = set()
    ids = set()
    result = []
    for item in items:
        if set(item)!={'package_name','package_id'}:
            raise ValueError('每个成员只能指定包名和包 ID。')
        name = r.name(item['package_name'])
        oid = r.identifier(item['package_id'])
        if name.casefold() in names or oid.lower() in ids:
            raise ValueError('批次包含重复名称或 ID。')
        names.add(name.casefold())
        ids.add(oid.lower())
        result.append(dict(kind='package_status',action=a['action'],package_name=name,package_id=oid,
                           workflow_id=r.identifier(a['workflow_id']),workflow_revision=r.name(a['workflow_revision']),
                           step_id=r.identifier(a['step_id'])))
    return result


async def snapshot(a):
    action = a['action']
    service = SERVICES[action]
    single,typ,old,new = cp.TRANSITIONS[action]
    args = members(a)
    note = r.text(a['comments'],'原因',180)
    if not note.strip() or not re.fullmatch('MCP-RES:[0-9a-f]{32}',a['_marker']):
        raise ValueError('必须明确整批状态变更的原因。')
    before = [await cp.source(item) for item in args]
    rows = [item['package'] for item in before]
    actor = rows[0]['OwnerId']
    if (any(row['OwnerId']!=actor for row in rows)
            or len({r.identifier(row['CurrentStatusId']).lower() for row in rows})!=len(rows)
            or any(item['workflow']!=before[0]['workflow'] or item['step']!=before[0]['step'] for item in before)):
        raise ValueError('各包须同责任人、同流程版本和步骤，且当前状态记录互相独立。')
    refs = [dict(name=row['Name'],instanceId=row['ChangePackageId']) for row in rows]
    body = dict(changePackages=refs,comments=a['_marker']+' '+note,printLabels=False)
    schema,schemas = await native_contract(service)
    field = schema['properties']['changePackages']
    if (set(schema['required'])!={'changePackages'} or field.get('readOnly') or field['type']!='array'
            or field['items']['$ref']!='#/components/schemas/NamedObjectRef'
            or not schemas[single]['properties']['status']['description'].startswith(f'CdoId: {typ};')
            or normalize_modeling_payload(service,body,schema,schemas,strict=True)!=body):
        raise ValueError('批量成员或子服务契约不符。')
    child,definitions = await native_contract(single)
    if (set(child['required'])!={'changePackage'} or child['properties']['status'].get('readOnly')
            or not child['properties']['status']['description'].startswith(f'CdoId: {typ};')):
        raise ValueError('单包预检契约不符。')
    locks = []
    for ref,row in zip(refs,rows):
        preview = dict(changePackage=ref,comments=body['comments'],printLabels=False,status=new)
        if normalize_modeling_payload(single,preview,child,definitions,strict=True)!=preview:
            raise ValueError('单包预检字段不符。')
        locks.append(await cp.preview_member(action,preview,row))
    d = await r.guarded_preview(service,body,('ChangePackages','PrintLabels','Employee','EmailGroup','DataCollectionDef'))
    if (not wire_matches(body,d) or r.ref_id(d['Employee'])!=actor
            or any(d[k] not in (None,[]) for k in ('EmailGroup','DataCollectionDef','ESigRequirement','AdditionalESigReqs'))):
        raise ValueError('批量预检未完整回显原成员顺序、员工或签名配置。')
    if [await cp.source(item) for item in args]!=before:
        raise ValueError('预检期间成员状态或流程配置变化。')
    return dict(kind='package_status_batch',action=action,service=service,name=service,
                resources=['trackable:'+ref['instanceId'] for ref in refs],
                method='POST',path='/api/'+service,execute_params={'execute':'true'},body=body,before=before,
                expected=dict(from_status=old,to_status=new,member_count=len(rows),step_id=a['step_id']),
                native_preview=dict(employee_id=actor,echo_verified=True,member_locks=locks))


async def receipt(snap):
    service = SERVICES[snap['action']]
    single,_,_,target = cp.TRANSITIONS[snap['action']]
    comment = snap['body']['comments']
    packages = [b['package'] for b in snap['before']]
    headers = await r.query_rows(f'SELECT TOP {len(packages)+1} HistoryMainlineId,HistoryId,TxnId,EmployeeId,'
        'Comments,TxnTypeName,TxnServiceName,TxnParentTypeName,ReversalStatus FROM HistoryMainline WHERE Comments='
        +literal(comment))
    ids = {p['ChangePackageId'] for p in packages}
    extra = any(h.get('HistoryId') not in ids for h in headers)
    mains = Counter(str(h.get('HistoryMainlineId')).lower() for h in headers)
    results,proofs = [],[]
    for prev in packages:
        oid = prev['ChangePackageId']
        result = dict(package_id=oid,package_name=prev['Name'],verified=False)
        matches = [h for h in headers if h.get('HistoryId')==oid]
        try:
            if not matches:
                raise ValueError('缺少对应历史。')
            if len(matches)!=1 or mains[r.identifier(matches[0]['HistoryMainlineId']).lower()]!=1:
                raise ValueError('成员或历史主线重复。')
            proof = await cp.verify_member(prev,matches[0],comment,single,target,parent=service)
            proofs.append(proof)
            result.update(verified=True,transaction_id=proof['transaction_id'])
        except (KeyError,TypeError,ValueError,AttributeError,TimeoutError) as exc:
            result['reason'] = str(exc)
        results.append(result)
    details = Counter(p['evidence']['detail']['ChangePackageStatusHistoryId'].lower() for p in proofs)
    transactions = {p['transaction_id'].lower() for p in proofs}
    by_id = {p['object_id']:p for p in proofs}
    for result in results:
        proof = by_id.get(result['package_id'])
        if not proof:
            continue
        detail_id = proof['evidence']['detail']['ChangePackageStatusHistoryId'].lower()
        if details[detail_id]!=1:
            result.update(verified=False,reason='状态历史明细被多个成员复用。')
        elif len(transactions)!=1:
            result.update(verified=False,reason='成员事务号不一致，无法确认属于同一批。')
    count = sum(result['verified'] for result in results)
    success = not extra and len(headers)==count==len(packages)
    return dict(verified_success=success,verified_count=count,member_count=len(packages),members=results,
                unexpected_history=extra,retry_allowed=False,evidence=dict(headers=headers,proofs=proofs),
                note='全部成员已核实。' if success else '整批保持未知，禁止重发或自动补交。请逐包核对历史和状态。')
