import os
import asyncio
import uuid
from typing import Literal

from fastapi import Header, APIRouter, File, Query, UploadFile, HTTPException
from fastapi.responses import HTMLResponse, Response, StreamingResponse
from urllib.parse import quote, unquote
from pydantic import BaseModel, Field, StrictBool

from config import (
    CAMSTAR_USERNAME, ENABLE_PERFORMANCE_LOG, AGENT_ENGINE, UPLOAD_MAX_BYTES,
    ENABLE_CHAT_CHARTS, ENABLE_CHAT_TABLES, ENABLE_OPERATION_CONFIRMATION,
)
from core.async_io import durable_io
from agent.memory import get_user_messages, get_sessions, create_session, set_active_session, get_active_session, user_memories
from agent.llm_client import chat_stream
from agent.experience import get_experience_status, list_candidates
from core.perf_logger import get_perf_logs, get_perf_log_groups
from core.version import get_version_info
from web.chat_runs import RUNS, RunConflict, QueueFull, public_step

router = APIRouter()


class ChatRequest(BaseModel):
    message: str
    username: str
    session_id: str = None
    request_id: str | None = Field(default=None, min_length=1, max_length=128)


class ConfirmationSettings(BaseModel):
    auto_confirm: StrictBool


class FeedbackRequest(BaseModel):
    username: str = Field(min_length=1, max_length=128)
    session_id: str = Field(min_length=1, max_length=128)
    message_index: int = Field(ge=-1)
    rating: Literal["good", "bad"]
    reason_tags: list[str] = Field(default_factory=list, max_length=10)
    comment: str = Field(default="", max_length=600)
    question: str = Field(default="", max_length=1200)
    answer: str = Field(default="", max_length=2000)


class PromoteFeedbackRequest(BaseModel):
    content: str = Field(default="", max_length=2000)
    topics: list[str] | None = None
    tool_name: str = Field(default="", max_length=128)


@router.put('/sessions/{username}/{session_id}/confirmation')
async def confirmation_settings(username: str, session_id: str, req: ConfirmationSettings):
    from agent.memory import save_session
    session = user_memories.get(username, {}).get('sessions', {}).get(session_id)
    if session is None:
        raise HTTPException(404, '对话不存在。')
    session['auto_confirm'] = req.auto_confirm
    await durable_io(save_session, username, session_id)
    return {'auto_confirm': req.auto_confirm}


@router.get("/")
@router.get("/records")
def index():
    """返回主页 HTML。"""
    html_path = os.path.join("static", "index.html")
    with open(html_path, "r", encoding="utf-8") as f:
        return HTMLResponse(f.read())


@router.get("/config")
def config_endpoint():
    """返回前端所需的配置（如当前绑定用户名与服务版本号）。"""
    ver = get_version_info()
    return {
        "username": CAMSTAR_USERNAME,
        "agent_engine": AGENT_ENGINE,
        "chat_charts": ENABLE_CHAT_CHARTS,
        "chat_tables": ENABLE_CHAT_TABLES,
        "operation_confirmation_enabled": ENABLE_OPERATION_CONFIRMATION,
        "app_version": ver["version"],
        "app_commit": ver["commit"],
        "app_committed_at": ver["committed_at"],
    }


@router.get("/workflow/{username}/{session_id}")
async def workflow_endpoint(username: str, session_id: str):
    """Read checkpoint state without creating a session or executing tools."""
    if AGENT_ENGINE != "langgraph":
        return {"engine": AGENT_ENGINE, "status": "unavailable"}
    from agent.langgraph_runtime import get_workflow_status
    return await get_workflow_status(username, session_id)


@router.get("/sessions/{username}")
def sessions_endpoint(username: str):
    """获取用户所有会话"""
    statuses = RUNS.session_statuses(username)
    return {"sessions": [{**session, "run": statuses.get(session['id'])} for session in get_sessions(username)],
            "active_session": get_active_session(username)}


@router.post("/sessions/{username}/new")
def new_session_endpoint(username: str):
    """创建新会话"""
    session_id = create_session(username)
    return {"session_id": session_id}


