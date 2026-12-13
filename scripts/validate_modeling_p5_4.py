"""GET-only permission checks. Export request evidence without identities or payloads."""
import argparse
import asyncio
import json
import logging
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.http_client import request
from scripts import audit_modeling_p3 as audit
from tools import catalog_reads as reads
from tools.modeling_details import raw_json, _has_next_link

MAINTENANCE_TYPES = ('DateReqs', 'RecurringDateReqs', 'ThruputReqs')
TRANSPORT_TYPES = ('FTPTransports', 'MSMQTransports', 'SMTPTransports', 'WebServiceTransports')


async def probe(entity, fields, sample=None):
    evidence = {}
    route = '/api/' + entity
    params = {'$select': ','.join(fields)}
    if sample is None:
        params['$top'] = 1
    else:
        route += '/' + reads.instance(sample['InstanceID'])
    raw = await request('GET', route, params=params, response_formatter=raw_json, request_evidence=evidence)
    status = evidence.get('http_status', 0)
    issue = {}
    identity = None
    try:
        data = json.loads(raw)
        if not 200 <= status < 300 or not isinstance(data, dict) or data.get('error') or data.get('ErrorCode'):
            raise ValueError
        if sample is None:
            rows = data.get('value')
            if rows == [] and not _has_next_link(data):
                outcome = 'no_sample'
            elif isinstance(rows, list) and len(rows) == 1:
                identity = reads.project(rows[0], fields, {})
                outcome = 'sample_found'
            else:
                raise ValueError
        else:
            reads.project(data, fields, sample)
            outcome = 'incomplete' if _has_next_link(data) else 'identity_verified'
    except (ValueError, TypeError, KeyError):
        issue = reads.problem(entity, 'get' if sample else 'list', raw) or {}
        outcome = issue.get('error_code', 'unverified')
    return [entity, 'get' if sample else 'list', params['$select'], status, outcome,
            issue.get('native_error_code', ''), issue.get('service_label', ''),
            evidence.get('started_utc', ''), evidence.get('finished_utc', ''),
            evidence.get('client_request_id', ''),
            ' '.join(f'{k}={v}' for k, v in evidence.get('response_ids', {}).items())], identity


async def review(*, derived=False):
    results = []
    entities = MAINTENANCE_TYPES + TRANSPORT_TYPES if derived else reads.SERVICE_LABELS
    for entity in entities:
        fields = ['InstanceID', 'Name']
        if entity in reads.VERSIONED or entity in MAINTENANCE_TYPES:
            fields.append('Revision')
        row, sample = await probe(entity, fields)
        results.append(row)
        if sample:
            row, _ = await probe(entity, fields, sample)
            results.append(row)
    return results


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--derived', action='store_true', help='Check seven concrete types in a separate report')
    args = parser.parse_args()
    logging.disable(logging.INFO)
    rows = asyncio.run(review(derived=args.derived))
    audit.write_csv('modeling-p5-4-derived.csv' if args.derived else 'modeling-p5-4-review.csv',
                    ['实体', '操作', '选择字段', 'HTTP', '状态', 'MES错误码', '服务显示名', '开始UTC', '完成UTC',
                     '客户端X-Request-ID', '响应关联号'], rows)
    for row in rows:
        print(row[0], row[1], *row[3:7])
