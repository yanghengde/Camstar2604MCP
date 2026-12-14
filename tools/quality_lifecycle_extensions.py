"""Bound quality lifecycle plans with explicit native permissions and read-only Load."""
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, StrictBool, StrictInt
from config import CAMSTAR_SHOPFLOOR_BASE_URL
from core.http_client import request
from core.modeling_payload import normalize_modeling_payload
from core.signature_channel import verified_channel
from tools import mcp, quality as q, quality_plans as plans, quality_event_lifecycle as life
from tools import quality_event_triage as triage, quality_event_update as update
from tools import quality_event_data as data, quality_approval_authorization as auth
from tools.quality_definitions import resources
from tools.quality_spc_annotations import iid
from tools.component_corrections import native_contract
from tools.modeling_details import raw_json
from tools.process_context import ReadContext

LABELS = {'reprint_production_label','print_production_label','print_label','reprint_label'}
SERVICES = {
    'reprint_production_label':('ReprintLabel',7311,None),
    'print_production_label':('PrintPELabel',8345,None),
    'print_label':('PrintQualityObjectLabel',8174,None),
    'reprint_label':('ReprintQualityObjectLabel',8175,None),
    'risk':('CompleteRiskAssessment',8155,2),
    'category':('ChangeCategory',7847,8),
    'process':('ChangeProcess',7690,128),
    'resolve_car':('ResolveCAR',7712,64),
    'decision':('RecordDecisionTree',7887,2),
    'report':('CreateRegulatoryReport',7891,2),
}
NAMES = frozenset(v[0] for v in SERVICES.values())
ARGS = {
    'reprint_production_label':{'label_definition','label_revision','print_queue','container_instance_id','label_history_id'},
    'print_production_label':{'label_definition','label_revision','print_queue','container_instance_id'},
    'print_label':{'label_definition','label_revision','print_queue'},
    'reprint_label':{'label_definition','label_revision','print_queue','label_history_id'},
    'risk':{'severity','occurrence','detection','rpn'},
    'category':{'new_category'}, 'process':{'template_name','template_revision'},
    'resolve_car':{'resolution_code_name','close_description'},
    'decision':{'tree_name','answers','result'},
    'report':{'agency_name','report_type_name','report_number','submission_required'},
}
CONFIG = {'agency_name':'RegulatoryAgencies','report_type_name':'RegulatoryReportTypes',
          'tree_name':'UIPageFlows','template_name':'ProcessModelTemplates'}
Action = Literal['reprint_production_label','print_production_label','print_label','reprint_label','risk','category','process','resolve_car','decision','report']


class Answer(BaseModel):
    model_config = ConfigDict(extra='forbid',strict=True)
    question: str
    response: str


def validate(a):
    action = a['action']
    if {k for k in set.union(*ARGS.values()) if a.get(k) is not None}!=ARGS[action]:
        raise ValueError('请仅填写该动作所需的全部字段。')
    iid(a['object_id'])
    for k in ('object_name','organization_name','comments'):
        update.text_value(a[k],k,200,True)
    if action=='risk':
        if (any(type(a[k]) is not int or not 1<=a[k]<=2147483647 for k in ARGS[action])
                or a['rpn']!=a['severity']*a['occurrence']*a['detection']):
            raise ValueError('须提供正整数评分及相符的风险优先数。')
        return
    for key in ARGS[action]:
        value = a[key]
        if key=='new_category':
            if type(value) is not int or not 1<=value<=2147483647:
                raise ValueError('类别须为明确的正整数原码。')
        elif key=='submission_required':
            if type(value) is not bool:
                raise ValueError('明确是否需要报送。')
        elif key=='answers':
            if not isinstance(value,list) or not 1<=len(value)<=20:
                raise ValueError('决策树必须提供 1 至 20 条有序问答。')
            for pair in value:
                item = Answer.model_validate(pair)
                update.text_value(item.question,'问题',1000,True)
                update.text_value(item.response,'回答',1000,True)
        else:
            update.text_value(value,key,2000 if key in ('result','close_description') else 100,True)


