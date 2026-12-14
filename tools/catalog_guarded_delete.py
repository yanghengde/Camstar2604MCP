"""Exact-instance DELETE for reviewed definitions. No caller-supplied SQL or automatic fallback."""
import json
import os
from typing import Literal

import httpx

from config import CAMSTAR_BASE_URL, CAMSTAR_QUERY_BASE_URL
from core import http_client
from tools import catalog_connections as net, catalog_reads, modeling_maintenance as native, catalog_typed_delete as typed
from tools.modeling_details import raw_json
from tools.production_reporting import query_rows, sql_boolean, sql_number
from tools.catalog_maintenance_choices import unique

TRANSPORT = {'FTPTransports','SMTPTransports','MSMQTransports','WebServiceTransports'}
TARGET = {'AIServers','TargetSystems'}
VERSIONED = {'SampleDataPoints','SampleTests','SamplingPlans','DataCollectionDefs'}
EXPRESSIONS = {'Computations','TextVariables','UserConstants','SummaryTableDefs'}
ENTITIES = TRANSPORT | TARGET | VERSIONED | EXPRESSIONS | {'SignalRConfigurations'}
Entity = Literal[tuple(sorted(ENTITIES))]
COMMON = ('CPModelingInstance.ObjectInstanceId','ModelingInstanceLock.ParentId','RolePermission.ObjectInstanceId',
          'OperatorLog.ObjectInstanceId','AttachDocumentHistory.ObjectInstanceId','NamedObjectGroupEntries.EntriesId',
          'UserCodeGroupEntries.EntriesId','RevisionedObjectGroupEntries.EntriesId')
LINKS = {
    **dict.fromkeys(TRANSPORT, ('Site.DefaultDataTransportId','Site.EMailTransportId',
        'OutboundXMLDocProcessing.DataTransportId','OutboundXMLDocStatus.TransportId',
        'A_EmailGroup.EmailTransportId','A_EmployeeGroup.EmailTransportId','CIOSettings.SMTPTransportId',
        'Factory.SMTPTransportId','Organization.SMTPTransportId','EMailQueue.SMTPTransportId',
        'ResourceDef.WebServiceTransportId')),
    **dict.fromkeys(TARGET, ('ChangePackageTarget.TargetSystemId','CPTargetSystemHistDtl.TargetSystemId',
        'DeployToTargets.TargetSystemId','PackageCreationTemplate.SourceSystemId','PackageTemplateTargetSystems.TargetSystemsId',
        'TargetDeployment.TargetSystemId','ShopFloorSettings.AIInferenceServerConfigId','ShopFloorSettings.AITrainingServerConfigId',
        'ExportImportTarget.TargetSystemId','StartChangePkgHistoryTargetSys.TargetSystemsId',
        'AssignChangePkgContentHistoryT.TargetSystemsId','UpdateChangePkgHistoryTargetSy.TargetSystemsId')),
    'SignalRConfigurations': ('Factory.SignalRConfigurationId',),
    'Computations': ('ComputationHistory.ComputationId','ComputationParamSpec.ParentId','TaskItem.ComputationId'),
    'TextVariables': ('AlarmDefinitionTextVariables.TextVariablesId','ComputationParamMap.ComputationVariableId'),
    'UserConstants': ('AlarmDefinitionTextVariables.TextVariablesId','ComputationParamMap.ComputationVariableId'),
    'SummaryTableDefs': (),
    'SampleDataPoints': ('CollectSamplingTestDtlHistory.SampleDataPointId','SampleTestSampleDataPoints.SampleDataPointsId',
                         'SampleTestSampleDataPoints.SampleDataPointsBaseId'),
    'SampleTests': ('CollectSamplingDataHistory.SampleTestId','CollectSamplingHistoryDetails.SampleTestId',
        'ContainerSampleData.SampleTestId','ExternalSampleData.SampleTestId','LotSampleData.SampleTestId',
        'SamplingCurrentStatus.SampleTestId','SamplingPlanDetails.SampleTestId','SamplingPlanDetails.SampleTestBaseId',
        'SampleTestSampleDataPoints.SampleTestId'),
    'SamplingPlans': ('CollectSamplingDataHistory.SamplingPlanId','ContainerSampleData.SamplingPlanId',
        'CreateSamplingLotHistory.SamplingPlanId','LotSampleData.SamplingPlanId','MfgLot.SamplingPlanId',
        'Product.SamplingPlanId','Product.SamplingPlanBaseId','ProductFamily.SamplingPlanId',
        'SamplingCurrentStatus.SamplingPlanId','SamplingPlanDetails.SamplingPlanId'),
    'DataCollectionDefs': tuple(t+'.DataCollectionDefId' for t in (
        'A_JobModelDetail','A_JobModelDetailChecklist','A_MaintenanceReqChecklist','ActivityTemplate',
        'AddSPCAnnotationHistory','CollectDataHistory','CompleteMaintHistoryDetails','DataPointHistory',
        'DataPointHistoryDetail','MaintenanceReq','TaskItem','DataPoint')) + (
        'TxnMap.DataCollectionDefinitionId','TxnMap.DataCollectionDefinitionBaseId','A_JobModelDetail.DataCollectionDefBaseId',
        'A_JobModelDetailChecklist.DataCollectionDefBaseId','A_MaintenanceReqChecklist.DataCollectionDefBaseId',
        'MaintenanceReq.DataCollectionDefBaseId','TaskItem.DataCollectionDefBaseId'),
}


