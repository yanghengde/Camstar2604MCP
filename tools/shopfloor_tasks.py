"""Confirmed, single-attempt Shopfloor tasks and standalone checklist submissions."""
import json
import uuid
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StrictBool
from config import CAMSTAR_SHOPFLOOR_BASE_URL
from core.http_client import request
from core.transfer_attempt_lock import AttemptBusy
from tools import mcp, production_reporting as prod, quality as q, quality_event_checklist as check
from tools.component_defects import identifier, container_snapshot
from tools.component_issue_payload import reference
from tools.modeling_details import raw_json, _has_next_link
from tools.process_context import ReadContext
from tools.quality_plans import wire_matches

ERRORS = (ValueError, TypeError, KeyError, AttributeError, OSError, AttemptBusy)


class ChecklistAnswer(BaseModel):
    model_config = ConfigDict(extra='forbid')
    entry_id: str
    response_item_id: str | None = None
    comment: str | None = None


def unique(rows, key):
    if not isinstance(rows, list) or _has_next_link(rows):
        raise ValueError('集合不完整')
    found = [r for r in rows if identifier(q.identifier(r)) == key]
    if len(found) != 1:
        raise ValueError('目标未唯一匹配')
    return found[0]


async def task_body(name, cid, lid, tid, passed, comment):
    prod.ensure_no_unresolved_throughput(cid)
    prod.ensure_no_unresolved_collection(cid)
    prod.ensure_no_unresolved_quality(cid)
    status = await container_snapshot(name, cid)
    if status['InProcess'] is not True or not status['Step']:
        raise ValueError('须为已进站的当前步骤')
    step = identifier(q.identifier(status['Step']))
    ctx = ReadContext(3)
    spec_id = identifier(q.identifier(status['Spec']))
    spec = await ctx.get('Specs', spec_id)
    if spec['InstanceID'] != spec_id:
        raise ValueError('工艺规范身份不符')
    procedure = reference(spec['ElectronicProcedure'], revisioned=True)
    config = await ctx.get('ElectronicProcedures', identifier(procedure['instanceId']),
                           {'$expand':'EProcedureDetails'})
    if _has_next_link(config) or reference(config, revisioned=True) != procedure:
        raise ValueError('作业指导版本不符')
    links = [reference(row['TaskList'], revisioned=True) for row in config['EProcedureDetails']]
    listing = await ctx.get('TaskLists', lid, {'$expand':'Tasks'})
    if _has_next_link(listing) or listing['InstanceID'] != lid:
        raise ValueError('任务清单不完整')
    task = unique(listing['Tasks'], tid)
    if links.count(reference(listing, revisioned=True)) != 1:
        raise ValueError('当前作业指导未唯一配置该任务清单')
    body = {'container': {'name':name, 'instanceId':cid}, 'step':{'instanceId':step},
            'taskList':reference(listing, revisioned=True), 'electronicProcedure':procedure,
            'task':{'name':q.text(task['Name']), 'instanceId':tid, 'parent':{'instanceId':lid}},
            'pass':passed}
    if comment is not None:
        body['taskComments'] = q.text(comment, '任务备注', 500)
    return body, (status, listing.get('ChangeCount'), task.get('ChangeCount'))


async def checklist_body(owner, cid, answers):
    # Event checklists require the parent service for ChecklistSaved and history.
    if await q.sql_rows(f"SELECT TOP 1 EventId FROM Event WHERE EventId='{identifier(owner)}' OR ChecklistId='{identifier(cid)}'", 1):
        raise ValueError('事件检查表须走父事务')
    state = await check.read_checklist(owner, cid, None)
    details = await answer_details(state,cid,answers)
    return {'trackableObject':{'instanceId':owner},
            'checklist':{'instanceId':cid,'parent':{'instanceId':owner}},
            'serviceDetails':details,'submit':True}, state


async def answer_details(state,cid,answers):
    root = state['checklist']
    if root['IsFrozen'] or state['responses'] or not state['entries']:
        raise ValueError('仅允许未冻结的首次提交')
    by_id = {identifier(a.entry_id):a for a in answers}
    if len(by_id) != len(answers) or set(by_id) != {e['ChecklistEntryId'] for e in state['entries']}:
        raise ValueError('须逐项明确作答')
    details = []
    ctx = ReadContext(20)
    for entry in state['entries']:
        key = entry['ChecklistEntryId']
        answer = by_id[key]
        if entry['IsFrozen'] or entry['UserComments']:
            raise ValueError('不能覆盖已填写或冻结条目')
        detail = {'checklistEntry':{'instanceId':key, 'parent':{'instanceId':cid}}}
        if answer.comment is not None:
            if entry['CommentsEntry'] == 1:
                raise ValueError('条目禁止备注')
            detail['userComments'] = q.text(answer.comment, '备注', 500)
        elif entry['CommentsEntry'] == 3:
            raise ValueError('缺少必填备注')
        if answer.response_item_id is not None:
            rid = identifier(answer.response_item_id)
            sid = identifier(entry['ResponseSetId'])
            options = await ctx.get('ResponseSets', sid, {'$expand':'Responses'})
            if _has_next_link(options) or options['InstanceID'] != sid:
                raise ValueError('响应集不完整')
            unique(options['Responses'], rid)
            detail['userResponses'] = [{'responseItem':{'instanceId':rid, 'parent':{'instanceId':sid}},
                                        'responseSelected':True}]
        elif entry['EntryRequired'] or answer.comment is None:
            raise ValueError('缺少响应')
        details.append(detail)
    return details


