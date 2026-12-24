"""Bounded quality reads, tied to this deployment's Swagger and SQL metadata."""
import json
import re
from typing import Literal

from tools import mcp
from tools.spc_modeling import CONTROL_NOTE
from tools.boms import encode,bom_ref
from tools.modeling_details import raw_json,_has_next_link
from tools.process_context import ReadContext
from tools.container_inquiry import get_container_details
from core.http_client import request
from config import CAMSTAR_QUERY_BASE_URL,CAMSTAR_SHOPFLOOR_BASE_URL

NCR_ALIASES={'ncr_failure_type':'ncr_type','ncr_failure_code':'ncr_failure',
             'ncr_cause_code':'ncr_cause','ncr_resolution_code':'ncr_resolution'}
ReferenceKind=Literal['ncr_failure_type','ncr_failure_code','ncr_cause_code','ncr_resolution_code','ncr_failure','ncr_cause','ncr_resolution','ncr_type','quality_resolution','disposition',
    'failure_mode','failure_severity','failure_action','organization','classification','subclassification','priority','delegation_reason',
    'sampling_plan','sample_test','sample_data_point','aql_level','loss_reason','loss_reason_group','inspection_level','auto_hold','spc_control','spc_chart','hold_reason','release_reason','defect_reason','rework_reason']
REFERENCES={
 'ncr_failure':('NCRFailureCodes',False,''),'ncr_cause':('NCRCauseCodes',False,''),
 'ncr_resolution':('NCRResolutionCodes',False,''),'ncr_type':('NCRFailureTypes',False,''),
 'quality_resolution':('QualityResolutionCodes',False,''),'disposition':('Dispositions',False,''),
 'failure_mode':('FailureModes',False,''),'failure_severity':('FailureSeverities',False,''),
 'failure_action':('FailureActionTypes',False,''),'organization':('Organizations',False,''),
 'classification':('Classifications',False,''),'subclassification':('SubClassifications',False,''),
 'priority':('PriorityLevels',False,''),'sampling_plan':('SamplingPlans',True,'SamplingPlanDetails'),
 'sample_test':('SampleTests',True,'SampleDataPoints'),'inspection_level':('InspectionLevels',False,'LotSizeDetails'),
 'sample_data_point':('SampleDataPoints',True,''),'aql_level':('AQLLevels',False,'SampleSizeDetails'),
 'loss_reason':('LossReasons',False,''),'loss_reason_group':('LossReasonGroups',False,'ResolvedEntries'),
 'auto_hold':('ContainerAutoHoldReqs',False,'ContainerList,LotList'),'spc_control':('SPCControls',False,''),
 'spc_chart':('SPCChartDefs',False,''),'hold_reason':('HoldReasons',False,''),
 'release_reason':('ReleaseReasons',False,''),'defect_reason':('ContainerDefectReasons',False,''),
 'rework_reason':('ReworkReasons',False,''),
 'delegation_reason':('DelegationReasonCodes',False,''),
}
SPC_CONTROL_GUIDANCE = (
    'SPCControls为维护服务，当前部署未提供可按名称列举的持久控制配置。'
    + CONTROL_NOTE + ' 请使用get_spc_native_readiness核对图依赖，或使用spc_chart读取图定义。'
)
NCR_COLUMNS='NonconformanceReportId,NonconformanceReportName,ContainerId,NCRStatus,ChangeCount,NCRComment,NCRFailureTypeId,NCRCauseCodeId,NCRResolutionCodeId,CreationDateGMT,CloseDateGMT,EscalatedEventId'
CAPA_COLUMNS='CAPAId,CAPAName,Category,Status,ChangeCount,IsFrozen,IsSubmitted,OrganizationId,BriefDescription,Description,ClassificationId,SubClassificationId,PriorityLevelId,SystemicIssue,OccurrenceDateGMT,CloseDateGMT,CloseDescription,QualityResolutionCodeId,ProcessModelId'


