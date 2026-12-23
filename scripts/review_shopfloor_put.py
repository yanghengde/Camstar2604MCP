"""Compare both keyed forms with root POST in digest-pinned exported contracts."""
import csv
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def inspect(service, doc):
    root = '/api/' + service
    paths = doc['paths']
    create = paths[root]['post']
    forms = [paths[root + suffix]['put'] for suffix in ('/{key}', '({key})')]
    for op in forms:
        key, = op['parameters']
        if (key != {'name':'key', 'in':'path', 'required':True, 'schema':{'type':'string'}}
                or op['requestBody'] != create['requestBody']
                or op['responses'] != {'200': {'description':'Success'}}
                or op.get('description') or op.get('summary')):
            raise ValueError((service, op))
    schema = create['requestBody']['content']['application/json']['schema']['$ref']
    if schema != '#/components/schemas/' + service:
        raise ValueError(service)
    model = doc['components']['schemas'][service]
    return [service, 'string', service, ' '.join(model.get('required', [])),
            str(model['properties']['instanceID'].get('readOnly', False)), '200']


def main():
    forms = json.loads((ROOT/'core/shopfloor_forms.json').read_bytes())
    rows = []
    for g, entry in sorted(forms.items()):
        folder = ROOT/'tmp'
        files = [folder/'full-swagger'/f'Shopfloor-{g}.json', folder/'es03'/f'{g}.json', folder/f'{g}.json']
        raw = next((f.read_bytes() for f in files if f.exists()
                    and hashlib.sha256(f.read_bytes()).hexdigest() == entry['sha256']), None)
        if not raw:
            raise ValueError('Missing matching export ' + g)
        rows.append(inspect(g, json.loads(raw)) + [entry['sha256']])
    with (ROOT/'docs/shopfloor-put-review.csv').open('w', encoding='utf-8-sig', newline='') as out:
        writer = csv.writer(out, lineterminator=chr(10))
        writer.writerow(['服务','key类型','与根POST相同的模型','根必填字段','instanceID只读','成功状态','SHA256'])
        writer.writerows(rows)


if __name__ == '__main__':
    main()
