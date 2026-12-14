"""Modeling release review. Only Swagger, list, detail, count and selection reads."""
import asyncio
from collections import Counter
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import sys

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import audit_modeling_p3 as audit, validate_modeling_p3_3 as p33
from scripts import validate_modeling_p3_4 as p34, validate_modeling_p4 as p4
from tools import catalog_modeling as catalog, spec_maintenance, operation_maintenance, get_tool_func
from core.tool_catalog import TOOL_POLICIES

PRIORITY = {
    '现场失败': 'P0', '目标未核实': 'P0', '契约变化': 'P0', '待核实': 'P0', '未见映射': 'P0',
    '查询待修复': 'P1', '写入前置风险': 'P1', '缺少样本': 'P2',
}


async def native_probe(group, _):
    raw = ''
    try:
        if group in catalog.context_choices.FIELDS:
            expr = catalog.context_choices.FIELDS[group]
            raw = await catalog.request_catalog_selection_values(group, expr, maintenance=True)
            data = json.loads(raw)
            if data.get('error'):
                return p33.failure(data)
            if data.get('complete') is False:
                return '候选分页'
            for part in expr.split('.'):
                data = data[part]
            return p33.selection({'ObjectToChange': data})
        if group in p34.scope.SELECTION_TYPES:
            return await p34.sample(group)
        if group == 'SpecMaint':
            raw = await spec_maintenance.request_spec_maintenance_selection_values('ObjectToChange', {})
        elif group == 'OperationMaint':
            raw = await operation_maintenance.request_operation_maintenance_selection_values('ObjectToChange', {})
        else:
            entity = {v: k for k, v in catalog.EntityService.items()}[group]
            raw = await catalog.request_catalog_selection_values(entity, 'ObjectToChange', fields={}, maintenance=True)
        data = json.loads(raw)
        if not isinstance(data, dict) or data.get('error') or data.get('ErrorCode'):
            return p33.failure(data)
        return p33.selection(data)
    except (ValueError, TypeError, KeyError, OSError, AttributeError):
        return p33.failure(raw)


def evidence():
    def read(name):
        return json.loads((audit.DOCS / f'modeling-p4-{name}.json').read_text(encoding='utf8'))

    create, switch, load, review, upload = map(read, ['4-review', '5-review', '6-review', '7-review', 'upload'])
    if (not create['timer_verified'] or not create['authenticated_mcp_detail_verified']
            or [s['method'] for s in create['submissions'] if s['submission_state'] == 'acknowledged'] != ['POST', 'PATCH']
            or not create['submissions'][1]['revision_verified']
            or [s['current_revision'] for s in switch['actions'] if s.get('revision_verified')] != ['B', 'A']
            or switch['actions'][-1].get('http_status') != 400
            or load['server_binding_verified'] or review['server_binding_verified']
            or upload['verified'] or upload['http_status'] != 400):
        raise ValueError('P4 现场证据变化，须重新评审上线条件')
    return {(r['分组'], r['操作']) for r in audit.load_rows('modeling-p4-3-review.csv')
            if r['结果'] == '本地通过，未提交'}


def normalize(matrix):
    unique = {}
    for g, family, _, _, op, action, _, status, names, note, hidden in matrix:
        entry = family, action, status, names, note, hidden
        if unique.setdefault((g, op), entry) != entry:
            raise ValueError(f'键格式映射冲突 {g} {op}')
    return unique


