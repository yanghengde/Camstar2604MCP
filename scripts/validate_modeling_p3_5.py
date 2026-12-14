"""Validate direct references against the deployed schema and sample identities. No maintenance events."""
import asyncio
from collections import Counter
import json
import logging
from pathlib import Path
import sys
from xml.etree import ElementTree as ET

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import audit_modeling_p3 as audit
from tools import catalog_modeling, factory_modeling, modeling_usage as usage, quality, resources
from tools.modeling_details import _has_next_link


def tool_for(g):
    if g in usage.FACTORY:
        return factory_modeling.get_factory_modeling_object, {'entity': g}
    if g in usage.CATALOG:
        return catalog_modeling.get_catalog_item, {'entity': g}
    if g in usage.RESOURCE_GROUP:
        return resources.get_resource_group_details, {}
    kind = next(k for k, entity in usage.QUALITY.items() if entity == g)
    return quality.get_quality_reference_details, {'kind': kind}


async def sample(g):
    if await usage.query_rows(usage.sql(g)) != []:
        raise ValueError(f'{g} 空集探针异常')
    data = await usage.ReadContext(1).get(g, params={'$top': 1, '$select': 'InstanceID,Name'})
    rows = data['value']
    if not rows and not _has_next_link(data):
        return '无可见样本'
    row = rows[0]
    tool, args = tool_for(g)
    result = json.loads(await tool(**args, instance_id=row['InstanceID'], view='where_used'))
    if not result.get('complete'):
        return '未核实 ' + result.get('failed_stage', '入口')
    if result['target'] != {k: row[k] for k in ('InstanceID', 'Name')}:
        raise ValueError(f'{g} 身份不符')
    if set(result['references']) != set(usage.SCOPE[g][2]):
        raise ValueError(f'{g} 引用范围不符')
    named = json.loads(await tool(**args, name=row['Name'], view='where_used'))
    if named != result:
        return '未核实 名称与ID查询不一致'
    return result['status']


async def samples():
    limit = asyncio.Semaphore(3)

    async def check(g):
        async with limit:
            return await sample(g)
    groups = sorted(usage.SCOPE.keys() - usage.PERSONNEL_AND_TRIAGE.keys())
    return dict(zip(groups, await asyncio.gather(*(check(g) for g in groups))))


def metadata(raw):
    root = ET.fromstring(raw)
    types = {x.get('Name'): x for x in root.findall('.//{*}EntityType')}
    sets = {x.get('Name'): x.get('EntityType').split('.')[-1] for x in root.findall('.//{*}EntitySet')}
    groups = sorted(r['分组'] for r in audit.load_rows('modeling-p3-groups.csv') if r['类别'] == '维护服务')
    entities = {r['分组'] for r in audit.load_rows('modeling-p3-groups.csv') if r['类别'] == '实体'}
    by_type = {}
    for entity in sorted(entities):
        if entity in sets:
            by_type.setdefault(sets[entity], []).append(entity)

    def declared(t):
        events = t.get('{customAttribute}EventList', '').split(';')
        return 'ExecuteWhereUsedQuery' in (name.strip() for name in events)

    rows = []
    for group in groups:
        service = types[sets[group]]
        fields = {f.get('Name'): f.get('Type') for f in service}
        target = fields.get('ObjectChanges', '').split('.')[-1]
        event = declared(types[target]) if target else False
        rows.append([group, target, ' '.join(by_type.get(target, [])), int(declared(service)),
                     int(event), int('WhereUsed' in fields), int('WhereUsedConfig' in fields)])
    return rows


def save(matrix, results):
    rows = []
    for g, status in sorted(results.items()):
        tool, args = tool_for(g)
        arg = ','.join(f'{k}={v}' for k, v in args.items())
        links = usage.SCOPE[g][2]
        rows.append([g, tool.__name__, arg, 'where_used', len(links), ' '.join(links), status])
    audit.write_csv('modeling-p3-5-services.csv',
                    ['维护服务', 'ObjectChanges类型', '匹配实体', '服务声明事件', '目标类型声明事件',
                     'WhereUsed字段', 'WhereUsedConfig字段'], matrix)
    audit.write_csv('modeling-p3-5-usage.csv',
                    ['实体', '只读工具', '参数', 'view', '字段数', '直接引用字段', '样本结果'], rows)
    print(len(matrix), Counter((r[3], r[4], r[5]) for r in matrix))
    print(len(rows), sum(r[4] for r in rows), Counter(results.values()))


async def main():
    async with httpx.AsyncClient(base_url=audit.CAMSTAR_BASE_URL.rstrip('/') + '/', headers=audit.get_headers(),
                                 trust_env=audit.CAMSTAR_TRUST_ENV, verify=False, timeout=60) as client:
        response = await client.get('api/$metadata')
        response.raise_for_status()
        matrix = metadata(response.content)
    results = await samples()
    save(matrix, results)
    return int(any(status.startswith('未核实') for status in results.values()))


if __name__ == '__main__':
    logging.disable(logging.INFO)
    sys.exit(asyncio.run(main()))
