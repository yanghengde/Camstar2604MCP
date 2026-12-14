"""Single issued-component defect. Never infer a component from the parent product."""
import json
import math
import uuid
from typing import Annotated

from pydantic import Field

from config import CAMSTAR_SHOPFLOOR_BASE_URL
from core.http_client import request
from core.transfer_attempt_lock import AttemptBusy
from tools import mcp, production_reporting as prod, quality
from tools.component_issue_payload import reference
from tools.modeling_details import raw_json, _has_next_link
from tools.process_context import ReadContext
from tools.quality_plans import wire_matches

PATH = '/api/ComponentDefect'


def identifier(value):
    if prod.identifier(value) == '0' * 16:
        raise ValueError('缺少有效实例 ID。')
    return value


async def container_snapshot(name, cid):
    status, _ = await prod.container_state(name, cid)
    if type(status.get('Status')) is not int or status['Status'] != 1:
        raise ValueError('容器未确认处于 Active。')
    # ViewContainerStatus assigns a new view-row InstanceID on every read.
    return {key: status.get(key) for key in ('Container', 'Status', 'Step', 'Operation', 'Spec',
                                            'Qty', 'Qty2', 'InProcess', 'InRework', 'CurrentHoldCount')}


async def issued(cid, aid, pid):
    rows = await prod.query_rows(
        'SELECT TOP 2 a.IssueActualsHistoryId,a.ToContainerId,a.ProductId,a.Qty,a.TxnId,h.ReversalStatus,'
        '(SELECT COUNT_BIG(*) FROM RemoveHistoryDetail d WHERE d.IssueActualsHistoryId=a.IssueActualsHistoryId) AS Removals '
        'FROM IssueActualsHistory a JOIN HistoryMainline h ON h.TxnId=a.TxnId AND h.ContainerId=a.ToContainerId '
        f"WHERE a.IssueActualsHistoryId='{identifier(aid)}' AND a.ToContainerId='{identifier(cid)}' "
        f"AND a.ProductId='{identifier(pid)}'")
    if len(rows) != 1:
        raise ValueError('投料记录未唯一匹配。')
    row = rows[0]
    if (row['IssueActualsHistoryId'] != aid or row['ToContainerId'] != cid or row['ProductId'] != pid
            or prod.sql_number(row['ReversalStatus'], '冲销状态', integer=True) != 1
            or prod.sql_number(row['Removals'], '移除次数', integer=True) != 0
            or prod.sql_number(row['Qty'], '发料数量') <= 0):
        raise ValueError('投料身份、有效数量、冲销或移除状态不符。')
    identifier(row['TxnId'])
    return row


async def preview(body):
    params = {'execute': 'false', '$expand': 'ServiceDetails',
              '$select': 'Container,Comments,ServiceDetails,IssueActualsHistory,ProcessESignatures,ESigRequirement,AdditionalESigReqs'
                         + (',QtyInspected' if 'qtyInspected' in body else '')}
    envelope = json.loads(await request('POST', PATH, base_url=CAMSTAR_SHOPFLOOR_BASE_URL,
                                       body=body, params=params, response_formatter=raw_json))
    data = envelope.get('data', envelope)
    if (not isinstance(data, dict) or _has_next_link(envelope)
            or any(obj.get(k) for obj in (envelope, data) for k in ('error', 'ErrorCode', 'Error'))
            or not prod.sql_boolean(data.get('ProcessESignatures'), '签名校验')
            or data['ESigRequirement'] is not None or data['AdditionalESigReqs'] not in (None, [])):
        raise ValueError('回显不完整或存在签名要求。')
    # The service can return its own list of candidate issue references.
    candidates = data.get('IssueActualsHistory')
    if candidates is not None:
        aid = body['serviceDetails'][0]['actualComponentIssue']['instanceId']
        if not isinstance(candidates, list) or [identifier(quality.identifier(r)) for r in candidates].count(aid) != 1:
            raise ValueError('原生投料候选未唯一命中。')
    fields = dict(body)
    if 'qtyInspected' in fields and prod.sql_number(data['QtyInspected'], '检查量') != fields.pop('qtyInspected'):
        raise ValueError('检查量不符。')
    if not wire_matches(fields, data):
        raise ValueError('容器、原投料、组件版本或缺陷明细回显不符。')


async def receipt(container, marker):
    rows = await prod.query_rows(
        'SELECT TOP 2 HistoryMainlineId,TxnId,ContainerId,ContainerName,TxnTypeName,TxnServiceName,'
        'TxnParentTypeName,ReversalStatus,Comments FROM HistoryMainline '
        f"WHERE ContainerId='{identifier(container['instanceId'])}' AND Comments={quality.literal(marker)}")
    if len(rows) != 1:
        raise ValueError('主历史未唯一匹配。')
    h = rows[0]
    if (h['Comments'] != marker or h['ContainerId'] != container['instanceId']
            or h['ContainerName'] != container['name'] or h['TxnParentTypeName']
            or h['TxnTypeName'] != 'ComponentDefect' or h['TxnServiceName'] != 'ComponentDefect'
            or prod.sql_number(h['ReversalStatus'], '冲销状态', integer=True) != 1):
        raise ValueError('主历史目标或服务不一致。')
    return {'txn_id': identifier(h['TxnId']), 'history_mainline_id': identifier(h['HistoryMainlineId'])}


