"""Correlate the P4-6 Load observations with read-only MES evidence. No event replay."""
import asyncio
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import validate_modeling_p4_4 as baseline
from tools.production_reporting import query_rows

HEADERS = """SELECT TOP 31 ModelingAuditTrailHeaderId,ObjectRevisionOrParent,ExecuteAction,
TxnName,TxnDateGMT,ObjectInstanceId,TxnId,ObjectTypeName
FROM ModelingAuditTrailHeader WHERE ObjectName='P44-MCP-20261213-TIMER'
AND TxnDateGMT BETWEEN '2026-12-13T11:03:00' AND '2026-12-13T11:15:00'
ORDER BY TxnDateGMT,ModelingAuditTrailHeaderId"""
UTC = timezone.utc


def key(value):
    if not isinstance(value, str) or not re.fullmatch('[0-9a-fA-F]{16}', value):
        raise ValueError('Invalid audit identifier')
    return value


def validate(rows):
    if not 1 <= len(rows) <= 30:
        raise ValueError('Missing or truncated timer audit history')
    for row in rows:
        rev = row['ObjectRevisionOrParent']
        if (rev not in baseline.FINGERPRINTS or row['TxnName'] != 'ProcessTimerMaint'
                or row['ObjectTypeName'] != 'ProcessTimer'
                or not baseline.identity(dict(Name=baseline.NAME, Revision=rev, InstanceID=row['ObjectInstanceId']), rev)):
            raise ValueError('Unexpected audit target')
        key(row['TxnId'])
        key(row['ModelingAuditTrailHeaderId'])
    if len({row['ModelingAuditTrailHeaderId'] for row in rows}) != len(rows):
        raise ValueError('Duplicate header')


async def counts(table, column, ids):
    if (table, column) not in {('ModelingAuditTrail', 'ModelingAuditTrailHeaderId'), ('ProcessedTxnGUID', 'TxnId')}:
        raise ValueError('Unsupported audit source')
    values = ','.join("'" + key(v) + "'" for v in ids)
    rows = await query_rows(f'SELECT TOP 31 {column}, COUNT_BIG(*) AS RowCountValue FROM {table} '
                            f'WHERE {column} IN ({values}) GROUP BY {column}')
    result = {}
    for row in rows:
        value = key(row[column])
        if value not in ids or value in result or not str(row['RowCountValue']).isdigit():
            raise ValueError('Unexpected audit count')
        result[value] = int(row['RowCountValue'])
    return result


async def snapshot():
    rows = await query_rows(HEADERS)
    validate(rows)
    details = await counts('ModelingAuditTrail', 'ModelingAuditTrailHeaderId',
                           {r['ModelingAuditTrailHeaderId'] for r in rows})
    guids = await counts('ProcessedTxnGUID', 'TxnId', {r['TxnId'] for r in rows})
    return [dict(revision=r['ObjectRevisionOrParent'], action=r['ExecuteAction'],
                 at_utc=datetime.fromisoformat(r['TxnDateGMT']).replace(tzinfo=UTC).isoformat(timespec='milliseconds'),
                 txn_id=r['TxnId'], detail_rows=details.get(r['ModelingAuditTrailHeaderId'], 0),
                 guid_rows=guids.get(r['TxnId'], 0)) for r in rows]


async def log_count(table):
    if table not in ('CLFTraceLog', 'CLFErrorLog'):
        raise ValueError('Unsupported log')
    # Check both local and UTC clock conventions. No log text or operator data is requested.
    rows = await query_rows(f"""SELECT COUNT_BIG(*) AS LogRows FROM {table}
        WHERE LogDate BETWEEN '2026-12-13T11:08:00' AND '2026-12-13T11:15:00'
        OR LogDate BETWEEN '2026-12-13T19:08:00' AND '2026-12-13T19:15:00'""")
    if len(rows) != 1 or not str(rows[0]['LogRows']).isdigit():
        raise ValueError('Missing log count')
    return int(rows[0]['LogRows'])


def windows(attempts, rows):
    result = []
    for attempt in attempts:
        stamp = datetime.fromisoformat(attempt['client_time'])
        if stamp.tzinfo is None:
            raise ValueError('Missing timezone')
        nearby = [r['txn_id'] for r in rows if
                  abs(datetime.fromisoformat(r['at_utc']) - stamp) <= timedelta(seconds=2)]
        result.append(dict(key_format=attempt['key_format'], client_time=attempt['client_time'],
                           nearby_txn_ids=nearby, request_attribution='unverified'))
    return result


async def review():
    source = json.loads((ROOT / 'docs/modeling-p4-6-review.json').read_text(encoding='utf8'))
    if (source['name'], source['revision'], source['event']) != (baseline.NAME, 'B', 'Load'):
        raise ValueError('Unexpected diagnostic source')
    first = await snapshot()
    state = await baseline.check_timer()
    logs = {table: await log_count(table) for table in ('CLFErrorLog', 'CLFTraceLog')}
    if await snapshot() != first:
        raise ValueError('Audit evidence changed during review')
    return dict(checked_utc=datetime.now(UTC).isoformat(timespec='seconds'), name=baseline.NAME,
                timer_state=state, audit_headers=first, log_rows=logs, window_seconds_each_side=2,
                observations=windows(source['attempts'], first), server_binding_verified=False,
                event_requests_this_review=0)


if __name__ == '__main__':
    print(json.dumps(asyncio.run(review()), indent=2))