@mcp.tool
async def get_quality_api_inventory()->str:
    """读取2026-10-26现场质量API核查与MCP覆盖清单。标明已封装、已有旧工具及仅发现待验证的接口；不是实时健康检查，更不是质量业务/权限验收。"""
    return encode({'checked_date':'2026-10-26','implementation_updated_date':'2026-10-30',
        'source':'live Swagger index + schemas + EDM + Query column metadata; archived docs/quality-fixtures',
        'live_health_check':False,'families':[
            {'domain':'NCR','checked_date':'2026-10-28','discovered':['NCRCreate','NCRUpdate','NCRClose','NCREscalate','NCRCloseQuality','GetNCRs','NCRHistoryInquiry'],
             'tools':['prepare_nonconformance_report','list_nonconformance_reports','get_nonconformance_report','get_quality_history','get_ncr_escalation_options','prepare_ncr_escalation','prepare_quality_ncr_closure'],
             'limitations':'创建/更新/关闭及按组织唯一分类映射升级质量事件已封装；NCRUpdate通用多签/协签已有条件接入：明确require_native_esign及完整人员分配，先get_nonconformance_report(include_native_signature_context=true)核对要求/契约，要求实际暴露具体ESigPasswordCapture并核实原生认证映射。保存的标准REST契约尚缺此能力，主签署/协签参数链待现场核实，当前执行门禁关闭，不生成多签计划或安全页面；不覆盖质量事件审批多签，原报告最终状态待验收。NCRCloseQuality仅处理原关联Event已Closed而仍Open的NCR，实际写入及副作用待现场验收。'},
            {'domain':'CAPA','discovered':['CreateCAPA','UpdateCAPA','CloseQualityObject'],
             'tools':['prepare_capa','prepare_capa_closure','get_quality_closure_options','prepare_capa_approval_revision'],
             'limitations':'类别5创建/普通更新及Close处置关闭计划；已有直接审批表时普通更新拒绝，须用原表/旧周期保护的CAPA审批文字修订入口。原生会刷新报告时间，须明确允许；不自动重提、不支持额外签名，真实效果待验收。'},
            {'domain':'质量对象','discovered':['QualityObjectInquiry','QualityObjectHistoryInquiry','OpenQualityObject','CloseQualityObject','TriageQualityObject'],
             'standard_model_discovered':['DelegateTask'],
             'live_event_lifecycle_contracts':['AssignChecklistToEvent','DeleteQualityObject','UpdateEventChecklist'],
             'live_delegation_contracts':['DelegateTasks','DelegationTaskMaint','DelegationReasonCodes','DelegateDateInquiry'],
             'tools':['list_quality_objects','get_quality_object_details','get_quality_history','get_quality_closure_options','get_quality_event_triage_context','prepare_quality_event_triage','get_quality_event_update_context','prepare_quality_event_update','get_quality_event_data_context','prepare_quality_event_data_update','get_quality_event_closure_context','prepare_quality_event_closure','validate_quality_event_creation','prepare_quality_event_creation','prepare_quality_event_submission','prepare_quality_event_draft_update','prepare_quality_event_open','prepare_quality_event_checklist_assignment','prepare_quality_event_draft_deletion','prepare_quality_event_reassignment','get_quality_approval_context','prepare_quality_approval_action','prepare_quality_approval_decision','prepare_quality_approval_delegation','prepare_quality_approval_delegation_batch','list_approval_date_delegations','get_quality_approval_history','get_quality_approval_template','prepare_quality_approval_assignment'],
             'limitations':'查询/历史及关闭处置候选；关闭计划仅CAPA。已提交Active基础Event受限首次分流：保留责任人/角色/类别/CAR策略，可明确优先级；另有仅简述/说明/发现区域的受限文字维护，固定Load保留原报告人/日期/优先级，submit=false。均无流程/检查表/审批及签名要求，原生动作与当前契约须核实，实际写入待验收。另有基础Event受限关闭计划，明确质量解决代码及关闭说明，无CAR/流程/检查表/审批/签名/自定义数据/关联NCR，实际关闭待验收。新增创建资料及组织配置只读核验；不调用CreateEvent、不创建草稿。新增自动编号创建、Closed独立Event开启和明确人员/角色的重新分派计划；创建为静态无原生预览计划，允许通知须明确选择。C3扩展原EventData维护工具支持date_received收到日期/report_date扩展报告日期，明确偏移量形成Local/GMT日期对；不会改原Event发生/报告时间或推断服务器时区。实际SQL datetime仅整秒，datetime2精确按列精度验证，不舍入/截断，类型/精度变化阻止旧计划。日期SQL及原生Load同值仍只作证据，不能自动归因/解锁。C3新增已有标准8085 EventData的问题描述/设备位置受限维护，仅已提交Active Category1、原数据且无客户/任意自定义数据、流程/审批/检查表/NCR/法规报告或复杂明细。固定UpdateEventData Load+静态差异，标准PreValidate强制内部执行，禁止普通POST假预览；保持原Event、28项扩展映射和禁用清单。当前责任人/角色组织及会话绑定、验证证书HTTPS，签名或采集要求拒绝。确认单次保存，unknown及原ID/8752历史证据和人工最终审计保持；实际写入未验收，EventCustomData任意现场字段尚无适配。C3新增classify_pending_draft只读诊断原分类/子分类及原组织完整组合，可比较明确拟选名称，不生成分类修改计划；标准UpdateEvent这两字段只读，EventDetail/UpdateEventData保存映射不含分类。修改既有草稿分类尚依赖已核实原生服务或部署扩展，禁止同名CreateEvent覆盖、直接改库或通用HTTP。正式提交强制核对原分类配置和唯一组织组合，Load/回显保持原ID，配置变化使旧计划失效；草稿仍可保持分类缺项保存其它资料。C3补齐Pending草稿受限编辑及资料补齐：明确报告人/发现人及其组织、优先级/带时区日期/文字；省略/null保留，不代填。固定Load加静态差异，不调用Submit=false普通假预览（标准会强制内部执行且跳过字段校验）；实际当前责任人/角色组织及同次会话核实、验证证书HTTPS，确认单次保存原Pending。unknown经最终人工审计后须独立准备正式提交，缺项清零亦非提交许可，现场未验收。C3新增已有Pending基础Event通过UpdateEvent Submit=true正式提交，完整保持原资料并核实AutoTriage空BusinessRules及保留归属/CAR配置，未知/复杂规则拒绝，最终审计后按实际状态衔接首次分流，现场未验收。显式复杂关闭可核实CAR/流程/关联NCR和已批准审批，原生最终校验流程完成；显式双选项可扩展类别3标准EventData制造NCR联动，唯一原NCR/原容器、同名代码及完整同容器批处置覆盖须核实，只发父关闭。其它事件数据、跨容器批、待审批/签名仍不支持，真实效果待验收。C1新增有效模板及原组织唯一Close映射的首次挂接并立即路由（静态计划，禁止危险原生预览）；Event唯一审批表拒绝/取消后可绑定旧周期修订文字，表级resubmit逐条核实旧路由/决策/评论历史后开启新周期。支持精确旧/新周期历史，旧LastDecision仅更早原条目证据匹配才允许新周期签批。新增C2角色替代闭环：原配置Role2且明确allow_role_substitution=true才开放，原生当前员工/条目及角色组织授权函数核实后同一内存会话单次审批，保留实际签署人；模板/路由/修订重提保持原策略。C2.B新增组织要求的单人QualityESigDetail：明确require_quality_esign=true，仅在独立本机页面输入并授权，短期一次性、仅内存、verified HTTPS、实际当前员工原生提交及签名历史候选；聊天/工具参数不收口令，captured不是签批成功，unknown不重试。C2.C新增当前指定审批人本人对Routed Named1条目的一次DelegateTask转派，原周期、双方角色/组织及会话绑定；原生转派历史核实及最终审计后，新员工可明确allow_delegated_approval和历史ID签批，可组合单人质量签名。支持连续转委托与同组织2至5个独立对象批量转派计划，支持按员工查询日期委托及委托原因建模维护。新增质量事件指定版本检查表首次挂接、已有已保存检查表的独立事件关闭、Pending草稿逻辑删除与标准EventData召回/RMA编号维护。新写入路径待现场验收，日期任务创建、改期及撤销的维护事件仍待核实。通用多签/协签仍未开放。'},
            {'domain':'质量检验/抽样','discovered':['SamplingPlans','SampleTests','SampleDataPoints','CollectSamplingData','CollectLotSamplingData','CreateSamplingLot','UpdateSamplingLot','ExecuteSamplingLot','CurrentSamplingStatusUpdate'],
             'tools':['list_quality_references','get_quality_reference_details','get_container_quality_context','get_inspection_test_definition',
                 'get_container_inspection_tasks','prepare_container_inspection','get_container_inspection_history','prepare_inspection_definition',
                 'prepare_product_sampling_plan','get_sampling_lot_details','prepare_sampling_lot_create',
                 'prepare_lot_inspection','get_sampling_lot_readiness','prepare_sampling_lot_completion','get_sampling_lot_history',
                 'get_inspection_result_history','find_quality_execution_candidates','reconcile_quality_execution',
                 'get_sampling_reference_definition','prepare_sampling_reference_definition','preview_sampling_table_lookup',
                 'prepare_sampling_lot_update','get_sampling_lot_maintenance_history','check_sampling_plan_configuration',
                 'get_current_sampling_status','prepare_current_sampling_status_update','prepare_sampling_lot_rework','prepare_sampling_lot_scrap'],
             'limitations':'单容器计数/测量提交计划、检验定义及AQL/检验水平维护、配置查表预览、产品关联、抽样批创建及只读详情。Modeling仅静态校验；零计数且无有效采样历史批的数量/频率调整、批采样记录及MES已通过批的OK执行计划已封装；另有同Workflow明确默认路径的受限批返工计划；批报废已有显式LossReason ID的原生结果3计划，实际效果待验收；单容器可显式允许MES已有全检规则或自动扣量，二者互斥。测量和计数可按本次样本数扣量，计数也支持按本次拒收合计扣量。计数支持单组或明确互不重叠的分组。逐原因报废、事件及批高级组合仍受限，单容器移站false；真实写入验收待补。'},
            {'domain':'SPC','discovered':['SPCControls','SPCChartDefs','RecordSPCViolation','AddSPCAnnotation','InlineSPCTxn','RPTControlLimitsUpdate'],
             'tools':['list_quality_references','get_quality_reference_details','get_spc_native_readiness','get_rpt_control_limits','prepare_rpt_control_limits_update','analyze_spc_history','analyze_spc_series','get_spc_annotation_context','prepare_spc_annotation','get_spc_violation_context','prepare_spc_violation'],
             'limitations':'配置与部署前置查询、调用方数据或MES原始历史的本地i_mr/xbar_r和WECO计算，非现场引擎结果；原始历史点受限注释。新增明确报告结果的单点越限违例登记，要求来源、原值、报告控制限、完整规则归属及无通知/自动处置配置；不认证报告或编译规则/外部引擎，不自动把本地判异写成原生违例，真实写入待验收。自动引擎判定、区内运行/派生值、排除/恢复、冻结/资源状态及自动放行未开放。'},
            {'domain':'不良/返工/冻结','discovered':['ContainerDefect','Rework','Hold','Release'],
             'tools':['container_defect','rework','hold_container','release_container'],'limitations':'已有直接封装，不能假定具备新NCR/CAPA事务journal。需确认、现场写入验收待完成，不盲重试。'},
            {'domain':'报废','checked_date':'2026-11-04','discovered':['PartScrap','ScrapReasons','ChangeQty','LossReasons','ExecuteSamplingLot'],'tools':['prepare_container_quantity_loss','get_sampling_lot_scrap_readiness','prepare_sampling_lot_scrap'],
             'limitations':'基础Container支持单/双单位部分损失和单单位全量损失。抽样批有明确LossReason持久ID、完整成员及原生默认值的结果3计划，统一单次ExecuteSamplingLot。已隔离验证双单位部分损失、单单位全量关闭、两成员整批报废及对应历史。Batch子类型、层级、载具及批双单位仍受限，独立报废失败注入未覆盖。'},
        ]})