def table(g):
    if g not in ENTITIES and g not in typed.DIRECT and not any(g in v for v in typed.BASES.values()):
        raise ValueError
    if g in typed.TABLES:
        return typed.TABLES[g]
    return 'DataTransport' if g in TRANSPORT else 'TargetSystem' if g in TARGET else g[:-1]


def references(g):
    if g in ('Occupations','PriorityCodes','BonusReasonGroups'):
        from tools.catalog_deletion import LINKS as ordinary
        links=ordinary[g]
    else:
        links=typed.LINKS[g] if g in typed.LINKS else LINKS[g]
    return COMMON + links + ((table(g)+'Base.RevOfRcdId',) if g in VERSIONED | typed.VERSIONED else ())


def contract(g):
    return dict(write_enabled=True, verified_tls_required=True, deletion_profile_required=True,
                expected_revision_required=g in VERSIONED | typed.VERSIONED, checked_references=list(references(g)),
                support_note='仅部署端按环境、类型、名称、ID、变更次数及版本绑定的目标。须先核实外部和文本引用。版本对象仅允许非当前版。')


def sql(g, key=None):
    t = table(g)
    cdo = typed.cdo(g)
    ident = f'd.[{t}Id]'
    where = '1=0' if key is None else f"{ident}='{catalog_reads.instance(key)}'"
    fields = [ident+' AS TargetId','d.ChangeCount','d.IsFrozen']
    source = f'[{t}] d'
    if g in VERSIONED | typed.VERSIONED:
        rev = t+'Revision' if g in ('DataCollectionDefs','TaskLists','ERPBOMs') else 'Revision'
        if g in typed.VERSIONED:
            where += ' AND ror.CDOTypeId=d.CDOTypeId'
        source += (f' JOIN [{t}Base] b ON b.[{t}BaseId]=d.[{t}BaseId]'
                   f' JOIN [{t}] ror ON ror.[{t}Id]=b.RevOfRcdId AND ror.[{t}BaseId]=b.[{t}BaseId]')
        fields += [f'b.[{t}Name] AS TargetName',f'd.[{rev}] AS TargetRevision',
                   'b.RevOfRcdId AS CurrentId',f'ror.[{rev}] AS CurrentRevision','b.ChangeCount AS BaseToken']
    else:
        fields.append(f'd.[{t}Name] AS TargetName')
    if g in typed.EXTRA:
        where += ' AND '+typed.EXTRA[g]
    if g in TARGET:
        where += ' AND d.IsSourceSystem=0'
    if g=='SummaryTableDefs':
        where += ' AND d.IsEnabled=0 AND d.LastRunDate IS NULL AND d.NextRunDate IS NULL AND d.IsView=0'
    for i, link in enumerate(references(g)):
        src,col = link.split('.')
        value = f'd.[{t}BaseId]' if col.endswith('BaseId') else ident
        if link=='Activity.ActivityName':
            value='d.[ActivityTemplateName]'
        fields.append(f'(SELECT COUNT_BIG(*) FROM [{src}] x WHERE x.[{col}]={value}) AS N{i}')
    return f"""SELECT {','.join(fields)} FROM {source}
    JOIN CDODefinition c ON c.CDODefID=d.CDOTypeId AND c.CDOName='{cdo}' AND c.IsAbstract=0
    WHERE {where} AND NOT EXISTS ({unknown_references(g)})"""


