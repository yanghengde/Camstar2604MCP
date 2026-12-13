"""Reconcile current Swagger and read checks with historical P4/P5 evidence, without MES writes."""
import asyncio
from collections import Counter, defaultdict
import json
import logging
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import audit_modeling_p3 as audit, validate_modeling_p4_8 as release

HEADER = ['分组', '类别', '归一化操作', '动作', '映射', '工具', 'Agent默认隐藏', '验收分层', '证据阶段',
          '核对结果', '下一步', '映射依据', 'P4-8验收分层', 'P5补充证据', '跟进类别', '优先级']
READ_LEVELS = {'查询通过', '空响应通过', '缺少样本', '查询待修复'}
PASSED = {'查询通过', '空响应通过'}
WORK = {
    '现场失败': '上传失败', '目标未核实': '事件目标未核实', '缺少样本': '详情缺样本',
    '写入契约通过': '普通写入待现场验收', '原生写入待验': '原生写入待现场验收',
    '业务入口待复核': '业务证据待关联', '空响应通过': '空响应待补非空样本',
}


def evidence():
    # A child operation already has its own matrix row. Never count it again for its base.
    options = {}
    for r in audit.load_rows('modeling-p5-1-review.csv'):
        target = r['concrete_entity'] or ('BOMs' if r['工具'] == 'get_bom_details' else '')
        if target:
            options[r['分组'], r['原操作']] = ('P5-1', target, r['本次结果'])
    for r in audit.load_rows('modeling-p5-5-review.csv'):
        if r['操作'] == 'get' and r['结果'] == '身份一致':
            base = r['基类']
            options[base, 'GET /api/' + base + '/{key}'] = ('P5-5', r['具体类型'], r['结果'])
    checks = {}
    for r in audit.load_rows('modeling-p5-2-review.csv'):
        if r['提交状态'] != 'not_submitted' or r['写权限'] != 'unverified':
            raise ValueError('P5-2 预查证据不一致')
        checks[r['实体'], r['目标路径']] = 'P5-2 ' + (r['错误分类'] or r['状态'])
    children = defaultdict(Counter)
    for r in audit.load_rows('modeling-p5-3-review.csv'):
        if r['提交状态'] != 'not_submitted' or r['写权限'] != 'unverified':
            raise ValueError('P5-3 预查证据不一致')
        children[r['基类'], r['操作']][r['错误分类'] or r['状态']] += 1
    return options, checks, children


def follow(row, options, checks, children):
    group, _, op, action, status, _, _, level = row[:8]
    key = group, op
    priority = release.PRIORITY.get(level, '')
    task = WORK.get(level, level)
    extra = ''
    if level == '查询待修复':
        task = '直接查询待核实'
        if key in options:
            stage, child, result = options[key]
            extra = f'{stage} {child} {result}'
            if result in release.p4.PASSED:
                task = '具体类型可查'
                row[10] = '限定具体类型使用，原接口仍未通过'
            elif result == '无样本':
                task = '具体类型缺样本'
                row[10] = '补具体类型样本后核实详情'
        elif group == 'RolePermissionses':
            task = '角色权限待核实'
            extra = 'P5-4 RolePermissionsMaint Load 13369354'
            row[10] = '核对服务授权对象与只读隔离'
    elif level == '写入前置风险':
        extra = checks[key]
        counts = children.get((group, action))
        if counts:
            extra += '；P5-3 ' + '、'.join(f'{k} {v}' for k, v in sorted(counts.items()))
            task = '具体类型写入待验'
            row[10] = '按实际类型核对目标和载荷，现场写入另需授权'
        else:
            task = '角色权限待核实' if group == 'RolePermissionses' else '写入前置风险'
            row[10] = '先核实详情读取，再复核写入前置条件'
    elif status not in audit.ENTRY and not priority:
        if row[1] == '文件':
            task = '文件变体受限'
            row[10] = '核实服务范围、文件归属与清理机制'
        elif action == 'selection_values':
            if status == '受限':
                task = '敏感候选受限'
                row[10] = '核实最小字段、允许的引用和权限，不开放任意表单'
            elif '2424886' in row[11]:
                task = '候选非持久化'
                row[10] = '核对具体类型候选与维护表单的语义差异'
            else:
                task = '候选上下文待核实'
                row[10] = '查明父对象、必要上下文和选择值表达式'
        elif action in ('advanced', 'event', 'native_update'):
            task = '原生维护仅契约'
            row[10] = '按业务效果选取必要操作，先核对目标、权限及回读'
        elif group == 'SPCControls' and action in release.p33.READS:
            task = 'SPC 基类查询受限'
        elif '2424886' in row[11]:
            task = '受限基类写入'
            row[10] = '先核实已有具体类型入口是否满足业务，不跨类型提交'
        else:
            task = '其他受限实体写入'
    elif level == '业务入口待复核':
        task = '业务查询待验' if action in release.p33.READS else '业务写入或下载待验'
    return extra, task, priority


