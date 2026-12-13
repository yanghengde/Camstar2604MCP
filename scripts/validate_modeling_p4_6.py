"""Audit keyed maintenance event binding. Only Swagger GETs, no event submissions."""
import asyncio
from collections import Counter
import json
from pathlib import Path
import sys
from typing import get_args

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import audit_modeling_p3 as audit
from tools import catalog_modeling as catalog, modeling_maintenance as native
from tools import operation_maintenance, spec_maintenance

SERVICES = {s.name: s for s in (
    operation_maintenance.SERVICE, spec_maintenance.SERVICE,
    *(catalog._native_service(entity) for group in get_args(catalog.MaintenanceEntity)
      for entity in get_args(group)),
)}


def inspect_service(group, doc):
    schemas = doc['components']['schemas']
    ref_type = schemas[group]['properties'].get('objectToChange', {}).get('$ref', '').split('/')[-1]
    exposed = group in SERVICES
    service = SERVICES.get(group, native.MaintenanceService(group, '', '', ref_type == 'RevisionedObjectRef'))
    row = {'Name': 'P46_OFFLINE', 'InstanceID': '0021be8000000003', 'Revision': 'B'}
    if ref_type not in ('NamedObjectRef', 'RevisionedObjectRef'):
        if exposed:
            raise ValueError(f'{group} unsupported target type')
        return [group, ref_type or '未声明', '未开放', 0, '需专用目标结构']
    if service.revisioned != (ref_type == 'RevisionedObjectRef'):
        raise ValueError(f'{group} revision mismatch')
    passed = 0
    for fmt in ('path', 'odata'):
        for action in native.EVENT_OPERATIONS:
            method, path = native._route(service, action, row['InstanceID'], fmt)
            op = doc['paths'][path][method.lower()]
            schema = native.request_body_schema(op, schemas, method, path)
            event = {'eventName': 'Load'}
            payload = {'event': event} if action == 'perform_event' else {'firstEvent': event}
            body = native.bind_event_target(service, action, payload, row, schema, schemas)
            context = 'data' if action == 'perform_event' else 'beforeEventData'
            expected = dict(instanceId=row['InstanceID'], name=row['Name'])
            if service.revisioned:
                expected.update(revision='B', useROR=False)
            if body[context]['objectToChange'] != expected:
                raise ValueError(f'{group} target mismatch')
            passed += 1
    return [group, ref_type, '已有事件工具' if exposed else '未开放', passed, '仅本地请求构造通过']


def report(rows):
    audit.write_csv('modeling-p4-6-binding.csv',
                    ['维护服务', '目标类型', '事件入口', '通过的键与事件组合数', '结果'], rows)
    print(len(rows), Counter(row[1] for row in rows), sum(row[3] for row in rows))


async def main():
    limit = asyncio.Semaphore(3)

    async def one(group):
        async with limit:
            raw = await native.request('GET', f'/swagger/{group}/swagger.json', response_formatter=native.raw_json)
            return inspect_service(group, json.loads(raw))

    groups = sorted(r['维护服务'] for r in audit.load_rows('modeling-p3-6-maintenance.csv'))
    report(await asyncio.gather(*(one(group) for group in groups)))


if __name__ == '__main__':
    asyncio.run(main())
