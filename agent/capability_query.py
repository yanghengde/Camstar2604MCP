"""Capability questions must refresh discovery instead of reusing old answers."""
import re
import json
import html

from agent.context_budget import _discovery_view
from core.user_errors import diagnostic_text
from config import AGENT_CAPABILITY_FAST_REPLY


BUSINESS_CAPABILITIES = (
    ('工单与容器', (
        ('get_mfgorder_production_summary', '查询工单进度、完工量和关联容器'),
        ('get_container_details', '查询容器状态与当前位置'),
        ('prepare_production_station_transition', '准备进站、移站和关闭操作'),
    )),
    ('工艺与主数据', (
        ('get_workflow_structure', '查看工艺路线、步骤及分支'),
        ('list_specs', '查询规格'),
        ('list_operations', '查询工序'),
        ('list_products', '查询产品'),
        ('update_catalog_item', '维护已接入的配置'),
    )),
    ('物料与用料', (
        ('get_component_requirement', '核对当前用料需求'),
        ('prepare_component_issue', '准备投料与补投'),
        ('prepare_component_correction', '准备适用场景的退料和换料'),
    )),
    ('质量与数据采集', (
        ('list_quality_objects', '查询质量事件和处理进度'),
        ('get_container_inspection_tasks', '查询检验任务'),
        ('get_spc_parameter_trend', '查看参数趋势'),
        ('get_container_collection_history', '查询采集历史'),
    )),
    ('生产活动与业务流程', (
        ('get_production_activity', '查询生产活动节点'),
        ('prepare_recipe_execution', '准备配方批次指令及首次全量发料'),
        ('prepare_production_activity', '准备生产活动执行和下一步流转'),
        ('prepare_activity_checklist', '为流程活动分配检查表'),
        ('get_change_package_context', '查询变更包身份、流程和成员'),
        ('prepare_change_package', '准备创建、更新变更包及维护成员'),
        ('prepare_change_package_status', '准备单个空变更包重开、关闭或作废'),
        ('prepare_change_package_status_batch', '准备批量空变更包重开、关闭或作废'),
        ('prepare_business_process_move', '准备空包或含直接成员变更包的流程移站'),
    )),
    ('设备与维修', (
        ('get_resource_operational_state', '查询设备状态'),
        ('get_maintenance_class_activation', '核对维护类成员与要求关联'),
        ('prepare_resource_class_activation', '准备整类保养要求启停'),
        ('prepare_resource_hv_setup', '准备设备首次单槽 HV 上料'),
        ('prepare_resource_activation', '准备启停保养要求'),
        ('prepare_resource_maintenance_completion', '准备登记已完成的简单保养'),
        ('prepare_resource_log_entry', '登记设备操作日志'),
        ('prepare_part_lifecycle', '准备零件创建、数量设置与部分报废'),
        ('get_resource_part_request', '查询单行备件申请'),
        ('prepare_resource_part_request', '准备备件申请、分配、变更、取消、领用和完结'),
        ('prepare_resource_repair', '准备维修开单、派工、接单、计时和完工'),
        ('get_resource_history', '查询设备事务历史'),
    )),
    ('工单和产品挂起', (('prepare_object_hold', '准备工单或固定产品版本挂起、解除'),)),
    ('发运、标签与附件', (
        ('prepare_production_event_labels', '准备生产事件批量标签首印'),
        ('prepare_nonconformance_report', '准备 NCR 单张标签首印或原队列补印'),
        ('prepare_quality_lifecycle_action', '准备生产事件单张首印、质量事件单张标签首印或按原历史补印'),
        ('prepare_container_auxiliary_action', '准备容器备注修改、发运、标签打印与补打、XShare 文档挂接及普通附件挂接与移除'),
        ('get_container_auxiliary_history', '查询相关历史'),
    )),
    ('查询与导入', (
        ('run_camstar_read_template', '批量查询工单计划与实际开工日期'),
        ('preview_workflow_import', '预览 Excel 工艺路线导入'),
    )),
)


