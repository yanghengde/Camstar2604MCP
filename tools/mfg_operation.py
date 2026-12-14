"""Production preparation comments keyed by order, resource and workflow step."""
import re

from core.modeling_payload import normalize_modeling_payload
from core.signature_channel import verified_channel
from tools import resource_operations as r, quality_approval_authorization as auth
from tools.component_corrections import native_contract
from tools.quality import literal
from tools.quality_event_update import parse_reply
from tools.quality_plans import wire_matches

SERVICE = 'MfgOperation'


def ids(a):
    return tuple(r.identifier(a[k]) for k in ('mfg_order_id','resource_id','workflow_step_id'))


def number(value):
    return r.sql_number(value,'生产准备状态或版本',integer=True)


async def history(a,limit):
    order,resource,step = ids(a)
    if type(limit) is not int or not 1<=limit<=50:
        raise ValueError('历史条数须在 1 至 50 之间。')
    rows = await r.query_rows(f"SELECT TOP {limit+1} h.MfgOperationHistoryId,h.CDOTypeId,h.HistoryMainlineId,"
        "h.HistoryId,h.TxnId,h.EmployeeId,h.MfgOrderId,h.ResourceId,h.WorkflowStepId,h.MfgOperationComments,"
        "h.TxnDateGMT,m.ReversalStatus,m.TxnType,m.TxnTypeName FROM MfgOperationHistory h LEFT JOIN HistoryMainline m "
        "ON m.HistoryMainlineId=h.HistoryMainlineId AND m.TxnId=h.TxnId AND m.HistoryId=h.HistoryId "
        f"WHERE h.MfgOrderId='{order}' AND h.ResourceId='{resource}' AND h.WorkflowStepId='{step}' "
        "ORDER BY h.TxnDateGMT DESC,m.TxnHistorySequence DESC,h.MfgOperationHistoryId DESC")
    if len(rows)>limit+1 or len({h['MfgOperationHistoryId'] for h in rows})!=len(rows):
        raise ValueError('生产准备历史数量异常或存在重复明细。')
    for h in rows:
        if (not h['TxnDateGMT'] or (h['MfgOrderId'],h['ResourceId'],h['WorkflowStepId'])!=(order,resource,step)
                or h['HistoryId']!=resource or number(h['CDOTypeId'])!=8842
                or number(h['TxnType'])!=8841 or h['TxnTypeName']!=SERVICE):
            raise ValueError('生产准备历史不属于目标工单、设备和步骤。')
        for key in ('MfgOperationHistoryId','TxnId','HistoryMainlineId','EmployeeId'):
            r.identifier(h[key])
    return dict(items=rows[:limit],has_more=len(rows)>limit,
                latest_history_id=rows[0]['MfgOperationHistoryId'] if rows else None)