def classify(g, op, entry, reads, native, previous, special):
    family, action, status, names, note, hidden = entry
    if (g, action) == ('CreateDocuments', 'create'):
        return '现场失败', 'P4-1', 'HTTP 400，未核验下载哈希', '暂停上传，核对原请求日志和目录配置'
    if g == 'ProcessTimerMaint' and action == 'event' and '{key}' in op:
        return '目标未核实', 'P4-5 至 P4-7', 'Freeze 失败，Load 回执无目标，事务归属未证实', '保持关闭，核对请求与事务关联'
    if action=='delete' and g in catalog.typed_delete.ROUTES:
        return '待核实','P5-34',note,'仅核实受限删除契约，未提交'
    if 'typed_base=true' in note:
        return '待核实','P5-32',note,'仅核对基类元数据写入契约，未提交'
    if action=='delete' and g in catalog.catalog_deletion.guarded.ENTITIES:
        return '待核实','P5-31',note,'仅核对限定范围，未删除'
    if status == '原生入口' and 'native_scope=bound_load' in note:
        return '待核实','P5-33',note,'仅核实目标绑定，未提交 Load'
    if status == '原生入口' and 'native_scope=' in note:
        return '待核实', 'P5-30', note, '已适配受限操作，未提交'
    if status == '仅契约':
        if family == '文件':
            return status, 'P4-1', note, '核实暂存归属与清理机制'
        if action == 'selection_values':
            return status, 'P3-4', note, '补齐父对象、业务上下文或持久化查询条件'
        return status, 'P4-6', note, '按业务事件核实实例绑定、授权及回读'
    if status not in audit.ENTRY:
        return status, 'P4-8', note, '保留限制，按依据逐项复核'
    if hidden:
        return '默认隐藏', 'P4-8', hidden, '核对可见性与调用策略'
    if g == 'ProcessTimers' and action in ('create', 'revise', 'update'):
        if action == 'update':
            return '现场写入样例', 'P4-5', '仅 revise_catalog_item 切换 ROR 并恢复', '普通字段更新另验'
        return '现场写入样例', 'P4-4', '隔离对象创建 A 或升版 B，已回读', '仅限已验字段'
    if ((g in catalog.restricted_reads.GROUPS and action=='selection_values')
            or (g=='SPCControls' and action in catalog.restricted_reads.SPC_TOOLS)
            or action in ('service_download','service_create','upload')):
        return '待核实','P5-29',note,'按受限原生接口专项核实'
    if status == '原生入口' and action == 'selection_values' and g in catalog.maintenance_choices.FIELDS:
        return '待核实', 'P5-25', note, '使用空表单核实字段候选，禁止提交变更包操作'
    if ((status == '参数匹配' and action in p33.READS)
            or (status == '原生入口' and action == 'selection_values')):
        result = reads[g][action] if status == '参数匹配' else native[g]
        if result in p4.PASSED:
            empty = result in ('空候选', '空列表')
            return ('空响应通过' if empty else '查询通过'), 'P4-8', result, ('补非空样本' if empty else '保留抽检')
        if result == '无样本':
            return '缺少样本', 'P4-8', result, '准备可见样本并按 ID 核实'
        return '查询待修复', 'P4-8', result, ('复核读取角色' if result == '权限不足' else '核对持久化类型、取样路径和表单上下文')
    if status == '参数匹配':
        if action in ('create', 'update') and catalog.catalog_changes.special.handles(g, 'POST' if action == 'create' else 'PUT'):
            return '写入契约通过', 'P5-18', '特殊定义绑定配置与模拟提交', '隔离环境验证实际持久化'
        if g in catalog.catalog_changes.connections.ENTITIES and action in ('create', 'update'):
            return '写入契约通过', 'P5-16', '服务端绑定配置模拟提交与回读', '隔离环境按目标配置并验收'
        if (g in catalog.catalog_changes.SPC and action in ('create', 'update')) or (g == 'isImages' and action == 'update'):
            return '写入契约通过', 'P5-15', '基础字段模拟提交与回读', '隔离环境按目标另行验收'
        if ((g in catalog.catalog_deletion.RELATED and action == 'delete')
                or (g == 'isImages' and action == 'revise')):
            return '写入契约通过', 'P5-14', '受限单次提交及回读模拟验证', '隔离环境按目标另行验收'
        if g == 'EmailGroups' and action in ('create', 'update'):
            return '写入契约通过', 'P5-13', '邮件组成员模拟提交与回读', '隔离环境验证成员变更'
        if action == 'create' and g in catalog.catalog_changes.PREFLIGHT_CREATE:
            source = 'P5-11' if g in catalog.catalog_changes.NEW_CREATE else 'P5-12'
            return '写入契约通过', source, '创建路径及模拟回读通过', '按明确目标另验写入效果'
        old = previous[g, op]
        if old['工具'] != names:
            raise ValueError(f'历史工具变更 {g} {op}')
        result, source = old['核对结果'], 'P3-3'
        if (g, action) in special:
            result, source = '专用参数本地通过', 'P4-3'
        if old['关联查询风险']:
            return '写入前置风险', source, old['关联查询风险'], '先核验查重、定位和回读'
        if result not in ('专用参数本地通过', '基础字段通过', '单实例契约通过'):
            return '待核实', source, result, '补齐请求验证'
        return '写入契约通过', source, result, '隔离环境验证业务效果和回读'
    if status == '原生入口' and g in catalog.extra.SECURITY and action in ('event', 'advanced'):
        return '原生写入待验', 'P5-24', note, '核对身份、主体和权限类型回显，不执行保存或授权'
    if status == '原生入口' and g in catalog.extra.BASES and action in ('event', 'advanced', 'native_update'):
        return '原生写入待验', 'P5-23', note, '核实基类服务对具体类型的解析及回显'
    if status == '原生入口' and g in catalog.extra.CONTEXT and action in ('event', 'advanced'):
        return '原生写入待验', 'P5-22', note, '按子记录键、父对象和关联回显核实原事务'
    if status == '原生入口' and g in catalog.extra.BY_SERVICE and action in ('native_update', 'event', 'advanced'):
        return '原生写入待验', 'P5-21', note, '确认受信任通道、目标回显及效果'
    if status == '原生入口' and g in catalog.events.BY_SERVICE and action == 'native_update':
        return '原生写入待验', 'P5-20', '受限维护 PUT，契约与模拟验证', '核对目标、维护备注和变更包成员关系'
    if status == '原生入口' and g in catalog.events.BY_SERVICE and action in ('event', 'advanced'):
        return '原生写入待验', 'P5-19', '仅集合 New 和实例 Load，契约与模拟验证', '按请求号核对事件回显和事务'
    if status == '原生入口':
        return '原生写入待验', 'P4-6', '已有入口，事件或维护更新效果未逐项验证', '逐事件验证目标与效果，禁止自动重试'
    if action == 'download_by_name':
        return '业务替代路径', 'P3-2', note, '按固定版本验证下载内容'
    return '业务入口待复核', 'P4-8', note, '关联历史专项验收或补端到端验证'


