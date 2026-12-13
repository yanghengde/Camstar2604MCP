"""Write scopes for the projected Modeling catalogs. No implicit delete or revision support."""
from typing import Literal, get_args

from core.catalog_reads import PROJECTED, ReasonMaintenance
from tools import site_policy_catalog as policy

Create = ReasonMaintenance | Literal[
    'CommentTypes', 'ESigCosignReasons', 'LogEntryTypeGroups', 'PortalMenuDefinitions',
    'ActionsMenus', 'ActivityTmpltDisps', 'BonusReasonGroups', 'BonusReasons', 'BuyReasonGroups',
    'BuyReasons', 'CARSeverities', 'Dictionaries', 'FilterTags', 'KPIMatrixs', 'KPITimeframes', 'KPITypes',
    'LogEntryTypes', 'MenuDefinitions', 'MessageCategoryLabels', 'Occupations', 'PortalTabs', 'PriorityCodes',
    'RollupReasonGroups', 'RollupReasons', 'SellReasonGroups', 'SellReasons', 'TextVariables', 'UserLabels', 'WebParts',
]
MetadataOnly = Literal['Computations', 'NamedObjectGroups', 'PortalMessageCategories', 'RevisionedObjectGroups',
                       'SummaryTableDefs', 'UserCodeGroups', 'UserConstants', 'DocumentViewers',
                       'EMailDistributions', 'EMailMessages', 'UIPageFlows', 'UIPreferences', 'UIVirtualPages']
Update = Create | MetadataOnly
CREATABLE = frozenset(value for part in get_args(Create) for value in get_args(part))
UPDATABLE = CREATABLE.union(get_args(MetadataOnly))
LABELS = {'MessageCategoryLabels', 'UserLabels'}
BLOCKED = {
    'ProcessLists': '基类查询返回 2424886，按实际任务清单子类维护。',
    'EmailGroups': '收件人和邮件传输引用未完成身份与回读校验。',
    'SPCChartDefGroups': '尚未核实图分组变动对现有采集计划和隔离测试图的影响。',
    'SPCViolations': '未核实违例参数继承及规则关联，生产越限登记使用专用事务。',
    **dict.fromkeys(('DataTransports', 'SMTPTransports', 'TargetSystems', 'WebServiceTransports'),
                    '传输和目标系统配置需要独立的凭据与连接验证。'),
    **dict.fromkeys(('Applications', 'Bills', 'NamedDataObjectEntitySubEntities', 'ObjectGroups',
                     'RevisionedObjectEntitySubEntities', 'UIProviderComponents', 'UserCodes', 'UserCodeWithWMs'),
                    '现场查询返回 2424886，无法可靠查重及定位。'),
    'MaintenanceReqs': '基类详情被拒绝，请使用实际保养要求子类。',
    'SetSessionFilterTags': '契约将名称及描述标为只读，涉及会话状态。',
    'ModelingESigReqs': '电子签名要求涉及继承及审批控制，未核实专用维护语义。',
    'ExternalPermissions': '外部授权配置缺少权限变更及回读验证。',
    'V4_SystemSecurityGroups': '安全组涉及域身份和权限映射，未核实变更效果。',
    'OperatorLogs': '操作日志关联业务实例，未核实审计记录维护语义。',
    'isImages': '涉及文件与版本关联，未核实文件持久化及回读。',
    **dict.fromkeys(('AIServers', 'FTPTransports', 'MSMQTransports', 'SignalRConfigurations'),
                    '连接配置需要专用地址、凭据及脱敏回读校验。'),
}
CREATE_LIMITS = {
    'DocumentViewers': '未核实查看器命令行与工作目录部署条件。',
    'EMailDistributions': '员工、角色及外部收件人尚未完成组合校验。',
    'EMailMessages': '须单独核实发件人、主题与模板字段。',
    **dict.fromkeys(('UIPageFlows', 'UIPreferences', 'UIVirtualPages'), '界面布局及子项配置未核实。'),
    'Computations': '需核实计算表达式、结果类型及参数。',
    'UserConstants': '需核实变量表达式和数据类型。',
    'SummaryTableDefs': '创建需要 SQL 与目标表，当前仅支持修改描述和备注。',
    'PortalMessageCategories': '创建需要通知映射及区间校验。',
    'NamedObjectGroups': '未确定成员的具体命名对象类型。',
    'RevisionedObjectGroups': '未确定版本化成员类型及 ROR 语义。',
    'UserCodeGroups': '成员目录 UserCodes 现场查询不可用。',
}


def reason(entity, method):
    if entity not in PROJECTED:
        raise ValueError('不在本批目录范围。')
    if entity in BLOCKED:
        return BLOCKED[entity]
    if method == 'POST':
        return CREATE_LIMITS.get(entity)
    if method != 'PUT':
        raise ValueError('只接受创建或修改。')
    return None


def writable(entity, method):
    if reason(entity, method):
        return set()
    allowed = {'description', 'notes'}
    if method == 'POST':
        allowed.add('name')
    if entity in policy.EXTRA_GROUPS:
        allowed |= policy.defect_fields(entity, method) - {'name'}
    if entity == 'PriorityCodes':
        allowed.add('relativePriority')
    if entity in LABELS:
        allowed.add('labelValue')
    return allowed


def scope(entity, method, schema):
    props = schema['properties']
    fields = sorted(k for k in writable(entity, method) if k in props and not props[k].get('readOnly'))
    note = reason(entity, method)
    if not note and method == 'POST' and set(schema.get('required', ())) - set(fields):
        note = '现场契约新增了尚未支持的必填字段。'
    return {'write_enabled': bool(fields) and not note, 'writable_fields': fields if not note else [],
            'support_note': note or '仅限所列字段，修改须核实实例 ID 与原名称。'}


def validate(entity, method, body, schema):
    rule = scope(entity, method, schema)
    if not rule['write_enabled'] or body.keys() - set(rule['writable_fields']):
        raise ValueError('此操作仅开放 ' + ', '.join(rule['writable_fields']) + '。')
    if entity in LABELS and 'labelValue' in body and not (body['labelValue'] or '').strip():
        raise ValueError('标签内容不可为空。')
    if 'relativePriority' in body and type(body['relativePriority']) is not int:
        raise ValueError('相对优先级须为整数。')
    if method == 'POST' and entity in LABELS and 'labelValue' not in body:
        raise ValueError('创建标签须提供 labelValue。')