async def run(service, key, builder):
    result = dict(service=service, state='not_submitted', submitted=False, stage='identity',
                  transaction_verified=False, retry_allowed=False)
    try:
        with prod.container_execution_locks([identifier(key)]):
            body, before = await builder()
            marker = 'MCP-P63:' + uuid.uuid4().hex
            payload = dict(body, comments=marker)
            result['stage'] = 'preview'
            fields = [k[0].upper()+k[1:] for k in payload]
            fields += ['ProcessESignatures','ESigRequirement','AdditionalESigReqs']
            params = {'execute':'false'}
            if service == 'ExecuteTask':
                fields.append('TaskType')
            else:
                params['$expand'] = 'ServiceDetails($expand=UserResponses)'
            params['$select'] = ','.join(fields)
            path = '/api/'+service
            outer = json.loads(await request('POST', path, body=payload, params=params,
                               base_url=CAMSTAR_SHOPFLOOR_BASE_URL, response_formatter=raw_json))
            data = outer.get('data',outer)
            if (_has_next_link(outer) or any(o.get(k) for o in (outer,data) for k in ('error','Error','ErrorCode'))
                    or not wire_matches(payload,data)
                    or not prod.sql_boolean(data['ProcessESignatures'],'签名')
                    or data['ESigRequirement'] is not None or data['AdditionalESigReqs'] not in (None,[])
                    or service == 'ExecuteTask' and prod.sql_number(data['TaskType'],'类型',integer=True) != 3):
                raise ValueError('预览不匹配')
            result['stage'] = 'recheck'
            if await builder() != (body,before):
                raise ValueError('状态变化')
            result.update(stage='submit',submitted=True,state='unknown',receipt_marker=marker,
                          note='按标记核实原事务，不得重发。')
            evidence = {}
            try:
                await request('POST', path, body=payload, params={'execute':'true'},
                              base_url=CAMSTAR_SHOPFLOOR_BASE_URL,response_formatter=raw_json,request_evidence=evidence)
            except OSError:
                pass
            result.update(stage='readback',http_status=evidence.get('http_status'))
            if service == 'ExecuteTask':
                rows = await prod.query_rows("SELECT TOP 2 TxnId,ContainerId,Comments,TxnTypeName,TxnServiceName,"
                    "TxnParentTypeName,ReversalStatus,WorkflowStepId FROM HistoryMainline "
                    f"WHERE ContainerId='{identifier(key)}' AND Comments={q.literal(marker)}")
                if len(rows)==1:
                    h = rows[0]
                    if (h['ContainerId']==key and h['Comments']==marker and not h['TxnParentTypeName']
                            and h['TxnTypeName']==h['TxnServiceName']==service
                            and h['WorkflowStepId']==body['step']['instanceId']
                            and prod.sql_number(h['ReversalStatus'],'冲销',integer=True)==1):
                        result.update(state='history_matched',txn_id=identifier(h['TxnId']),
                                      note='主历史匹配，任务结果明细待核实，不得重发。')
            else:
                after = await check.read_checklist(key,body['checklist']['instanceId'],None)
                expected = {d['checklistEntry']['instanceId']:d.get('userComments') or '' for d in body['serviceDetails']}
                selected = sorted((d['checklistEntry']['instanceId'],r['responseItem']['instanceId'])
                                  for d in body['serviceDetails'] for r in d.get('userResponses',[]))
                if (expected == {e['ChecklistEntryId']:e['UserComments'] or '' for e in after['entries']}
                        and selected == sorted((r['ChecklistEntryId'],r['ResponseItemId']) for r in after['responses'])):
                    result.update(state='values_matched',note='当前响应和备注匹配，事务归属未核实，不得重发。')
    except ERRORS:
        if not result['submitted']:
            result['error'] = {'identity':'请核对目标身份、任务或条目归属、冻结状态和输入。',
                               'preview':'原生回显、签名条件或常规任务类型未通过。',
                               'recheck':'提交前状态变化或无法复核。'}[result['stage']]
    return raw_json(result)


@mcp.tool
async def execute_container_task(container_name:str, container_instance_id:str, task_list_id:str,
                                 task_id:str, passed:StrictBool, task_comment:str|None=None)->str:
    """确认后执行已进站容器当前步骤的常规任务。固定 TaskLists 版本 ID 和 Tasks 条目 ID，明确通过或失败。与工单前后任务分开。外部客户端须确认，未知结果禁止重发。"""
    async def build():
        if type(passed) is not bool:
            raise ValueError('须明确通过或失败')
        return await task_body(q.text(container_name),container_instance_id,identifier(task_list_id),
                               identifier(task_id),passed,task_comment)
    return await run('ExecuteTask',container_instance_id,build)


@mcp.tool
async def execute_checklist(trackable_object_id:str, checklist_id:str,
                            answers:Annotated[list[ChecklistAnswer],Field(min_length=1,max_length=20)])->str:
    """确认后首次提交独立检查表，排除质量事件。每项传 entry_id、单选 response_item_id 和适用的 comment。外部客户端须确认，结果未知勿重发。"""
    async def build():
        if not isinstance(answers,list) or not 1 <= len(answers) <= 20:
            raise ValueError('条目数量无效')
        return await checklist_body(trackable_object_id, identifier(checklist_id),
                                    [ChecklistAnswer.model_validate(a) for a in answers])
    return await run('ExecuteChecklist',trackable_object_id,build)
