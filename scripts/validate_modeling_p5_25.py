"""Reconcile normalized P5-24 gaps. Live calls only inspect Swagger, samples and references."""
import asyncio
from collections import Counter
import csv
import json
import logging
from pathlib import Path
import sys
from typing import get_args

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import audit_modeling_p3 as audit, validate_modeling_p5_7 as prev
from tools import catalog_modeling as c, catalog_deletion as deletion
from core.http_client import close_client

DELETE = frozenset(get_args(deletion.AdditionalCatalog))
SELECT = c.maintenance_choices.FIELDS
LEDGER = 'modeling-p5-25-gaps.csv'


def classify(g, action, status):
    if status in audit.ENTRY and action in ('delete', 'selection_values'):
        if action == 'delete':
            return '已封装单实例删除', '先用 get_catalog_item 的 deletion_impact 检查引用，隔离样本待验'
        return '已封装字段候选', '仅查 allowed_expressions，待现场验证候选，不支持基类 ObjectToChange'
    if action in ('upload', 'service_create', 'service_download'):
        return '文件与暂存', '核实 serviceName、文件归属、清理机制及哈希，禁止重放上传'
    if g in ('SPCControls', 'SPCControlMaint'):
        return '非持久化身份', '核查 2424886 及持久化替代对象，不推断实例 ID'
    if g in ('SetSessionFilterTags', 'SetSessionFilterTagMaint'):
        return '会话范围', '确认会话归属及只读必填名称的来源'
    if g in ('Resources', 'ResourceMaint'):
        return '资源专用流程', '核对 prepare_resource_change 的适用动作和资源依赖'
    if g == 'ProcessTimerMaint':
        return '实例绑定', '补请求与事务关联证据，核实 Load 的实例回执'
    if g in c.extra.SECURITY or g.startswith(('RolePermissions', 'ESig', 'Employee', 'V4_', 'SetupAccess',
                                              'ExternalPermissions', 'ModelingESig')):
        return '身份与权限', '核实服务权限标识、主体和组织边界，不扩大授权'
    if g in c.dispatch.BASES and action in ('create', 'update'):
        return '已有子类分派', f'{action}_catalog_item 指定 concrete_entity，plan_entities 只生成计划'
    if g in c.extra.BASES or g in c.dispatch.BASES:
        return '基类与继承', '核对具体子类、版本及继承，子类操作不计入基类覆盖'
    if g in c.extra.CONTEXT or g in ('WIPMsgMaint', 'SubentityMaintenance'):
        return '父子与上下文', '核对父对象、子记录键及事件必填上下文'
    if g.startswith(('AIServer', 'FTPTransport', 'MSMQTransport', 'SMTPTransport', 'SPCConnection',
                     'SignalRConfiguration', 'TargetSystem', 'WebServiceTransport')):
        return '连接配置', '核实敏感字段保留、依赖及脱敏回读'
    if action == 'delete':
        return '删除依赖', deletion.LIMITS.get(g) or '补齐反向引用、使用历史及删除后双重回查'
    return '专项维护', '核实专用字段、目标绑定与提交后回读'


def reconcile(mapper, baseline):
    rows, keys, remaining = [], set(), set()
    for r in audit.load_rows('modeling-p5-6-coverage.csv'):
        g, op, action = r['分组'], r['归一化操作'], r['动作']
        key = g, op
        if key in keys:
            raise ValueError(key)
        keys.add(key)
        status, tool, note = mapper.match(g, op, action)
        if status not in audit.ENTRY:
            remaining.add(key)
        if key not in baseline:
            continue
        category, todo = classify(g, action, status)
        rows.append([g, op, action, baseline[key], status, tool, category, todo, note])
    if len(keys) != 3836 or len(rows) != 248 or not remaining <= baseline.keys():
        raise ValueError('归一化清单或基线已变化')
    return rows, dict(total=len(keys), covered=len(keys)-len(remaining), remaining=len(remaining),
                      added=len(rows)-len(remaining), categories=Counter(r[6] for r in rows),
                      remaining_actions=Counter(r[2] for r in rows if r[4] not in audit.ENTRY))


async def verify_sql():
    try:
        for g in sorted(DELETE):
            if await deletion.query_rows(deletion.sql(g)) != []:
                raise ValueError(g)
    finally:
        await close_client()


def verify(schemas, invoke, g):
    selection = g in SELECT
    action = 'selection_values' if selection else 'delete'
    tool = 'request_catalog_selection_values' if selection else 'delete_catalog_item'
    if g not in audit.choices(schemas[tool]['entity']) or not prev.TOOL_POLICIES[tool].default_visible:
        raise ValueError(tool)
    info = json.loads(invoke('get_catalog_contract', dict(entity=g, operation=action, maintenance=selection)))
    route = f'POST /api/{g}/RequestSelectionValues' if selection else f'DELETE /api/{g}/{{key}}'
    if info.get('method', '') + ' ' + info.get('path', '') != route:
        raise ValueError('契约不匹配 ' + g)
    if selection:
        if not info.get('selection_enabled') or info['allowed_expressions'] != list(SELECT[g]):
            raise ValueError(g)
        return dict(route=route, fields=info['allowed_expressions'], query='not_submitted')
    if not info.get('write_enabled') or info['checked_references'] != list(deletion.COMMON + deletion.LINKS[g]):
        raise ValueError(g)
    if g in c.REASON_MAINTENANCE:
        kind = next(k for k, entity in deletion.modeling_usage.QUALITY.items() if entity == g)
        page = json.loads(invoke('list_quality_references', dict(kind=kind, limit=1)))
    else:
        page = json.loads(invoke('list_catalog_items', dict(entity=g, limit=1)))
    sample = 'no_sample' if page.get('complete') else 'unknown'
    if page.get('rows'):
        row = page['rows'][0]
        review = json.loads(invoke('get_catalog_item', dict(entity=g, instance_id=row['InstanceID'],
                                                            name=row['Name'], view='deletion_impact')))
        sample = review.get('decision', 'unknown')
    return dict(route=route, references=len(info['checked_references']), sample=sample, delete='not_submitted')


def run():
    baseline = {(r['分组'], r['归一化操作']): r['P5-24状态'] for r in audit.load_rows(LEDGER)}
    asyncio.run(verify_sql())
    with prev.session() as (schemas, invoke):
        from agent.llm_client import openai_tools
        rows, report = reconcile(audit.Mapper(openai_tools), baseline)
        report.update(tools=len(schemas), contracts=[verify(schemas, invoke, g) for g in sorted(DELETE | SELECT.keys())])
    if report['added'] != 16:
        print('后续阶段已扩展路由，保留 P5-25 历史快照。')
        return
    with (audit.DOCS / LEDGER).open('w', encoding='utf-8-sig', newline='') as f:
        writer = csv.writer(f, lineterminator='\n')
        writer.writerow(['分组', '归一化操作', '动作', 'P5-24状态', '当前映射', '工具', '分类', '下一步', '映射依据'])
        writer.writerows(rows)
    (audit.DOCS / 'modeling-p5-25-review.json').write_text(json.dumps(report, ensure_ascii=False, indent=2)+'\n',
                                                           encoding='utf8')
    print(report['covered'], report['remaining'])


if __name__ == '__main__':
    logging.disable(logging.INFO)
    run()