async def car_source(a):
    key = iid(a['object_id'])
    inquiry = await q.object_details(a['object_name'],key)
    detail = inquiry['QualityObjectInquiryDetail']
    rows = await q.sql_rows('SELECT TOP 2 Id,Category,Status,Organization,Owner,[Role],PriorityLevel,TriageComplete '
                            f"FROM QualityObject WHERE Id='{key}'",2)
    if len(rows)!=1:
        raise ValueError('CAR 持久身份不唯一。')
    obj = rows[0]
    if (iid(obj['Id'])!=key or life.iint(obj['Category'])!=2 or life.iint(detail['Category'])!=2
            or life.iint(obj['Status'])!=1 or life.iint(detail['Status'])!=1
            or not update.i.wire_bool(obj['TriageComplete'],'分流')
            or iid(q.identifier(detail['Organization']))!=iid(obj['Organization'])):
        raise ValueError('仅接受已分流、活动的类别 2 CAR。')
    # Bind the persistent CAR revision, not just a status projection.
    tables = []
    for table in ('Event','CAPA'):
        records = await q.sql_rows(f"SELECT TOP 2 {table}Id,{table}Name,Category,Status,IsSubmitted,IsFrozen,"
            f"ChangeCount,ProcessModelId,OrigProcessModelTemplateId,CloseDateGMT FROM {table} WHERE {table}Id='{key}'",2)
        for record in records:
            if (iid(record[table+'Id'])!=key or record[table+'Name']!=a['object_name']
                    or life.iint(record['Category'])!=2 or life.iint(record['Status'])!=1
                    or not update.i.wire_bool(record['IsSubmitted'],'已提交')
                    or update.i.wire_bool(record['IsFrozen'],'冻结')
                    or any(record[k] for k in ('ProcessModelId','OrigProcessModelTemplateId','CloseDateGMT'))):
                raise ValueError('CAR 身份或状态、流程不满足要求。')
            tables.append((table,life.iint(record['ChangeCount'])))
    if len(tables)!=1:
        raise ValueError('未唯一定位 CAR 持久版本。')
    for table in ('ApprovalSheet','RegulatoryReport'):
        if await q.sql_rows(f"SELECT TOP 1 {table}Id FROM {table} WHERE ParentId='{key}'",1):
            raise ValueError('已有审批或法规报告，不能执行受限解决。')
    row = dict(EventId=key,EventName=a['object_name'],Category=2,Status=1,TriageComplete=True,
               IsCARRequiredToClose=False,ProcessModelId=None)
    before = {'event':row,'record_table':tables[0][0],'change_count':tables[0][1]}
    for field,kind in [('Organization','organization'),('Owner','owner'),('Role','role'),('PriorityLevel','priority')]:
        row[field+'Id'] = iid(obj[field])
        before[kind] = await triage.asset(kind,key=row[field+'Id'],
            name=a['organization_name'] if kind=='organization' else None,signature_txn_type=7712)
    return before


async def source(a):
    if a['action']=='resolve_car':
        before = await car_source(a)
    else:
        typ = SERVICES[a['action']][1]
        args = dict(event_name=a['object_name'],event_instance_id=iid(a['object_id']),
                    organization_name=a['organization_name'])
        before = await life.source(args,typ,1)
        row = before['event']
        if a['action'] in ('print_production_label','reprint_production_label'):
            from tools.quality_event_labels import production_context
            before['production'] = await production_context(a,row)
        if row['CloseDateGMT'] or row['Category'] in (2,5) or row['Category']<1:
            raise ValueError('仅支持活动基础事件。')
        before['disallowed'] = await data.disallowed(row['EventId'],typ)
        if a['action']=='reprint_production_label':
            restricted=set(before['organization']['QualityESigTxns'])
            restricted.update(i['DisallowedTxns'] for i in before['disallowed'])
            if restricted.intersection({7308,7311,8175,8345}):
                raise ValueError('标签打印或补印有签名或禁用要求，不能经通用服务提交。')
        if await q.sql_rows("SELECT TOP 1 RegulatoryReportId FROM RegulatoryReport WHERE ParentId='"
                            +iid(row['EventId'])+"'",1):
            raise ValueError('已有法规报告，不能由此入口覆盖。')
        if a['action']=='risk':
            # Standard service 8155 also declares BaseTxnType 8157.
            if 8157 in before['organization']['QualityESigTxns']:
                raise ValueError('风险评估要求签名。')
            await data.disallowed(row['EventId'],8157)
            existing = await q.sql_rows("SELECT TOP 1 RiskAssessmentId FROM Event WHERE EventId='"
                                        +iid(row['EventId'])+"'",1)
            if (len(existing)!=1 or existing[0]['RiskAssessmentId'] not in (None,'')
                    or await q.sql_rows("SELECT TOP 1 RiskAssessmentId FROM RiskAssessment WHERE ParentId='"
                                        +iid(row['EventId'])+"'",1)):
                raise ValueError('已有评估或关联不明确，不覆盖。')
        if a['action']=='category':
            if a['new_category'] in (row['Category'],2,5):
                raise ValueError('不能保持原类别或以类别变更创建 CAR/CAPA。')
            before['destination'] = await triage.triage_configuration(dict(row,Category=a['new_category']))
    policy = await life.creation.notification_policy(before['organization'])
    if policy['smtp_configured'] and policy['entries']:
        raise ValueError('组织配置了自动通知，当前入口不触发外发。')
    before['notification_policy'] = policy
    return before


