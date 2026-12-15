"""Build ES-01 route inventory from a directory of exported Modeling Swagger JSON files."""
import csv
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def inventory(folder, batch='ES-01'):
    with (ROOT / 'docs/es-batches.csv').open(encoding='utf-8-sig') as source:
        groups = [row for row in csv.DictReader(source) if row['批次'] == batch]
    for row in groups:
        group = row['服务']
        native = group.endswith(('Maint', 'MaintEx'))
        entity = (row['关联候选'] or group) if native else group
        doc = json.loads((folder / f'{group}.json').read_bytes())
        schemas = doc['components']['schemas']
        seen = {}
        for path, operations in doc['paths'].items():
            canonical = path.replace('({key})', '/{key}')
            for method, op in operations.items():
                if method not in {'get', 'post', 'put', 'patch', 'delete'}:
                    continue
                model = (op.get('requestBody', {}).get('content', {}).get('application/json', {})
                         .get('schema', {}).get('$ref', '').split('/')[-1])
                key = method.upper(), canonical
                if key in seen and seen[key] != model:
                    raise ValueError(f'Key variants disagree for {key}')
                seen[key] = model
        for (method, path), model in sorted(seen.items()):
            keyed = '{key}' in path
            if path.endswith('RequestSelectionValues'):
                action, tool = 'selection_values', 'request_catalog_selection_values'
            elif path.endswith('PerformEvent'):
                action = 'advanced_event' if 'AdvancedPerformEvent' in path else 'perform_event'
                tool = 'perform_catalog_maintenance_event'
            elif native:
                assert method == 'PUT' and keyed
                action, tool = 'update', 'update_catalog_maintenance'
            elif method == 'GET':
                action = 'count' if path.endswith('$count') else 'get' if keyed else 'list'
                tool = action + ('_catalog_item' if keyed else '_catalog_items')
            else:
                action = {'POST': 'create', 'PUT': 'update', 'DELETE': 'delete', 'PATCH': 'revise'}[method]
                tool = action + '_catalog_item'
            if group in {'ES_NDOses', 'ES_NDOsMaint', 'ES_RDOses', 'ES_RDOsMaint', 'ES_DictionaryMaintEx'} and action != 'selection_values':
                tool = 'get_catalog_contract'
            required = ','.join(schemas[model].get('required', [])) if model else ''
            yield [group, entity, int(native), action, int(keyed), method, path, model, required, tool]


if __name__ == '__main__':
    batch = sys.argv[2] if len(sys.argv) > 2 else 'ES-01'
    rows = list(inventory(Path(sys.argv[1]), batch))
    with (ROOT / f'docs/{batch.lower()}-routes.csv').open('w', encoding='utf-8-sig', newline='') as out:
        writer = csv.writer(out)
        writer.writerow('group entity maintenance operation keyed method path schema required tool'.split())
        writer.writerows(rows)
    print(len(rows), 'normalized routes')