def valid_id(value):return isinstance(value,str) and re.fullmatch(r'[0-9a-fA-F]{16}',value) is not None
def identifier(ref):return (ref.get('InstanceID') or ref.get('InstanceId')) if isinstance(ref,dict) else None
def text(value,label='名称',maximum=128):
    if not isinstance(value,str) or not value.strip() or len(value)>maximum or any(c in value for c in '\r\n\x00'):
        raise ValueError(label+'须为非空、无换行的字符串。')
    return value.strip()
def literal(value):return "N'"+value.replace("'","''")+"'"
def paging(offset,limit):
    if type(offset) is not int or not 0<=offset<=1000000 or type(limit) is not int or not 1<=limit<=100:
        raise ValueError('offset=0..1000000，limit=1..100。')


async def sql_rows(query,maximum):
    data=json.loads(await request('POST','/api/AdHoc',base_url=CAMSTAR_QUERY_BASE_URL,
        body={'queryText':query},response_formatter=raw_json,retry_read_only=True))
    if not isinstance(data,list) or len(data)>maximum or any(not isinstance(r,dict) for r in data):
        raise ValueError('固定质量查询未返回受限记录列表。')
    return data


async def find_record(kind,name='',instance_id=None):
    table,key,label,columns={'ncr':('NonconformanceReport','NonconformanceReportId','NonconformanceReportName',NCR_COLUMNS),
                             'capa':('CAPA','CAPAId','CAPAName',CAPA_COLUMNS)}[kind]
    if instance_id is not None and not valid_id(instance_id):raise ValueError('显式ID须为16位十六进制。')
    if not instance_id:name=text(name)
    where=f"{key}='{instance_id}'" if instance_id else f'{label}={literal(name)}'
    rows=await sql_rows(f'SELECT TOP 2 {columns} FROM {table} WHERE {where}',2)
    if len(rows)>1:raise ValueError('质量记录名称不唯一。')
    if rows and (not valid_id(rows[0].get(key)) or instance_id and rows[0].get(key)!=instance_id or name and rows[0].get(label)!=name):raise ValueError('质量记录身份不匹配。')
    return rows[0] if rows else None


