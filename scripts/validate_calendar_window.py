"""Read-only acceptance for one explicit window. Store counts only."""
import argparse
import asyncio
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools.factory_modeling import list_factory_modeling_objects, get_factory_modeling_object


async def validate(start, end):
    page = json.loads(await list_factory_modeling_objects('MfgCalendars', limit=50))
    rows = page['rows']
    if (not page['complete'] or page['has_more'] or not rows
            or len({r['InstanceID'].lower() for r in rows}) != len(rows)):
        raise ValueError('需要完整且唯一的日历清单，最多 50 项。')
    summaries = []
    for row in rows:
        args = dict(view='shift_window', shift_start=start, shift_end=end)
        data = json.loads(await get_factory_modeling_object('MfgCalendars', instance_id=row['InstanceID'], **args))
        by_name = json.loads(await get_factory_modeling_object('MfgCalendars', name=row['Name'], **args))
        if not data.get('complete') or data != by_name or data['calendar']['name'] != row['Name']:
            raise ValueError('日历检查未完成或两种定位结果不一致。')
        summaries.append({**{k: data[k] for k in ('assignment_count', 'shift_master_count',
                          'factory_count', 'overlap_count', 'protection_unknown')},
                          **{k: len(data[k]) for k in ('factories', 'selected', 'carry_in')}})
    return {'checked_at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
            'shift_start': start, 'shift_end': end, 'calendars': summaries}


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('start')
    parser.add_argument('end')
    opts = parser.parse_args()
    result = asyncio.run(validate(opts.start, opts.end))
    output = json.dumps(result, indent=2)
    (ROOT / 'docs/calendar-window-summary.json').write_text(output + '\n', encoding='utf-8')
    print(output)
