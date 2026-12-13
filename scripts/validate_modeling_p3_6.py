"""Read-only maintenance write review. Fetch Swagger. Never invoke events or submit changes."""
import asyncio
from collections import Counter
import json
import logging
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core.http_client import request
from scripts import audit_modeling_p3 as audit
from tools.modeling_details import raw_json

EVENTS = ('NewCopy', 'SaveAs', 'NewRev', 'NewRevCopy', 'SaveAsRev', 'ExecuteAddRev',
          'AssignChangePackage', 'RemoveChangePackages', 'Freeze', 'UnFreeze')


def inspect_service(g, doc):
    props = doc['components']['schemas'][g]['properties']
    description = doc['info']['description']
    if not description.startswith('<b>List of events: </b>'):
        raise ValueError(f'{g} 事件格式变化')
    names = {name.strip() for name in description.split('</b>')[-1].split(';') if name.strip()}
    if not names or not all(re.fullmatch(r'[a-zA-Z_]\w*', name) for name in names):
        raise ValueError(g)
    op = doc['paths'][f'/api/{g}/{{key}}']['put']
    model = op['requestBody']['content']['application/json']['schema']['$ref'].split('/')[-1]
    if model != g:
        raise ValueError(f'{g} 更新模型变化')
    fields = [k for k in ('changePackageToAssign', 'changePackagesToRemove', 'dataVersion', 'eSigRequirement')
              if k in props]
    return [g, ' '.join(k for k in EVENTS if k in names), ' '.join(fields), len(names)]


async def services():
    groups = sorted(r['分组'] for r in audit.load_rows('modeling-p3-groups.csv') if r['类别'] == '维护服务')
    limit = asyncio.Semaphore(3)

    async def one(g):
        async with limit:
            raw = await request('GET', f'/swagger/{g}/swagger.json', response_formatter=raw_json)
            return inspect_service(g, json.loads(raw))

    return await asyncio.gather(*(one(g) for g in groups))


async def validate_copy(g):
    from tools import catalog_modeling as catalog
    contract = json.loads(await catalog.get_catalog_contract(g, 'create'))
    if not contract.get('copy_preview_supported') or not contract.get('write_enabled'):
        raise ValueError(g)
    fields = sorted(set(contract['writable_fields']) - {'name'})
    if fields != sorted(['description', 'notes'] + (['relativePriority'] if g == 'PriorityCodes' else [])):
        raise ValueError(f'{g} 字段变化')
    page = json.loads(await catalog.list_catalog_items(g, limit=1))
    rows = page['rows']
    if not rows and page['complete']:
        return [g, ' '.join(fields), '无可见样本', '无可见样本']
    key = rows[0]['InstanceID']
    impact = json.loads(await catalog.get_catalog_item(g, instance_id=key, view='change_package_impact'))
    preview = json.loads(await catalog.get_catalog_item(g, instance_id=key, view='copy_preview'))
    if not impact.get('complete'):
        raise ValueError(f'{g} 关联检查未核实')
    if not preview.get('complete'):
        outcome = '受保护或不可复制'
    elif not preview['has_values']:
        outcome = '无可复制字段'
    else:
        if preview['copy_from']['instance_id'] != key or not set(preview['copy_fields']) <= set(fields):
            raise ValueError(g)
        outcome = '基础字段已预览'
    return [g, ' '.join(fields), impact['status'], outcome]


async def copy_samples():
    from tools.catalog_write_checks import COPYABLE
    limit = asyncio.Semaphore(2)

    async def one(g):
        async with limit:
            return await validate_copy(g)
    return await asyncio.gather(*(one(g) for g in sorted(COPYABLE)))


def save(rows, samples):
    from tools.catalog_write_checks import COPYABLE
    from tools.catalog_modeling import RevisionEntity
    from typing import get_args

    targets = {r['维护服务']: r['匹配实体'] for r in audit.load_rows('modeling-p3-5-services.csv')}
    ops = audit.load_rows('modeling-p3-operations.csv')
    revisions = {r['分组']: r for r in ops if r['动作'] == 'revise'}
    native = {r['分组']: r['工具'] for r in ops if r['动作'] == 'native_update' and r['判定'] == '原生入口'}
    if {g for g, *_ in rows} != targets.keys() or {g for g, *_ in samples} != COPYABLE:
        raise ValueError('核查范围发生变化')
    report = []
    for service, events, fields, total in rows:
        entity = targets[service]
        revision = ''
        if 'NewRev' in events.split():
            item = revisions[entity]
            revision = item['工具'] or '受限'
            if revision == 'revise_catalog_item' and entity not in get_args(RevisionEntity):
                raise ValueError(entity)
        copy = 'create_catalog_item 基础字段' if entity in COPYABLE else ''
        report.append([service, entity, total, events, fields, copy, revision, native.get(service, '')])
    audit.write_csv('modeling-p3-6-maintenance.csv',
                    ['维护服务', '目标实体', '声明事件数', '重点事件', '契约字段', '复制替代入口',
                     '版本入口', '已有维护更新入口'], report)
    audit.write_csv('modeling-p3-6-copy.csv', ['实体', '可复制字段', '包关联预查', '复制预览'], samples)
    print(len(rows), Counter(r[6] for r in report), Counter(r[-1] for r in samples))


async def main():
    save(await services(), await copy_samples())


if __name__ == '__main__':
    logging.disable(logging.INFO)
    asyncio.run(main())