async def ncr_failure_assignments(instance_id):
    from tools.quality_inspection import wire_int
    if not valid_id(instance_id):raise ValueError('NCR关联查询ID无效。')
    # FieldId 10019 is NonconformanceReport.NCRFailureCodes in the deployed EDM.
    rows=await sql_rows('SELECT TOP 51 a.NonconformanceReportId,a.FieldId,a.Sequence,a.NCRFailureCodesId,'
        'c.NCRFailureCodeName,c.ChangeCount AS FailureCodeChangeCount FROM NonconformanceReportNCRFailure a '
        'LEFT JOIN NCRFailureCode c ON c.NCRFailureCodeId=a.NCRFailureCodesId '
        +f"WHERE a.NonconformanceReportId='{instance_id}' AND a.FieldId=10019 ORDER BY a.Sequence,a.NCRFailureCodesId",51)
    if len(rows)>50:raise ValueError('NCR失败代码超过50个，不能完整维护。')
    for row in rows:
        row['FieldId']=wire_int(row.get('FieldId'),'NCR失败码关联字段')
        row['Sequence']=wire_int(row.get('Sequence'),'NCR失败码顺序')
        if (row.get('NonconformanceReportId')!=instance_id or row.get('FieldId')!=10019
                or type(row.get('Sequence')) is not int or row['Sequence']<0
                or not valid_id(row.get('NCRFailureCodesId'))):raise ValueError('NCR失败代码关联身份/顺序未确认。')
        text(row.get('NCRFailureCodeName'),'现有NCR失败代码')
    if (len({r['Sequence'] for r in rows})!=len(rows)
            or len({r['NCRFailureCodesId'] for r in rows})!=len(rows)
            or len({r['NCRFailureCodeName'].casefold() for r in rows})!=len(rows)):
        raise ValueError('NCR失败代码关联重复或不唯一。')
    if rows!=sorted(rows,key=lambda r:(r['Sequence'],r['NCRFailureCodesId'])):raise ValueError('NCR失败代码顺序不完整。')
    return rows


async def ncr_snapshot(name='',instance_id=None):
    row=await find_record('ncr',name,instance_id)
    if row is None:return None
    assigned=await ncr_failure_assignments(row['NonconformanceReportId'])
    if await find_record('ncr',name,row['NonconformanceReportId'])!=row:raise ValueError('读取失败代码时NCR已变化，请重新查询。')
    return {**row,'failure_code_assignments':assigned}


async def closure_options(body=None,*,service='CloseQualityObject'):
    if service not in ('ResolveCAR','CloseQualityObject'):
        raise ValueError('未知质量解决服务。')
    raw=await request('POST','/api/'+service+'/RequestSelectionValues',base_url=CAMSTAR_SHOPFLOOR_BASE_URL,
        body=body or {},params={'selectionValuesExpression':'ResolutionAction'},response_formatter=raw_json,retry_read_only=True)
    response=json.loads(raw)
    if not isinstance(response,dict):raise ValueError('质量关闭选项响应无效。')
    data=response.get('data',response);selection=data.get('ResolutionAction') if isinstance(data,dict) else None
    if (response.get('error') or response.get('ErrorCode') or not isinstance(selection,dict)
            or data.get('error') or data.get('ErrorCode') or _has_next_link(data)):
        raise ValueError('质量关闭选项未完整返回。')
    rows=selection.get('SelectionValuesEx')
    if not isinstance(rows,list) or not 1<=len(rows)<=100:raise ValueError('质量关闭选项列表无效。')
    for field in ('RecordCount','RowCount'):
        if type(selection.get(field)) not in (int,str) or str(selection[field])!=str(len(rows)):
            raise ValueError('质量关闭选项被截断或数量不符。')
    for row in rows:
        if (not isinstance(row,dict) or type(row.get('Value')) not in (int,str)
                or not re.fullmatch(r'[1-9][0-9]{0,9}',str(row['Value'])) or int(row['Value'])>2147483647):
            raise ValueError('质量关闭动作原码无效。')
        text(row.get('Name'),'关闭动作');text(row.get('Label'),'关闭动作说明',maximum=1000)
    if len({str(r['Value']) for r in rows})!=len(rows) or len({r['Name'] for r in rows})!=len(rows):
        raise ValueError('质量关闭动作重复或不唯一。')
    return rows


TXN_SELECTION = {
    'QualityTxn': 'QualityObject',
    'NCRTxn': 'NonconformanceReport',
    'SamplingLotTxn': 'SamplingLot',
    'UpdateEventDetails': 'Classification',
    'UpdateEventChecklist': 'QualityObject',
}


def transaction_candidates(raw, field, *, row_limit=100, extra_name=None):
    response = json.loads(raw)
    data = response.get('data', response) if isinstance(response, dict) else None
    table = data.get(field) if isinstance(data, dict) else None
    for part in (response, data, table):
        if (not isinstance(part, dict) or _has_next_link(part)
                or any(part.get(k) for k in ('Error', 'error', 'ErrorCode', 'errorCode', 'Errors', 'errors'))):
            raise ValueError('事务候选返回错误或分页。')
    rows = table.get('SelectionValuesEx')
    if (not isinstance(rows, list) or len(rows) > row_limit
            or any(str(table.get(k)) != str(len(rows)) for k in ('RecordCount', 'RowCount'))):
        raise ValueError(f'候选总数缺失、不一致或超过{row_limit}。')
    result, seen = [], set()
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError('候选行无效。')
        names = [text(row[k]) for k in ('Name', field+'Name',extra_name) if k and k in row]
        keys = [row[k] for k in ('InstanceId','InstanceID',field+'Id',field+'ID') if k in row]
        if len(set(names)) != 1 or not keys or not all(valid_id(k) for k in keys):
            raise ValueError('候选名称或ID缺失、无效或有歧义。')
        name, key = names[0], keys[0]
        if len({k.lower() for k in keys}) != 1 or key.lower() in seen:
            raise ValueError('候选ID缺失、无效或重复。')
        seen.add(key.lower())
        result.append(dict(name=name, instance_id=key.lower()))
    return result


