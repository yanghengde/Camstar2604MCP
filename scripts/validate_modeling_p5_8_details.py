"""Check visible resource and collection identities, retaining only aggregate evidence."""
from collections import Counter
import json
import logging
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import validate_modeling_p5_7 as prev
from tools.modeling_details import _has_next_link


def identity(row, versioned):
    keys = ('InstanceID', 'Name', 'Revision') if versioned else ('InstanceID', 'Name')
    return tuple(prev.catalog_reads.project(row, keys, {}).values())


def visible(invoke, kind=None):
    records = {}
    for offset in range(0, 1000, 100):
        if kind:
            page = json.loads(invoke('list_data_collections', dict(kind=kind, offset=offset, limit=100)))
        else:
            page = json.loads(invoke('list_resources', dict(offset=offset, limit=100)))
        rows = page.get('rows' if kind else 'resources')
        if (page.get('error') or page.get('warnings') or not isinstance(rows, list)
                or len(rows) > 100 or type(page.get('has_more')) is not bool):
            raise ValueError('无法确认列表范围')
        for row in rows:
            key = identity(row, bool(kind))
            if key[0] in records:
                raise ValueError('重复实例，停止核对')
            records[key[0]] = key
        if not page['has_more']:
            return records
        if len(rows) != 100 or page.get('next_offset') != offset + 100:
            raise ValueError('分页边界不明确')
    raise ValueError('超出专项复核范围')


def resources(invoke):
    records = visible(invoke)
    fields = {k: Counter() for k in ('Availability', 'ParentResource', 'CurrentSetup', 'ChildResources')}
    results = Counter()
    for key, expected in records.items():
        detail = json.loads(invoke('get_resource_details', {'instance_id': key}))
        if detail.get('error') or not detail.get('data') or identity(detail['data'], False) != expected:
            results['unverified'] += 1
            continue
        for field, counts in fields.items():
            counts[detail['field_states'][field]] += 1
        results['complete' if detail.get('complete') is True else 'identity_only'] += 1
    return dict(visible=len(records), outcomes=results, fields=fields)


def collections(invoke):
    base = visible(invoke, 'base')
    children = {kind: visible(invoke, kind) for kind in ('user', 'point')}
    results = Counter()
    for key, expected in base.items():
        matches = [kind for kind, items in children.items() if key in items]
        if len(matches) != 1 or children[matches[0]][key] != expected:
            results['unresolved'] += 1
            continue
        kind = matches[0]
        detail = json.loads(invoke('get_data_collection_details', dict(kind=kind, instance_id=key, limit=200)))
        if (detail.get('error') or not detail.get('definition')
                or identity(detail['definition'], True) != expected):
            results['identity_mismatch'] += 1
        elif detail.get('complete') is not True or _has_next_link(detail):
            results['identity_only'] += 1
        else:
            results[kind + '_verified'] += 1
    return dict(visible=len(base), child_counts={k: len(v) for k, v in children.items()}, outcomes=results)


def review(invoke):
    return {'Resources': resources(invoke), 'DataCollectionDefs': collections(invoke)}


if __name__ == '__main__':
    logging.disable(logging.INFO)
    with prev.session() as (_, invoke):
        summary = review(invoke)
    text = json.dumps(summary, ensure_ascii=False, indent=2)
    (prev.audit.DOCS / 'modeling-p5-8-details.json').write_text(text + '\n', encoding='utf8')
    print(text)
