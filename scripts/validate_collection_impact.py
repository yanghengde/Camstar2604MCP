"""Bounded read-only acceptance for collection change impact. Persist aggregates only."""
import asyncio
from collections import Counter
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools.collection_modeling import list_data_collections
from tools.data_collection import get_data_collection_details
from tools.collection_impact import key


async def validate():
    page = json.loads(await list_data_collections(kind='base', limit=100))
    rows = page.get('rows') or []
    if not page.get('complete') or not rows or len({key(r['InstanceID']).upper() for r in rows}) != len(rows):
        raise ValueError('需要完整且非空的定义清单，最多 100 条。')
    kinds, decisions, findings, unknown = Counter(), Counter(), Counter(), Counter()
    fixed = floating = current = 0
    for row in rows:
        data = json.loads(await get_data_collection_details(
            kind='base', instance_id=row['InstanceID'], view='change_impact'))
        decisions[data['decision']] += 1
        unknown.update(data['unknown'])
        if 'identity' in data['unknown']:
            continue
        target = data['target']
        if (target['instance_id'], target['name'], target['revision'], target['is_ror']) != (
                row['InstanceID'], row['Name'], row['Revision'], row['IsRevOfRcd']):
            raise ValueError('清单与详情版本不一致。')
        kinds[target['kind']] += 1
        current += int(target['is_ror'])
        fixed += data['reference_rows']['fixed']
        if target['is_ror']:
            floating += data['reference_rows']['follow_ror']
        findings.update(k for k, v in data['checks'].items() if v['status'] == 'found')
    return {'checked_at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
            'checked': len(rows), 'kinds': kinds, 'current_revisions': current, 'decisions': decisions,
            'fixed_rows': fixed, 'ror_rows_for_current_revisions': floating, 'definitions_with_findings': findings,
            'unknown': unknown, 'complete': not unknown}


if __name__ == '__main__':
    logging.disable(logging.INFO)
    result = asyncio.run(validate())
    output = json.dumps(result, indent=2, sort_keys=True)
    (ROOT / 'docs/collection-impact-summary.json').write_text(output + '\n', encoding='utf-8')
    print(output)
    sys.exit(0 if result['complete'] else 1)
