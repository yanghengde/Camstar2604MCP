"""Recheck unresolved P5-6/7 reads with the configured identity. Never create samples."""
import asyncio
from collections import Counter
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import validate_modeling_p5_1 as p51, validate_modeling_p5_4 as p54
from scripts import validate_modeling_p5_5 as p55, validate_modeling_p5_7 as prev
from tools import catalog_modeling as catalog

audit = prev.audit
HEADER = ['分组', '归一化操作', '动作', '工具', '原分层', '列表取样', '计数核对', '原操作已调用',
          '本轮结果', '跟进类别', '补充证据', '下一步']


def inventory():
    matrix = audit.load_rows('modeling-p5-6-coverage.csv')
    idx = {(r['分组'], r['动作']): r for r in matrix if r['动作'] in prev.prior.READS}
    todo = {k: r['验收分层'] for k, r in idx.items() if r['验收分层'] in ('缺少样本', '查询待修复')}
    for item in audit.load_rows('modeling-p5-7-issues.csv'):
        key = item['分组'], item['动作']
        if key in todo or idx[key]['归一化操作'] != item['归一化操作'] or idx[key]['工具'] != item['工具']:
            raise ValueError('历史查询证据冲突')
        todo[key] = item['验收分层']
    if Counter(todo.values()) != {'缺少样本': 161, '查询待修复': 54, '待复核': 2}:
        raise ValueError('P5-8 待核实范围变化')
    return idx, todo


def call_read(schemas, invoke, tool, args):
    if tool not in schemas or prev.TOOL_POLICIES[tool].effect != 'read' or not prev.get_tool_func(tool):
        raise ValueError('未注册的只读工具')
    return invoke(tool, args)


def probe_page(row, schemas, invoke, samples):
    group, tool = row['分组'], row['工具']
    args = prev.arguments(row, schemas[tool], None)
    raw = call_read(schemas, invoke, tool, args)
    outcome = prev.check(row, raw, samples)
    if outcome == '有样本' and group in (catalog.REVISIONED | prev.catalog_reads.VERSIONED):
        item = json.loads(raw)['rows'][0]
        try:
            samples[group] = prev.catalog_reads.project(item, ('InstanceID', 'Name', 'Revision'), {})
        except (ValueError, TypeError, KeyError):
            samples.pop(group, None)
            return '样本身份不完整'
    return outcome


def classify(level, outcome, sample, count):
    if level == '缺少样本' and (count not in ('零', '正数') or
            (sample == '空列表' and count != '零') or (sample == '有样本' and count != '正数')):
        return '取样与计数待复核', '按原账号核实集合与计数范围'
    if outcome in prev.PASS:
        return '原操作通过', '保留抽检'
    if outcome == '无样本':
        return '当前身份无可见样本', '核实现有测试样本及适用组织，不创建记录'
    if outcome == '权限不足':
        return '服务授权待核实', '按服务核实有效权限，保留现有限制'
    if outcome == '非持久化字段' or sample == '非持久化字段':
        return '基类查询受限', '按实际对象显式选择具体类型'
    if outcome == '身份一致但详情不完整':
        return '详情字段待核实', '核实字段适用性与具体类型'
    return '查询待复核', '复查返回格式与取样条件'


