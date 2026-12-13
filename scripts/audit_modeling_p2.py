"""Bounded GET-only P2 contract and identity review. Never persist MES rows or IDs."""
import asyncio
import hashlib
import json
import re
import sys
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from config import CAMSTAR_BASE_URL, CAMSTAR_TRUST_ENV
from core.http_client import get_headers


FAMILIES = {
    'DataCollectionDefs': ('UserDataCollectionDefs', 'DataPointCollectionDefs'),
    'MaintenanceReqs': ('DateReqs', 'RecurringDateReqs', 'ThruputReqs'),
}
ENTITIES = ('Resources', 'ResourceGroups', 'Specs', 'MfgCalendars', 'Shifts', *FAMILIES,
            *(child for children in FAMILIES.values() for child in children))
SERVICES = ('ResourceMaint', 'DataCollectionDefMaint', 'UserDataCollectionDefMaint',
            'DataPointCollectionDefMaint', 'MaintenanceReqMaint', 'MfgCalendarMaint',
            'MfgCalendarUpdateCalShiftMaint', 'ShiftMaint')
LIMIT = 100


def contract(group, raw):
    doc = json.loads(raw)
    paths = doc['paths']
    schemas = doc['components']['schemas']
    root = '/api/' + group
    if not any(p == root or p.startswith(root + '/') for p in paths):
        raise ValueError('wrong contract')
    ops = {}
    for path, methods in paths.items():
        for method, op in methods.items():
            if method not in ('post', 'put', 'delete', 'patch'):
                continue
            model = op.get('requestBody', {}).get('content', {}).get('application/json', {}).get('schema', {})
            ops[method.upper() + ' ' + path] = model.get('$ref', '').split('/')[-1] or None
    result = {'sha256': hashlib.sha256(raw).hexdigest(), 'request_models': ops}
    if group in SERVICES:
        events = sorted({s.strip() for s in doc['info']['description'].split('</b>')[-1].split(';') if s.strip()})
        service = schemas[group]
        props = service['properties']
        result.update(events=events, required=service.get('required', []),
                      object_changes=props['objectChanges']['$ref'].split('/')[-1],
                      target=props['objectToChange']['$ref'].split('/')[-1],
                      controls=sorted(props.keys() & {'eSigDetails', 'eSigRequirement', 'dataVersion',
                                                       'whereUsed', 'changePackageToAssign'}),
                      event_models={name: sorted(schemas[name]['properties']) for name in set(ops.values())
                                    if name and 'Event' in name})
    else:
        schema = schemas[doc['info']['title']]
        result.update(required=schema.get('required', []), fields=sorted(schema['properties']))
    return result


def metadata(raw):
    xml = ET.fromstring(raw)
    types = {t.get('Name'): t for t in xml.findall('.//{*}EntityType')}
    out = {}
    for item in xml.findall('.//{*}EntitySet'):
        name = item.get('Name')
        if name not in ENTITIES:
            continue
        kind = item.attrib['EntityType'].split('.')[-1]
        element = types[kind]
        events = element.get('{customAttribute}EventList', '').split(';')
        out[name] = {'type': kind, 'base_type': element.get('BaseType'),
                     'abstract': element.get('Abstract', 'false').lower() == 'true',
                     'where_used_event': 'ExecuteWhereUsedQuery' in [v.strip() for v in events]}
    return out


def identities(doc, count):
    rows = doc['value']
    if (type(count) is not int or not 0 <= count <= LIMIT or not isinstance(rows, list)
            or len(rows) != count or any('nextlink' in k.lower() and v for k, v in doc.items())
            or 'error' in doc or 'ErrorCode' in doc):
        raise ValueError('incomplete')
    ids = set()
    for row in rows:
        key = row['InstanceID']
        if not isinstance(key, str) or not re.fullmatch('[0-9a-fA-F]{16}', key):
            raise ValueError('invalid identity')
        ids.add(key.upper())
    if len(ids) != count:
        raise ValueError('duplicate identity')
    return ids


def compare(parent, children):
    union = set().union(*children)
    return {'parent_count': len(parent), 'child_union': len(union),
            'parent_only': len(parent - union), 'children_only': len(union - parent),
            'duplicate_memberships': sum(map(len, children)) - len(union)}


def verify_detail(row, key):
    def truncated(value):
        if isinstance(value, list):
            return any(map(truncated, value))
        return isinstance(value, dict) and any(
            ('nextlink' in k.lower() and v) or truncated(v) for k, v in value.items())

    if row['InstanceID'].upper() != key or 'error' in row or 'ErrorCode' in row or truncated(row):
        raise ValueError('unverified detail')