async def source(a):
    order,resource,step = ids(a)
    cid = r.identifier(a['container_id'])
    rows = await r.query_rows("SELECT TOP 2 o.MfgOrderId,o.MfgOrderName,o.ChangeCount AS OrderVersion,"
        "o.ExternallyControlled,o.ProductionCompleteDateGMT,o.IsFrozen AS OrderFrozen,o.ProductId,"
        "o.BillOfProcessId,o.BillOfProcessBaseId,p.ProductRevision,p.Status AS ProductStatus,"
        "p.ChangeCount AS ProductVersion,p.IsFrozen AS ProductFrozen,p.BillOfProcessId AS ProductBOP,"
        "p.BillOfProcessBaseId AS ProductBOPBase,c.ContainerId,c.ContainerName,c.Status,c.CurrentHoldCount,"
        "c.ProductionComplete,c.ChangeCount AS ContainerVersion,c.CurrentStatusId,s.ChangeCount AS StatusVersion,"
        "s.InProcess,s.InRework,s.SpecId,s.FactoryId,w.WorkflowStepId,w.WorkflowStepName,w.WorkflowId,"
        "w.IsFrozen AS StepFrozen,w.ChangeCount AS StepVersion,t.SpecRevision,t.ChangeCount AS SpecVersion,"
        "t.IsFrozen AS SpecFrozen,t.Status AS SpecStatus,d.ResourceId,d.ResourceName,d.ChangeCount AS ResourceVersion,"
        "d.IsFrozen AS ResourceFrozen,d.ProductionStatusId,z.ChangeCount AS ProductionVersion "
        "FROM Container c JOIN CurrentStatus s ON s.CurrentStatusId=c.CurrentStatusId "
        "JOIN MfgOrder o ON o.MfgOrderId=c.MfgOrderId JOIN Product p ON p.ProductId=o.ProductId AND p.ProductId=c.ProductId "
        "JOIN WorkflowStep w ON w.WorkflowStepId=s.WorkflowStepId AND w.SpecId=s.SpecId JOIN Spec t ON t.SpecId=w.SpecId "
        "JOIN ResourceDef d ON d.ResourceId=s.ResourceId AND d.FactoryId=s.FactoryId "
        "JOIN ProductionStatus z ON z.ProductionStatusId=d.ProductionStatusId AND z.ResourceId=d.ResourceId "
        "AND z.ActiveMfgOrderId=o.MfgOrderId AND (z.ProductId IS NULL OR z.ProductId=p.ProductId) "
        f"WHERE c.ContainerId='{cid}' AND o.MfgOrderId='{order}' AND d.ResourceId='{resource}' AND w.WorkflowStepId='{step}'")
    if len(rows)!=1:
        raise ValueError('未唯一定位同厂设备当前工单和在制容器步骤。')
    b = rows[0]
    if ((b['MfgOrderId'],b['ResourceId'],b['WorkflowStepId'],b['ContainerId'])!=(order,resource,step,cid)
            or b['MfgOrderName']!=a['mfg_order_name'] or b['ResourceName']!=a['resource_name']
            or not all(b[k] for k in ('WorkflowStepName','ProductRevision','SpecRevision','ContainerName'))
            or any(number(b[k])!=1 for k in ('Status','ProductStatus','SpecStatus'))
            or number(b['CurrentHoldCount']) or not r.sql_boolean(b['InProcess'],'在制')
            or any(r.sql_boolean(b[k],k) for k in ('OrderFrozen','ProductFrozen','StepFrozen','ResourceFrozen',
                'SpecFrozen','ExternallyControlled','ProductionComplete','InRework'))
            or any(b[k] for k in ('ProductionCompleteDateGMT','BillOfProcessId','BillOfProcessBaseId','ProductBOP','ProductBOPBase'))):
        raise ValueError('工单、设备、产品或当前工艺状态不符合备注追加范围。')
    for k in ('WorkflowId','SpecId','ProductId','FactoryId','CurrentStatusId','ProductionStatusId'):
        r.identifier(b[k])
    recent = await history(a,1)
    if (recent['latest_history_id']!=a['expected_history_id'] or recent['items'] and
            (number(recent['items'][0]['ReversalStatus'])!=1 or recent['items'][0]['MfgOperationComments']==a['comments'])):
        raise ValueError('最新历史 ID 不匹配、已冲销或备注重复。')
    return dict(context=b,recent=recent)