@mcp.tool
async def get_quality_transaction_candidates(
    service: Literal['QualityTxn','NCRTxn','SamplingLotTxn','UpdateEventDetails','UpdateEventChecklist'],
    object_name: str | None = None, object_id: str | None = None,
) -> str:
    """只读查询质量事务原生候选，最多100项。NCRTxn须提供原NCR名称和ID，UpdateEventDetails须提供原事件名称和ID以查询分类。
    其余服务不传对象，分别查询质量对象、抽样批或检查表事件。候选不证明可修改或提交，不执行事务。
    """
    try:
        if service not in TXN_SELECTION:
            raise ValueError('不支持的质量事务。')
        field = TXN_SELECTION[service]
        body = {}
        if service in ('NCRTxn', 'UpdateEventDetails'):
            if not valid_id(object_id):
                raise ValueError('须提供原对象16位ID。')
            key = 'nonconformanceReport' if service == 'NCRTxn' else 'qualityObject'
            body[key] = dict(name=text(object_name), instanceId=object_id.lower())
        elif object_name is not None or object_id is not None:
            raise ValueError('该查询不接收对象参数。')
        raw = await request('POST', '/api/'+service+'/RequestSelectionValues',
                            base_url=CAMSTAR_SHOPFLOOR_BASE_URL, body=body,
                            params={'selectionValuesExpression': field}, response_formatter=raw_json,
                            retry_read_only=True)
        rows = transaction_candidates(raw, field)
        return encode(dict(service=service, field=field, candidates=rows, complete=True, ready_for_execution=False))
    except (ValueError, TypeError) as exc:
        return encode(dict(error=str(exc), complete=False, ready_for_execution=False))


@mcp.tool
async def get_quality_closure_options()->str:
    """实时只读CloseQualityObject的ResolutionAction候选及原码。当前仅支持CAPA的Close（无需后续行动）关闭计划；AttachToCAPA/CreateCAPA未开放。候选存在不表示目标可关闭、审批完成或有权限。"""
    try:
        return encode({'options':await closure_options(),'complete':True,'supported_plan_actions':['Close'],
            'target_permission_verified':False,'quality_verdict':None})
    except (ValueError,TypeError,KeyError,AttributeError) as error:return encode({'complete':False,'error':str(error)})


async def container_identity(container_name,instance_id=None):
    name=text(container_name,'容器名')
    if instance_id is not None and not valid_id(instance_id):raise ValueError('容器ID无效。')
    data=json.loads(await get_container_details(name,instance_id,view='status'))
    status=data.get('data',{}).get('ContainerStatusDetails') or {};ref=status.get('Container') or {}
    cid=identifier(ref)
    if data.get('error') or not valid_id(cid) or ref.get('Name')!=name or instance_id is not None and instance_id!=cid:
        raise ValueError('容器身份未确认。')
    return {'name':name,'instanceId':cid},status


async def resolve_reference(kind,name):
    if kind == 'spc_control':raise ValueError(SPC_CONTROL_GUIDANCE)
    entity,revisioned,_=REFERENCES[kind]
    if revisioned:raise ValueError('版本引用须明确版本/ID，不采用名称默认ROR。')
    row=await ReadContext(3).resolve(entity,{'Name':text(name)},revisioned=False)
    if not valid_id(row.get('InstanceID')):raise ValueError('质量参考数据未返回有效ID。')
    return {'name':row['Name'],'instanceId':row['InstanceID']}


@mcp.tool
async def list_quality_references(kind:ReferenceKind,name_contains:str='',offset:int=0,limit:int=20,native_query:bool=False)->str:
    """spc_control 需 native_query=true 执行原生身份查询，权限或持久化拒绝不作空列表。只读质量原因/失败/解决代码、组织分类、处置、抽检计划/测试、自动冻结和SPC配置。固定实体白名单；多取1条判后页。列出原因不证明适用于当前事务；不自动挑选原因，不计算质量结论。"""
    try:
        kind=NCR_ALIASES.get(kind,kind)
        if kind not in REFERENCES:
            extra = ' 生产原因（如 hold/release/scrap/rework/issue/removal/component_defect）请改用 list_production_reasons。'
            raise ValueError('未知参考类型，NCR 使用 ncr_failure、ncr_type、ncr_cause 或 ncr_resolution。' + extra)
        paging(offset,limit);entity,revisioned,_=REFERENCES[kind]
        if native_query:
            from tools.catalog_restricted_reads import spc
            if kind != 'spc_control':
                raise ValueError('原生模式仅用于 spc_control。')
            return encode(await spc('list', offset=offset, limit=limit, name=name_contains))
        if kind == 'spc_control':
            return encode({'source':entity,'complete':False,'supported':False,'error':SPC_CONTROL_GUIDANCE,
                           'next_tool':'get_spc_native_readiness'})
        params={'$top':limit+1,'$skip':offset,'$orderby':'Name,Revision' if revisioned else 'Name',
                '$select':'InstanceID,Name,Description,IsFrozen'+(',Revision,IsRevOfRcd' if revisioned else '')}
        if name_contains:params['$filter']="contains(Name,'"+text(name_contains).replace("'","''")+"')"
        data=await ReadContext(1).get(entity,params=params);rows=data.get('value')
        if not isinstance(rows,list) or any(not isinstance(r,dict) or not valid_id(r.get('InstanceID')) for r in rows):raise ValueError('质量参考列表不完整。')
        more=len(rows)>limit or _has_next_link(data)
        return encode({'source':entity,'rows':rows[:limit],'has_more':more,'next_offset':offset+limit if more else None,'complete':offset==0 and not more})
    except (ValueError,TypeError,KeyError,AttributeError) as error:return encode({'complete':False,'error':str(error)})


