"""Compare both keyed forms with root POST in digest-pinned exported contracts."""
import argparse
import asyncio
import csv
import re
import sys
import gzip
from xml.etree import ElementTree as ET
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if not __package__:
    sys.path.insert(0, str(ROOT))

from scripts.build_shopfloor_request_snapshot import project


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


def model_bundle(service, doc, saved):
    stack, visited, variants = [service], set(), {}
    while stack:
        name = stack.pop()
        if name in visited:
            continue
        visited.add(name)
        schema = project(doc['components']['schemas'][name])
        if saved.setdefault(name, schema) != schema:
            variants[name] = schema
        for prop in schema.get('properties', {}).values():
            ref = prop.get('items', prop).get('$ref')
            if ref:
                stack.append(ref.split('/')[-1])
    return variants


def key_info(service, entity, cdo):
    keys = [k.get('Name') for k in entity.findall('./{*}Key/{*}PropertyRef')]
    field, = [p for p in entity.findall('./{*}Property') if p.get('Name') == 'InstanceID']
    if (keys != ['InstanceID'] or field.get('Type') != 'Edm.String'
            or field.get('{customAttribute}Flags') != 'ReadOnly' or field.get('Nullable') != 'false'
            or cdo['IsAbstract'] not in ('false','true')):
        raise ValueError(('Unreviewed EDM key', service))
    return [keys[0], field.get('Type'), cdo['CDODefID'], cdo['ParentName'], cdo['IsAbstract'],
            cdo['DefaultTableID'], cdo['MaintenanceTypeID']]


async def collect(groups):
    from config import CAMSTAR_SHOPFLOOR_BASE_URL
    from core.http_client import build_url, close_client, get_client, get_headers
    from tools.production_reporting import query_rows

    if not all(re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', g) for g in groups):
        raise ValueError('Invalid service')
    folder = ROOT / 'tmp'
    folder.mkdir(exist_ok=True)
    try:
        response = await get_client().get(build_url('/api/$metadata', CAMSTAR_SHOPFLOOR_BASE_URL),
                                          headers={**get_headers(), 'Accept': 'application/xml'},
                                          follow_redirects=False, timeout=150)
        response.raise_for_status()
        ET.fromstring(response.content)
        rows = []
        for i in range(0, len(groups), 65):
            names = ','.join("'" + g + "'" for g in groups[i:i+65])
            rows.extend(await query_rows(
                "SELECT TOP 80 c.CDOName,c.CDODefID,c.IsAbstract,p.CDOName AS ParentName,"
                "c.DefaultTableID,c.MaintenanceTypeID FROM CDODefinition c "
                "LEFT JOIN CDODefinition p ON p.CDODefID=c.ParentCDOID "
                f"WHERE c.CDOName IN ({names}) ORDER BY c.CDOName"))
        if sorted(r['CDOName'] for r in rows) != groups:
            raise ValueError('Designer inventory drift')
        (folder/'put-meta.xml').write_bytes(response.content)
        (folder/'put-cdos.json').write_text(json.dumps(rows), encoding='utf8')
    finally:
        await close_client()


def main():
    forms = json.loads((ROOT/'core/shopfloor_forms.json').read_bytes())
    parser = argparse.ArgumentParser()
    parser.add_argument('--refresh-evidence', action='store_true')
    if parser.parse_args().refresh_evidence:
        asyncio.run(collect(sorted(forms)))
    rows = []
    folder = ROOT/'tmp'
    cdos = {r['CDOName']: r for r in json.loads((folder/'put-cdos.json').read_bytes())}
    metadata = (folder/'put-meta.xml').read_bytes()
    entities = {e.get('Name'): e for e in ET.fromstring(metadata).findall('.//{*}EntityType')}
    saved = dict(models={}, overrides={}, digests={}, metadata_sha256=hashlib.sha256(metadata).hexdigest())
    if cdos.keys() != forms.keys():
        raise ValueError('Incomplete Designer inventory')
    for g, entry in sorted(forms.items()):
        files = [folder/'full-swagger'/f'Shopfloor-{g}.json', folder/'es03'/f'{g}.json', folder/f'{g}.json']
        raw = next((data for f in files if f.exists()
                    and hashlib.sha256(data := f.read_bytes()).hexdigest() == entry['sha256']), None)
        if not raw:
            raise ValueError('Missing matching export ' + g)
        doc = json.loads(raw)
        rows.append(inspect(g, doc) + [entry['sha256']] + key_info(g, entities[g], cdos[g]))
        saved['overrides'][g] = model_bundle(g, doc, saved['models'])
        saved['digests'][g] = entry['sha256']
    encoded = json.dumps(saved, sort_keys=True, separators=(',', ':')).encode()
    (ROOT/'docs/shopfloor-put-models.json.gz').write_bytes(gzip.compress(encoded, mtime=0))
    with (ROOT/'docs/shopfloor-put-review.csv').open('w', encoding='utf-8-sig', newline='') as out:
        writer = csv.writer(out, lineterminator=chr(10))
        writer.writerow(['服务','key类型','与根POST相同的模型','根必填字段','instanceID只读','成功状态','SHA256','EDM键','EDM类型','CDO编号',
                         '父类','抽象','默认表编号','维护类型编号'])
        writer.writerows(rows)


if __name__ == '__main__':
    main()
