"""Read-only subtype checks for the P4-8 query exceptions, without saving business records."""
import asyncio
from collections import Counter
import json
import logging
from pathlib import Path
import sys
from xml.etree import ElementTree

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import audit_modeling_p3 as audit, validate_modeling_p3_3 as prior
from tools import boms, catalog_modeling as catalog, catalog_reads as scope

EXAMPLES = {
    'Applications': 'ChangeMgtApplications', 'Bills': 'BOMs', 'JobControls': 'JobModels',
    'NamedDataObjectEntitySubEntities': 'ActionCategories', 'ObjectGroups': 'FailureModeGroups',
    'ProcessLists': 'TaskLists', 'ProcessObjectTemplates': 'ActivityTemplates',
    'ProductionProcesses': 'ElectronicProcedures', 'RevisionedObjectEntitySubEntities': 'ProcessTimers',
    'UIProviderComponents': 'UIPageFlows', 'UserCodes': 'CarrierStatusCodes', 'UserCodeWithWMs': 'Owners',
}


def verify_metadata(content, mapping=None):
    root = ElementTree.fromstring(content)
    parents = {x.get('Name'): x.get('BaseType', '').split('.')[-1] for x in root.findall('.//{*}EntityType')}
    entities = {x.get('Name'): x.get('EntityType').split('.')[-1].removesuffix('Entity')
                for x in root.findall('.//{*}EntitySet')}
    for base, choices in (scope.SUBTYPES if mapping is None else mapping).items():
        for choice in choices:
            current = entities[choice]
            seen = set()
            while current and current not in seen:
                seen.add(current)
                current = parents.get(current)
                if current == entities[base]:
                    break
            else:
                raise ValueError(f'{base} / {choice} inheritance mismatch')


async def probe(base, concrete):
    results = {}
    kwargs = dict(concrete_entity=concrete)
    page, error = await prior.invoke(catalog.list_catalog_items, base, limit=1, **kwargs)
    rows = page.get('rows') if isinstance(page, dict) else None
    sample = rows[0] if isinstance(rows, list) and rows else None
    results['list'] = error or ('有样本' if sample and sample.get('InstanceID') and sample.get('Name')
                                else '空列表' if rows == [] and page.get('complete') else '未核实')
    results['get'] = '无样本' if results['list'] == '空列表' else '取样失败'
    if results['list'] == '有样本':
        if concrete == 'BOMs':
            detail = json.loads(await boms.get_bom_details(instance_id=sample['InstanceID']))
            error = prior.failure(detail) if detail.get('error') else ''
        else:
            detail, error = await prior.invoke(catalog.get_catalog_item, base, instance_id=sample['InstanceID'], **kwargs)
        keys = ['InstanceID', 'Name'] + (['Revision'] if sample.get('Revision') else [])
        ok = (detail and detail.get('complete') and isinstance(detail.get('data'), dict)
              and (detail.get('source') == 'BOMs/' + sample['InstanceID'] if concrete == 'BOMs'
                   else detail.get('entity') == concrete)
              and all(detail['data'].get(k) == sample[k] for k in keys))
        results['get'] = error or ('身份一致' if ok else '身份未核实')
    count, error = await prior.invoke(catalog.count_catalog_items, base, **kwargs)
    results['count'] = error or ('非负整数' if type(count) is int and count >= 0 else '计数未核实')
    for maintenance in ([False, True] if base in scope.MAINTENANCE_BASES else [False]):
        values, error = await prior.invoke(catalog.request_catalog_selection_values, base, maintenance=maintenance,
                                           selection_values_expression='ObjectToChange', **kwargs)
        results['native' if maintenance else 'selection_values'] = error or prior.selection(values)
    return results


async def review():
    checks = await prior.batch(EXAMPLES, probe)
    services = {catalog.EntityService[g]: g for g in scope.MAINTENANCE_BASES}
    rows = []
    for item in audit.load_rows('modeling-p4-8-issues.csv'):
        if item['验收分层'] != '查询待修复':
            continue
        group, action = item['分组'], item['动作']
        base = services.get(group, group)
        if base in EXAMPLES:
            outcome = checks[base]['native' if group in services else action]
            target = EXAMPLES[base]
        else:
            if action != 'get' or item['核对结果'] != '权限不足':
                raise ValueError(group)
            actions = prior.inventory()[group]
            outcome = (await prior.reads(group, {k: v for k, v in actions.items() if k in ('list', 'get')}))['get']
            target = ''
        standard_bom = target == 'BOMs' and action == 'get'
        tool = 'get_bom_details' if standard_bom else item['工具']
        rows.append([group, item['归一化操作'], item['核对结果'], tool, '' if standard_bom else base,
                     '' if standard_bom else target, group in services, outcome])
    return rows


async def check_site_metadata(mapping=None):
    async with httpx.AsyncClient(base_url=audit.CAMSTAR_BASE_URL.rstrip('/') + '/', headers=audit.get_headers(),
                                 trust_env=audit.CAMSTAR_TRUST_ENV, verify=False, timeout=60) as client:
        response = await client.get('api/$metadata')
        response.raise_for_status()
        verify_metadata(response.content, mapping)


async def main():
    await check_site_metadata()
    rows = await review()
    audit.write_csv('modeling-p5-1-review.csv',
                    ['分组', '原操作', '原结果', '工具', 'entity', 'concrete_entity', 'maintenance', '本次结果'], rows)
    print(len(rows), Counter(r[-1] for r in rows))


if __name__ == '__main__':
    logging.disable(logging.INFO)
    asyncio.run(main())