def unknown_references(g):
    t, cdo = table(g), typed.cdo(g)
    known = [*references(g),f'{t}.{t}Id']
    names = ','.join(f"'{v}'" for v in known)
    types = {cdo,t,typed.PARENT.get(g,cdo)}
    if g=='UserConstants':
        types.add('TextVariable')
    models = ','.join(f"'{v}'" for v in sorted(types))
    return f"""SELECT t.DBTableName,b1.ColumnName FROM FieldDefinitions f
    JOIN CDODefinition m ON m.CDODefID=f.CDODefID
    JOIN CDOFields x ON x.FieldDefID=f.FieldDefID JOIN DBColumns b1 ON b1.DBColumnID=x.DBColumnID
    JOIN DBTableDefinition t ON t.DBTableID=b1.DBTableID
    WHERE m.CDOName IN ({models}) AND CONCAT(t.DBTableName,'.',b1.ColumnName) NOT IN ({names})"""


async def lookup(client,g,name,revision):
    conditions = {'Name':name}
    if revision is not None:
        conditions['Revision']=revision
    data = await net.read(client,'/api/'+g,{'$select':'InstanceID,Name'+(',Revision' if revision else ''),
        '$top':2,'$filter':' and '.join(k+" eq '"+v.replace("'","''")+"'" for k,v in conditions.items())})
    rows = data['value']
    if not isinstance(rows,list) or len(rows)>1:
        raise ValueError
    if not rows:
        return None
    if any(rows[0][k]!=v for k,v in conditions.items()):
        raise ValueError
    return catalog_reads.instance(rows[0]['InstanceID'])


async def snapshot(client,g,key,name,rev,base=None):
    await typed.check_detail(net,client,base,g,key,name,rev)
    if await lookup(client,g,name,rev)!=key:
        raise ValueError
    cols='InstanceID,Name,IsFrozen,InstanceLocked'+(',Revision,IsRevOfRcd' if rev else '')
    row=await net.read(client,f'/api/{g}/{key}',{'$select':cols})
    if (row['InstanceID']!=key or row['Name']!=name or any(type(row[k]) is not bool for k in ('IsFrozen','InstanceLocked'))
            or (rev and (row['Revision']!=rev or type(row['IsRevOfRcd']) is not bool))):
        raise ValueError
    record,=await query_rows(sql(g,key))
    if (record['TargetId']!=key or record['TargetName']!=name
            or sql_boolean(record['IsFrozen'],'frozen')!=row['IsFrozen']):
        raise ValueError
    token=sql_number(record['ChangeCount'],'version',integer=True)
    blockers=[k for k in ('IsFrozen','InstanceLocked') if row[k]]
    current=None
    if rev:
        current=(catalog_reads.instance(record['CurrentId']),record['CurrentRevision'],
                 sql_number(record['BaseToken'],'base',integer=True))
        if (record['TargetRevision']!=rev or row['IsRevOfRcd']!=(current[0]==key)
                or not net.text(current[1]) or (current[1]==rev)!=(current[0]==key)):
            raise ValueError
        if row['IsRevOfRcd']:
            blockers.append('IsRevOfRcd')
        await check_current(client,g,name,current)
    counts={v:sql_number(record['N'+str(i)],v,integer=True) for i,v in enumerate(references(g))}
    blockers.extend(k for k,v in counts.items() if v)
    return token,counts,blockers,current


async def check_current(client,g,name,current):
    item=await net.read(client,f'/api/{g}/{current[0]}',{'$select':'InstanceID,Name,Revision,IsRevOfRcd'})
    if (item['InstanceID'],item['Name'],item['Revision'],item['IsRevOfRcd'] is True)!=(current[0],name,current[1],True):
        raise ValueError