async def selections(a,before):
    refs = {}
    if a['action']=='resolve_car':
        refs['code'] = await triage.asset('quality_resolution',name=a['resolution_code_name'])
        opts = await q.closure_options(dict(qualityObject={'name':a['object_name'],'instanceId':iid(a['object_id'])},
                                           organization=triage.ref(before['organization'])),service='ResolveCAR')
        close = [r for r in opts if r['Name']=='Close']
        if len(close)!=1:
            raise ValueError('原生 CAR 未返回唯一 Close 候选，不推断动作码。')
        return refs,int(close[0]['Value'])
    ctx = ReadContext(12)
    for key,entity in CONFIG.items():
        if a.get(key) is None:
            continue
        ref = {'Name':a[key]}
        if key=='template_name':
            ref['Revision']=a['template_revision']
        obj = await ctx.resolve(entity,ref,revisioned='Revision' in ref)
        if (obj.get('IsFrozen') is not False or obj.get('InstanceLocked') is True
                or 'Revision' in ref and obj.get('Status')!=1):
            raise ValueError('配置冻结、锁定或模板版本未激活。')
        refs[key] = dict(ref,entity=entity,InstanceID=iid(obj['InstanceID']),digest=plans.digest(obj))
        if key=='agency_name':
            links = await q.sql_rows("SELECT TOP 2 RegulatoryAgencyId,DecisionTreePageFlowId FROM RegulatoryAgency "
                                     f"WHERE RegulatoryAgencyId='{refs[key]['InstanceID']}'",2)
            if len(links)!=1 or iid(links[0]['RegulatoryAgencyId'])!=refs[key]['InstanceID'] or links[0]['DecisionTreePageFlowId']:
                raise ValueError('机构要求决策树或策略未核实，不绕过决策树生成报告。')
    if a['action']=='report':
        agency = refs['agency_name']['InstanceID']
        if await q.sql_rows("SELECT TOP 1 RegulatoryReportId FROM RegulatoryReport WHERE RegulatoryAgencyId="
                            +q.literal(agency)+" AND ReportNumber="+q.literal(a['report_number']),1):
            raise ValueError('该机构已使用这个报告编号。')
    return refs,None


def body_for(a,before,marker,refs,close):
    validate(a)
    if a['action'] in LABELS:
        from tools.quality_event_labels import body_for as label_body
        return label_body(a,before,marker,refs,close)
    body = data.root_body(before,marker,a['comments'])
    action = a['action']
    if action=='risk':
        body.update(severity=a['severity'],occurrence=a['occurrence'],detection=a['detection'],
                    rpn=a['rpn'],riskAssessmentNotRequired=False)
    elif action=='category':
        body.update(newCategory=a['new_category'],triageComplete=True)
    elif action=='process':
        body.update(processModelTemplate=dict(triage.ref(refs['template_name']),revision=a['template_revision']),
                    triageComplete=True)
    elif action=='resolve_car':
        body.update(qualityResolutionCode=triage.ref(refs['code']),resolutionAction=close,
                    closeDescription=a['close_description'])
    elif action=='decision':
        body.update(decisionTree=triage.ref(refs['tree_name']),result=a['result'],
                    serviceDetails=[dict(item,sequence=i) for i,item in enumerate(a['answers'],1)])
    else:
        agency = triage.ref(refs['agency_name'])
        body.update(regulatoryAgency=agency,regulatoryReportDetails=[dict(regulatoryAgency=agency,
            regulatoryReportType=triage.ref(refs['report_type_name']),reportNumber=a['report_number'],
            submissionRequired=a['submission_required'],comments=a['comments'])])
    return body


