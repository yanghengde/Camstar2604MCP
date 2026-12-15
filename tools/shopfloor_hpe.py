"""Explicit HPE variants. Never initialize DB services to preview them."""
from core.modeling_payload import normalize_modeling_payload
from tools.component_corrections import native_contract

START = ('Start_ChildContainers', 'Start_IssueConditions')
TABLES = {
    'DBStart': START, 'DBStartSimple': START,
    'DBClose': ('CloseContainer',),
    'DBRenameContainers': ('ContainerRenameTemp', 'ContainerRenameTemp_Detail'),
    'DBAssociate': ('AssociateContainerTemp', 'AssociateFindAllChildTemp', 'EventsTemp', 'UpdateEventsTemp'),
    'DBDisassociate': ('Selected_Tbl', 'container_tbl', 'containerdetail_tbl', 'existingtimer_tbl',
                       'steppasscout_tbl', 'timer_tbl'),
    'DBRPTControlLimitsUpdate': ('RPTLoop', 'RPTLoopNormalized', 'RPTLoopToUpdate'),
}


def joined(names):
    if (not 1 <= len(names) <= 8 or any(not isinstance(n, str) or not n or n.strip() != n
            or '|' in n or not n.isprintable() for n in names)
            or len(set(n.casefold() for n in names)) != len(names)):
        raise ValueError('HPE 名称须唯一且不可含竖线、控制字符或首尾空白。')
    return '|'.join(names)


async def guard(service, body):
    schema, schemas = await native_contract(service)
    if (set(schema.get('required', ())) - body.keys()
            or normalize_modeling_payload(service, body, schema, schemas, strict=True) != body):
        raise ValueError('HPE 写入契约不匹配。')
    await check_tables(service)


async def check_tables(service):
    from tools import production_reporting as p
    checks = ' OR '.join(f"OBJECT_ID(N'tempdb..##{name}') IS NOT NULL" for name in TABLES[service])
    rows = await p.query_rows(f'SELECT CASE WHEN {checks} THEN 1 ELSE 0 END AS Busy')
    if len(rows) != 1 or p.sql_number(rows[0]['Busy'], 'HPE 临时表', integer=True) != 0:
        raise ValueError('HPE 全局临时表占用或状态未知。请核实独占窗口。')


def start(service, body, names):
    if len(names) < 3:
        raise ValueError('HPE 组开工限 2 至 7 个子容器。')
    joined(names)
    body.update(isIndividualContainer=False, printLabels=False)
    if service == 'DBStartSimple':
        body['details'].pop('childContainers')
        body['containerNamesStr'] = joined(names[1:])


async def family(snap):
    from tools import production_reporting as p
    refs = snap['body']['childContainers']
    parent = snap['body']['container']
    joined([parent['name'], *(r['name'] for r in refs)])
    ids = ','.join("'" + p.identifier(r['instanceId']) + "'" for r in [parent, *refs])
    if await p.query_rows(f"SELECT TOP 1 TimerId FROM Timer WHERE ParentId IN ({ids}) "
                          f"OR ParentId IN (SELECT CurrentStatusId FROM Container WHERE ContainerId IN ({ids}))"):
        raise ValueError('HPE 装拆箱不支持关联计时器。')
    for link in snap['children']:
        node = link['child']
        if any(r.get('ParentContainerId') == node['id'] for r in node['family']):
            raise ValueError('HPE 仅允许叶子容器。')
    service = 'DB' + snap['operation']
    body = dict(container=parent, containerNamesStr=joined([r['name'] for r in refs]), printLabels=False)
    if service == 'DBDisassociate':
        body['disassociateAll'] = False
    else:
        body['childCount'] = len(refs)
    await guard(service, body)
    return dict(snap, body=body, db_service=service, query_environment=p.CAMSTAR_QUERY_BASE_URL.rstrip('/'))
