"""Declarative business recipes over the same generic read executor."""
from datetime import datetime, timezone
import re
from zoneinfo import ZoneInfo
from core import read_plan


def ref(step, column=None):
    return {'$ref': step + '#/data', **({'column': column} if column else {})}


def order_dates_plan(names):
    return {'version': 1, 'steps': [
        {'id': 'orders', 'op': 'dataset', 'dataset': 'orders',
         'fields': ['MfgOrderId', 'MfgOrderName', 'PlannedStartDateGMT', 'ProductionStartDateGMT', 'ProductionCompleteDateGMT'],
         'filters': [{'field': 'MfgOrderName', 'operator': 'in', 'value': names}], 'limit': 20},
        {'id': 'containers', 'op': 'dataset', 'dataset': 'containers',
         'fields': ['ContainerId', 'ContainerName', 'MfgOrderId', 'Status', 'FactoryStartDateGMT'],
         'filters': [{'field': 'MfgOrderId', 'operator': 'in', 'value': ref('orders', 'MfgOrderId')}],
         'limit': 100, 'max_pages': 5},
        {'id': 'first_start', 'op': 'group', 'source': ref('containers'), 'keys': ['MfgOrderId'],
         'metrics': {'container_count': {'op': 'count'},
                     'first_container_start': {'op': 'min', 'field': 'FactoryStartDateGMT', 'kind': 'utc_timestamp'}}},
        {'id': 'dates', 'op': 'join', 'left': ref('orders'), 'right': ref('first_start'),
         'left_key': 'MfgOrderId', 'right_key': 'MfgOrderId', 'right_prefix': 'actual_'}
    ], 'output': ref('dates')}


def display_gmt(value, zone):
    if value in (None, ''):
        return None
    from tools.collection_validation import timestamp_ticks
    original = value if re.search(r'(Z|[+-]\d\d:\d\d)$', value) else value + 'Z'
    timestamp_ticks(original)
    parsed = datetime.fromisoformat(original.replace('Z', '+00:00'))
    if parsed.utcoffset() != timezone.utc.utcoffset(None):
        raise ValueError('GMT字段返回非UTC偏移，未自动改解释。')
    fraction = re.search(r'\.(\d{1,7})', value)
    # DateTimeOffset seventh digit is retained; Python datetime only stores six.
    local = parsed.astimezone(zone)
    offset = local.strftime('%z')
    return local.strftime('%Y-%m-%dT%H:%M:%S') + ('.' + fraction[1] if fraction else '') + offset[:3] + ':' + offset[3:]


async def order_dates(parameters):
    if not isinstance(parameters, dict) or set(parameters) - {'order_names', 'timezone'}:
        raise ValueError('order_dates只接受order_names及timezone。')
    names = parameters.get('order_names')
    if (not isinstance(names, list) or not 1 <= len(names) <= 20
            or any(not isinstance(n, str) or not n.strip() or len(n) > 100 or '\x00' in n for n in names)
            or len(set(names)) != len(names)):
        raise ValueError('order_names须为1..20个唯一明确工单名，每个最多100字符。')
    zone_name = parameters.get('timezone', 'Asia/Shanghai')
    if not isinstance(zone_name, str) or len(zone_name) > 100:
        raise ValueError('timezone须为明确IANA时区。')
    zone = ZoneInfo(zone_name)
    result = await read_plan.run(order_dates_plan(names))
    # Do not label missing containers as zero unless the complete filtered read,
    # group and left join all succeeded.
    if not result['complete'] or not isinstance(result['output'], list):
        return {'complete': False, 'rows': [], 'mes_write_performed': False, 'execution': result,
                'note': '查询失败/分页未完整时不推断未开工、零容器或无日期。'}
    orders = result['output']
    by_name = {}
    for row in orders:
        if row['MfgOrderName'] in by_name or row['MfgOrderName'] not in names:
            raise ValueError('工单名重复或与原请求不符。')
        by_name[row['MfgOrderName']] = row
    rows = []
    for name in names:
        if name not in by_name:
            rows.append({'order_name': name, 'found': False, 'status': 'not_found', 'container_count': None})
            continue
        row = by_name[name]; matched = row['actual_matched']
        count = row['actual_container_count'] if matched else 0
        start = row.get('actual_first_container_start')
        missing = row.get('actual_first_container_start_missing_count', 0)
        entry = {'order_name': name, 'order_id': row['MfgOrderId'], 'found': True,
                 'container_count': count, 'containers_with_missing_start': missing,
                 'actual_start_basis': 'earliest FactoryStartDateGMT among all currently order-linked containers; all statuses',
                 'actual_start_state': ('no_current_linked_containers' if not matched else
                     'all_container_dates_missing' if not start else
                     'earliest_recorded_date_with_missing_values' if missing else 'earliest_recorded_date'),
                 'timezone': zone_name}
        for output, field in [('planned_start', 'PlannedStartDateGMT'),
                              ('native_production_start', 'ProductionStartDateGMT'),
                              ('native_production_complete', 'ProductionCompleteDateGMT')]:
            value = row.get(field)
            entry[output] = {'source': 'MfgOrder.' + field, 'utc_raw': value,
                             'display': display_gmt(value, zone)}
        entry['actual_first_container_start'] = {'source': 'Container.FactoryStartDateGMT',
            'utc_raw': start, 'display': display_gmt(start, zone)}
        rows.append(entry)
    return {'complete': True, 'all_requested_orders_found': all(r['found'] for r in rows),
            'rows': rows, 'metrics': result['metrics'], 'mes_write_performed': False,
            'source': 'order_dates v1 via shared deterministic read plan', 'atomic_snapshot': False,
            'warnings': ['当前关联范围，历史改绑未回溯；无当前容器不等于历史未开工。',
                         '原生工单日期与实际首箱日期分别保留；日期缺失不解释为未开工。'],
            'evidence': {'steps': {key: {k: value[k] for k in ('status', 'complete', 'source', 'page', 'elapsed_ms') if k in value}
                                  for key, value in result['steps'].items()}}}