async def load(a,before,marker,headers):
    service,_,mask = SERVICES[a['action']]
    root = data.root_body(before,marker)
    select = ('QualityObject,Organization,Comments,AvailableActions,IgnoreProcessModel,Employee,User,'
              'ProcessESignatures,ESigRequirement,AdditionalESigReqs,ESigDetails,QualityESigDetail,'
              'DataCollectionDef,ParametricData,QualityObjectDetail')
    expand = life.close.EXPAND
    if service=='CompleteRiskAssessment':
        select += ',Severity,Occurrence,Detection,RPN,RiskAssessmentNotRequired'
    if service=='ResolveCAR':
        select += ',ApprovalRequired,ApprovalSheetMap,ApprovalSheetTemplate,ApprovalSheetStatus'
    elif service=='CreateRegulatoryReport':
        expand += ',RegulatoryReportDetails'
    raw = await request('POST','/api/'+service+'/PerformEvent',base_url=CAMSTAR_SHOPFLOOR_BASE_URL,
        body={'event':{'eventName':'Load'},'inputData':root},params={'$select':select,'$expand':expand},
        bound_headers=headers,require_stable_session=True,response_formatter=raw_json)
    d = update.parse_reply(raw)
    proof = life.verify(d,root,before,mask)
    actor = iid(q.identifier(d['Employee']))
    if (proof['available_actions_raw']<0 or actor!=before['event']['OwnerId'] or iid(q.identifier(d['User']))!=actor
            or not update.i.wire_bool(d['ProcessESignatures'],'签名校验') or d['ESigDetails'] not in ([],None)
            or any(d[k] is not None for k in ('QualityESigDetail','DataCollectionDef','ParametricData'))):
        raise ValueError('原生权限、签名或数据采集上下文不符。')
    if service=='CompleteRiskAssessment':
        if (any(d[k] not in (None,0,'0') for k in ('Severity','Occurrence','Detection','RPN'))
                or update.i.wire_bool(d['RiskAssessmentNotRequired'],'风险豁免')):
            raise ValueError('原生已有评分或豁免。')
    if service=='ResolveCAR':
        life.close.verify(d,root,before)
    if service=='CreateRegulatoryReport' and d['RegulatoryReportDetails']!=[]:
        raise ValueError('原生法规报告清单非空。')
    return actor,proof['available_actions_raw']


