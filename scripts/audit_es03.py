"""Build the ES-03 offline request models and route inventory from exported Swagger."""
import csv
import hashlib
import json
import sys
from pathlib import Path

from build_shopfloor_request_snapshot import build

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.electronics_services import FIELDS

DOCS = Path(__file__).resolve().parents[1] / 'docs'


def generate(folder):
    with (DOCS / 'es-batches.csv').open(encoding='utf-8-sig') as stream:
        groups = [r for r in csv.DictReader(stream) if r['批次'] == 'ES-03']
    if len({r['服务'] for r in groups}) != len(groups) or len(groups) != 32:
        raise ValueError('Expected 32 ES-03 groups')
    reviewed, routes, selections = [], [], {}
    for row in groups:
        name = row['服务']
        raw = (folder / (name + '.json')).read_bytes()
        doc = json.loads(raw)
        root = '/api/' + name
        query = row['模块'] == 'Query'
        if not query:
            reviewed.append({'分组': name, 'Swagger SHA256': hashlib.sha256(raw).hexdigest()})
            props = doc['components']['schemas'][name]['properties']
            for field in ('resource', 'factory', 'mfgOrder', 'container'):
                ref = props.get(field, {}).get('$ref', '').split('/')[-1]
                if ref in ('NamedObjectRef', 'ContainerRef'):
                    selections[name] = [field[0].upper()+field[1:], 'empty_form', ref]
                    break
        operations = sorted({(m.upper(), path.replace('({key})', '/{key}'))
                             for path, methods in doc['paths'].items() for m in methods
                             if m in ('post', 'get', 'put', 'patch', 'delete')})
        for method, path in operations:
            tool = ''
            if method == 'POST' and path == root:
                tool = 'execute_query_inquiry' if query else 'get_shopfloor_transaction_context'
            if path.endswith('/RequestSelectionValues') and (query or name in selections):
                tool = 'request_query_selection_values' if query else 'get_shopfloor_transaction_context'
            plan = 'prepare_electronics_transaction' if name in FIELDS and path == root and method == 'POST' else ''
            routes.append([name, row['业务'], method, path, tool or '未开放', plan])
    saved = build(folder, reviewed)
    saved['selections'] = selections
    (DOCS / 'es-03-contract.json').write_text(json.dumps(saved, ensure_ascii=False, separators=(',', ':')), 'utf8')
    with (DOCS / 'es-03-routes.csv').open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.writer(stream)
        writer.writerow(['服务','业务','方法','路径','查询或草稿入口','计划入口'])
        writer.writerows(routes)


if __name__ == '__main__':
    generate(Path(sys.argv[1]))