@mcp.tool
async def get_quality_reference_details(kind:ReferenceKind,name:str='',revision:str='',instance_id:str|None=None,
                                       use_ror:bool=False,include_details:bool=False,
                                       view:Literal['details','where_used', 'full', 'related', 'deep']='details',native_query:bool=False)->str:
    """spc_control 原生查询传 native_query=true 与 instance_id，仅核实身份。只读质量配置详情。where_used 支持 defect_reason 和 rework_reason 直接引用反查。抽检计划/测试需明确版本、ID或显式ROR。include_details 可展开 SPC 图参数及损失原因组直接成员、子组和默认类型。"""
    kind=NCR_ALIASES.get(kind,kind)
    if view in ("full", "related", "deep"):
        from tools.detail_views import read_view
        return await read_view(get_quality_reference_details, locals())
    try:
        if native_query:
            from tools.catalog_restricted_reads import spc
            if kind != 'spc_control' or view != 'details' or revision or use_ror or include_details:
                raise ValueError('仅支持明确 SPC 实例 ID 的身份核对。')
            return encode(await spc('get', key=instance_id, name=name))
        if view == 'where_used':
            from tools import modeling_usage
            if kind not in modeling_usage.QUALITY or revision or use_ror or include_details:
                raise ValueError('仅支持容器缺陷、返工原因按名称或实例 ID 反查。')
            return encode(await modeling_usage.inspect(modeling_usage.QUALITY[kind], name, instance_id))
        if view != 'details':
            raise ValueError('不支持的质量配置视图。')
        entity,revisioned,expand=REFERENCES[kind];ctx=ReadContext(4)
        if kind == 'spc_control':
            return encode({'source':entity,'complete':False,'supported':False,'error':SPC_CONTROL_GUIDANCE,
                           'next_tool':'get_spc_native_readiness'})
        if instance_id is not None and not valid_id(instance_id):raise ValueError('配置ID无效。')
        if revisioned:ref=bom_ref(name,revision,instance_id,use_ror)
        else:
            if revision or use_ror:raise ValueError('此质量配置不是版本对象。')
            ref={'InstanceID':instance_id} if instance_id else {'Name':text(name)}
            if name:ref['Name']=text(name)
        root=await ctx.resolve(entity,ref,revisioned)
        if kind in ('auto_hold', 'loss_reason_group') or kind == 'spc_chart' and include_details:
            from tools import catalog_modeling
            fields = (tuple(catalog_modeling.DETAIL_COLLECTIONS[entity].values()) if include_details
                      else tuple(expand.split(',')))
            root = await catalog_modeling._expand_catalog_details(ctx, entity, root, fields)
            complete = not _has_next_link(root)
        elif expand:
            expanded=await ctx.get(entity,root['InstanceID'],{'$expand':expand})
            if expanded.get('InstanceID')!=root['InstanceID']:raise ValueError('展开配置身份不符。')
            for field in expand.split(','):
                if not isinstance(expanded.get(field),list):raise ValueError('配置明细未展开。')
                root[field]=expanded[field]
            complete=not _has_next_link(expanded)
        else:complete=True
        if len(json.dumps(root,ensure_ascii=False))>100000:raise ValueError('质量配置超过输出上限，不能完整展示。')
        return encode({'source':entity,'data':root,'complete':complete,'quality_verdict':None,'note':'配置完整不等于动态规则、权限、质量或放行已通过。'})
    except (ValueError,TypeError,KeyError,AttributeError) as error:return encode({'complete':False,'error':str(error)})


async def quality_detail_page(source,offset,limit):
    if source=='defects':
        sql=("SELECT d.ContainerDefectHistoryDetailId,d.ContainerId,c.ContainerName,d.DefectCount,"
             "d.ReasonCodeId,r.DefectReasonName,d.TxnId FROM ContainerDefectHistoryDetail d "
             "LEFT JOIN Container c ON c.ContainerId=d.ContainerId "
             "LEFT JOIN ContainerDefectReason r ON r.DefectReasonId=d.ReasonCodeId")
        key='ContainerDefectHistoryDetailId'
    else:
        sql=("SELECT d.ContainerSampleDataId,d.ContainerId,c.ContainerName,d.CompletedSamples,d.Rejects,"
             "d.AllowedRejects,d.SampleTestId FROM ContainerSampleData d "
             "LEFT JOIN Container c ON c.ContainerId=d.ContainerId WHERE d.Rejects>0")
        key='ContainerSampleDataId'
    rows=await sql_rows(sql+f' ORDER BY d.{key} DESC OFFSET {offset} ROWS FETCH NEXT {limit+1} ROWS ONLY',limit+1)
    if any(not valid_id(r.get(key)) for r in rows) or len({r[key] for r in rows})!=len(rows):
        raise ValueError('质量明细标识缺失或重复。')
    more=len(rows)>limit
    return dict(rows=rows[:limit],has_more=more,next_offset=offset+limit if more else None,
                complete=not offset and not more)


@mcp.tool
async def list_quality_issues(source:Literal['all','defects','ncr','events','rejects']='all',
                              offset:int=0,limit:int=20)->str:
    """全局查询不合格品、缺陷历史、NCR、质量事件和有拒收的抽检任务。无需容器。各来源独立分页，按 source 和 next_offset 续查。拒收是任务累计数，不代表整批拒收，各来源不可相加。"""
    sources=('defects','ncr','events','rejects')
    try:
        paging(offset,limit)
        if source!='all' and source not in sources:raise ValueError('未知质量来源。')
    except ValueError as exc:return encode(dict(error=str(exc),complete=False))
    results={}
    for key in sources if source=='all' else (source,):
        try:
            if key in ('ncr','events'):
                reader=list_nonconformance_reports if key=='ncr' else list_quality_objects
                page=json.loads(await reader(offset=offset,limit=limit))
            else:
                page=await quality_detail_page(key,offset,limit)
            results[key]=page
        except (ValueError,TypeError,KeyError,AttributeError,TimeoutError) as exc:
            results[key]=dict(error=str(exc) or '查询超时',complete=False)
    return encode(dict(sources=results,failed_sources=[k for k,v in results.items() if 'error' in v],
                       more_sources=[k for k,v in results.items() if v.get('has_more')],
                       note='各来源独立分页。拒收为抽检任务累计数，不跨来源合计。'))