_CONTAINER_STATUS_LABELS = {
    1: '活动(1)',
    2: '已关闭(2)',
    3: '在途(3)',
    4: '已发料组件(4)',
    5: '已删除(5)',
}


def _safe_int(value, default=0):
    if value in (None, ''):
        return default
    return int(value)


def _display_optional_gmt(value, zone):
    if value in (None, ''):
        return None
    try:
        return display_gmt(str(value), zone)
    except ValueError:
        return str(value)


def _format_status(value):
    if value in (None, ''):
        return ''
    try:
        code = int(value)
        return _CONTAINER_STATUS_LABELS.get(code, str(code))
    except (ValueError, TypeError):
        return str(value)


async def step_execution_history(parameters):
    """Exact SQL-pushed execution statistics and paginated/staged detail table for a workflow step."""
    from core import chat_tables, read_catalog as catalog

    allowed = {'step_name', 'workflow_name', 'txn_types', 'start_gmt', 'end_gmt',
               'include_reversed', 'view', 'timezone', 'preview_limit'}
    if not isinstance(parameters, dict) or set(parameters) - allowed:
        raise ValueError('step_execution_history仅接受step_name/workflow_name/txn_types/start_gmt/end_gmt/include_reversed/view/timezone/preview_limit。')
    step_name = parameters.get('step_name')
    if not isinstance(step_name, str) or not step_name.strip() or len(step_name) > 100 or '\x00' in step_name:
        raise ValueError('step_name须为1..100字符的明确工步名称。')
    step_name = step_name.strip()
    workflow_name = parameters.get('workflow_name')
    if workflow_name is not None:
        if not isinstance(workflow_name, str) or not workflow_name.strip() or len(workflow_name) > 100 or '\x00' in workflow_name:
            raise ValueError('workflow_name须为1..100字符。')
        workflow_name = workflow_name.strip()
    txn_types = parameters.get('txn_types')
    if txn_types is not None:
        if (not isinstance(txn_types, list) or not 1 <= len(txn_types) <= 20
                or any(not isinstance(t, str) or not t.strip() or len(t) > 100 or '\x00' in t for t in txn_types)):
            raise ValueError('txn_types须为1..20个非空事务类型名。')
        txn_types = [t.strip() for t in txn_types]
    start_gmt = parameters.get('start_gmt')
    end_gmt = parameters.get('end_gmt')
    for label, bound in (('start_gmt', start_gmt), ('end_gmt', end_gmt)):
        if bound is not None and (not isinstance(bound, str) or not bound.strip() or len(bound) > 64 or '\x00' in bound):
            raise ValueError(f'{label}须为明确日期或ISO时间文本。')
    include_reversed = bool(parameters.get('include_reversed', False))
    view = parameters.get('view', 'containers')
    if view not in ('containers', 'transactions'):
        raise ValueError('view须为containers或transactions。')
    zone_name = parameters.get('timezone', 'Asia/Shanghai')
    if not isinstance(zone_name, str) or len(zone_name) > 100:
        raise ValueError('timezone须为明确IANA时区。')
    zone = ZoneInfo(zone_name)
    preview_limit = parameters.get('preview_limit', 20)
    if type(preview_limit) is not int or not 1 <= preview_limit <= 50:
        raise ValueError('preview_limit须为1..50整数。')

    step_where = [f"ws.WorkflowStepName={read_plan.literal(step_name)}"]
    if workflow_name:
        step_where.append(f"wb.WorkflowName={read_plan.literal(workflow_name)}")
    matched_steps = await catalog.sql_rows(
        "SELECT TOP 51 ws.WorkflowStepId, ws.WorkflowStepName, ws.WorkflowId, ws.SpecId, "
        "wb.WorkflowName, w.WorkflowRevision "
        "FROM WorkflowStep ws "
        "LEFT JOIN Workflow w ON w.WorkflowId = ws.WorkflowId "
        "LEFT JOIN WorkflowBase wb ON wb.WorkflowBaseId = w.WorkflowBaseId "
        "WHERE " + " AND ".join(step_where) + " ORDER BY wb.WorkflowName ASC, w.WorkflowRevision ASC, ws.WorkflowStepId ASC"
    )
    if len(matched_steps) > 50:
        raise ValueError('同名工步匹配超过50个版本，请指定workflow_name缩小范围。')
    if not matched_steps:
        return {
            'complete': True, 'found': False, 'step_name': step_name, 'workflow_name': workflow_name,
            'matched_steps': [], 'summary': {'distinct_containers': 0, 'total_txns': 0},
            'by_txn_type': [], 'view': view, 'total_detail_rows': 0, 'preview_rows': [],
            'mes_write_performed': False, 'source': 'step_execution_history v1 (SQL aggregate)',
        }

    step_ids = [r['WorkflowStepId'] for r in matched_steps if r.get('WorkflowStepId')]
    where_parts = ['h.WorkflowStepId IN (' + ','.join(read_plan.literal(sid) for sid in step_ids) + ')']
    if not include_reversed:
        where_parts.append('h.ReversalStatus=1')
    if txn_types:
        where_parts.append('h.TxnTypeName IN (' + ','.join(read_plan.literal(t) for t in txn_types) + ')')
    if start_gmt:
        where_parts.append(f"h.TxnDateGMT>={read_plan.literal(start_gmt.strip())}")
    if end_gmt:
        where_parts.append(f"h.TxnDateGMT<={read_plan.literal(end_gmt.strip())}")
    where_sql = ' AND '.join(where_parts)

    agg_rows = await catalog.sql_rows(
        "SELECT COUNT(*) AS total_txns, COUNT(DISTINCT h.ContainerId) AS distinct_containers, "
        "MIN(h.TxnDateGMT) AS earliest_gmt, MAX(h.TxnDateGMT) AS latest_gmt "
        f"FROM HistoryMainline h WHERE {where_sql}"
    )
    agg = agg_rows[0] if agg_rows else {}
    total_txns = _safe_int(agg.get('total_txns'))
    distinct_containers = _safe_int(agg.get('distinct_containers'))
    earliest_gmt = agg.get('earliest_gmt')
    latest_gmt = agg.get('latest_gmt')

    txn_breakdown_rows = await catalog.sql_rows(
        "SELECT TOP 50 h.TxnTypeName, COUNT(*) AS txn_count, COUNT(DISTINCT h.ContainerId) AS distinct_containers "
        f"FROM HistoryMainline h WHERE {where_sql} "
        "GROUP BY h.TxnTypeName ORDER BY COUNT(*) DESC, h.TxnTypeName ASC"
    )
    by_txn_type = [
        {
            'txn_type': row.get('TxnTypeName') or '(未知)',
            'txn_count': _safe_int(row.get('txn_count')),
            'distinct_containers': _safe_int(row.get('distinct_containers')),
        }
        for row in txn_breakdown_rows
    ]

    max_rows = chat_tables.MAX_TABLE_ROWS
    if view == 'containers':
        raw_details = await catalog.sql_rows(
            f"SELECT TOP {max_rows + 1} "
            "h.ContainerId, COALESCE(c.ContainerName, MAX(h.ContainerName)) AS ContainerName, "
            "mo.MfgOrderName, pb.ProductName, p.ProductRevision, c.Status AS ContainerStatus, "
            "c.Qty AS CurrentQty, COUNT(*) AS execution_count, "
            "COUNT(DISTINCT h.TxnTypeName) AS txn_type_count, "
            "MIN(h.TxnDateGMT) AS first_txn_gmt, MAX(h.TxnDateGMT) AS last_txn_gmt "
            "FROM HistoryMainline h "
            "LEFT JOIN Container c ON c.ContainerId = h.ContainerId "
            "LEFT JOIN MfgOrder mo ON mo.MfgOrderId = c.MfgOrderId "
            "LEFT JOIN Product p ON p.ProductId = c.ProductId "
            "LEFT JOIN ProductBase pb ON pb.ProductBaseId = p.ProductBaseId "
            f"WHERE {where_sql} "
            "GROUP BY h.ContainerId, c.ContainerName, mo.MfgOrderName, pb.ProductName, p.ProductRevision, c.Status, c.Qty "
            "ORDER BY MAX(h.TxnDateGMT) DESC, h.ContainerId ASC"
        )
        detail_complete = len(raw_details) <= max_rows
        total_detail_rows = distinct_containers
        formatted_rows = [
            {
                'container_name': r.get('ContainerName') or r.get('ContainerId') or '',
                'mfg_order': r.get('MfgOrderName') or '',
                'product': (f"{r['ProductName']}:{r['ProductRevision']}" if r.get('ProductName') and r.get('ProductRevision') else (r.get('ProductName') or '')),
                'execution_count': _safe_int(r.get('execution_count')),
                'txn_type_count': _safe_int(r.get('txn_type_count')),
                'first_txn_time': _display_optional_gmt(r.get('first_txn_gmt'), zone) or '',
                'last_txn_time': _display_optional_gmt(r.get('last_txn_gmt'), zone) or '',
                'container_status': _format_status(r.get('ContainerStatus')),
                'current_qty': r.get('CurrentQty') if r.get('CurrentQty') is not None else '',
            }
            for r in raw_details[:max_rows]
        ]
        columns = [
            {'key': 'container_name', 'label': '容器号'},
            {'key': 'mfg_order', 'label': '工单'},
            {'key': 'product', 'label': '产品'},
            {'key': 'execution_count', 'label': '执行次数'},
            {'key': 'txn_type_count', 'label': '事务种类'},
            {'key': 'first_txn_time', 'label': '首次执行时间'},
            {'key': 'last_txn_time', 'label': '末次执行时间'},
            {'key': 'container_status', 'label': '当前状态'},
            {'key': 'current_qty', 'label': '当前数量'},
        ]
        table_title = f"{step_name} · 执行容器明细"
    else:
        raw_details = await catalog.sql_rows(
            f"SELECT TOP {max_rows + 1} "
            "h.HistoryMainlineId, h.TxnDateGMT, COALESCE(c.ContainerName, h.ContainerName) AS ContainerName, "
            "mo.MfgOrderName, h.TxnTypeName, h.StepPass, h.Qty, h.ReversalStatus, h.Comments "
            "FROM HistoryMainline h "
            "LEFT JOIN Container c ON c.ContainerId = h.ContainerId "
            "LEFT JOIN MfgOrder mo ON mo.MfgOrderId = c.MfgOrderId "
            f"WHERE {where_sql} "
            "ORDER BY h.TxnDateGMT DESC, h.HistoryMainlineId DESC"
        )
        detail_complete = len(raw_details) <= max_rows
        total_detail_rows = total_txns
        formatted_rows = [
            {
                'txn_time': _display_optional_gmt(r.get('TxnDateGMT'), zone) or '',
                'container_name': r.get('ContainerName') or '',
                'mfg_order': r.get('MfgOrderName') or '',
                'txn_type': r.get('TxnTypeName') or '',
                'step_pass': r.get('StepPass') if r.get('StepPass') is not None else '',
                'qty': r.get('Qty') if r.get('Qty') is not None else '',
                'reversed': '否' if str(r.get('ReversalStatus')) == '1' else f"状态({r.get('ReversalStatus')})",
                'comments': r.get('Comments') or '',
            }
            for r in raw_details[:max_rows]
        ]
        columns = [
            {'key': 'txn_time', 'label': '执行时间'},
            {'key': 'container_name', 'label': '容器号'},
            {'key': 'mfg_order', 'label': '工单'},
            {'key': 'txn_type', 'label': '事务类型'},
            {'key': 'step_pass', 'label': '工步次序'},
            {'key': 'qty', 'label': '数量'},
            {'key': 'reversed', 'label': '已冲销'},
            {'key': 'comments', 'label': '备注'},
        ]
        table_title = f"{step_name} · 历史事务流水"

    wf_summary = ', '.join(
        f"{s.get('WorkflowName') or '未知路线'}({s.get('WorkflowRevision') or '-'})"
        for s in matched_steps[:5]
    ) + (f' 等 {len(matched_steps)} 个工步实例' if len(matched_steps) > 5 else '')

    from core.mcp_directory import http_profile
    stage_web_table = http_profile.get() is None and chat_tables.ENABLE_CHAT_TABLES
    if formatted_rows and stage_web_table:
        chat_tables.stage({
            'title': table_title,
            'subtitle': f"去重容器 {distinct_containers} 个 · 总执行 {total_txns} 次 · 所属路线：{wf_summary}",
            'note': (
                f"已完整载入全部 {len(formatted_rows)} 条明细（时区 {zone_name}）；支持搜索、排序、分页和导出 CSV。"
                if detail_complete
                else f"总计 {total_detail_rows} 条，表格快照已载入最近 {len(formatted_rows)} 条（时区 {zone_name}）；如需更早数据请按 start_gmt/end_gmt 分段查询。"
            ),
            'tool': 'run_camstar_read_template',
            'complete': detail_complete,
            'total_rows': total_detail_rows,
            'columns': columns,
            'rows': formatted_rows,
        })

    return {
        'complete': True,
        'found': True,
        'step_name': step_name,
        'matched_steps': [
            {
                'workflow_name': s.get('WorkflowName'),
                'workflow_revision': s.get('WorkflowRevision'),
                'step_name': s.get('WorkflowStepName'),
                'step_id': s.get('WorkflowStepId'),
            }
            for s in matched_steps
        ],
        'summary': {
            'distinct_containers': distinct_containers,
            'total_txns': total_txns,
            'earliest_gmt': earliest_gmt,
            'earliest_display': _display_optional_gmt(earliest_gmt, zone),
            'latest_gmt': latest_gmt,
            'latest_display': _display_optional_gmt(latest_gmt, zone),
            'include_reversed': include_reversed,
            'timezone': zone_name,
        },
        'by_txn_type': by_txn_type,
        'view': view,
        'total_detail_rows': total_detail_rows,
        'preview_count': min(preview_limit, len(formatted_rows)),
        'preview_rows': formatted_rows[:preview_limit],
        'detail_table_attached': bool(formatted_rows) and stage_web_table,
        'detail_table_stored_rows': len(formatted_rows) if stage_web_table else 0,
        'detail_table_complete': detail_complete if stage_web_table else False,
        'mes_write_performed': False,
        'source': 'step_execution_history v1 (SQL pushdown aggregate + paged table)',
        'warnings': [
            '统计基于数据库侧直接聚合（COUNT/COUNT DISTINCT），不受500行明细上限限制；非事务快照，包含已关闭容器。',
            ('仅统计未冲销记录（ReversalStatus=1）。' if not include_reversed else '包含全部冲销状态记录。'),
            'preview_rows 仅包含前 preview_limit 条预览行；如需检索或缩小范围，请调整 preview_limit 或按 start_gmt/end_gmt/txn_types 筛选。',
        ],
    }