def review(schemas, invoke):
    idx, todo = inventory()
    results, samples, pages = [], {}, {}
    for (group, action), level in sorted(todo.items()):
        row = idx[group, action]
        tool = row['工具']
        called = True
        sample, count = '', ''
        if action in ('list', 'get'):
            if group not in pages:
                pages[group] = probe_page(idx[group, 'list'], schemas, invoke, samples)
            sample = pages[group]
        if level == '缺少样本':
            counter = idx[group, 'count']
            args = prev.arguments(counter, schemas[counter['工具']], None)
            raw = call_read(schemas, invoke, counter['工具'], args)
            status = prev.check(counter, raw, {})
            count = ('零' if json.loads(raw) == 0 else '正数') if status == '非负整数' else status
        if action == 'list':
            outcome = sample
        elif action == 'get' and group not in samples:
            called = False
            outcome = '无样本' if sample == '空列表' else '取样失败'
        else:
            args = prev.arguments(row, schemas[tool], samples.get(group))
            if row['类别'] == '维护服务':
                if action != 'selection_values':
                    raise ValueError('不允许执行维护事件')
                args.update(entity=row['映射依据'].split(',')[0].removeprefix('entity='), maintenance=True)
            raw = call_read(schemas, invoke, tool, args)
            outcome = prev.check(row, raw, samples)
        task, follow = classify(level, outcome, sample, count)
        results.append([group, row['归一化操作'], action, tool, level, sample, count, called, outcome, task,
                        row['P5补充证据'], follow])
    return results


async def scoped_checks():
    # Explicit P5-1 and P5-5 targets only, independent of the base request outcome.
    checks = await p51.prior.batch(p51.EXAMPLES, p51.probe)
    rows = [[base, p51.EXAMPLES[base], action, outcome]
            for base, results in checks.items() for action, outcome in results.items()]
    rows.extend([base, child, action, outcome] for base, child, action, _, _, outcome in await p55.review())
    return rows


def permissions(invoke):
    rows = []
    for action in ('create', 'update', 'delete'):
        opts = {'name': 'P58_READ_ONLY_PROBE'} if action == 'create' else {}
        result = json.loads(invoke('get_catalog_contract', dict(entity='RolePermissionses', operation=action,
                                                                preflight=opts)))['preflight']
        if result['submission_state'] != 'not_submitted' or result['write_permission'] != 'unverified':
            raise ValueError('角色权限预查状态异常')
        rows.append([action, result['status'], result.get('error_code', ''), result.get('native_error_code', ''),
                     result.get('service_label', ''), result['write_permission'], result['submission_state']])
    return rows


def sample_list(rows):
    audit.write_csv('modeling-p5-8-samples.csv',
                    ['实体', '详情工具', '是否需要版本', '列表', '计数', '现场样本情况', '组织范围是否可比', '脱敏依据'],
                    [[r[0], r[3], r[0] in catalog.REVISIONED or r[0] in prev.catalog_reads.VERSIONED,
                      r[5], r[6], '', '', ''] for r in rows if r[9] == '当前身份无可见样本'])


def save(rows):
    if len(rows) != 217 or len({(r[0], r[1]) for r in rows}) != len(rows):
        raise ValueError('复验明细与历史清单不一致')
    summary = dict(checked_at=datetime.now(timezone.utc).isoformat(timespec='seconds'), operations=len(rows),
                   invoked=sum(r[7] for r in rows), levels=Counter(r[4] for r in rows),
                   results=Counter(r[8] for r in rows), tasks=Counter(r[9] for r in rows))
    audit.write_csv('modeling-p5-8-review.csv', HEADER, rows)
    sample_list(rows)
    (audit.DOCS / 'modeling-p5-8-summary.json').write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + '\n', encoding='utf8')
    print(summary)


def save_supplement(scope, roles):
    audit.write_csv('modeling-p5-8-scoped.csv', ['基类', '具体类型', '操作', '结果'], scope)
    audit.write_csv('modeling-p5-8-roles.csv', ['操作', '状态', '错误分类', 'MES错误码', '服务显示名', '写权限', '提交状态'], roles)


async def check_permissions():
    rows = await p54.review()
    audit.write_csv('modeling-p5-8-permissions.csv', list(audit.load_rows('modeling-p5-4-review.csv')[0]), rows)
    return rows


async def supplement(roles):
    await check_permissions()
    save_supplement(await scoped_checks(), roles)


if __name__ == '__main__':
    logging.disable(logging.INFO)
    with prev.session() as (schemas, invoke):
        save(review(schemas, invoke))
        roles = permissions(invoke)
    asyncio.run(supplement(roles))