@mcp.tool
async def list_nonconformance_reports(container_name:str='',container_instance_id:str|None=None,ncr_status:int|None=None,offset:int=0,limit:int=20)->str:
    """只读有界NCR不合格报告列表，可按明确容器和原始NCRStatus码筛选。固定SQL字段已核对部署元数据；返回原码，不猜状态枚举。多取1条，不把当前页称为全部记录。"""
    try:
        paging(offset,limit);where=[];expected_cid=None
        if container_instance_id and not container_name:raise ValueError('提供容器ID时还需名称核对。')
        if container_name:
            ref,_=await container_identity(container_name,container_instance_id);expected_cid=ref['instanceId'];where.append(f"ContainerId='{expected_cid}'")
        if ncr_status is not None:
            if type(ncr_status) is not int or not 0<=ncr_status<=2147483647:raise ValueError('NCRStatus须为明确非负整数原码。')
            where.append(f'NCRStatus={ncr_status}')
        query=f'SELECT {NCR_COLUMNS} FROM NonconformanceReport'+(' WHERE '+' AND '.join(where) if where else '')
        query+=f' ORDER BY CreationDateGMT DESC,NonconformanceReportId OFFSET {offset} ROWS FETCH NEXT {limit+1} ROWS ONLY'
        rows=await sql_rows(query,limit+1)
        if any(not valid_id(r.get('NonconformanceReportId')) or expected_cid is not None and r.get('ContainerId')!=expected_cid
                or ncr_status is not None and str(r.get('NCRStatus'))!=str(ncr_status) for r in rows):raise ValueError('NCR记录ID/筛选身份不匹配。')
        if len({r['NonconformanceReportId'] for r in rows})!=len(rows):raise ValueError('NCR列表重复，分页不可确认。')
        more=len(rows)>limit
        return encode({'rows':rows[:limit],'has_more':more,'next_offset':offset+limit if more else None,'page_complete':True,'complete':False,'status_mapping':'raw_unverified'})
    except (ValueError,TypeError,KeyError,AttributeError) as error:return encode({'complete':False,'error':str(error)})


@mcp.tool
async def get_nonconformance_report(name:str='',instance_id:str|None=None,include_native_signature_context:bool=False,
        view: Literal["raw", "full", "related", "deep"] = "raw")->str:
    """读取明确NCR当前记录与完整失败码。可明确include_native_signature_context=true，以验证证书的HTTPS只读核对NCRUpdate通用多签/协签契约及原生要求；不采集口令、不产生计划/业务提交。契约缺项返回阻塞，ready_for_execution恒false。"""
    if view in ("full", "related", "deep"):
        from tools.detail_views import read_view
        return await read_view(get_nonconformance_report, locals())
    try:
        if include_native_signature_context:
            from core.signature_channel import verified_channel
            from tools.quality_native_signatures import context
            with verified_channel():
                row=await ncr_snapshot(name,instance_id)
                if row is None:return encode({'data':None,'found':False,'complete':True})
                signature=await context(row)
                return encode({'data':row,'found':True,'complete':True,'native_signature_context':signature,'quality_verdict':None})
        row=await ncr_snapshot(name,instance_id)
        return encode({'data':row,'found':row is not None,'complete':True,'scope':'current_ncr_record','quality_verdict':None})
    except (ValueError,TypeError,KeyError,AttributeError) as error:return encode({'complete':False,'error':str(error)})


@mcp.tool
async def list_quality_objects(category:int|None=None,status:int|None=None,offset:int=0,limit:int=20)->str:
    """只读QualityObject视图有界列表，返回真实Id/Type/Category/Status和组织/责任人等。视图没有名称列，不用ID拼造名称；用get_quality_object_details(instance_id=返回Id)读取详情。category/status为原始整数。"""
    try:
        paging(offset,limit);where=[]
        for field,value in [('Category',category),('Status',status)]:
            if value is not None:
                if type(value) is not int or not 0<=value<=2147483647:raise ValueError('分类/状态须为原始整数。')
                where.append(f'[{field}]={value}')
        query='SELECT Id,[Type],QualityObjectType,Category,Status,Organization,Owner,[Role],PriorityLevel,TriageComplete,ReportedDateGMT FROM QualityObject'
        query+=(' WHERE '+' AND '.join(where) if where else '')+f' ORDER BY ReportedDateGMT DESC,Id OFFSET {offset} ROWS FETCH NEXT {limit+1} ROWS ONLY'
        rows=await sql_rows(query,limit+1)
        if any(not valid_id(r.get('Id')) or category is not None and str(r.get('Category'))!=str(category)
                or status is not None and str(r.get('Status'))!=str(status) for r in rows):raise ValueError('质量对象ID/筛选不匹配。')
        if len({r['Id'] for r in rows})!=len(rows):raise ValueError('质量对象列表重复，分页不可确认。')
        more=len(rows)>limit
        return encode({'rows':rows[:limit],'has_more':more,'next_offset':offset+limit if more else None,'page_complete':True,'complete':False,'scope':'quality_object_view'})
    except (ValueError,TypeError,KeyError,AttributeError) as error:return encode({'complete':False,'error':str(error)})