async def active_order_progress(parameters):
    """Resolve current WIP from live containers. QtyStarted is descriptive, not a gate."""
    from core import chat_tables
    from tools.production_reporting import query_rows

    if parameters != {"scope": "wip"}:
        raise ValueError("活动工单总览请指定 scope=wip。指定工单用 get_mfgorder_progress。")
    # One grouped read. Retain unresolved order/step links and detect upstream truncation.
    groups = await query_rows(f"""
        SELECT TOP {chat_tables.MAX_TABLE_ROWS + 1} m.MfgOrderId, m.MfgOrderName, m.Qty, m.QtyStarted,
               m.ProductionCompleteDateGMT, s.WorkflowStepId, w.WorkflowStepName,
               COUNT(*) AS Containers, COUNT(*) OVER() AS GroupCount
        FROM Container c
        LEFT JOIN MfgOrder m ON m.MfgOrderId=c.MfgOrderId
        LEFT JOIN CurrentStatus s ON s.CurrentStatusId=c.CurrentStatusId
        LEFT JOIN WorkflowStep w ON w.WorkflowStepId=s.WorkflowStepId
        WHERE c.Status=1 AND (c.ProductionComplete IS NULL OR c.ProductionComplete=0)
        GROUP BY m.MfgOrderId,m.MfgOrderName,m.Qty,m.QtyStarted,m.ProductionCompleteDateGMT,
                 s.WorkflowStepId,w.WorkflowStepName
        ORDER BY m.MfgOrderId,s.WorkflowStepId
    """)
    if len(groups) > chat_tables.MAX_TABLE_ROWS or any(int(g['GroupCount']) != len(groups) for g in groups):
        raise ValueError("在制分组超出完整读取范围，请按工单查询。未将部分记录汇总为全量。")
    orders, rows = {}, []
    unmatched = closed = 0
    for g in groups:
        count = int(g['Containers'])
        if not g['MfgOrderId']:
            unmatched += count
            continue
        if g['ProductionCompleteDateGMT']:
            closed += count
            continue
        step = g['WorkflowStepName'] or '未匹配工步'
        order = orders.setdefault(g['MfgOrderId'], dict(
            order=g['MfgOrderName'], planned=g['Qty'], started=g['QtyStarted'], containers=0, steps=[]))
        order['containers'] += count
        order['steps'].append(dict(step=step, count=count))
        rows.append(dict(order=order['order'], planned=g['Qty'], started=g['QtyStarted'],
                         step=step, count=count, order_id=g['MfgOrderId'], step_id=g['WorkflowStepId']))
    total = sum(o['containers'] for o in orders.values())
    note = '按未完工工单关联的活动且未完工容器统计。工单开工量仅供核对，容器数不是产品完工量。'
    from core.mcp_directory import http_profile
    if rows and http_profile.get() is None:
        chat_tables.stage(dict(title='活动工单 · 在制容器分布',
            subtitle=f'{len(orders)} 张工单 · {total} 个在制容器', note=note,
            tool='run_camstar_read_template', complete=True, total_rows=len(rows), rows=rows,
            columns=[dict(key=k, label=v) for k,v in (
                ('order','工单'),('planned','计划量'),('started','登记开工量'),('step','当前工步'),
                ('count','容器数'),('order_id','工单 ID'),('step_id','工步 ID'))]))
    return dict(template='active_order_progress', complete=True, mes_write_performed=False,
                scope=note, active_orders=len(orders), linked_containers=total,
                unmatched_containers=unmatched, completed_order_containers=closed,
                orders=list(orders.values()))


