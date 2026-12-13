"""Read-only P5-5 subtype checks. Only ordinary ObjectToChange selection uses POST."""
import asyncio
from collections import Counter
import json
import logging
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import audit_modeling_p3 as audit, validate_modeling_p5_1 as previous
from tools import catalog_modeling as catalog, catalog_reads as reads

ACTIONS = ('list', 'get', 'count', 'selection_values')


async def review():
    await previous.check_site_metadata(reads.IDENTITY_TYPES)
    rows = []
    for base, children in reads.IDENTITY_TYPES.items():
        for action in ACTIONS:
            contract = json.loads(await catalog.get_catalog_contract(base, action))
            if contract.get('concrete_entities') != list(children):
                raise ValueError(f'{base} {action} 缺少具体类型。')
        for child in children:
            outcomes = await previous.probe(base, child)
            for action in ACTIONS:
                method, path = catalog._route(child, action)
                rows.append([base, child, action, audit.CATALOG[action], f'{method} {path}', outcomes[action]])
    return rows


if __name__ == '__main__':
    logging.disable(logging.INFO)
    results = asyncio.run(review())
    audit.write_csv('modeling-p5-5-review.csv',
                    ['基类', '具体类型', '操作', '工具', '目标路径', '结果'], results)
    print(len(results), Counter(row[-1] for row in results))