async def build(a,marker,execution_binding=None):
    validate(a)
    service = SERVICES[a['action']][0]
    with verified_channel():
        if a['action'] in LABELS:
            from tools.quality_event_labels import build as build_label
            return await build_label(a,marker,execution_binding)
        before = await source(a)
        headers = auth.capture_headers(service)
        actor,mask = await load(a,before,marker,headers)
        proof = await auth.membership(actor,before['organization'],before['role'])
        refs,close = await selections(a,before)
        body = body_for(a,before,marker,refs,close)
        schema,schemas = await native_contract(service)
        field = {'risk':'rpn','category':'newCategory','process':'triageComplete','resolve_car':'resolutionAction',
                 'decision':'serviceDetails','report':'regulatoryReportDetails'}[a['action']]
        if (not schema['properties'][field].get('description','').startswith(f"CdoId: {SERVICES[a['action']][1]};")
                or set(schema.get('required',[]))-body.keys()
                or normalize_modeling_payload(service,body,schema,schemas,strict=True)!=body):
            raise ValueError('目标服务契约不匹配。')
        if (await source(a)!=before or await selections(a,before)!=(refs,close)
                or await load(a,before,marker,headers)!=(actor,mask)
                or await auth.membership(actor,before['organization'],before['role'])!=proof):
            raise ValueError('原对象、配置或权限变化。')
        if execution_binding is not None:
            execution_binding.update(headers=headers,actor_id=actor)
        row = before['event']
        reads = set()
        for obj in [before[k] for k in ('organization','owner','role','priority')]+list(refs.values()):
            reads.update(resources(obj['entity'],obj))
        if 'destination' in before:
            reads.update(resources('TriageSpecs',before['destination']['spec']))
        writes = ['runtime:quality-event:id:'+row['EventId']]
        if a['action']=='report':
            writes.append('runtime:regulatory-report:'+refs['agency_name']['InstanceID']+':'+a['report_number'].casefold())
        return dict(kind='event_lifecycle_extension',action=a['action'],service=service,name=row['EventName'],
            target_id=row['EventId'],scope_key='quality-event:id:'+row['EventId'],arguments=a,body=body,
            marker=marker,environment=plans.environment(),before=before,references=refs,close_option=close,
            resource_reads=sorted(reads),resource_writes=writes,
            actor_authorization=proof,preview=dict(employee_id=actor,available_actions_raw=mask,
                static_preview_only=True,verified_success=False,external_submission=False,
                note='仅固定 Load 与静态契约校验。确认后单次提交，未知结果须人工核实。'))


def validate_transport(s):
    a = s['arguments']
    row = s['before']['event']
    if (s['kind']!='event_lifecycle_extension' or s['service']!=SERVICES[a['action']][0]
            or s['action']!=a['action'] or s['name']!=row['EventName'] or row['EventName']!=a['object_name']
            or row['EventId']!=iid(a['object_id']) or row['EventId']!=s['target_id']
            or not re.fullmatch('MCP-QUAL:[0-9a-f]{32}',s['marker'])
            or s['body']!=body_for(a,s['before'],s['marker'],s['references'],s['close_option'])):
        raise ValueError('生命周期计划服务、原对象或允许字段不一致。')


async def inspect(s):
    validate_transport(s)
    key = iid(s['target_id'])
    with verified_channel():
        obj = await q.object_details(s['name'],key)
        history = await q.sql_rows('SELECT TOP 2 HistoryMainlineId,HistoryId,TxnId,TxnType,TxnTypeName,Comments,ReversalStatus '
            f"FROM HistoryMainline WHERE HistoryId='{key}' AND Comments="+q.literal(s['body']['comments']),2)
        if len(history)>1:
            raise ValueError('同一标记存在多条历史，须人工复核。')
        for h in history:
            iid(h['HistoryMainlineId'])
            iid(h['TxnId'])
            if (iid(h['HistoryId'])!=key or h['TxnTypeName']!=s['service'] or h['Comments']!=s['body']['comments']
                    or life.iint(h['TxnType'])!=SERVICES[s['action']][1] or life.iint(h['ReversalStatus'])!=1):
                raise ValueError('历史归属、事务类型或冲销状态不匹配。')
        extra = {}
        if s['action'] in LABELS:
            from tools.quality_event_labels import history as label_history
            extra['label_history'] = [r for r in await label_history(key) if history
                and r['HistoryMainlineId']==history[0]['HistoryMainlineId'] and r['TxnId']==history[0]['TxnId']]
            extra['physical_print_verified'] = False
        if s['action']=='report':
            extra['reports'] = await q.sql_rows('SELECT TOP 2 RegulatoryReportId,ParentId,ReportNumber,RegulatoryAgencyId,'
                f"RegulatoryReportTypeId FROM RegulatoryReport WHERE ParentId='{key}'",2)
            expected = s['body']['regulatoryReportDetails'][0]
            extra['matching_reports'] = [iid(r['RegulatoryReportId']) for r in extra['reports']
                if iid(r['ParentId'])==key and r['ReportNumber']==expected['reportNumber']
                and iid(r['RegulatoryAgencyId'])==expected['regulatoryAgency']['instanceId']
                and iid(r['RegulatoryReportTypeId'])==expected['regulatoryReportType']['instanceId']]
        elif s['action']=='risk':
            extra['risk_history'] = await q.sql_rows(
                "SELECT TOP 2 HistoryMainlineId,HistoryId,Severity,Occurrence,Detection,RPN,RiskAssessmentNotRequired "
                f"FROM CompleteRiskAssessmentHistory WHERE HistoryId='{key}' AND HistoryMainlineId="
                +q.literal(iid(history[0]['HistoryMainlineId'])),2) if history else []
        elif s['action'] in ('process','category'):
            event = await update.event_record(instance_id=key)
            if not event or event['EventId']!=key:
                raise ValueError('未定位原事件。')
            extra['current_event'] = {k:event[k] for k in ('EventId','Status','Category','ProcessModelId',
                                                          'OrigProcessModelTemplateId','ChangeCount')}
        elif s['action']=='decision':
            extra['decision_history'] = await q.sql_rows('SELECT TOP 2 HistoryMainlineId,HistoryId,DecisionTreeId,Result '
                f"FROM RecordDecisionTreeHistory WHERE HistoryId='{key}' AND HistoryMainlineId="
                +q.literal(iid(history[0]['HistoryMainlineId'])),2) if history else []
        return dict(complete=True,current=obj['QualityObjectInquiryDetail'],history_candidates=history,
                    expected=s['body'],verified_success=False,retry_allowed=False,**extra)


