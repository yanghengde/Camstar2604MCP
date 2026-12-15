"""Build a local validation snapshot from hash-matched, unmodified Swagger files."""
import csv
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT/'docs'


def project(schema, keep_description=False):
    result = {}
    for key,value in schema.items():
        if key=='properties':
            result[key] = {name:project(prop,name=='exportImportType') for name,prop in value.items()}
        elif key=='items':
            result[key] = project(value)
        elif key not in ('description','example','title','default') or key=='description' and keep_description:
            result[key] = value
    return result


def build(cache, rows):
    models, digests = {}, {}
    for row in rows:
        name = row['分组']
        if name=='HistoryViewTxn':
            continue
        raw = (cache/(name+'.json')).read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        if digest!=row['Swagger SHA256']:
            raise ValueError(f'Unreviewed Swagger version for {name}')
        doc = json.loads(raw)
        op = doc['paths']['/api/'+name]['post']
        if op['requestBody']['content']['application/json']['schema']['$ref']!='#/components/schemas/'+name:
            raise ValueError(name)
        digests[name] = digest
        pending, visited = [name], set()
        while pending:
            model = pending.pop()
            if model in visited:
                continue
            visited.add(model)
            item = project(doc['components']['schemas'][model])
            if models.setdefault(model,item)!=item:
                raise ValueError(f'Conflicting model {model}')
            for prop in item.get('properties',{}).values():
                ref = prop.get('items',prop).get('$ref')
                if ref:
                    pending.append(ref.split('/')[-1])
    return dict(digests=digests,models=models)


if __name__=='__main__':
    with (DOCS/'shopfloor-p6-39.csv').open(encoding='utf-8-sig',newline='') as stream:
        result = build(ROOT/'tmp',csv.DictReader(stream))
    if len(result['digests'])!=51:
        raise ValueError('P6-40 service set changed')
    (DOCS/'shopfloor-p6-40-contract.json').write_text(
        json.dumps(result,ensure_ascii=False,sort_keys=True,indent=1)+'\n',encoding='utf8')
