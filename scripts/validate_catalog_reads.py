"""Sample read-only catalog endpoints. Keep only per-entity outcomes, never rows."""
import asyncio
from collections import Counter
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core.catalog_reads import READ_ENTITIES
from tools.catalog_modeling import get_catalog_item, list_catalog_items


def outcome(response):
    error = response.get('error', '')
    if '2424886' in error:
        return 'nonpersistent_field'
    if '服务权限不足' in error:
        return 'service_denied'
    return 'unverified'


async def sample(entity):
    result = {'list': 'unverified', 'by_id': 'no_sample', 'by_name': 'no_sample'}
    page = json.loads(await list_catalog_items(entity, limit=1))
    if 'rows' not in page:
        result['list'] = outcome(page)
        return result
    if not page['rows']:
        result['list'] = 'empty' if page.get('complete') else 'unverified'
        return result
    result['list'] = 'sampled'
    row = page['rows'][0]
    by_id = json.loads(await get_catalog_item(entity, instance_id=row['InstanceID']))
    if not by_id.get('complete') or any(by_id['data'].get(k) != v for k, v in row.items()):
        result['by_id'] = outcome(by_id)
        result['by_name'] = 'not_attempted'
        return result
    result['by_id'] = 'verified'
    by_name = json.loads(await get_catalog_item(entity, name=row['Name'], revision=row.get('Revision')))
    result['by_name'] = 'verified' if by_name == by_id else outcome(by_name)
    return result


async def validate():
    rows = {g: await sample(g) for g in sorted(READ_ENTITIES)}
    counts = {key: dict(Counter(row[key] for row in rows.values())) for key in ('list', 'by_id', 'by_name')}
    return {'checked_at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
            'counts': counts, 'entities': rows}


if __name__ == '__main__':
    logging.disable(logging.INFO)
    result = asyncio.run(validate())
    (ROOT / 'docs/modeling-p3-1-1-validation.json').write_text(json.dumps(result, indent=2) + '\n', encoding='utf-8')
    print(result['counts'])
    sys.exit(int(any('unverified' in values for values in result['counts'].values())))
