"""Write scopes for the projected Modeling catalogs. No implicit delete or revision support."""
from typing import Literal, get_args

from core.catalog_reads import PROJECTED, ReasonMaintenance
from tools import site_policy_catalog as policy, catalog_definitions as definitions

BasicCreate = Literal['NamedObjectGroups', 'RevisionedObjectGroups', 'UserCodeGroups', 'DocumentViewers',
                      'EMailDistributions', 'UIPageFlows', 'UIPreferences', 'UIVirtualPages']
BASIC_CREATE = frozenset(get_args(BasicCreate))
NEW_CREATE = BASIC_CREATE | {'EMailMessages'}
MAIL_FIELDS = {'sender': 'Sender', 'subject': 'Subject', 'message': 'Message'}
Create = ReasonMaintenance | BasicCreate | definitions.Definition | Literal[
    'EMailMessages',
    'CommentTypes', 'ESigCosignReasons', 'LogEntryTypeGroups', 'PortalMenuDefinitions',
    'ActionsMenus', 'ActivityTmpltDisps', 'BonusReasonGroups', 'BonusReasons', 'BuyReasonGroups',
    'BuyReasons', 'CARSeverities', 'Dictionaries', 'FilterTags', 'KPIMatrixs', 'KPITimeframes', 'KPITypes',
    'LogEntryTypes', 'MenuDefinitions', 'MessageCategoryLabels', 'Occupations', 'PortalTabs', 'PriorityCodes',
    'RollupReasonGroups', 'RollupReasons', 'SellReasonGroups', 'SellReasons', 'TextVariables', 'UserLabels', 'WebParts',
]
MetadataOnly = Literal['SummaryTableDefs']
Update = Create | MetadataOnly
CREATABLE = frozenset(value for part in get_args(Create) for value in get_args(part))
PREFLIGHT_CREATE = NEW_CREATE | definitions.ENTITIES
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
    'SummaryTableDefs': '创建需要 SQL 与目标表，当前仅支持修改描述和备注。',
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
        allowed.update(definitions.FIELDS.get(entity, {}))
        if entity == 'EMailMessages':
            allowed.update(MAIL_FIELDS)
    if entity in policy.EXTRA_GROUPS:
        allowed |= policy.defect_fields(entity, method) - {'name'}
    if entity == 'PriorityCodes':
        allowed.add('relativePriority')
    if entity in LABELS:
        allowed.add('labelValue')
    return allowed


def scope(entity, method, schema, schemas=None):
    props = schema['properties']
    fields = sorted(k for k in writable(entity, method) if k in props and not props[k].get('readOnly'))
    note = reason(entity, method)
    hint = '仅限所列字段，修改须核实实例 ID 与原名称。'
    if method == 'POST' and entity in NEW_CREATE:
        required = {'name'}
        hint = '仅创建基础记录，不设置分组成员、收件人、查看器命令、页面布局或代码。'
        if entity == 'EMailMessages':
            required.update(('sender', 'subject'))
            hint = '创建邮件模板须提供 name、sender、subject，可选 message。不会发送邮件。'
        if not required.issubset(fields) or any(props[k].get('type') != 'string' for k in fields):
            note = '现场创建契约缺少预期的文本字段。'
    extra = {}
    supported = set(fields)
    if method == 'POST' and entity in definitions.ENTITIES:
        note = definitions.contract(entity, schema, fields, schemas or {})
        extra = definitions.describe(entity)
        if entity == definitions.PORTAL:
            supported.add(definitions.MAP + '-Expanded')
            hint = '使用原始 categoryNotificationMap 和 notificationTypes 数组，不同时提交展开字段。'
        else:
            hint = '仅保存表达式文本，不在本地执行或验证运行结果。'
    if not note and method == 'POST' and set(schema.get('required', ())) - supported:
        note = '现场契约新增了尚未支持的必填字段。'
    return {'write_enabled': bool(fields) and not note, 'writable_fields': fields if not note else [],
            'support_note': note or hint, **extra}


def validate(entity, method, body, schema, schemas=None):
    rule = scope(entity, method, schema, schemas)
    if not rule['write_enabled'] or body.keys() - set(rule['writable_fields']):
        raise ValueError('此操作仅开放 ' + ', '.join(rule['writable_fields']) + '。')
    if method == 'POST' and entity in definitions.ENTITIES:
        definitions.validate(entity, body)
    if method == 'POST' and entity == 'EMailMessages':
        for key in ('sender', 'subject'):
            value = body.get(key)
            if not isinstance(value, str) or not value.strip() or any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
                raise ValueError(key + ' 须为非空单行文本。')
    if entity in LABELS and 'labelValue' in body and not (body['labelValue'] or '').strip():
        raise ValueError('标签内容不可为空。')
    if 'relativePriority' in body and type(body['relativePriority']) is not int:
        raise ValueError('相对优先级须为整数。')
    if method == 'POST' and entity in LABELS and 'labelValue' not in body:
        raise ValueError('创建标签须提供 labelValue。')