FIELD_VALIDATED_CAPABILITIES = (
    ('G02', '吞吐量与整单报工', (
        'prepare_container_throughput', 'execute_container_throughput',
        'prepare_production_station_transition', 'execute_production_station_transition',
    ), '部分吞吐、分步进出站、工单进度、两类不良处置和良品关联、分别统计人工分钟与自动历时，以及过站触发整单生产完成。',
       '目前采用分步进站、报工和移站。复杂父子容器、返工、签名及必填采集路线尚待验收。'),
    ('G06', 'BOM 维护', (
        'prepare_bom_change', 'execute_bom_change', 'prepare_product_bom_binding', 'compare_bom_versions',
    ), '标准 BOM 基础与明细维护、复制升版、关联产品和比较版本。',
       '资源 BOM、幻影 BOM、整份删除和替代料表写入已接入，待现场验收。既有工单及容器用料清单的批量迁移尚未接入。'),
    ('G07', '设备主数据与资源生产事务', (
        'prepare_resource_change', 'prepare_resource_activation', 'prepare_resource_setup',
        'prepare_resource_throughput', 'prepare_resource_collection', 'execute_resource_change',
    ), '设备创建与修改、启用或停用日期型保养要求、停机与恢复、记录带明确单位的主副吞吐量，以及普通设备点检落账。',
       '分组采集暂不可提交。父子设备级联、零件/HV、删除、状态模型迁移和现场维修任务执行不在已验收范围。'),
    ('G10', '多成员抽样批报废', (
        'prepare_sampling_lot_scrap', 'execute_quality_transaction',
    ), '两成员现场样本经整批报废后归零关闭，保留成员归属与批级任务，并核对了原生批及成员历史。',
       '工具适用于 1–20 个符合条件的基础成员。复杂签名、全检组合和其他故障下的整批回滚仍需单独验证。'),
    ('G04', '模式2首次完整投料', (
        'prepare_bulk_component_issue', 'issue_components', 'reconcile_component_issue',
    ), '单来源批量投料已实际提交并核对来源扣减、目标发料和原生历史。',
       '部分量、补投和替代料等后续扩展单独验收。'),
    ('G09', '父子层级与跟踪载具数量损失', (
        'prepare_related_container_quantity_loss', 'reconcile_quality_execution',
    ), '六笔现场事务覆盖子容器部分或全量损失、父子树全量级联及跟踪载具处理。',
       '无载具层级叶容器的双单位部分扣量已接入，仍待现场写入验收。'),
    ('G11', '计数检验扣量与累计', (
        'prepare_container_inspection', 'execute_quality_transaction',
    ), '五笔现场事务覆盖首次和续检扣量、多组不良、多原因及扣至零。',
       '全检转换、测量组合和关联事件创建仍待现场验收。'),
    ('G12', 'MES 原始趋势与本地 I-MR', (
        'get_spc_parameter_trend', 'analyze_spc_history',
    ), '使用真实 MES 历史验证了参数趋势和本地 I-MR，从问答到页面出图。',
       '原生 SPC 引擎、实际控制限和自动处置仍待联调。'),
)


EXTENDED_CAPABILITIES = (
    ('G03', '容器关闭与非标准移站', ('prepare_production_station_transition', 'execute_production_station_transition')),
    ('G04', '物料投料模式', ('prepare_component_issue',)),
    ('G05', '退料、替换与分配', ('prepare_component_correction', 'prepare_bulk_component_issue')),
    ('G08', '设备保养与维修', ('prepare_resource_maintenance_completion', 'prepare_resource_repair')),
    ('G11', '高级抽样检验', ('prepare_container_inspection', 'prepare_inspection_quality_event')),
    ('G12', '现场 SPC', ('get_spc_native_readiness', 'analyze_spc_history')),
    ('G13', '日期委托', ('list_approval_date_delegations', 'prepare_quality_approval_delegation_batch')),
    ('G15', '质量事件生命周期', ('prepare_quality_event_draft_deletion', 'prepare_quality_event_checklist_assignment')),
    ('G16', '文档集与附件', ('get_spec_documents', 'verify_document_upload', 'prepare_container_auxiliary_action', 'prepare_quality_process_object')),
    ('G18', '生产计时器', ('get_container_auxiliary_history', 'prepare_container_auxiliary_action')),
    ('G22', '容器拆合与层级', ('prepare_container_association', 'reconcile_container_transfer_plan')),
    ('G09', '容器数量损失', ('prepare_related_container_quantity_loss', 'reconcile_quality_execution')),
    ('G20', '单位与基础资料', ('get_uom', 'get_uom_conversion', 'delete_uom')),
)


def needs_capability_refresh(messages):
    start = max((i for i, m in enumerate(messages) if m.get('role') == 'user'), default=-1)
    if start < 0:
        return False
    text = str(messages[start].get('content', ''))
    intent = re.search(r'你(?:目前|现在|当前)?(?:具备|有|支持|能做).{0,15}(?:能力|功能|什么|哪些)|'
                       r'(?:能力|功能)(?:目录|清单|列表|介绍)|(?:介绍|列出|更新|刷新).{0,12}能力|'
                       r'哪些能力.{0,10}(?:未完成|没完成|待验收|未接入|没封装|没有封装)|'
                       r'能力.{0,10}(?:写部分|标为部分|标成部分)|'
                       r'(?:已经?|现场|通过).{0,8}验收.{0,6}(?:能力|范围)|'
                       r'(?:支持|查看).{0,6}哪些(?:业务|操作|能力|功能)|'
                       r'what can you do|your capabilities', text, re.I)
    return bool(intent) and not any(m.get('role') == 'tool' and m.get('name') == 'get_capabilities'
                                    for m in messages[start+1:])