@router.get("/history/{username}")
async def history_endpoint(username: str, session_id: str = None, presentation: bool = False):
    """获取指定用户的聊天历史。"""
    def read_history():
        if session_id: set_active_session(username, session_id)
        target = session_id or get_active_session(username)
        messages = list(get_user_messages(username, session_id))
        if presentation:
            # The browser never renders tool JSON or tool-call arguments. Keep
            # message positions and call IDs for journals/charts, without shipping
            # hundreds of historical measurement arrays to the UI JSON parser.
            messages = [{
                'index': idx,
                'role': m.get('role'),
                **({'content': m.get('content') or ''} if m.get('role') in ('user','assistant') else {}),
                **({'tool_call_id': m.get('tool_call_id')} if m.get('role') == 'tool' else {}),
                **({'tool_calls': [{'id': c.get('id'), 'function': {'name': c.get('function', {}).get('name')},
                                   'label': public_step({'func': c.get('function', {}).get('name'),
                                                         'args': c.get('function', {}).get('arguments')})['label']}
                                  for c in m.get('tool_calls', [])]} if m.get('tool_calls') else {})
            } for idx, m in enumerate(messages)]
        return messages, RUNS.latest(username, target), target
    messages, run, target = await durable_io(read_history)
    from core.chat_charts import STORE
    from core.chat_tables import STORE as TABLE_STORE
    from core.response_feedback import list_session_feedback
    charts = []
    if ENABLE_CHAT_CHARTS:
        try:
            charts = await asyncio.wait_for(asyncio.to_thread(STORE.list, username, target, messages), .2)
        except Exception:
            pass  # Optional chart storage cannot prevent loading the conversation.
    tables = []
    if ENABLE_CHAT_TABLES:
        try:
            tables = await asyncio.wait_for(asyncio.to_thread(TABLE_STORE.list, username, target, messages), .2)
        except Exception:
            pass  # Optional table storage cannot prevent loading the conversation.
    feedback = {}
    try:
        feedback = await asyncio.wait_for(asyncio.to_thread(list_session_feedback, username, target), .2)
    except Exception:
        pass
    return {"messages": messages, "run": run, 'charts': charts, 'tables': tables, 'feedback': feedback}


@router.get('/api/chat/charts/{chart_id}')
async def chart_snapshot(chart_id: str, username: str, session_id: str):
    if (not ENABLE_CHAT_CHARTS or username != CAMSTAR_USERNAME
            or session_id not in user_memories.get(username, {}).get('sessions', {})):
        raise HTTPException(404, '图表不存在。')
    from core.chat_charts import STORE
    try:
        payload = await durable_io(STORE.get, username, session_id, chart_id)
    except (ValueError, TypeError):
        raise HTTPException(409, '图表快照暂时无法读取，原文字结果仍可查看。') from None
    if payload is None: raise HTTPException(404, '图表不存在。')
    return payload


@router.get('/api/chat/tables/{table_id}')
async def table_page(
    table_id: str,
    username: str,
    session_id: str,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200),
    q: str = Query(default="", max_length=200),
    sort_by: str = Query(default="", max_length=100),
    sort_dir: Literal["asc", "desc"] = Query(default="desc"),
):
    if (not ENABLE_CHAT_TABLES or username != CAMSTAR_USERNAME
            or session_id not in user_memories.get(username, {}).get('sessions', {})):
        raise HTTPException(404, '表格不存在。')
    from core.chat_tables import STORE as TABLE_STORE
    try:
        payload = await durable_io(
            TABLE_STORE.get_page, username, session_id, table_id, page, page_size, q, sort_by, sort_dir,
        )
    except (ValueError, TypeError):
        raise HTTPException(409, '表格快照暂时无法读取，原文字结果仍可查看。') from None
    if payload is None:
        raise HTTPException(404, '表格不存在。')
    return payload


XLSX_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


class WorkbookSheet(BaseModel):
    table_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    title: str = Field(default="", max_length=200)
    rows: list[list[str]] | None = None