async def product_wip_progress(parameters):
    """Exact SQL-pushed WIP/container statistics and interactive table for a Product."""
    from core import chat_tables, read_catalog as catalog
    from core.mcp_directory import http_profile

    allowed = {'product_name', 'product_revision', 'include_closed', 'timezone', 'preview_limit'}
    if not isinstance(parameters, dict) or set(parameters) - allowed:
        raise ValueError('product_wip_progress仅接受product_name/product_revision/include_closed/timezone/preview_limit。')
    product_name = parameters.get('product_name')
    if not isinstance(product_name, str) or not product_name.strip() or len(product_name) > 100 or '\x00' in product_name:
        raise ValueError('product_name须为1..100字符的明确产品名称。')
    product_name = product_name.strip()
    product_revision = parameters.get('product_revision')
    if product_revision is not None:
        if not isinstance(product_revision, str) or not product_revision.strip() or len(product_revision) > 100 or '\x00' in product_revision:
            raise ValueError('product_revision须为1..100字符。')
        product_revision = product_revision.strip()
    include_closed = bool(parameters.get('include_closed', False))
    zone_name = parameters.get('timezone', 'Asia/Shanghai')
    if not isinstance(zone_name, str) or len(zone_name) > 100:
        raise ValueError('timezone须为明确IANA时区。')
    zone = ZoneInfo(zone_name)
    preview_limit = parameters.get('preview_limit', 20)
    if type(preview_limit) is not int or not 1 <= preview_limit <= 50:
        raise ValueError('preview_limit须为1..50整数。')

    prod_where = [f"pb.ProductName={read_plan.literal(product_name)}"]
    if product_revision:
        prod_where.append(f"p.ProductRevision={read_plan.literal(product_revision)}")
    matched_products = await catalog.sql_rows(
        "SELECT TOP 51 p.ProductId, pb.ProductName, p.ProductRevision "
        "FROM Product p "
        "INNER JOIN ProductBase pb ON pb.ProductBaseId = p.ProductBaseId "
        "WHERE " + " AND ".join(prod_where) + " ORDER BY p.ProductRevision ASC, p.ProductId ASC"
    )
    if len(matched_products) > 50:
        raise ValueError('同名产品匹配超过50个版本，请指定product_revision缩小范围。')
    if not matched_products:
        return {
            'template': 'product_wip_progress', 'complete': True, 'found': False,
            'product_name': product_name, 'product_revision': product_revision,
            'matched_products': [],
            'summary': {'total_containers': 0, 'active_containers': 0, 'held_containers': 0, 'distinct_orders': 0},
            'by_order_step': [], 'total_detail_rows': 0, 'preview_count': 0, 'preview_rows': [],
            'detail_table_attached': False, 'detail_table_stored_rows': 0, 'detail_table_complete': False,
            'mes_write_performed': False, 'source': 'product_wip_progress v1 (SQL aggregate)',
        }

    product_ids = [r['ProductId'] for r in matched_products if r.get('ProductId')]
    where_parts = ['c.ProductId IN (' + ','.join(read_plan.literal(pid) for pid in product_ids) + ')']
    if not include_closed:
        where_parts.append('c.Status=1 AND (c.ProductionComplete IS NULL OR c.ProductionComplete=0)')
    where_sql = ' AND '.join(where_parts)

    agg_rows = await catalog.sql_rows(
        "SELECT COUNT(*) AS total_containers, "
        "SUM(CASE WHEN c.Status = 1 THEN 1 ELSE 0 END) AS active_containers, "
        "SUM(CASE WHEN COALESCE(c.CurrentHoldCount, 0) > 0 THEN 1 ELSE 0 END) AS held_containers, "
        "COUNT(DISTINCT c.MfgOrderId) AS distinct_orders "
        f"FROM Container c WHERE {where_sql}"
    )
    agg = agg_rows[0] if agg_rows else {}
    total_containers = _safe_int(agg.get('total_containers'))
    active_containers = _safe_int(agg.get('active_containers'))
    held_containers = _safe_int(agg.get('held_containers'))
    distinct_orders = _safe_int(agg.get('distinct_orders'))

    breakdown_rows = await catalog.sql_rows(
        "SELECT TOP 200 mo.MfgOrderName, wb.WorkflowName, w.WorkflowRevision, ws.WorkflowStepName, "
        "COUNT(*) AS container_count, "
        "SUM(CASE WHEN COALESCE(c.CurrentHoldCount, 0) > 0 THEN 1 ELSE 0 END) AS held_count "
        "FROM Container c "
        "LEFT JOIN MfgOrder mo ON mo.MfgOrderId = c.MfgOrderId "
        "LEFT JOIN CurrentStatus cs ON cs.CurrentStatusId = c.CurrentStatusId "
        "LEFT JOIN WorkflowStep ws ON ws.WorkflowStepId = cs.WorkflowStepId "
        "LEFT JOIN Workflow w ON w.WorkflowId = ws.WorkflowId "
        "LEFT JOIN WorkflowBase wb ON wb.WorkflowBaseId = w.WorkflowBaseId "
        f"WHERE {where_sql} "
        "GROUP BY mo.MfgOrderName, wb.WorkflowName, w.WorkflowRevision, ws.WorkflowStepName "
        "ORDER BY COUNT(*) DESC, mo.MfgOrderName ASC, ws.WorkflowStepName ASC"
    )
    by_order_step = [
        {
            'mfg_order': row.get('MfgOrderName') or '(未关联工单)',
            'workflow': (
                f"{row['WorkflowName']}:{row['WorkflowRevision']}"
                if row.get('WorkflowName') and row.get('WorkflowRevision')
                else (row.get('WorkflowName') or '')
            ),
            'step': row.get('WorkflowStepName') or '(未匹配工步)',
            'container_count': _safe_int(row.get('container_count')),
            'held_count': _safe_int(row.get('held_count')),
        }
        for row in breakdown_rows
    ]

    max_rows = chat_tables.MAX_TABLE_ROWS
    raw_details = await catalog.sql_rows(
        f"SELECT TOP {max_rows + 1} "
        "c.ContainerId, c.ContainerName, mo.MfgOrderName, pb.ProductName, p.ProductRevision, "
        "c.Status, c.Qty, u.UOMName, COALESCE(c.CurrentHoldCount, 0) AS CurrentHoldCount, "
        "ws.WorkflowStepName, wb.WorkflowName, w.WorkflowRevision, "
        "cs.InProcess, cs.InRework, cs.LastMoveDateGMT "
        "FROM Container c "
        "LEFT JOIN MfgOrder mo ON mo.MfgOrderId = c.MfgOrderId "
        "LEFT JOIN Product p ON p.ProductId = c.ProductId "
        "LEFT JOIN ProductBase pb ON pb.ProductBaseId = p.ProductBaseId "
        "LEFT JOIN UOM u ON u.UOMId = c.UOMId "
        "LEFT JOIN CurrentStatus cs ON cs.CurrentStatusId = c.CurrentStatusId "
        "LEFT JOIN WorkflowStep ws ON ws.WorkflowStepId = cs.WorkflowStepId "
        "LEFT JOIN Workflow w ON w.WorkflowId = ws.WorkflowId "
        "LEFT JOIN WorkflowBase wb ON wb.WorkflowBaseId = w.WorkflowBaseId "
        f"WHERE {where_sql} "
        "ORDER BY mo.MfgOrderName ASC, c.ContainerId ASC"
    )
    detail_complete = len(raw_details) <= max_rows
    formatted_rows = [
        {
            'container_name': r.get('ContainerName') or r.get('ContainerId') or '',
            'mfg_order': r.get('MfgOrderName') or '',
            'product': (
                f"{r['ProductName']}:{r['ProductRevision']}"
                if r.get('ProductName') and r.get('ProductRevision')
                else (r.get('ProductName') or '')
            ),
            'status': _format_status(r.get('Status')),
            'qty': r.get('Qty') if r.get('Qty') is not None else '',
            'uom': r.get('UOMName') or '',
            'step': r.get('WorkflowStepName') or '',
            'workflow': (
                f"{r['WorkflowName']}:{r['WorkflowRevision']}"
                if r.get('WorkflowName') and r.get('WorkflowRevision')
                else (r.get('WorkflowName') or '')
            ),
            'on_hold': '是' if _safe_int(r.get('CurrentHoldCount')) > 0 else '否',
            'in_process': '是' if str(r.get('InProcess')).lower() in ('1', 'true') else ('否' if str(r.get('InProcess')).lower() in ('0', 'false') else ''),
            'last_move_time': _display_optional_gmt(r.get('LastMoveDateGMT'), zone) or '',
        }
        for r in raw_details[:max_rows]
    ]
    columns = [
        {'key': 'container_name', 'label': '容器号'},
        {'key': 'mfg_order', 'label': '工单'},
        {'key': 'product', 'label': '产品'},
        {'key': 'status', 'label': '状态'},
        {'key': 'qty', 'label': '数量'},
        {'key': 'uom', 'label': '单位'},
        {'key': 'step', 'label': '当前工步'},
        {'key': 'workflow', 'label': '工艺路线'},
        {'key': 'on_hold', 'label': '冻结'},
        {'key': 'in_process', 'label': '已进站'},
        {'key': 'last_move_time', 'label': '最近移站时间'},
    ]
    label = f"{product_name}:{product_revision}" if product_revision else product_name
    scope_label = '全部关联容器（含关闭）' if include_closed else '活动且未完工在制容器'
    stage_web_table = http_profile.get() is None and chat_tables.ENABLE_CHAT_TABLES
    if formatted_rows and stage_web_table:
        chat_tables.stage({
            'title': f"{label} · 产品容器分布明细",
            'subtitle': f"共 {total_containers} 个容器 · 涉及 {distinct_orders} 张工单 · 冻结 {held_containers} 个（{scope_label}）",
            'note': (
                f"已完整载入全部 {len(formatted_rows)} 条明细（时区 {zone_name}）；支持搜索、排序、分页和导出。"
                if detail_complete
                else f"总计 {total_containers} 条，表格快照已载入前 {len(formatted_rows)} 条（时区 {zone_name}）；如需精确缩小范围请指定 product_revision 或按工单查询。"
            ),
            'tool': 'run_camstar_read_template',
            'complete': detail_complete,
            'total_rows': total_containers,
            'columns': columns,
            'rows': formatted_rows,
        })

    return {
        'template': 'product_wip_progress',
        'complete': True,
        'found': True,
        'product_name': product_name,
        'product_revision': product_revision,
        'scope': scope_label,
        'matched_products': [
            {'product_id': p.get('ProductId'), 'product_name': p.get('ProductName'), 'product_revision': p.get('ProductRevision')}
            for p in matched_products
        ],
        'summary': {
            'total_containers': total_containers,
            'active_containers': active_containers,
            'held_containers': held_containers,
            'distinct_orders': distinct_orders,
            'include_closed': include_closed,
            'timezone': zone_name,
        },
        'by_order_step': by_order_step,
        'total_detail_rows': total_containers,
        'preview_count': min(preview_limit, len(formatted_rows)),
        'preview_rows': formatted_rows[:preview_limit],
        'detail_table_attached': bool(formatted_rows) and stage_web_table,
        'detail_table_stored_rows': len(formatted_rows) if stage_web_table else 0,
        'detail_table_complete': detail_complete if stage_web_table else False,
        'mes_write_performed': False,
        'source': 'product_wip_progress v1 (SQL pushdown aggregate + paged table)',
        'warnings': [
            '统计基于数据库侧直接聚合（COUNT/SUM/COUNT DISTINCT），不受500行明细上限限制；容器数不等同于产品完工量。',
            'preview_rows 仅包含前 preview_limit 条预览行；跨查询不保证事务快照。',
        ],
    }