@mcp.tool
async def get_production_event_label_context(object_name:str,object_id:str,organization_name:str,
        container_instance_id:str)->str:
    """只读核对生产事件唯一首印、原模板、版本、队列和标签内容摘要。不会打印或调用打印预检。"""
    from tools.quality_event_labels import history,production_original
    try:
        a=dict(action='reprint_production_label',object_name=object_name,object_id=iid(object_id),
               organization_name=organization_name,container_instance_id=iid(container_instance_id))
        with verified_channel():
            b=await source(a)
            if b['event']['EventName']!=object_name or iid(b['event']['EventId'])!=a['object_id']:
                raise ValueError('生产事件名称或 ID 不匹配。')
            original=await production_original(a,await history(a['object_id']))
        return q.encode(dict(**a,**original,submitted=False))
    except (ValueError,TypeError,KeyError,AttributeError) as exc:
        return q.encode(dict(submitted=False,error=str(exc)))


@mcp.tool
async def prepare_quality_lifecycle_action(action:Action,object_name:str,object_id:str,organization_name:str,
        comments:str,new_category:StrictInt|None=None,template_name:str|None=None,template_revision:str|None=None,
        resolution_code_name:str|None=None,close_description:str|None=None,tree_name:str|None=None,
        answers:list[Answer]|None=None,result:str|None=None,agency_name:str|None=None,report_type_name:str|None=None,
        report_number:str|None=None,submission_required:StrictBool|None=None,
        severity:StrictInt|None=None,occurrence:StrictInt|None=None,detection:StrictInt|None=None,
        rpn:StrictInt|None=None,label_definition:str|None=None,label_revision:str|None=None,
        print_queue:str|None=None,label_history_id:str|None=None,container_instance_id:str|None=None)->str:
    """准备已分流事件的类别变更 category、首次流程分配 process、决策问答记录 decision、内部法规报告 report，
    生产事件补印 reprint_production_label 先 get_production_event_label_context，传原模板、版本、队列、容器 ID、label_history_id 和补印原因 comments。
    生产事件单张首印 print_production_label 传模板、版本、队列及原 container_instance_id。
    质量事件单张首印 print_label 传 label_definition、label_revision、print_queue。补印 reprint_label 另传原 label_history_id 和补印原因 comments。
    首次风险评估 risk 需明确严重度 severity、发生度 occurrence、探测度 detection 及三者乘积 rpn，禁止豁免。
    或类别 2 纠正措施请求解决 resolve_car。传原名称、ID、组织和说明。报告不向外部机构报送。
    确认后 execute_quality_transaction，结果未知用 inspect_quality_transaction 核对，不自动重试。"""
    args = dict(locals())
    try:
        if answers is not None:
            args['answers'] = [Answer.model_validate(item).model_dump() for item in answers]
        validate(args)
    except (ValueError,TypeError,KeyError):
        return raw_json(dict(submitted=False,error='动作与必填参数、原ID或问答格式不匹配。'))
    return await plans.prepare('event_lifecycle_extension',args)