def approved(g,key,name,rev,token,base=None):
    config=json.loads(os.getenv('CAMSTAR_DELETE_TARGET') or 'null',object_pairs_hook=unique)
    return (isinstance(config,dict) and type(config.get('change_count')) is int and config==dict(
        base_url=CAMSTAR_BASE_URL.rstrip('/'),query_url=CAMSTAR_QUERY_BASE_URL.rstrip('/'),
        entity=base or g,instance_id=key,name=name,revision=rev,change_count=token,
        **({'concrete_entity':g} if base else {})))


async def handle(g,key,name,rev,*,execute=False,base=None):
    if base is not None:
        typed.validate(base,g)
    elif g not in ENTITIES | typed.DIRECT:
        raise ValueError('不允许直接使用此删除路径。')
    out=dict(entity=g,view='deletion_impact',submission_state='not_submitted',complete=False,decision='unknown')
    if base:
        out.update(entity=base,concrete_entity=g,typed_base=True)
    stage='identity'
    try:
        catalog_reads.instance(key)
        if (not net.text(name) or (not net.text(rev) if g in VERSIONED | typed.VERSIONED else rev is not None)):
            raise ValueError
        stage='tls'
        if not net.https(CAMSTAR_QUERY_BASE_URL):
            raise ValueError
        async with net.client() as client:
            token=http_client._request_client.set(client)
            try:
                stage='contract'
                template='/api/'+(base or g)+'/{key}'
                op,_=await native.read_operation_contract(base or g,'DELETE',template)
                from tools import catalog_deletion
                catalog_deletion.contract(base or g,op)
                stage='references'
                before=await snapshot(client,g,key,name,rev,base)
                out.update(change_count=before[0],references=before[1],blockers=before[2])
                if not approved(g,key,name,rev,before[0],base):
                    out['blockers'].append('deployment_target')
                if out['blockers']:
                    out.update(decision='blocked',complete=True)
                    return out
                stage='stability'
                if await snapshot(client,g,key,name,rev,base)!=before or not approved(g,key,name,rev,before[0],base):
                    raise ValueError
                out.update(decision='no_findings_in_scope',complete=True)
                if not execute:
                    return out
                path=template.format(key=key)
                stage='submission'
                out.update(submission_state='unknown',readback_required=True,request_evidence={})
                reply=await native.request('DELETE',path,response_formatter=raw_json,request_evidence=out['request_evidence'])
                if out['request_evidence'].get('http_status')!=200:
                    raise ValueError
                if not reply.startswith('✅ DELETE succeeded (HTTP 200,'):
                    ack=json.loads(reply,object_pairs_hook=unique)
                    if (not isinstance(ack,dict) or not any(ack.get(k) is True for k in ('ok','success','Success','Ok'))
                            or not native._acknowledged(reply,'DELETE',strict=True)):
                        raise ValueError
                stage='readback'
                raw=await native.request('GET',path,params={'$select':'InstanceID,Name'},response_formatter=raw_json)
                if not raw.startswith('❌ HTTP 404 Error\n') or await lookup(client,g,name,rev) is not None:
                    raise ValueError
                if base:
                    raw=await native.request('GET',f'/api/{g}/{key}',params={'$select':'InstanceID,Name'},response_formatter=raw_json)
                    if not raw.startswith('❌ HTTP 404 Error\n'):
                        raise ValueError
                t=table(g)
                if await query_rows(f"SELECT [{t}Id] AS TargetId FROM [{t}] WHERE [{t}Id]='{key}'"):
                    raise ValueError
                if rev:
                    await check_current(client,g,name,before[3])
                out.update(submission_state='acknowledged',readback_required=False,original_instance_missing=True,
                           current_revision_verified=bool(rev))
            finally:
                http_client._request_client.reset(token)
    except (ValueError,TypeError,KeyError,AttributeError,IndexError,OSError,OverflowError,httpx.HTTPError):
        out.update(stage=stage,complete=False)
        if out['submission_state']=='unknown':
            out['warning']='删除结果未核实，请只读复核原 ID、名称与当前版，禁止重发。'
        else:
            out['error']='目标、通道、依赖或部署绑定未核实，未删除。'
    return out
