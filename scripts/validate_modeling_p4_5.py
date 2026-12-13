"""Only read existing timer versions and Swagger. Event payloads stay in memory."""
import asyncio
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import validate_modeling_p4_4 as baseline
from tools import catalog_modeling as catalog, modeling_maintenance as native

EVENTS = {
    'Freeze': {}, 'UnFreeze': {},
    'AssignChangePackage': {'changePackageToAssign': {'name': 'P45_OFFLINE'}},
    'RemoveChangePackages': {'changePackagesToRemove': [{'name': 'P45_OFFLINE'}]},
}


def check_payloads(op, schema, schemas, row):
    target = {'name': row['Name'], 'revision': row['Revision'], 'instanceId': row['InstanceID'], 'useROR': False}
    checked = []
    for event, fields in EVENTS.items():
        if event not in op.get('declared_lifecycle_events', []):
            raise ValueError('missing lifecycle event')
        payload = {'event': {'eventName': event}, 'data': {'objectToChange': target, **fields}}
        body = native.normalize_modeling_payload('ProcessTimerMaint', payload, schema, schemas,
                                                  strict=True, allow_object_to_change=True)
        native._check_target(body, row)
        if body != payload or native._package_action(body) != bool(fields):
            raise ValueError('unexpected event payload')
        checked.append(event)
    return checked


async def main():
    versions = await baseline.check_timer()
    entity = baseline.ENTITY
    targets = {}
    for rev, version in versions.items():
        impact = json.loads(await catalog.get_catalog_item(
            entity, baseline.NAME, rev, view='change_package_impact'))
        state = {'IsRevOfRcd': rev == 'A', 'IsFrozen': False, 'InstanceLocked': False}
        if (not impact.get('complete') or not baseline.identity(impact['target'], rev)
                or impact.get('lifecycle_state') != state
                or impact['counts'] != {'PackageRows': 0, 'LockRows': 0}):
            raise ValueError('unstable timer state')
        version.update(state)
        targets[rev] = impact['target']
    service = catalog._native_service(entity)
    method, path = native._route(service, 'perform_event', targets['B']['InstanceID'], 'path')
    contract = await native._contract(service, method, path)
    events = check_payloads(*contract, targets['B'])
    print(json.dumps({'versions': versions, 'offline_payloads': events, 'submissions': 0}, indent=2))


if __name__ == '__main__':
    asyncio.run(main())