async def read_capability_directory(messages, selected_tools, lookup):
    """Application-owned read, before inference; no provider forced tool choice.

    This executes the real local tool. Do not invent an assistant tool call or
    reasoning_content: thinking providers require their own continuation data.
    """
    if not needs_capability_refresh(messages) or not any(
            t['function']['name'] == 'get_capabilities' for t in selected_tools):
        return ''
    try:
        tool = lookup('get_capabilities')
        if tool is None:
            raise ValueError('本地能力目录工具不可用。')
        return await tool()
    except Exception as exc:
        return json.dumps({'complete': False, 'error': diagnostic_text(exc)}, ensure_ascii=False)


def capability_context(raw):
    if not raw:
        return ''
    # Reuse the same bounded projection as actual directory tool responses.
    # Raw source remains in graph state; provider messages contain no fake tool exchange.
    projected = _discovery_view({'role': 'tool', 'name': 'get_capabilities', 'content': raw})['content']
    return ('以下是应用在本轮推理前实际读取的能力目录证据，仅用于回答本次能力问题。'
            '本轮已经刷新目录，无需重复读取；若包含error或不可用说明，必须说明无法完整核实，不能沿用旧答案。'
            '按 status_label 和具体场景陈述已接入与已验收范围；status 是整项记录的分类。'
            '不显示处理时长或历史核查日期；不把工具注册等同现场验收。\n' + projected)


def render_capability_overview(message, raw):
    """Render only an unambiguous generic overview from actual registry data.

    Detailed, domain-specific and gap questions use the full directory.
    """
    if not AGENT_CAPABILITY_FAST_REPLY or not needs_capability_refresh([{'role': 'user', 'content': message}]):
        return None
    if re.search(r'详细|参数|schema|对比|比较|为什么|如何|接口|原理|只|仅|特别|重点|针对|关于|方面|'
                 r'质量|工单|产品|资源|采集|物料|设备|容器|工艺|路线|审批|检验|生产|BOM|SPC|'
                 r'SQL|JSON|英文|English|格式|不要|修改|修复|代码|开发|文件|调整|设置|'
                 r'尚不支持|不支持哪些|尚未完成|没完成|未完成|现场验收|已验收|待验收|缺口|未接入|没封装|没有封装|具体限制|写部分|标为部分|标成部分', message, re.I):
        return None
    try:
        data = json.loads(raw)
        if data.get('error') or not isinstance(data.get('groups'), list):
            return None
        gaps = data['capability_gaps']
        if gaps.get('available') is False or not isinstance(gaps.get('items'), list):
            return None
        available = {tool['name'] for group in data['groups'] for tool in group['tools']
                     if tool.get('status') != 'disabled'}
        if not available:
            return None

        def cell(value):
            return html.escape(re.sub(r'(?:于)?20\d\d-\d\d-\d\d', '', str(value))).replace('|', '\\|').replace('\n', '<br>')

        business_rows = []
        for title, operations in BUSINESS_CAPABILITIES:
            supported = [description for tool, description in operations if tool in available]
            if supported:
                business_rows.append('| ' + cell(title) + ' | ' + cell('，'.join(supported) + '。') + ' |')
        if not business_rows:
            return None
        lines = ['# 系统能力', '', '在聊天中可以查询 MES 资料、维护配置，并为支持的现场事务准备操作。', '',
                 '| 业务场景 | 可以做什么 |', '|---|---|', *business_rows]
        if data.get('freshness', {}).get('reload_required'):
            lines += ['', '部分功能更新将在服务重新加载后可用。']
        modeling = gaps.get('modeling_overview', [])
        if modeling:
            lines += ['', '<details><summary>查看可维护的配置</summary>', '']
            for item in modeling:
                lines.append('- **' + cell(item['title']) + '**。' + cell(item['summary']))
            lines += ['', '</details>']
        validated = {item['id'] for item in gaps['items'] if item.get('status') in ('implemented', 'partial')}
        validated_rows = [f'| {cell(title)} | {cell(scope)} | {cell(boundary)} |'
                          for key, title, tools, scope, boundary in FIELD_VALIDATED_CAPABILITIES
                          if key in validated and available.issuperset(tools)]
        if validated_rows:
            lines += ['', '<details><summary>查看已通过现场验收的范围</summary>', '',
                      '| 能力 | 已验收范围 | 适用边界 |', '|---|---|---|', *validated_rows,
                      '', '</details>']
        extended = {item['id']: item for item in gaps['items']
                    if item.get('status') in ('partial', 'validation_pending')}
        extended_rows = []
        for key, title, tools in EXTENDED_CAPABILITIES:
            item = extended.get(key)
            if item and available.issuperset(tools):
                extended_rows.append(f"| {cell(title)} | {cell(item['current'])} | {cell(item['missing'])} |")
        if extended_rows:
            lines += ['', '<details><summary>查看已接入能力及后续验证</summary>', '',
                      '| 能力 | 当前可做 | 后续验证与边界 |', '|---|---|---|', *extended_rows, '', '</details>']
        lines += ['', '能否提交取决于 MES 权限、现场配置和对象状态。预览后可根据提示核对条件及提交结果。']
        return '\n'.join(lines)
    except (ValueError, TypeError, KeyError, AttributeError):
        return None