class AnswerWorkbook(BaseModel):
    username: str
    session_id: str
    question: str = Field(default="", max_length=500)
    sheets: list[WorkbookSheet] = Field(min_length=1, max_length=50)


@router.post("/api/chat/tables/workbook")
async def export_answer_workbook(req: AnswerWorkbook):
    from core.chat_tables import STORE, MAX_BYTES
    if (req.username != CAMSTAR_USERNAME
            or req.session_id not in user_memories.get(req.username, {}).get("sessions", {})):
        raise HTTPException(404, "对话不存在。")
    sources = []
    for item in req.sheets:
        if bool(item.table_id) == (item.rows is not None):
            raise HTTPException(422, "每个工作表须指定唯一数据来源。")
        if item.table_id and not ENABLE_CHAT_TABLES:
            raise HTTPException(404, "表格服务未启用。")
        sources.append(item.model_dump())
    if sum(len(v.encode("utf-8")) for item in req.sheets for row in item.rows or [] for v in row) > MAX_BYTES:
        raise HTTPException(422, "问答表格超过导出大小上限。")
    try:
        content = await durable_io(STORE.export_workbook, req.username, req.session_id, sources, req.question)
    except LookupError:
        raise HTTPException(404, "部分表格不可用，请刷新后重试。") from None
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    return Response(content=content, media_type=XLSX_TYPE, headers={
        "Content-Disposition": "attachment; filename=results.xlsx; filename*=UTF-8''" + quote("全部查询结果.xlsx")})


class AnswerTable(BaseModel):
    username: str
    session_id: str
    rows: list[list[str]]
    question: str = Field(default="", max_length=500)


@router.post("/api/chat/answer-table/export")
async def export_answer_table(req: AnswerTable):
    from core.chat_tables import excel_bytes, MAX_BYTES
    if (req.username != CAMSTAR_USERNAME
            or req.session_id not in user_memories.get(req.username, {}).get("sessions", {})):
        raise HTTPException(404, "对话不存在。")
    rows = req.rows
    if (not rows or not rows[0] or len(rows) > 10001 or max(map(len, rows)) > 256
            or sum(map(len, rows)) > 150000
            or sum(len(v.encode("utf-8")) for row in rows for v in row) > MAX_BYTES):
        raise HTTPException(422, "表格为空或超出导出上限。")
    headers = rows[0] + [""] * (max(map(len, rows)) - len(rows[0]))
    try:
        content = await durable_io(excel_bytes, headers, rows[1:], req.question)
    except ValueError as exc:
        raise HTTPException(422, "表格内容超出 Excel 限制。") from exc
    return Response(content=content, media_type=XLSX_TYPE,
                    headers={"Content-Disposition": "attachment; filename=answer.xlsx"})


@router.get('/api/chat/tables/{table_id}/export')
async def table_export_csv(
    table_id: str,
    username: str,
    session_id: str,
    q: str = Query(default="", max_length=200),
    sort_by: str = Query(default="", max_length=100),
    sort_dir: Literal["asc", "desc"] = Query(default="desc"),
    format: Literal["csv", "xlsx"] = "csv",
    x_export_question: str = Header(default="", max_length=6000),
):
    if (not ENABLE_CHAT_TABLES or username != CAMSTAR_USERNAME
            or session_id not in user_memories.get(username, {}).get('sessions', {})):
        raise HTTPException(404, '表格不存在。')
    from core.chat_tables import STORE as TABLE_STORE
    try:
        exported = await durable_io(
            TABLE_STORE.export_xlsx if format == "xlsx" else TABLE_STORE.export_csv,
            username, session_id, table_id, q, sort_by, sort_dir,
            **({"question": unquote(x_export_question)[:500]} if format == "xlsx" else {}),
        )
    except (ValueError, TypeError):
        raise HTTPException(409, '表格快照暂时无法导出。') from None
    if exported is None:
        raise HTTPException(404, '表格不存在。')
    filename, content = exported
    encoded_name = quote(filename)
    return Response(
        content=content,
        media_type=XLSX_TYPE if format == 'xlsx' else 'text/csv; charset=utf-8',
        headers={'Content-Disposition': f"attachment; filename=\"table.{format}\"; filename*=UTF-8''{encoded_name}"},
    )


