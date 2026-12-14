"""Capability questions must refresh discovery instead of reusing old answers."""
import re
import json
import html

from agent.context_budget import _discovery_view
from core.user_errors import diagnostic_text
from config import AGENT_CAPABILITY_FAST_REPLY


BUSINESS_CAPABILITIES = (
    ('工单与开工', (
        ('get_mfgorder_production_summary', '查询工单进度、完工量和关联容器'),
        ('check_mfgorder_readiness', '检查开工条件'),
        ('container_start', '按工单启动容器'),
    )),
    ('过站与报工', (
        ('get_container_details', '查看容器状态和位置'),
        ('prepare_production_station_transition', '准备进站、移站和关闭'),
        ('prepare_container_throughput', '准备分次报工'),
        ('get_production_worktime', '核对人工工时和生产历时'),
    )),
    ('容器拆合与挂起管理', (
        ('prepare_container_split', '准备拆分容器'),
        ('prepare_container_combination', '准备合批'),
        ('prepare_object_hold', '准备工单或指定版本产品的挂起与解除'),
    )),
    ('工艺与主数据', (
        ('get_product_process', '查看产品工艺'),
        ('get_workflow_structure', '核对路线步骤和分支'),
        ('list_specs', '查询规格'),
        ('list_operations', '查询工序'),
        ('update_catalog_item', '修改已接入的配置'),
    )),
    ('BOM 与用料', (
        ('compare_bom_versions', '比较 BOM 版本'),
        ('prepare_bom_change', '准备修改用料清单'),
        ('get_component_requirement', '核对用料需求'),
        ('prepare_component_issue', '准备投料和补投'),
        ('prepare_component_correction', '准备退换料'),
    )),
    ('检验与质量处理', (
        ('get_container_inspection_tasks', '查看检验任务'),
        ('prepare_container_inspection', '准备登记检验结果'),
        ('list_quality_objects', '跟踪质量事件'),
        ('prepare_nonconformance_report', '准备不合格报告'),
        ('prepare_quality_approval_decision', '准备审批意见'),
    )),
    ('数据采集与 SPC', (
        ('collect_container_data', '录入容器采集数据'),
        ('get_container_collection_history', '查询采集历史'),
        ('get_spc_parameter_trend', '查看参数趋势'),
        ('analyze_spc_history', '在本地分析控制图'),
    )),
    ('生产活动与配方', (
        ('get_production_activity', '查看当前活动节点'),
        ('prepare_recipe_execution', '准备配方批次指令和首次全量发料'),
        ('prepare_production_activity', '准备执行活动和流转'),
        ('prepare_activity_checklist', '准备分配检查表'),
    )),
    ('变更包管理', (
        ('get_change_package_context', '查询流程、成员和变更包决策候选'),
        ('prepare_change_package', '准备创建或更新变更包'),
        ('list_export_import_queue', '按状态分页查看本地导入导出任务及队列锁数量'),
        ('get_transaction_reversal_context', '核对容器或设备冲销关联历史'),
        ('get_remote_start_context', '核对跨站开工本地证据'),
        ('get_inline_spc_context', '检查采集定义关联的 SPC 图组风险'),
        ('get_page_role_permissions', '核对门户角色直接权限及候选'),
        ('prepare_model_transfer', '准备建模对象本地导出或新增 UOM 导入'),
        ('prepare_signalr_broadcast', '准备单组 SignalR 通知'),
        ('get_export_import_progress', '查询本地导入导出进度、队列、控制候选和单项导入集'),
        ('prepare_export_import_control', '准备本地导入导出任务停止、恢复或重启'),
        ('get_change_package_deployment', '查询变更包目标部署跟踪和激活状态'),
        ('prepare_change_package_deployment', '准备变更包首次部署、失败整头重新处理或本地激活'),
        ('prepare_change_package_approval', '准备变更包首次审批路由或撤销'),
        ('prepare_change_package_status', '准备单个空包的状态变更'),
        ('prepare_change_package_status_batch', '准备批量变更空包状态'),
        ('prepare_business_process_move', '准备流程移站'),
    )),
    ('设备与保养', (
        ('get_resource_operational_state', '查询设备状态'),
        ('get_resource_history', '查看设备历史'),
        ('prepare_resource_activation', '准备启停保养要求'),
        ('prepare_resource_maintenance_completion', '准备登记简单保养结果'),
        ('get_rpt_control_limits', '查询工厂剩余加工时间 RPT 控制限和队列'),
        ('prepare_rpt_control_limits_update', '准备 RPT 月度单项控制限更新'),
        ('get_mfg_operation_comments', '查询生产准备备注历史'),
        ('prepare_mfg_operation_comment', '准备追加工单设备步骤备注'),
        ('prepare_resource_log_entry', '准备记录操作日志'),
    )),
    ('维修与备件', (
        ('prepare_resource_repair', '准备维修开单、派工、接单、计时和完工'),
        ('get_resource_part_request', '查询备件申请'),
        ('prepare_resource_part_request', '准备申请、分配和领用备件'),
    )),
    ('发运、附件与标签', (
        ('prepare_container_auxiliary_action', '准备容器发运、附件挂接与移除、标签打印与补打'),
        ('get_production_event_label_context', '查询生产事件原标签、模板版本和补印队列'),
        ('prepare_production_event_labels', '准备生产事件批量标签首印'),
        ('prepare_quality_lifecycle_action', '准备质量事件标签首印或补印'),
    )),
    ('查询与导入', (
        ('run_camstar_read_template', '批量核对工单计划与实际开工日期'),
        ('execute_camstar_read_plan', '关联汇总已支持的查询结果'),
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
                actions = []
                for description in supported:
                    if actions and actions[-1].startswith('准备') and description.startswith('准备'):
                        actions[-1] += '、' + description.removeprefix('准备')
                    else:
                        actions.append(description)
                business_rows.append('| ' + cell(title) + ' | ' + cell('，'.join(actions) + '。') + ' |')
        if not business_rows:
            return None
        lines = ['# 系统能力', '', '可以直接用工单号、容器号或设备名提问。表中的“准备”表示生成操作计划，尚未提交到 MES。', '',
                 '| 业务场景 | 可以做什么 |', '|---|---|', *business_rows]
        if data.get('freshness', {}).get('reload_required'):
            lines += ['', '部分功能更新将在服务重新加载后可用。']
        modeling = gaps.get('modeling_overview', [])
        if modeling:
            lines += ['', '<details><summary>查看可维护的配置</summary>', '']
            categories = {}
            for item in modeling:
                categories.setdefault(item.get('category') or '其他配置', []).append(item)
            for category, items in categories.items():
                lines += ['**' + cell(category) + '**', '']
                for item in items:
                    lines.append('- **' + cell(item['title']) + '**　' + cell(item['summary']))
                lines.append('')
            lines += ['', '</details>']
        validated = {item['id'] for item in gaps['items'] if item.get('status') in ('implemented', 'partial')}
        validated_rows = {key: f'| {cell(title)} | {cell(scope)} | {cell(boundary)} |'
                          for key, title, tools, scope, boundary in FIELD_VALIDATED_CAPABILITIES
                          if key in validated and available.issuperset(tools)}
        if validated_rows:
            lines += ['', '<details><summary>查看已通过现场验收的范围</summary>', '',
                      '| 能力 | 已验收范围 | 适用边界 |', '|---|---|---|', *validated_rows.values(),
                      '', '</details>']
        extended = {item['id']: item for item in gaps['items']
                    if item.get('status') in ('partial', 'validation_pending')}
        extended_rows = []
        for key, title, tools in EXTENDED_CAPABILITIES:
            item = extended.get(key)
            if item and available.issuperset(tools):
                current = item['current']
                # Omit the acceptance recap only when the same evidence is shown above.
                if key in validated_rows:
                    first, _, remainder = current.partition('。')
                    if remainder.strip() and re.search(r'已现场验收|已完成六笔限定现场验收|已有5笔现场验收|已通过问答到页面的端到端验证', first):
                        current = remainder
                extended_rows.append(f"| {cell(title)} | {cell(current)} | {cell(item['missing'])} |")
        if extended_rows:
            lines += ['', '<details><summary>查看已接入能力及后续验证</summary>', '',
                      '| 能力 | 当前可做 | 后续验证与边界 |', '|---|---|---|', *extended_rows, '', '</details>']
        lines += ['', '能否提交取决于 MES 权限、现场配置和对象状态。提交后请核对结果，状态不明时请勿重复提交。']
        return '\n'.join(lines)
    except (ValueError, TypeError, KeyError, AttributeError):
        return None