async def object_details(name='',instance_id=None):
    if instance_id is not None and not valid_id(instance_id):raise ValueError('质量对象ID无效。')
    ref={'instanceId':instance_id} if instance_id else {'name':text(name)}
    if name:ref['name']=text(name)
    raw=await request('POST','/api/QualityObjectInquiry',base_url=CAMSTAR_QUERY_BASE_URL,body={'qualityObject':ref},
        params={'execute':'true','$select':'QualityObject,QualityObjectInquiryDetail','$expand':'QualityObjectInquiryDetail'},response_formatter=raw_json,retry_read_only=True)
    data=json.loads(raw);data=data.get('data',data)
    returned=data.get('QualityObject') or {}
    if (data.get('error') or data.get('ErrorCode') or not valid_id(identifier(returned))
            or instance_id and identifier(returned)!=instance_id or name and returned.get('Name')!=name):raise ValueError('质量对象查询未确认身份。')
    detail=data.get('QualityObjectInquiryDetail')
    if not isinstance(detail,dict) or detail.get('Status') is None or detail.get('Category') is None or _has_next_link(data):raise ValueError('质量对象详情未完整返回。')
    return data


@mcp.tool
async def get_quality_object_details(name:str='',instance_id:str|None=None,
        view: Literal["raw", "full", "related", "deep"] = "raw")->str:
    """固定Query/QualityObjectInquiry读取质量事件/CAR/CAPA等详情。名称/ID核对后返回状态、分类、组织、责任人和审批信息；不把查询当成开启/关闭/放行，不推断角色许可。"""
    if view in ("full", "related", "deep"):
        from tools.detail_views import read_view
        return await read_view(get_quality_object_details, locals())
    try:return encode({'data':await object_details(name,instance_id),'complete':True,'scope':'quality_object_inquiry','quality_verdict':None})
    except (ValueError,TypeError,KeyError,AttributeError) as error:return encode({'complete':False,'error':str(error)})


@mcp.tool
async def get_quality_history(kind:Literal['ncr','quality_object'],name:str,instance_id:str|None=None,start_row:int=1,limit:int=20)->str:
    """固定NCRHistoryInquiry/QualityObjectHistoryInquiry只读历史，start_row从1起、limit=1..100。核对对象引用，不按数组下标盲配历史说明；空页不证明没有事务，不证明本次提交成功。"""
    try:
        name=text(name);paging(start_row-1,limit)
        if type(start_row) is not int or start_row<1:raise ValueError('start_row须为正整数。')
        if instance_id is not None and not valid_id(instance_id):raise ValueError('历史目标ID无效。')
        service,field={'ncr':('NCRHistoryInquiry','nonconformanceReport'),'quality_object':('QualityObjectHistoryInquiry','qualityObject')}[kind]
        ref={'name':name}
        if instance_id:ref['instanceId']=instance_id
        body={field:ref,'resultsetStartRow':start_row,'resultsetSizeLimit':limit,'sortAscending':False,'showFullHistory':True,'showAllTxnTypes':True}
        data=json.loads(await request('POST','/api/'+service,base_url=CAMSTAR_QUERY_BASE_URL,body=body,
            params={'execute':'true','$select':field[0].upper()+field[1:]+',Histories,HistoryDisplayTexts'},response_formatter=raw_json,retry_read_only=True))
        data=data.get('data',data);actual=data.get(field[0].upper()+field[1:]) or {};rows=data.get('Histories');labels=data.get('HistoryDisplayTexts')
        if data.get('error') or data.get('ErrorCode') or actual.get('Name')!=name or not valid_id(identifier(actual)) or instance_id and identifier(actual)!=instance_id:
            raise ValueError('历史对象身份未确认。')
        if not isinstance(rows,list) or len(rows)>limit or _has_next_link(data):raise ValueError('历史页无效/被截断。')
        return encode({'data':data,'page_complete':True,'complete':False,'start_row':start_row,'limit':limit,'has_more':None,
            'next_start_row_to_try':start_row+limit if len(rows)==limit else None,'labels_aligned':isinstance(labels,list) and len(labels)==len(rows),
            'submission_outcome':'unknown','note':'各页不是一致性快照；不解除未知事务占用。'})
    except (ValueError,TypeError,KeyError,AttributeError) as error:return encode({'complete':False,'error':str(error)})


@mcp.tool
async def get_container_quality_context(container_name:str,container_instance_id:str|None=None,offset:int=0,limit:int=20)->str:
    """只读容器冻结计数、质量控制/抽检标志及ContainerSampleData的必采数、已采数、拒收数和计划/测试ID。不是合格判定，不把CurrentHoldCount/采样标志当成完整冻结或放行历史。采样行有界分页。"""
    try:
        paging(offset,limit);ref,_=await container_identity(container_name,container_instance_id);cid=ref['instanceId']
        rows=await sql_rows("SELECT ContainerId,ContainerName,Status,CurrentHoldCount,HoldReasonId,InQualityControl,SamplingRequired,SamplingPassed,SamplingLotId,Qty,ChangeCount FROM Container WHERE ContainerId='"+cid+"'",1)
        if len(rows)!=1 or rows[0].get('ContainerId')!=cid or rows[0].get('ContainerName')!=ref['name']:raise ValueError('质量上下文容器身份变化。')
        samples=await sql_rows('SELECT ContainerSampleDataId,ContainerId,SamplingPlanId,SampleTestId,InspectionLevelId,AQLLevelId,TotalSamplesRequired,CompletedSamples,Rejects,AllowedRejects,InspectAllContQty,InspectAllQtyOnFailure FROM ContainerSampleData '
            +f"WHERE ContainerId='{cid}' ORDER BY ContainerSampleDataId OFFSET {offset} ROWS FETCH NEXT {limit+1} ROWS ONLY",limit+1)
        if any(r.get('ContainerId')!=cid or not valid_id(r.get('ContainerSampleDataId')) for r in samples):raise ValueError('采样上下文父容器不匹配。')
        more=len(samples)>limit
        return encode({'container':ref,'status':rows[0],'sampling_rows':samples[:limit],'page_complete':True,'has_more':more,'next_offset':offset+limit if more else None,
            'complete':False,'quality_verdict':None,'release_authorized':False,'note':'仅当前字段和本页采样数据；不执行采样、扣减、移站或关闭质量对象。'})
    except (ValueError,TypeError,KeyError,AttributeError) as error:return encode({'complete':False,'error':str(error)})
