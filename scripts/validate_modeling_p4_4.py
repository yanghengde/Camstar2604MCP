"""Read-only recheck of the two authorized P4-4 timer versions and the earlier P4 upload."""
import asyncio
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools import catalog_modeling as catalog
from tools.document_files import verify_document_upload

ENTITY = 'ProcessTimers'
NAME = 'P44-MCP-20261213-TIMER'
FILENAME = 'P4-MCP-20261213-7c31fa.txt'
# Pin the original instances so recreation with the same name cannot pass.
FINGERPRINTS = {
    'A': '7e3b38241cbf732a8fcd06d7562e80599f7e6ca9709355ddcf3860876e4d74ef',
    'B': '3a08eda411d09d6b5734157037ec17c43c1a3547600890e69dac97f50d4cbe0c',
}


def identity(row, revision):
    key = row.get('InstanceID')
    return (row.get('Name') == NAME and row.get('Revision') == revision
            and isinstance(key, str) and hashlib.sha256(key.encode()).hexdigest() == FINGERPRINTS[revision])


def detail_ok(row, revision):
    expected = {'TimerType': 1, 'MinTime': 1 if revision == 'A' else 2}
    return (identity(row, revision) and row.get('IsRevOfRcd') is (revision == 'A')
            and row.get('InstanceLocked') is False and row.get('IsFrozen') is False
            and row.get('Description') == f'P4-4 isolated MCP validation {revision}'
            and all(type(row.get(k)) in (float, int) and row[k] == v for k, v in expected.items()))


async def check_timer():
    page = json.loads(await catalog.list_catalog_items(ENTITY, name=NAME, limit=3))
    rows = page.get('rows', [])
    if (page.get('complete') is not True or page.get('has_more') is not False or len(rows) != 2
            or not all(any(identity(r, rev) for r in rows) for rev in FINGERPRINTS)):
        raise ValueError('unexpected version set')
    versions = {}
    for rev in FINGERPRINTS:
        # The list endpoint can return null for TimerType and MinTime.
        detail = json.loads(await catalog.get_catalog_item(ENTITY, NAME, rev))
        row = detail.get('data', {})
        if detail.get('complete') is not True or not detail_ok(row, rev):
            raise ValueError('detail mismatch')
        impact = json.loads(await catalog.get_catalog_item(
            ENTITY, NAME, rev, row['InstanceID'], view='change_package_impact'))
        if (impact.get('complete') is not True or not identity(impact.get('target', {}), rev)
                or impact.get('status') != 'no_findings_in_scope'
                or impact.get('counts') != {'PackageRows': 0, 'LockRows': 0}):
            raise ValueError('package or lock evidence inconclusive')
        versions[rev] = {k: row[k] for k in ('IsRevOfRcd', 'TimerType', 'MinTime')}
        versions[rev].update(impact['counts'])
    current = await catalog.ReadContext().resolve(ENTITY, {'Name': NAME, 'UseROR': True}, revisioned=True)
    if not detail_ok(current, 'A'):
        raise ValueError('unexpected current revision')
    return versions


async def main():
    report = {'name': NAME, 'timer_verified': False, 'filename': FILENAME, 'upload_verified': False}
    try:
        report['versions'] = await check_timer()
        report['timer_verified'] = True
    except (ValueError, KeyError, AttributeError, OSError, TypeError):
        report['timer_state'] = 'unknown'
    upload = json.loads(await verify_document_upload(FILENAME))
    report['upload_verified'] = upload.get('verified') is True
    report['upload_state'] = upload.get('state', 'unknown')
    report['checked_at'] = datetime.now(timezone(timedelta(hours=8))).isoformat(timespec='seconds')
    print(json.dumps(report, indent=2))
    return 0 if report['timer_verified'] and report['upload_verified'] else 1


if __name__ == '__main__':
    sys.exit(asyncio.run(main()))