async def snapshot(a,binding=None):
    note = r.text(a['comments'],'生产准备备注',500)
    if not note.strip() or note.strip()!=note or not re.fullmatch('MCP-RES:[0-9a-f]{32}',a['_marker']):
        raise ValueError('须提供明确的生产准备备注。')
    with verified_channel():
        before = await source(a)
        b = before['context']
        order,resource,step = ids(a)
        body = dict(trackableObject=dict(instanceId=resource,cdoTypeName='Resource'),
            resource=dict(instanceId=resource,name=b['ResourceName']),
            mfgOrder=dict(instanceId=order,name=b['MfgOrderName']),
            workflowStep=dict(instanceId=step,name=b['WorkflowStepName']),
            mfgOperationComments=note,clearComments=False,comments=a['_marker'])
        schema,schemas = await native_contract(SERVICE)
        prop = schema['properties']['mfgOperationComments']
        if (not prop.get('description','').startswith('CdoId: 8841; FieldId: 26861;')
                or set(schema['required'])!={'trackableObject'}
                or normalize_modeling_payload(SERVICE,body,schema,schemas,strict=True)!=body):
            raise ValueError('生产准备契约不匹配。')
        headers = auth.capture_headers(SERVICE)
        empty = ['EmailGroup','DataCollectionDef','ESigRequirement','ESigDetails','AdditionalESigReqs','MfgProcessOverrides']
        fields = [k[0].upper()+k[1:] for k in body]+empty+['User','Employee','ProcessESignatures','Product','Factory']
        raw = await r.request('POST','/api/'+SERVICE,body=body,params={'execute':'false','$select':','.join(fields)},
            base_url=r.CAMSTAR_SHOPFLOOR_BASE_URL,response_formatter=r.raw_json,bound_headers=headers,require_stable_session=True)
        d = parse_reply(raw)
        actor = r.ref_id(d['Employee'])
        if (r.ref_id(d['User'])!=actor or not wire_matches(body,d) or r.ref_id(d['Product'])!=b['ProductId']
                or r.ref_id(d['Factory'])!=b['FactoryId'] or not r.sql_boolean(d['ProcessESignatures'],'签名')
                or any(d[k] not in (None,[]) for k in empty) or await source(a)!=before):
            raise ValueError('设备、工单、步骤、员工、签名或原备注预检不符。')
        if binding is not None:
            binding['headers']=headers
    return dict(kind='mfg_operation',action='append',service=SERVICE,name=b['ResourceName'],resource_id=resource,
        resources=['resource:'+resource,'resource-name:'+b['ResourceName'].casefold(),'mfg-order:'+order],
        method='POST',path='/api/'+SERVICE,execute_params={'execute':'true'},body=body,before=before,
        expected=dict(order_id=order,resource_id=resource,step_id=step,comments=note),
        native_preview=dict(employee_id=actor,echo_verified=True))


async def receipt(snap):
    body = snap['body']
    b = snap['before']['context']
    rows = await r.query_rows("SELECT TOP 2 h.MfgOperationHistoryId,h.HistoryMainlineId,h.TxnId,h.HistoryId,"
        "h.CDOTypeId,h.EmployeeId,h.ResourceId,h.MfgOrderId,h.WorkflowStepId,h.MfgOperationComments,"
        "m.EmployeeId AS Actor,m.TxnType,m.TxnTypeName,m.ReversalStatus,m.Comments "
        "FROM HistoryMainline m LEFT JOIN MfgOperationHistory h ON h.HistoryMainlineId=m.HistoryMainlineId "
        "AND h.TxnId=m.TxnId AND h.HistoryId=m.HistoryId WHERE m.Comments="+literal(body['comments']))
    if len(rows)!=1:
        raise ValueError('未定位唯一的生产准备主历史和明细。')
    h = rows[0]
    for k in ('HistoryMainlineId','TxnId','MfgOperationHistoryId'):
        r.identifier(h[k])
    if (h['Comments']!=body['comments'] or h['MfgOperationComments']!=body['mfgOperationComments']
            or h['HistoryId']!=b['ResourceId'] or h['Actor']!=snap['native_preview']['employee_id']
            or h['EmployeeId']!=h['Actor'] or number(h['CDOTypeId'])!=8842 or number(h['TxnType'])!=8841
            or h['TxnTypeName']!=SERVICE or number(h['ReversalStatus'])!=1
            or any(h[k]!=b[k] for k in ('MfgOrderId','ResourceId','WorkflowStepId'))
            or h['MfgOperationHistoryId']==snap['before']['recent']['latest_history_id']):
        raise ValueError('生产准备备注、原操作人、工单、设备或步骤历史不符。')
    return dict(verified_success=True,evidence=h,history_id=h['MfgOperationHistoryId'])