def _chat_identity(req):
    session_id = req.session_id or get_active_session(req.username)
    if req.session_id and req.session_id not in user_memories.get(req.username, {}).get('sessions', {}):
        raise HTTPException(404, "对话不存在，请重新选择。")
    if not session_id:
        session_id = create_session(req.username)
    if not req.message.strip():
        raise HTTPException(422, "消息不能为空。")
    return session_id, len(get_user_messages(req.username, session_id))


async def start_chat_run(req):
    session_id, history_start = await durable_io(_chat_identity, req)
    try:
        return await RUNS.astart(req.username, session_id, req.message, req.request_id or uuid.uuid4().hex,
                                history_start, chat_stream, workflow_endpoint)
    except QueueFull as exc:
        raise HTTPException(429, str(exc), headers={'Retry-After': '2'}) from exc
    except RunConflict as exc:
        raise HTTPException(409, {"message": str(exc), "run": exc.run}) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post('/api/chat/runs', status_code=202)
async def create_chat_run(req: ChatRequest):
    """Accept once, run on the server, and return before execution finishes."""
    return await start_chat_run(req)


@router.get('/api/chat/runs/{run_id}')
def get_chat_run(run_id: str, username: str):
    run = RUNS.get(username, run_id)
    if not run:
        raise HTTPException(404, '任务不存在。')
    return run