def reconcile(summary, matrix):
    baseline = {(r['分组'], r['归一化操作']): r for r in audit.load_rows('modeling-p4-8-coverage.csv')}
    if len(matrix) != len(baseline) or {(r[0], r[2]) for r in matrix} != baseline.keys():
        raise ValueError('操作集合与 P4-8 不一致，须重新审查差异')
    previous = evidence()
    rows = []
    for source in matrix:
        row = list(source)
        old = baseline[row[0], row[2]]
        if row[8] == 'P4-8':
            row[8] = 'P5-6' if row[7] in READ_LEVELS else 'P5-6 映射'
        extra, task, priority = follow(row, *previous)
        rows.append([*row, old['验收分层'], extra, task, priority])
    gaps = [r for r in rows if r[4] not in audit.ENTRY]
    issues = sorted((r for r in rows if r[-1]), key=lambda r: (r[-1], r[-2], r[0], r[2]))
    probes = [r for r in rows if r[7] in READ_LEVELS]
    summary = dict(summary, direct_checks=len(probes), direct_passed=sum(r[7] in PASSED for r in probes),
                   follow_up=dict(Counter(r[-2] for r in issues)),
                   workstreams=dict(Counter(r[-2] for r in rows)),
                   priority_gap_overlap=sum(bool(r[-1]) for r in gaps),
                   mapping_changes=sum(r[4] != baseline[r[0], r[2]]['映射'] for r in rows),
                   level_changes=sum(r[7] != r[12] for r in rows))
    if summary['mapped'] + len(gaps) != len(rows) or summary['priority'] != Counter(r[-1] for r in issues):
        raise ValueError('分项与汇总不一致')
    return summary, rows, gaps, issues


def save(summary, rows, gaps, issues):
    for name, data in [('coverage', rows), ('gaps', gaps), ('issues', issues)]:
        audit.write_csv(f'modeling-p5-6-{name}.csv', HEADER, data)
    batches = defaultdict(list)
    for row in rows:
        batches[row[-1], row[-2], row[3]].append(row)
    plan = []
    for (priority, task, action), items in sorted(batches.items(), key=lambda pair: (pair[0][0] or 'Z', *pair[0][1:])):
        plan.append([priority, task, action, len(items), sum(r[4] in audit.ENTRY for r in items),
                     len({r[0] for r in items}), ' / '.join(sorted({r[10] for r in items}))])
    audit.write_csv('modeling-p5-6-plan.csv',
                    ['优先级', '跟进类别', '动作', '操作数', '已映射数', '涉及分组数', '下一步'], plan)
    (audit.DOCS / 'modeling-p5-6-summary.json').write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + '\n', encoding='utf8')
    print(summary['mapped'], summary['gaps'], summary['follow_up'])


async def main():
    summary, matrix, _ = await release.scan()
    save(*reconcile(summary, matrix))


if __name__ == '__main__':
    logging.disable(logging.INFO)
    asyncio.run(main())
