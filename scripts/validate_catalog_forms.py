"""Read-only catalog counts and ordinary form choices. Persist only outcomes."""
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
from tools.catalog_modeling import count_catalog_items, request_catalog_selection_values
from scripts.validate_catalog_reads import outcome


async def selection(entity, expression):
    data = json.loads(await request_catalog_selection_values(entity, expression))
    if 'error' in data:
        return outcome(data)
    parent = data if expression == 'ObjectToChange' else data['ObjectChanges']
    field = parent[expression]
    if field.get('RecordCount', 0) > len(field['SelectionValuesEx']):
        return 'partial'
    return 'sampled' if field['SelectionValuesEx'] else 'empty'


async def validate():
    limit = asyncio.Semaphore(3)

    async def sample(entity):
        async with limit:
            n = json.loads(await count_catalog_items(entity))
            return {'count': ('positive' if n else 'zero') if type(n) is int else outcome(n),
                    'ObjectToChange': await selection(entity, 'ObjectToChange')}

    groups = sorted(READ_ENTITIES)
    rows = dict(zip(groups, await asyncio.gather(*(sample(g) for g in groups))))
    counts = {k: dict(Counter(v[k] for v in rows.values())) for k in ('count', 'ObjectToChange')}
    references = {g + '.' + k: await selection(g, k)
                  for g, k in [('Bills', 'BillType'), ('MaintenanceReqs', 'DataCollectionDef')]}
    return {'checked_at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
            'counts': counts, 'references': references, 'entities': rows}


if __name__ == '__main__':
    logging.disable(logging.INFO)
    report = asyncio.run(validate())
    (ROOT / 'docs/modeling-p3-1-2-validation.json').write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
    print(report['counts'], report['references'])
    sys.exit(int(any(v not in ('positive', 'zero', 'sampled', 'empty')
                     for row in [*report['entities'].values(), report['references']] for v in row.values())))
