"""Append one plain-text entry to an operator log bound to a resource."""
import re

from core.modeling_payload import normalize_modeling_payload
from tools import resource_operations as r
from tools.component_corrections import native_contract
from tools.quality_plans import wire_matches
from tools.quality_spc_annotations import schema_check

SERVICE = 'RecordLogEntry'
HISTORY = 'RecordLogEntryHistoryId,HistoryMainlineId,HistoryId,TxnId,OperatorLogId,LogEntryTypeId,LogEntry'


async def snapshot(args):
    rid = r.identifier(args['resource_instance_id'])
    device = await r.read_resource(r.name(args['resource_name']),rid)
    if device['InstanceID']!=rid or device['Name']!=r.name(args['resource_name']):
        raise ValueError('日志目标设备身份不符。')
    state = await r.operational(device)
    r.runtime_allowed(device,state)
    marker = args['_marker']
    entry = r.text(args['entry'],'操作记录',1000)
    if not entry.strip() or not re.fullmatch(r'MCP-RES:[0-9a-f]{32}',marker):
        raise ValueError('日志正文或事务标记无效。')
    deps = []
    log, config = await r.resolve_ref('OperatorLogs',args['operator_log_name'],deps)
    kind, definition = await r.resolve_ref('LogEntryTypes',args['entry_type_name'],deps)
    if (log['instanceId']!=r.identifier(args['operator_log_id'])
            or any(x.get('IsFrozen') is not False or x.get('InstanceLocked') is True for x in (config,definition))
            or config['ObjectInstanceId']!=rid or r.ref_id(config['NamedDataObject'])!=rid
            or config['LogObjectType']!=0 or config['IsNDO'] is not True
            or any(config[k] is not False for k in ('IsContainer','IsQualityObject','IsRDO'))):
        raise ValueError('操作日志未唯一绑定指定设备或日志配置不可用。')
    group = r.ref_id(config['LogEntryTypeGroup'])
    await schema_check({'RecordLogEntryHistory':HISTORY,'LogEntryTypeGroupEntries':'LogEntryTypeGroupId,EntriesId'})
    type_id = kind['instanceId']
    members = await r.query_rows('SELECT TOP 2 EntriesId FROM LogEntryTypeGroupEntries '
        f"WHERE LogEntryTypeGroupId='{group}' AND EntriesId='{type_id}'")
    if members!=[{'EntriesId':type_id}]:
        raise ValueError('日志类型不是原日志类型组唯一直接成员。')
    body = dict(operatorLog=log, logEntryType=kind, logEntry=entry, comments=marker,
                namedDataObject=dict(name=device['Name'],instanceId=rid),isNDO=True,
                isContainer=False,isRDO=False,isQualityObject=False,printLabels=False)
    schema, schemas = await native_contract(SERVICE)
    if (set(schema.get('required',[]))-body.keys()
            or normalize_modeling_payload(SERVICE,body,schema,schemas,strict=True)!=body):
        raise ValueError('日志请求契约变化。')
    fields = tuple(k[0].upper()+k[1:] for k in body if k!='comments')
    echo = await r.guarded_preview(SERVICE,body,fields+('AttachDocumentDetails','Container','QualityObject','RevisionedObject'))
    if (not wire_matches(body,echo) or any(echo[k] not in (None,[]) for k in
            ('AttachDocumentDetails','Container','QualityObject','RevisionedObject','ESigRequirement','AdditionalESigReqs'))):
        raise ValueError('日志原文、归属、附件或签名校验失败。')
    return dict(kind='operator_entry', action='append', service=SERVICE, name=device['Name'], resource_id=rid,
                resources=['resource:'+rid,'operator-log:'+log['instanceId']],dependencies=deps,
                method='POST',path='/api/'+SERVICE,execute_params={'execute':'true'},body=body,
                state_before=state,native_preview=dict(echo_verified=True),expected=dict(operator_log=log,entry_type=kind))


async def receipt(snap):
    body = snap['body']
    rows = await r.history_headers(snap['resource_id'],body['comments'],limit=2)
    if len(rows)!=1:
        raise ValueError('未找到唯一操作日志历史。')
    h = rows[0]
    mid = r.identifier(h['HistoryMainlineId'])
    if (h['Comments']!=body['comments'] or h['TxnTypeName']!=SERVICE or h['TxnServiceName']!=SERVICE
            or h['TxnParentTypeName'] or h['ResourceId'] not in (None,snap['resource_id'])
            or r.sql_number(h['ReversalStatus'],'冲销',integer=True)!=1):
        raise ValueError('操作日志主历史身份或冲销状态不符。')
    details = await r.query_rows(f"SELECT TOP 2 {HISTORY} FROM RecordLogEntryHistory WHERE HistoryMainlineId='{mid}'")
    if (len(details)!=1 or any(details[0][k]!=r.identifier(h[k]) for k in ('HistoryMainlineId','HistoryId','TxnId'))
            or details[0]['OperatorLogId']!=body['operatorLog']['instanceId']
            or details[0]['LogEntryTypeId']!=body['logEntryType']['instanceId']
            or details[0]['LogEntry']!=body['logEntry']):
        raise ValueError('原日志、类型、正文或历史关联不匹配。')
    return dict(verified_success=True,transaction_id=h['TxnId'],entry_id=r.identifier(details[0]['RecordLogEntryHistoryId']),
                verification_basis='operator_log_history',evidence=dict(header=h,detail=details[0]))