@mcp.tool
async def component_defect(
    container_name: str, container_instance_id: str, issue_actual_history_id: str,
    product_name: str, product_revision: str, reason_code_name: str,
    defect_count: Annotated[int, Field(strict=True, ge=1, le=2147483647)],
    qty_inspected: Annotated[float, Field(strict=True, gt=0, allow_inf_nan=False)] | None = None,
    detail_comment: str | None = None,
) -> str:
    """确认后登记一条组件缺陷。用 get_component_issue_history 的 IssueActualsHistoryId 和实际组件固定版本。
    原因取 list_production_reasons(kind="component_defect")。defect_count 是缺陷次数，qty_inspected 是检查量。
    限有效且无移除记录的投料。先核对非执行回显，执行一次并按标记查主历史。unknown 禁止重发。
    外部 MCP 调用方须先取得写入确认。"""
    out = {'service': 'ComponentDefect', 'state': 'not_submitted', 'submitted': False,
           'detail_verified': False, 'stage': 'input'}
    try:
        cid = identifier(container_instance_id)
        aid = identifier(issue_actual_history_id)
        name = quality.text(container_name)
        product = {'Name': quality.text(product_name), 'Revision': quality.text(product_revision)}
        reason = {'Name': quality.text(reason_code_name)}
        if type(defect_count) is not int or not 1 <= defect_count <= 2147483647:
            raise ValueError('缺陷次数须为正 int32。')
        if qty_inspected is not None and (type(qty_inspected) not in (float, int)
                                         or not math.isfinite(qty_inspected) or qty_inspected <= 0):
            raise ValueError('检查量须为有限正数。')
        detail = {'actualComponentIssue': {'instanceId': aid}, 'defectCount': defect_count}
        if detail_comment is not None:
            detail['comment'] = quality.text(detail_comment, '明细备注', 500)
        with prod.container_execution_locks([cid]):
            out['stage'] = 'identity'
            prod.ensure_no_unresolved_throughput(cid)
            prod.ensure_no_unresolved_collection(cid)
            prod.ensure_no_unresolved_quality(cid)
            status = await container_snapshot(name, cid)
            ctx = ReadContext(4)
            detail['product'] = reference(await ctx.resolve('Products', product), revisioned=True)
            detail['reasonCode'] = reference(await ctx.resolve('ComponentDefectReasons', reason, revisioned=False))
            identifier(detail['reasonCode']['instanceId'])
            pid = detail['product']['instanceId']
            out['stage'] = 'issue'
            before = await issued(cid, aid, pid)
            marker = 'MCP-CDEF:' + uuid.uuid4().hex
            target = {'name': name, 'instanceId': cid}
            body = {'container': target, 'serviceDetails': [detail], 'comments': marker}
            if qty_inspected is not None:
                body['qtyInspected'] = qty_inspected
            out['stage'] = 'preview'
            await preview(body)
            out['stage'] = 'recheck'
            if before != await issued(cid, aid, pid) or await container_snapshot(name, cid) != status:
                raise ValueError('容器或发料记录已变化。')
            out.update(state='unknown', submitted=True, stage='submit', receipt_marker=marker,
                       container_instance_id=cid, issue_actual_history_id=aid, retry_allowed=False,
                       note='结果待核实。按标记查原事务，禁止重复提交。')
            evidence = {}
            try:
                await request('POST', PATH, base_url=CAMSTAR_SHOPFLOOR_BASE_URL, body=body,
                              params={'execute': 'true'}, response_formatter=raw_json, request_evidence=evidence)
            except OSError:
                pass  # A transport timeout still warrants a read-only history check.
            out['http_status'] = evidence.get('http_status')
            out['stage'] = 'history'
            out.update(await receipt(target, marker))
            out.update(state='history_matched', note='主历史匹配。缺陷明细及数量影响未独立核实，勿重发。')
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError, OSError, AttemptBusy):
        if not out['submitted']:
            out['error'] = {
                'input': '请核对真实容器及投料 ID、名称、版本、缺陷次数和检查量。',
                'identity': '请核对待查事务、容器状态、组件固定版本及组件缺陷原因。',
                'issue': '未确认该容器和组件有唯一有效、未移除的指定投料记录。',
                'preview': '原生回显不完整、与请求不一致或签名条件不满足。',
                'recheck': '重新核对容器和投料状态失败，请重新查询。',
            }.get(out['stage'], '未能完成登记前检查。')
    return raw_json(out)
