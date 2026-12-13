"""Read-only P2-1 acceptance, with counts only. Does not create or execute plans."""
import asyncio
import json
import logging
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools import resources
from tools.production_reporting import identifier


async def validate():
    page = json.loads(await resources.list_resources(limit=100))
    rows = page.get('resources', [])
    if not page.get('complete') or not rows or len({identifier(r['InstanceID']).upper() for r in rows}) != len(rows):
        raise ValueError('需要 1 至 100 个可见设备，清单须完整且实例唯一。')
    decisions, blockers, unknown = Counter(), Counter(), Counter()
    for row in rows:
        data = json.loads(await resources.get_resource_details(
            name=row['Name'], instance_id=row['InstanceID'], view='deletion_impact'))
        if (data['deletion_supported'] is not False or data['decision'] not in
                {'blocked', 'unknown', 'no_findings_in_scope'} or
                data['complete'] != (not data['unknown'])):
            raise ValueError('检查结果不符合只读视图约定。')
        if 'identity' not in data['unknown'] and data['target'] != {
                'name': row['Name'], 'instance_id': row['InstanceID']}:
            raise ValueError('设备身份不符。')
        decisions[data['decision']] += 1
        blockers.update(data['blockers'])
        unknown.update(data['unknown'])
    return {'checked_at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
            'checked': len(rows), 'decisions': decisions, 'blockers': blockers,
            'unknown': unknown, 'complete': not unknown, 'deletion_supported': False}


if __name__ == '__main__':
    logging.disable(logging.INFO)
    result = asyncio.run(validate())
    output = json.dumps(result, indent=2, sort_keys=True)
    (ROOT / 'docs/resource-impact-summary.json').write_text(output + '\n', encoding='utf-8')
    print(output)
    sys.exit(0 if result['complete'] else 1)