def failure_label(response):
    # Camstar can return HTTP 400 for a service authorization denial. Do not log identities.
    if response.status_code == 400 and 'not authorized to perform the service' in response.text.lower():
        return '400:service_authorization_denied'
    return str(response.status_code)


async def audit(client):
    report = {'checked_at': datetime.now(timezone(timedelta(hours=8))).isoformat(timespec='seconds'),
              'method': 'GET', 'limit_per_entity': LIMIT, 'failures': {}, 'contracts': {},
              'counts': {}, 'identity_comparison': {}, 'metadata': {}}
    ids = {}
    limit = asyncio.Semaphore(4)

    async def get(path, params=None):
        async with limit:
            response = await client.get(path, params=params)
        response.raise_for_status()
        return response

    async def check(group):
        try:
            if group == '$metadata':
                report['metadata'] = metadata((await get('api/$metadata')).content)
                if set(report['metadata']) != set(ENTITIES):
                    raise ValueError('missing entity sets')
                return
            raw = (await get(f'swagger/{group}/swagger.json')).content
            report['contracts'][group] = contract(group, raw)
            if group in SERVICES:
                return
            count = (await get(f'api/{group}/$count')).json()
            if type(count) is not int or count < 0:
                raise ValueError('invalid count')
            report['counts'][group] = count
            if group == 'Shifts':
                return
            page = await get('api/' + group, {'$select': 'InstanceID', '$top': LIMIT})
            ids[group] = identities(page.json(), count)
        except httpx.HTTPStatusError as exc:
            report['failures'][group] = failure_label(exc.response)
        except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError, ET.ParseError) as exc:
            report['failures'][group] = type(exc).__name__

    await asyncio.gather(*(check(g) for g in (*ENTITIES, *SERVICES, '$metadata')))
    for parent, children in FAMILIES.items():
        if all(g in ids for g in (parent, *children)):
            report['identity_comparison'][parent] = compare(ids[parent], [ids[c] for c in children])
    async def detail(group, key, fields, expand):
        params = {'$select': ','.join(['InstanceID', *fields])}
        if expand:
            params['$expand'] = expand
        try:
            row = (await get(f'api/{group}/{key}', params)).json()
            verify_detail(row, key)
            flags = {}
            for field in fields:
                value = row[field]
                if field in ('ParentResource', 'ResourceGroup', 'DataCollectionDef'):
                    if value is not None and not isinstance(value, dict):
                        raise ValueError('invalid reference')
                elif not isinstance(value, list):
                    raise ValueError('invalid collection')
                flags[field] = bool(value)
                if field == 'TxnMap':
                    flags['TxnMap.DataCollectionDef'] = sum(bool(v['DataCollectionDef']) for v in value) > 0
            return flags
        except httpx.HTTPStatusError as exc:
            return failure_label(exc.response)
        except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError) as exc:
            return type(exc).__name__

    for group, fields, expand in (
        ('Resources', ['ParentResource', 'ChildResources', 'PMStatus'], 'PMStatus'),
        ('ResourceGroups', ['Entries', 'Groups', 'ResolvedEntries'], None),
        ('Specs', ['ResourceGroup', 'TxnMap'], 'TxnMap($select=DataCollectionDef)'),
        ('MfgCalendars', ['MfgCalendarShifts'], 'MfgCalendarShifts'),
        ('MaintenanceReqs', [], None),
        *((g, ['DataCollectionDef'], None) for g in FAMILIES['MaintenanceReqs']),
        ('DataCollectionDefs', [], None),
    ):
        if group not in ids:
            continue
        keys = sorted(ids[group])
        results = await asyncio.gather(*(detail(group, key, fields, expand) for key in keys))
        summary = {'checked': 0, 'nonempty': dict.fromkeys(fields, 0), 'errors': {}}
        report[group] = summary
        for flags in results:
            if isinstance(flags, str):
                summary['errors'][flags] = summary['errors'].get(flags, 0) + 1
                continue
            for field, flag in flags.items():
                summary['nonempty'][field] = summary['nonempty'].get(field, 0) + int(flag)
            summary['checked'] += 1
        if summary['errors']:
            report['failures'][group + '_detail'] = summary['errors']
    report['complete'] = not report['failures']
    return report


async def main():
    async with httpx.AsyncClient(base_url=CAMSTAR_BASE_URL.rstrip('/') + '/', headers=get_headers(),
                                 timeout=20, trust_env=CAMSTAR_TRUST_ENV, verify=False) as client:
        report = await audit(client)
    target = ROOT / 'docs/modeling-p2-review.json'
    target.write_text(json.dumps(report, sort_keys=True, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    print(target.name, report['counts'], report['identity_comparison'], report['failures'])
    return 0 if report['complete'] else 1


if __name__ == '__main__':
    sys.exit(asyncio.run(main()))
