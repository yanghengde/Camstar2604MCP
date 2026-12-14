"""Bounded, read-only evidence for local export, import and import-set jobs."""
from tools import business_execution as bp, resource_operations as r
from tools.quality import literal

TYPES={'export':1,'import':2,'import_set':3}
STATUS=('NotStarted','InProcess','Completed','Failed','Cancelled','FileGenerated',
        'FileDeleted','Deleted','FileGenerationInProgress','FileUploadInProgress')


async def observe(name,kind,expected):
    typ=TYPES[kind]
    where=f"ExportImportType={typ} AND ExportImportName="+literal(r.name(name))
    if expected is not None:
        if type(expected) is not int or not 1<=expected<=2147483647:
            raise ValueError('请指定有效的正整数头 ID。')
        where+=f" AND ExportImportHeaderId={expected}"
    fields=('ExportImportHeaderId','ExportImportName','ExportImportType','Status','ProcessedObjectCount',
            'TotalObjectCount','TargetSystemCount','TrackableObjectName','ProcessStartDateGMT','LastUpdateDateGMT')
    header=await bp.one('SELECT TOP 2 '+','.join(fields)+' FROM ExportImportHeader WHERE '+where)
    hid=bp.number(header['ExportImportHeaderId'])
    if (not 1<=hid<=2147483647 or expected is not None and hid!=expected
            or header['ExportImportName']!=name or bp.number(header['ExportImportType'])!=typ):
        raise ValueError('任务名、类型或头 ID 不匹配。')
    queue=await r.query_rows("SELECT TOP 21 RequestAction,CreationDate,"
        "CASE WHEN LockGUID IS NULL THEN 0 ELSE 1 END AS HasLock FROM ExportImportQueue "
        f"WHERE ExportImportHeaderId={hid} ORDER BY ExportImportQueueId")
    if len(queue)>20:
        raise ValueError('队列超过 20 项，未截断判定。')
    counts={}
    for table in ('ExportImportDetail','ExportImportLog'):
        rows=await r.query_rows(f"SELECT TOP 51 Status,COUNT_BIG(*) AS Records FROM {table} "
            f"WHERE ExportImportHeaderId={hid} GROUP BY Status ORDER BY Status")
        if len(rows)>50:
            raise ValueError('状态分组过多。')
        counts[table]=[dict(status=i['Status'],records=bp.number(i['Records'])) for i in rows]
    code=bp.number(header['Status'])
    return dict(header={k:header[k] for k in fields},header_status=STATUS[code] if code<len(STATUS) else 'Unknown',
        queue=[dict(action=i['RequestAction'],created=i['CreationDate'],has_lock=bool(bp.number(i['HasLock']))) for i in queue],
        detail_counts=counts['ExportImportDetail'],log_counts=counts['ExportImportLog'])


async def progress(name,kind,expected):
    first=await observe(name,kind,expected)
    if first!=await observe(name,kind,expected):
        raise ValueError('查询期间任务状态变化，请重新读取。')
    return dict(first,submitted=False,scope='仅本地任务证据。明细与日志状态按原码分别统计，日志可重复，头完成不证明远端交付或激活。')