@router.get('/api/chat/runs/{run_id}/events')
def chat_run_events(run_id: str, username: str, after: int = Query(default=0, ge=0)):
    if not RUNS.get(username, run_id):
        raise HTTPException(404, '任务不存在。')
    return StreamingResponse(RUNS.events(username, run_id, after), media_type='text/event-stream',
                             headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'})


@router.post('/api/chat/runs/{run_id}/cancel')
async def cancel_chat_run(run_id: str, username: str):
    run = await RUNS.acancel(username, run_id)
    if not run:
        raise HTTPException(404, '任务不存在。')
    return run


@router.post("/chat")
async def chat_endpoint(req: ChatRequest):
    """Backward-compatible SSE subscription to a server-owned background run."""
    run = await start_chat_run(req)
    return StreamingResponse(
        RUNS.events(req.username, run['id']), media_type="text/event-stream",
        headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'}
    )


@router.get("/logs")
def logs_page():
    """返回性能日志管理页面 HTML。"""
    html_path = os.path.join("static", "logs.html")
    with open(html_path, "r", encoding="utf-8") as f:
        return HTMLResponse(f.read())


@router.get("/api/logs/data")
def api_logs_data():
    """获取统计与原始日志数据"""
    if not ENABLE_PERFORMANCE_LOG:
        return {"status": "disabled", "logs": []}
        
    logs = get_perf_logs(1000)
    return {"status": "enabled", "logs": logs}


@router.get('/api/logs/groups')
def api_log_groups(limit: int = Query(default=20, ge=1, le=100),
                   cursor: str | None = Query(default=None, max_length=512)):
    if not ENABLE_PERFORMANCE_LOG:
        return {'status': 'disabled', 'groups': [], 'next_cursor': None, 'has_more': False}
    try:
        return {'status': 'enabled', **get_perf_log_groups(limit, cursor)}
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/api/experience/status")
def experience_status_endpoint():
    """Return aggregate self-improvement queue status (read-only)."""
    return get_experience_status()


@router.get("/api/experience/candidates")
def experience_candidates_endpoint(
    status: Literal["pending", "approved", "rejected", "all"] = "pending",
    limit: int = Query(default=100, ge=1, le=500),
):
    """List sanitized experience candidates for human review (read-only)."""
    return {"candidates": list_candidates(status=status, limit=limit)}


def _resolve_feedback_message_index(messages: list[dict], requested: int, answer_hint: str = "") -> int:
    if requested >= 0:
        return requested
    hint = (answer_hint or "").strip()
    if hint:
        for i in range(len(messages) - 1, -1, -1):
            m = messages[i]
            if m.get("role") == "assistant" and not m.get("tool_calls") and (m.get("content") or "").strip() == hint:
                return i
    for i in range(len(messages) - 1, -1, -1):
        m = messages[i]
        if m.get("role") == "assistant" and not m.get("tool_calls") and (m.get("content") or "").strip():
            return i
    return max(0, len(messages) - 1)


@router.post("/api/chat/feedback")
async def save_chat_feedback_endpoint(req: FeedbackRequest):
    if req.username != CAMSTAR_USERNAME or req.session_id not in user_memories.get(req.username, {}).get("sessions", {}):
        raise HTTPException(404, "对话不存在。")
    from core.response_feedback import save_feedback

    def _save():
        msgs = list(get_user_messages(req.username, req.session_id))
        idx = _resolve_feedback_message_index(msgs, req.message_index, req.answer)
        return save_feedback(
            username=req.username,
            session_id=req.session_id,
            message_index=idx,
            rating=req.rating,
            reason_tags=req.reason_tags,
            comment=req.comment,
            messages=msgs,
            fallback_question=req.question,
            fallback_answer=req.answer,
        )

    try:
        return await durable_io(_save)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.delete("/api/chat/feedback")
async def delete_chat_feedback_endpoint(
    username: str = Query(min_length=1, max_length=128),
    session_id: str = Query(min_length=1, max_length=128),
    message_index: int = Query(ge=0),
):
    if username != CAMSTAR_USERNAME or session_id not in user_memories.get(username, {}).get("sessions", {}):
        raise HTTPException(404, "对话不存在。")
    from core.response_feedback import delete_feedback
    try:
        removed = await durable_io(
            delete_feedback, username=username, session_id=session_id, message_index=message_index,
        )
        return {"removed": removed, "message_index": message_index}
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/api/feedback/summary")
async def feedback_summary_endpoint(limit: int = Query(default=50, ge=1, le=200)):
    from core.response_feedback import feedback_summary
    return await durable_io(feedback_summary, limit)


@router.post("/api/feedback/{feedback_id}/promote")
async def promote_feedback_endpoint(feedback_id: int, req: PromoteFeedbackRequest):
    from core.response_feedback import promote_to_knowledge
    try:
        return await durable_io(
            promote_to_knowledge,
            feedback_id,
            content=req.content,
            topics=req.topics,
            tool_name=req.tool_name,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/api/feedback/export-golden")
async def export_golden_feedback_endpoint(limit: int = Query(default=200, ge=1, le=1000)):
    import json
    from core.response_feedback import export_golden_cases
    data = await durable_io(export_golden_cases, limit)
    content = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
    return Response(
        content=content,
        media_type="application/json; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="golden-feedback-cases.json"'},
    )


UPLOAD_DIR = os.path.join("data", "uploads")


@router.post("/api/upload")
def upload_file(file: UploadFile = File(...)):
    """接收并暂存上传的文件，返回文件本地路径"""
    os.makedirs(UPLOAD_DIR, exist_ok=True)
    
    unique_filename = f"{uuid.uuid4().hex}_{os.path.basename((file.filename or 'upload').replace(chr(92), '/'))}"
    file_path = os.path.join(UPLOAD_DIR, unique_filename)
    
    if file.size is not None and file.size > UPLOAD_MAX_BYTES:
        raise HTTPException(413, '上传文件超过大小限制。')
    try:
        total = 0
        with open(file_path, "wb") as buffer:
            while chunk := file.file.read(min(1024 * 1024, UPLOAD_MAX_BYTES + 1 - total)):
                total += len(chunk)
                if total > UPLOAD_MAX_BYTES:
                    raise HTTPException(413, '上传文件超过大小限制。')
                buffer.write(chunk)
    except BaseException:
        if os.path.exists(file_path):
            os.remove(file_path)
        raise
        
    return {
        "success": True,
        "filename": file.filename,
        "file_path": file_path.replace("\\", "/")
    }