def build(data, tools, reads, native):
    mapper = audit.Mapper(tools)
    if len(tools) != len(mapper.tools):
        raise ValueError('工具名称重复')
    hidden = {n for n, p in TOOL_POLICIES.items() if not p.default_visible}
    summary, groups, matrix, _ = audit.evaluate(data, mapper, hidden)
    if summary['errors'] or summary['added'] or summary['removed']:
        raise ValueError('Swagger 分组缺失或变化，禁止套用旧验收结论')
    baseline = {r['分组']: r['SHA256'] for r in audit.load_rows('modeling-p3-groups.csv')}
    changed = sorted(r[0] for r in groups if baseline.get(r[0]) != r[-1])
    unique = normalize(matrix)
    previous = {(r['分组'], r['归一化操作']): r for r in audit.load_rows('modeling-p3-3-review.csv')}
    special = evidence()
    rows, gaps = [], []
    for (g, op), entry in unique.items():
        family, action, status, names, note, private = entry
        if any(n not in TOOL_POLICIES or not get_tool_func(n) for n in names.split()):
            raise ValueError(f'工具策略或函数缺失 {names}')
        if g in changed:
            level, source, result, follow = '契约变化', 'P4-8', 'Swagger 哈希变化', '重新审查该组'
        else:
            level, source, result, follow = classify(g, op, entry, reads, native, previous, special)
        if g == 'ProcessTimers' and action == 'update' and level == '现场写入样例':
            names += ' revise_catalog_item'
        row = [g, family, op, action, status, names, private, level, source, result, follow, note]
        rows.append(row)
        if status not in audit.ENTRY:
            gaps.append(row)
    mapped = len(rows) - len(gaps)
    summary.update(report_utc=datetime.now(timezone.utc).isoformat(timespec='seconds'),
                   changed_contracts=changed, mapped=mapped, gaps=len(gaps),
                   mapped_percent=round(100 * mapped / len(rows), 2),
                   visible_mapped=sum(r[4] in audit.ENTRY and not r[6] for r in rows),
                   evidence=dict(Counter(r[7] for r in rows)),
                   priority=dict(Counter(PRIORITY[r[7]] for r in rows if r[7] in PRIORITY)),
                   read_results={status: dict(Counter(r[9] for r in rows if r[4] == status
                                                     and r[3] in p33.READS and r[8] == 'P4-8'))
                                 for status in ('参数匹配', '原生入口')},
                   gap_actions=dict(Counter(r[3] for r in gaps)))
    return summary, rows, gaps


def save(summary, rows, gaps):
    header = ['分组', '类别', '归一化操作', '动作', '映射', '工具', 'Agent默认隐藏', '验收分层', '证据阶段', '核对结果', '下一步', '映射依据']
    audit.write_csv('modeling-p4-8-coverage.csv', header, rows)
    audit.write_csv('modeling-p4-8-gaps.csv', header, gaps)
    issues = sorted([PRIORITY[row[7]], *row] for row in rows if row[7] in PRIORITY)
    audit.write_csv('modeling-p4-8-issues.csv', ['优先级', *header], issues)
    (audit.DOCS / 'modeling-p4-8-summary.json').write_text(
        json.dumps(summary, indent=2, ensure_ascii=False) + '\n', encoding='utf8')
    print(summary['mapped'], summary['gaps'], summary['evidence'])


async def scan():
    from agent.llm_client import register_tools
    tools = await register_tools()
    mapper = audit.Mapper(tools)
    groups = p33.inventory()
    p33.verify_scope(mapper, groups)
    for entity in catalog.IDENTITY_SELECTIONS:
        groups.setdefault(entity, {})['selection_values'] = {'工具': 'request_catalog_selection_values'}
    async with httpx.AsyncClient(base_url=audit.CAMSTAR_BASE_URL.rstrip('/') + '/',
                                 headers=audit.get_headers(), timeout=20,
                                 trust_env=audit.CAMSTAR_TRUST_ENV, verify=False) as client:
        data = await audit.collect(client)
    reads = await p33.batch({g: ops for g, ops in groups.items() if any(a in p33.READS for a in ops)}, p33.reads)
    native = await p33.batch({r['分组']: True for r in audit.load_rows('modeling-p3-operations.csv')
                              if r['判定'] == '原生入口' and r['动作'] == 'selection_values'}
                             | {catalog.EntityService[e]: True for e in catalog.NATIVE_IDENTITY_SELECTIONS}
                             | dict.fromkeys(catalog.context_choices.FIELDS, True), native_probe)
    return build(data, tools, reads, native)


async def main():
    save(*await scan())


if __name__ == '__main__':
    logging.disable(logging.INFO)
    asyncio.run(main())
