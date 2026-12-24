/* Modeling workspace: existing chat/upload APIs and durable approval state. */
'use strict';
const $ = id => document.getElementById(id);
const initialDraft = new URLSearchParams(location.search).get('draft');
let username = '', sessionId = null, sessions = [], attachment = null;
let busy = false, loading = false, controller = null, pendingApproval = false, initialized = false;
let operationConfirmationEnabled = true;
let activeRun = null, viewVersion = 0, runClock = null;
const activeRunStates = new Set(['queued','running','cancelling']);
const runIsActive = () => !!activeRun && activeRunStates.has(activeRun.status);
let view = location.pathname === '/records' ? 'records' : 'chat';
const RECORD_PAGE_SIZE = 50;
let recordLimit = RECORD_PAGE_SIZE;
function resizeComposer() {
    const input = $('inputBox');
    // Native sizing avoids resetting height and forcing synchronous layout of
    // the entire conversation on every keystroke (especially long histories).
    if (globalThis.CSS?.supports('field-sizing','content')) {
        input.style.height=''; input.style.overflowY=''; return;
    }
    if (!input.getClientRects().length) return;
    input.style.height = 'auto';
    input.style.height = `${input.scrollHeight}px`;
    input.style.overflowY = input.scrollHeight > input.clientHeight ? 'auto' : 'hidden';
}
function setComposerText(text) {
    $('inputBox').value = text;
    resizeComposer();
}
$('inputBox').addEventListener('input', resizeComposer);
window.addEventListener('resize', resizeComposer);
function startedSessions() {
    return sessions.filter(session => {
        if (session.run) return true;
        if (typeof session.has_messages === 'boolean') return session.has_messages;
        // Older running servers do not expose message metadata yet.
        // Their untouched drafts have an automatically numbered title.
        return !/^新对话 \d+$/.test(session.title || '');
    });
}
function matchingRecords() {
    const query = $('recordSearch').value.trim().toLocaleLowerCase();
    return startedSessions().filter(session => (session.title || '未命名对话').toLocaleLowerCase().includes(query));
}
const statusLabels = {idle:'准备就绪', complete:'处理已结束', completed:'处理已结束', queued:'任务已提交，正在排队等待执行', running:'后台执行中 · 可切换页面', cancelling:'正在停止执行…', cancelled:'执行已停止，请核实已提交操作', failed:'执行出现错误，请检查回复与运行日志', interrupted:'上次执行已中断，请核实实际结果', limited:'已达到执行上限',context_limited:'上下文容量不足，请查看处理建议', incomplete:'上次流程尚未完成，请核对执行结果后继续', unavailable:'流程状态暂不可用', approval_required:'等待确认操作'};
async function api(url, options) {
    const response = await fetch(url, options);
    let data;
    try { data = await response.json(); }
    catch (_) {
        throw new Error(response.ok ? '服务返回的数据暂时无法读取，请稍后重试。' : '请求暂时未能完成，请查看运行日志。');
    }
    if (!response.ok) {
        const error = new Error(typeof data.detail === 'string' ? data.detail : data.detail?.message || `请求失败（${response.status}）`);
        error.detail = data.detail;
        error.status = response.status;
        throw error;
    }
    return data;
}
function notice(message) { $('notice').textContent = message; $('notice').hidden = false; }
const HIDDEN_STATUS_MESSAGES = new Set(['', statusLabels.idle, statusLabels.complete,
    statusLabels.running, statusLabels.queued, statusLabels.cancelling]);
const FEEDBACK_REASON_OPTIONS = [
    { key: 'wrong_tool', label: '工具选错/漏查' },
    { key: 'wrong_data', label: '数据/口径不对' },
    { key: 'incomplete', label: '信息不全/格式差' },
    { key: 'slow_or_error', label: '报错多/太慢' },
];
function status(message) {
    const text = message || '';
    const node = $('workflowStatus');
    node.textContent = text;
    node.hidden = HIDDEN_STATUS_MESSAGES.has(text);
}
function formatRelativeTime(epochMs) {
    if (!epochMs || Number.isNaN(epochMs)) return '';
    const diffSec = Math.max(0, Math.floor((Date.now() - epochMs) / 1000));
    if (diffSec < 60) return '刚刚';
    const diffMin = Math.floor(diffSec / 60);
    if (diffMin < 60) return `${diffMin}m ago`;
    const diffHour = Math.floor(diffMin / 60);
    if (diffHour < 24) return `${diffHour}h ago`;
    const diffDay = Math.floor(diffHour / 24);
    if (diffDay < 30) return `${diffDay}d ago`;
    return new Date(epochMs).toLocaleDateString('zh-CN');
}
function parseEpochMs(value) {
    if (!value) return null;
    if (typeof value === 'number') return value > 1e12 ? value : value * 1000;
    const parsed = Date.parse(String(value));
    return Number.isNaN(parsed) ? null : parsed;
}
function makeActionSvg(paths) {
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('aria-hidden', 'true');
    svg.classList.add('msg-action-icon');
    for (const d of paths) {
        const path = document.createElementNS('http://www.w3.org/2000/svg', 'path');
        path.setAttribute('d', d);
        svg.append(path);
    }
    return svg;
}
const ICON_COPY = ['M9 9h10v10H9z', 'M5 15H4a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1h10a1 1 0 0 1 1 1v1'];
const ICON_CHECK = ['M5 13l4 4L19 7'];
const ICON_RETRY = ['M3 12a9 9 0 1 0 3-6.7L3 8', 'M3 3v5h5'];
const ICON_THUMB_UP = ['M7 10v11', 'M15 5.88 14 10h5.83a2 2 0 0 1 1.92 2.56l-2.33 8A2 2 0 0 1 17.5 22H4a2 2 0 0 1-2-2v-8a2 2 0 0 1 2-2h2.76a2 2 0 0 0 1.79-1.11L12 2a3.13 3.13 0 0 1 3 3.88Z'];
const ICON_THUMB_DOWN = ['M17 14V3', 'M9 18.12 10 14H4.17a2 2 0 0 1-1.92-2.56l2.33-8A2 2 0 0 1 6.5 2H20a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2h-2.76a2 2 0 0 0-1.79 1.11L12 22a3.13 3.13 0 0 1-3-3.88Z'];

function attachAgentFooter(wrapper, meta = {}) {
    if (!wrapper) return;
    wrapper.querySelector('.msg-footer')?.remove();
    const footer = document.createElement('div');
    footer.className = 'msg-footer';

    const bar = document.createElement('div');
    bar.className = 'msg-actions';

    const state = {
        messageIndex: typeof meta.messageIndex === 'number' ? meta.messageIndex : -1,
        rating: meta.feedback?.rating || null,
        reasonTags: new Set(meta.feedback?.reason_tags || []),
        comment: meta.feedback?.comment || '',
        question: meta.question || '',
        text: meta.text || '',
        timestampMs: parseEpochMs(meta.timestamp || meta.feedback?.updated_at),
    };

    const copyBtn = document.createElement('button');
    copyBtn.type = 'button';
    copyBtn.className = 'msg-action-btn';
    copyBtn.title = '复制回答';
    copyBtn.setAttribute('aria-label', '复制回答');
    copyBtn.append(makeActionSvg(ICON_COPY));
    let copyTimer = null;
    copyBtn.onclick = async () => {
        const textToCopy = state.text || wrapper.querySelector('.agent-bubble')?.innerText || '';
        try {
            if (navigator.clipboard?.writeText) await navigator.clipboard.writeText(textToCopy);
            else {
                const ta = document.createElement('textarea');
                ta.value = textToCopy; document.body.append(ta); ta.select();
                document.execCommand('copy'); ta.remove();
            }
            copyBtn.replaceChildren(makeActionSvg(ICON_CHECK));
            copyBtn.classList.add('is-copied');
            clearTimeout(copyTimer);
            copyTimer = setTimeout(() => {
                copyBtn.replaceChildren(makeActionSvg(ICON_COPY));
                copyBtn.classList.remove('is-copied');
            }, 1500);
        } catch (_) { notice('复制失败，请手动选中复制。'); }
    };

    const retryBtn = document.createElement('button');
    retryBtn.type = 'button';
    retryBtn.className = 'msg-action-btn';
    retryBtn.title = '重新生成';
    retryBtn.setAttribute('aria-label', '重新生成');
    retryBtn.append(makeActionSvg(ICON_RETRY));
    retryBtn.hidden = !state.question;
    retryBtn.onclick = () => {
        if (!busy && state.question) send(state.question);
    };

    const goodBtn = document.createElement('button');
    goodBtn.type = 'button';
    goodBtn.className = 'msg-action-btn';
    goodBtn.title = 'Good response（回答满意）';
    goodBtn.setAttribute('aria-label', 'Good response');
    goodBtn.append(makeActionSvg(ICON_THUMB_UP));

    const badBtn = document.createElement('button');
    badBtn.type = 'button';
    badBtn.className = 'msg-action-btn';
    badBtn.title = 'Bad response（回答不好）';
    badBtn.setAttribute('aria-label', 'Bad response');
    badBtn.append(makeActionSvg(ICON_THUMB_DOWN));

    const feedbackHint = document.createElement('span');
    feedbackHint.className = 'msg-feedback-hint';

    const timeEl = document.createElement('span');
    timeEl.className = 'msg-time';
    if (state.timestampMs) {
        timeEl.dataset.epochMs = String(state.timestampMs);
        timeEl.textContent = formatRelativeTime(state.timestampMs);
        timeEl.title = new Date(state.timestampMs).toLocaleString('zh-CN', { hour12: false });
    }

    const panel = document.createElement('div');
    panel.className = 'feedback-panel';
    panel.hidden = true;

    const panelHead = document.createElement('div');
    panelHead.className = 'feedback-panel-title';
    panelHead.textContent = '哪里不够准确？（可选，帮助持续优化）';

    const chipsWrap = document.createElement('div');
    chipsWrap.className = 'feedback-chips';
    const chipButtons = new Map();
    for (const opt of FEEDBACK_REASON_OPTIONS) {
        const chip = document.createElement('button');
        chip.type = 'button';
        chip.className = 'feedback-chip';
        chip.textContent = opt.label;
        chip.onclick = () => {
            if (state.reasonTags.has(opt.key)) state.reasonTags.delete(opt.key);
            else state.reasonTags.add(opt.key);
            syncUI();
        };
        chipButtons.set(opt.key, chip);
        chipsWrap.append(chip);
    }

    const inputRow = document.createElement('div');
    inputRow.className = 'feedback-input-row';
    const commentInput = document.createElement('input');
    commentInput.type = 'text';
    commentInput.className = 'feedback-input';
    commentInput.maxLength = 500;
    commentInput.placeholder = '补充具体问题或期望的回答方式（可选）…';
    commentInput.value = state.comment;

    const submitBtn = document.createElement('button');
    submitBtn.type = 'button';
    submitBtn.className = 'feedback-btn primary';
    submitBtn.textContent = '提交说明';

    const retryWithFeedbackBtn = document.createElement('button');
    retryWithFeedbackBtn.type = 'button';
    retryWithFeedbackBtn.className = 'feedback-btn';
    retryWithFeedbackBtn.textContent = '按此反馈重试';
    retryWithFeedbackBtn.hidden = !state.question;

    const closeBtn = document.createElement('button');
    closeBtn.type = 'button';
    closeBtn.className = 'feedback-btn subtle';
    closeBtn.textContent = '收起';
    closeBtn.onclick = () => { panel.hidden = true; };

    inputRow.append(commentInput, submitBtn, retryWithFeedbackBtn, closeBtn);
    panel.append(panelHead, chipsWrap, inputRow);

    function syncUI() {
        goodBtn.classList.toggle('is-active-good', state.rating === 'good');
        goodBtn.setAttribute('aria-pressed', String(state.rating === 'good'));
        badBtn.classList.toggle('is-active-bad', state.rating === 'bad');
        badBtn.setAttribute('aria-pressed', String(state.rating === 'bad'));
        for (const [key, btn] of chipButtons.entries()) {
            btn.classList.toggle('is-selected', state.reasonTags.has(key));
        }
    }

    async function persist(rating, { showHint = '' } = {}) {
        if (!sessionId || !username) return false;
        try {
            const resp = await api('/api/chat/feedback', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    username,
                    session_id: sessionId,
                    message_index: state.messageIndex,
                    rating,
                    reason_tags: rating === 'bad' ? [...state.reasonTags] : [],
                    comment: rating === 'bad' ? commentInput.value.trim() : '',
                    question: state.question,
                    answer: state.text,
                }),
            });
            state.rating = resp.rating;
            state.messageIndex = resp.message_index;
            state.comment = resp.comment || '';
            if (showHint) {
                feedbackHint.textContent = showHint;
                setTimeout(() => { if (feedbackHint.textContent === showHint) feedbackHint.textContent = ''; }, 2400);
            }
            syncUI();
            return true;
        } catch (err) {
            notice(`反馈保存失败：${err.message}`);
            return false;
        }
    }

    async function removeRating() {
        if (!sessionId || !username || state.messageIndex < 0) {
            state.rating = null;
            panel.hidden = true;
            syncUI();
            return;
        }
        try {
            await api(`/api/chat/feedback?username=${encodeURIComponent(username)}&session_id=${encodeURIComponent(sessionId)}&message_index=${state.messageIndex}`, {
                method: 'DELETE',
            });
            state.rating = null;
            state.reasonTags.clear();
            state.comment = '';
            commentInput.value = '';
            panel.hidden = true;
            feedbackHint.textContent = '';
            syncUI();
        } catch (err) {
            notice(`取消反馈失败：${err.message}`);
        }
    }

    goodBtn.onclick = async () => {
        if (state.rating === 'good') {
            await removeRating();
            return;
        }
        panel.hidden = true;
        await persist('good', { showHint: '已记录好评' });
    };

    badBtn.onclick = async () => {
        if (state.rating === 'bad') {
            if (panel.hidden) {
                panel.hidden = false;
                commentInput.focus();
            } else {
                await removeRating();
            }
            return;
        }
        panel.hidden = false;
        await persist('bad');
        commentInput.focus();
    };

    submitBtn.onclick = async () => {
        const ok = await persist('bad', { showHint: '已提交反馈' });
        if (ok) panel.hidden = true;
    };

    retryWithFeedbackBtn.onclick = async () => {
        if (busy || !state.question) return;
        await persist('bad', { showHint: '已提交并重试' });
        panel.hidden = true;
        const tagLabels = FEEDBACK_REASON_OPTIONS.filter(o => state.reasonTags.has(o.key)).map(o => o.label);
        const note = commentInput.value.trim();
        const extra = [tagLabels.length ? `问题类型：${tagLabels.join('、')}` : '', note].filter(Boolean).join('；');
        const prompt = extra
            ? `请重新回答上一个问题「${state.question}」，注意修正以下问题：${extra}`
            : state.question;
        send(prompt);
    };

    commentInput.addEventListener('keydown', event => {
        if (event.key === 'Enter' && !event.isComposing) {
            event.preventDefault();
            submitBtn.click();
        }
    });

    bar.append(copyBtn, retryBtn, goodBtn, badBtn, timeEl, feedbackHint);
    footer.append(bar, panel);
    wrapper.append(footer);
    syncUI();
}
setInterval(() => {
    document.querySelectorAll('.msg-time[data-epoch-ms]').forEach(el => {
        const ms = Number(el.dataset.epochMs);
        if (ms) el.textContent = formatRelativeTime(ms);
    });
}, 60000);
// Annotate explicit business fields only. Never infer a status from narrative or an ID.
function answerColumn(label) {
    const heading = label.trim().replace(/\s*[▲▼]$/, '');
    if (/(?:状态|执行结果|处理结果|^status)$/i.test(heading)) return 'status';
    if (/(?:数量|总数|次数|条数|件数|容器数|工单数|良率|占比|百分比|金额|工时|^(?:qty|count|quantity|total))([（(][^()（）]*[）)])?$/i.test(heading)) return 'number';
    return '';
}
function answerStatus(value) {
    if (/^(正常|成功|已完成|执行成功|通过|已通过|已验证|未冻结|ok|success)$/i.test(value)) return 'good';
    if (/^(异常|失败|执行失败|已拒绝|错误|未通过|error|failed)$/i.test(value)) return 'bad';
    if (/^(冻结|已冻结|挂起|已挂起|待确认|等待确认|结果未知|未知|部分完成|部分成功|待核实|unknown|partial)$/i.test(value)) return 'attention';
    return '';
}
function decorateAnswerTable(table) {
    const headers = Array.from(table.tHead?.rows[0]?.cells || []);
    const rows = Array.from(table.tBodies[0]?.rows || []);
    if (!rows.length || !headers.length || rows.some(row => row.cells.length !== headers.length)) return;
    headers.forEach((header, index) => {
        const kind = answerColumn(header.textContent);
        if (!kind) return;
        if (kind === 'number') header.classList.add('answer-number');
        for (const row of rows) {
            const cell = row.cells[index];
            if (kind === 'number') {
                cell.classList.add('answer-number');
                continue;
            }
            const tone = answerStatus(cell.textContent.trim());
            if (!tone || cell.querySelector('a, button, .answer-state')) continue;
            const label = document.createElement('span');
            label.className = 'answer-state state-' + tone;
            label.append(...cell.childNodes);
            cell.append(label);
        }
    });
}
function addExcelExport(wrap, table) {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'chat-table-btn chat-table-export answer-export';
    button.textContent = '导出 Excel';
    button.title = '导出本表中已展示的所有行';
    button.addEventListener('click', async () => {
        button.disabled = true;
        try {
            const rows = Array.from(table.rows, row => Array.from(row.cells, cell => cell.innerText.trim()));
            const response = await fetch('/api/chat/answer-table/export', {
                method: 'POST', headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({username, session_id: sessionId, rows, question: globalThis.ChatTables.questionFor(table)})
            });
            await globalThis.ChatTables.downloadFile(response, '问答结果.xlsx');
        } catch (error) {
            notice('Excel 导出失败，请检查当前会话和表格大小。' + error.message);
        } finally {
            button.disabled = false;
        }
    });
    wrap.before(button);
}

function enhanceTables(container) {
    for (const table of container.querySelectorAll('table')) {
        if (!table.parentElement?.classList.contains('table-scroll')) {
            const wrap = document.createElement('div');
            wrap.className = 'table-scroll';
            table.parentNode.insertBefore(wrap, table);
            wrap.append(table);
            addExcelExport(wrap, table);
        }
        decorateAnswerTable(table);
        const rows = [...table.rows];
        if (!rows.length) continue;
        const colCount = Math.max(...rows.map(r => r.cells.length));
        const maxLens = Array(colCount).fill(0);
        const headLens = Array(colCount).fill(0);
        for (let r = 0; r < rows.length; r++) {
            const cells = rows[r].cells;
            for (let c = 0; c < cells.length; c++) {
                const len = (cells[c].textContent || '').trim().length;
                if (r === 0 && cells[c].tagName === 'TH') headLens[c] = len;
                if (len > maxLens[c]) maxLens[c] = len;
            }
        }
        for (let c = 0; c < colCount; c++) {
            const cls = maxLens[c] <= 14 ? 'col-nowrap' : maxLens[c] <= 32 ? 'col-medium' : 'col-wide';
            for (const row of rows) {
                const cell = row.cells[c];
                if (!cell) continue;
                cell.classList.add(cls);
                if (cell.tagName === 'TH' && headLens[c] > 16) cell.classList.add('th-wrap');
            }
        }
    }
}
function renderMarkdown(element, text) {
    if (window.marked && window.DOMPurify) {
        const positions = window.matchMedia('(min-width: 1024px)').matches
            ? Array.from(element.querySelectorAll('.table-scroll'), el => [el.scrollLeft, el.scrollTop]) : [];
        element.innerHTML = DOMPurify.sanitize(marked.parse(text));
        enhanceTables(element);
        const lead = element.firstElementChild;
        if (lead?.tagName === 'P' && lead.textContent.trim().length <= 100 && !lead.querySelector('br, img')) {
            lead.classList.add('answer-lead');
        }
        if (positions.length) element.querySelectorAll('.table-scroll').forEach((el, i) => {
            if (positions[i]) [el.scrollLeft, el.scrollTop] = positions[i];
        });
    } else element.textContent = text;
}
function setBusy(value) {
    loading = value; busy = value || runIsActive();
    renderConfirmationMode();
    if (value) $('confirmationMenu').hidePopover();
    for (const id of ['inputBox','sendBtn','uploadBtn','newChatTopBtn','removeAttachmentBtn','approveBtn','rejectBtn']) $(id).disabled = value || !initialized;
    for (const id of ['inputBox','sendBtn','uploadBtn','removeAttachmentBtn','approveBtn','rejectBtn']) $(id).disabled = busy || !initialized;
    $('sendBtn').hidden = runIsActive();
    $('stopBtn').hidden = !runIsActive();
    $('stopBtn').disabled = loading || activeRun?.status === 'cancelling';
    $('msgs').setAttribute('aria-busy', String(runIsActive()));
    document.querySelectorAll('.session-item,.record-card').forEach(el => el.disabled = value);
}
function rememberSession() {
    if (!sessionId) return;
    try { sessionStorage.setItem(`modeling.session.${username}`, sessionId); } catch (_) { /* URL remains the fallback. */ }
    const url = new URL(location.href);
    url.searchParams.set('session_id', sessionId);
    history.replaceState({}, '', url.pathname + url.search);
}
function storedSession() {
    try { return sessionStorage.getItem(`modeling.session.${username}`); } catch (_) { return null; }
}
function closeNavigation() { document.body.classList.remove('sidebar-open'); $('menuToggle').setAttribute('aria-expanded','false'); }
function setView(next, update = true) {
    view = next;
    $('chatColumn').hidden = view !== 'chat'; $('recordsView').hidden = view !== 'records';
    if (view === 'chat') resizeComposer();
    $('chatNav').classList.toggle('active', view === 'chat'); $('recordsNav').classList.toggle('active', view === 'records');
    $('pageTitle').textContent = view === 'chat' ? '制造助手' : '操作记录';
    if (update) {
        const url = (view === 'chat' ? '/' : '/records') + (sessionId ? `?session_id=${encodeURIComponent(sessionId)}` : '');
        if (url !== location.pathname + location.search) history.pushState({}, '', url);
    }
    closeNavigation();
}
function updateSessionDivider() {
    document.querySelector('.recent-heading')?.classList.toggle('is-scrolled', $('sessionListUI').scrollTop > 0);
}
$('sessionListUI').addEventListener('scroll', updateSessionDivider, {passive: true});
function renderSessions() {
    $('sessionListUI').replaceChildren(); $('recordList').replaceChildren();
    const matches = matchingRecords();
    const visibleIds = new Set(matches.slice(0, recordLimit).map(session => session.id));
    let lastDay = null;
    const started = startedSessions();
    document.querySelector('.recent-heading').hidden = !started.length;
    for (const [index, session] of started.entries()) {
        const targets = [];
        if (index < 30) targets.push('sessionListUI');
        if (visibleIds.has(session.id)) targets.push('recordList');
        for (const target of targets) {
            const button = document.createElement('button');
            button.className = target === 'recordList' ? 'record-card' : 'session-item' + (session.id === sessionId ? ' active' : '');
            const title = document.createElement('span'); title.className = 'session-title'; title.textContent = session.title || '未命名对话'; button.append(title);
            const label = {queued:'排队中',running:'执行中',cancelling:'停止中',approval_required:'待确认',interrupted:'需核实',incomplete:'需核实',limited:'达到上限',context_limited:'上下文已满',failed:'出错'}[session.run?.status];
            if (label) { const badge = document.createElement('span'); badge.className = 'run-badge ' + session.run.status; badge.textContent = label; button.append(badge); }
            button.disabled = loading || !initialized;
            if (target === 'recordList') {
                const date = new Date(Number(session.updated_at) * 1000);
                const valid = Number(session.updated_at) > 0 && !Number.isNaN(date.getTime());
                const day = valid ? date.toLocaleDateString('zh-CN', {year:'numeric', month:'long', day:'numeric'}) : '时间未知';
                if (day !== lastDay) {
                    const heading = document.createElement('h3');
                    heading.className = 'record-date'; heading.textContent = day;
                    $('recordList').append(heading); lastDay = day;
                }
                const time = document.createElement('time');
                time.className = 'record-time';
                time.textContent = valid ? '最近更新 ' + date.toLocaleTimeString('zh-CN', {hour:'2-digit', minute:'2-digit', hour12:false}) : '暂无时间信息';
                if (valid) time.dateTime = date.toISOString();
                button.prepend(time);
            }
            button.onclick = () => selectSession(session.id);
            $(target).append(button);
        }
    }
    if (!started.length) { $('recordList').textContent = '开始一次对话，记录将显示在这里。'; }
    else if (!matches.length) $('recordList').textContent = '没有找到匹配的记录';
    $('recordLoadStatus').textContent = matches.length ? `已显示 ${Math.min(recordLimit, matches.length)} / ${matches.length} 条` + (recordLimit < matches.length ? '，向下滚动加载更多' : '，已显示全部') : '';
    updateSessionDivider();
}
document.addEventListener('input', event => {
    if (event.target.id !== 'recordSearch') return;
    recordLimit = RECORD_PAGE_SIZE;
    $('recordsView').scrollTop = 0;
    renderSessions();
});
$('recordsView').addEventListener('scroll', () => {
    const panel = $('recordsView');
    if (panel.scrollHeight - panel.scrollTop - panel.clientHeight > 160 || recordLimit >= matchingRecords().length) return;
    recordLimit += RECORD_PAGE_SIZE;
    renderSessions();
}, {passive:true});
async function refreshSessions() {
    const data = await api(`/sessions/${encodeURIComponent(username)}`);
    const nextSessions = (data.sessions || []).slice().reverse();
    const changed = JSON.stringify(sessions) !== JSON.stringify(nextSessions);
    sessions = nextSessions;
    const previousSession = sessionId;
    if (!sessionId) {
        const candidates = [new URLSearchParams(location.search).get('session_id'), storedSession(), data.active_session, sessions[0]?.id];
        sessionId = candidates.find(id => sessions.some(s => s.id === id)) || null;
    }
    if (changed || previousSession !== sessionId) {
        rememberSession();
        renderSessions();
        renderConfirmationMode();
    }
}
function appendMessage(role, text) {
    $('msgs').querySelector('.welcome')?.remove();
    const wrapper = document.createElement('div'); wrapper.className = `msg-wrapper ${role}-wrapper`;
    const bubble = document.createElement('div'); bubble.className = `bubble ${role}-bubble`;
    if (role === 'agent') renderMarkdown(bubble, text); else bubble.textContent = text;
    wrapper.append(bubble); $('msgs').append(wrapper); scrollBottom(); return bubble;
}
let scrollFrame = null;
function scrollBottom() {
    if (scrollFrame !== null) return;
    scrollFrame = requestAnimationFrame(() => {
        scrollFrame = null;
        $('msgs').scrollTop = $('msgs').scrollHeight;
    });
}
function createWorkSummary(label) {
    const details = document.createElement('details'); details.className = 'work-summary';
    const summary = document.createElement('summary');
    const timer = document.createElement('span'); timer.className = 'work-timer';
    timer.textContent = label;
    const preview = document.createElement('span'); preview.className = 'work-preview';
    summary.append(timer, preview);
    const steps = document.createElement('div'); steps.className = 'work-steps';
    steps.textContent = '正在处理请求…';
    details.append(summary, steps); $('msgs').append(details);
    return {summary, timer, preview, steps, details, count: 0};
}
function showWorkPreview(work, text) {
    if (work.preview.textContent === text) return;
    const line = document.createElement('span');
    line.textContent = text;
    work.preview.replaceChildren();
    work.preview.append(line);
    work.preview.title = text;
}
function appendToolStep(work, data) {
    if (work.steps.textContent === '正在处理请求…') work.steps.textContent = '';
    const name = data.func?.trim();
    const label = data.label && name && !data.label.includes(name)
        ? `${data.label}（${name}）` : data.label || name || '调用工具';
    const text = `第 ${++work.count} 步 · ${label}`;
    const step = document.createElement('div');
    step.className = 'work-tool';
    step.textContent = text;
    if (data.label && data.func) step.title = data.func;
    work.steps.append(step);
    showWorkPreview(work, text);
}
function appendWorkDetail(work, text, label = '处理过程') {
    if (!text) return;
    if (work.steps.textContent === '正在处理请求…') work.steps.textContent = '';
    const entry = document.createElement('div'); entry.className = 'work-detail';
    const heading = document.createElement('strong'); heading.textContent = label;
    const body = document.createElement('pre'); body.textContent = String(text).slice(0, 4000);
    entry.append(heading, body); work.steps.append(entry);
    if (label === '处理过程') showWorkPreview(work, String(text).replace(/\s+/g, ' ').trim().slice(0, 200));
}
function appendTaskError(message, detail) {
    const bubble = appendMessage('agent', message || '本次任务未能完成。');
    bubble.className += ' answer-error';
    if (detail) {
        const details = document.createElement('details'); details.className = 'diagnostic-details';
        const summary = document.createElement('summary'); summary.textContent = '查看技术详情';
        const body = document.createElement('pre'); body.textContent = String(detail).slice(0, 4000);
        details.append(summary, body); bubble.append(details);
    }
}
async function refreshWorkflow() {
    if (!sessionId) return;
    const target = sessionId, token = viewVersion;
    const data = await api(`/workflow/${encodeURIComponent(username)}/${encodeURIComponent(sessionId)}`);
    if (sessionId !== target || token !== viewVersion) return;
    pendingApproval = !runIsActive() && data.status === 'approval_required';
    $('approvalCard').hidden = !pendingApproval;
    const isImport = pendingApproval && data.approval?.import_review === true;
    $('approvalCard').classList.toggle('import-review', isImport);
    $('approvalCard').querySelector('strong').textContent = isImport ? '导入前确认 · 尚未写入 MES' : '操作等待确认';
    $('approveBtn').textContent = isImport ? '确认本次导入' : '确认执行';
    $('approveBtn').hidden = $('rejectBtn').hidden = !operationConfirmationEnabled && !isImport;
    $('approvalText').scrollTop = 0;
    $('approvalText').textContent = data.approval?.message || '';
    const details = $('approvalDetails');
    details.hidden = !data.approval?.execution_details;
    details.open = false;
    $('approvalDetailsText').textContent = data.approval?.execution_details || '';
    status(statusLabels[activeRun?.status] || statusLabels[data.status] || '准备就绪');
}
function detachRunView() {
    ++viewVersion;
    globalThis.ChatCharts?.reset(username,sessionId);
    globalThis.ChatTables?.reset(username,sessionId);
    controller?.abort(); controller = null; clearInterval(runClock); runClock = null; activeRun = null;
    pendingApproval = false; $('approvalCard').hidden = true;
}
async function loadHistory() {
    detachRunView();
    const target = sessionId, token = viewVersion;
    setBusy(true);
    const data = await api(`/history/${encodeURIComponent(username)}?session_id=${encodeURIComponent(target)}&presentation=true`);
    if (token !== viewVersion || target !== sessionId) return;
    $('msgs').replaceChildren();
    let historyWork = null;
    const allMessages = data.messages || [];
    const messages = data.run ? allMessages.slice(0, data.run.history_start) : allMessages;
    const chartCalls = new Map((data.charts || []).map(chart => [chart.tool_call_id,chart]));
    const tableCalls = new Map((data.tables || []).map(table => [table.tool_call_id,table]));
    const feedbackMap = data.feedback || {};
    let pendingTables = [];
    let lastUserQuestion = '';
    const sessionUpdatedMs = parseEpochMs(sessions.find(s => s.id === target)?.updated_at);
    let batchCount=0;
    for (let i = 0; i < messages.length; i++) {
        const message = messages[i];
        const msgIndex = typeof message.index === 'number' ? message.index : i;
        if (++batchCount % 8 === 0 && messages.length > 40) {
            await new Promise(resolve => requestAnimationFrame(resolve));
            if (token !== viewVersion || target !== sessionId) return;
        }
        if (message.role === 'user') {
            if (pendingTables.length) {
                globalThis.ChatTables?.appendBatch(pendingTables);
                pendingTables = [];
            }
            lastUserQuestion = message.content || '';
            appendMessage('user', lastUserQuestion);
            historyWork = null;
        } else if (message.role === 'assistant' && (message.content || message.tool_calls?.length)) {
            if (message.tool_calls?.length) {
                historyWork ||= createWorkSummary('查看处理详情');
                appendWorkDetail(historyWork, message.content);
                for (const call of message.tool_calls) {
                    if (call.function?.name) appendToolStep(historyWork, {func: call.function.name, label: call.label});
                }
            } else {
                const bubble = appendMessage('agent', message.content);
                const wrapper = bubble.parentElement;
                globalThis.ChatTables?.appendBatch(pendingTables, wrapper);
                pendingTables = [];
                const fb = feedbackMap[String(msgIndex)] || null;
                attachAgentFooter(wrapper, {
                    text: message.content,
                    messageIndex: msgIndex,
                    question: lastUserQuestion,
                    feedback: fb,
                    timestamp: fb?.updated_at || (i === messages.length - 1 ? sessionUpdatedMs : null),
                });
            }
        } else if (message.role === 'tool') {
            if (chartCalls.has(message.tool_call_id)) globalThis.ChatCharts?.append(chartCalls.get(message.tool_call_id));
            if (tableCalls.has(message.tool_call_id)) pendingTables.push(tableCalls.get(message.tool_call_id));
        }
    }
    if (pendingTables.length) {
        globalThis.ChatTables?.appendBatch(pendingTables);
    }
    if (data.run) {
        let runAnswerIndex = -1, runFeedback = null;
        for (let i = allMessages.length - 1; i >= (data.run.history_start || 0); i--) {
            const m = allMessages[i];
            if (m?.role === 'assistant' && !m.tool_calls?.length && m.content) {
                runAnswerIndex = typeof m.index === 'number' ? m.index : i;
                runFeedback = feedbackMap[String(runAnswerIndex)] || null;
                break;
            }
        }
        const key = `modeling.pending.${username}.${target}`;
        try {
            if (JSON.parse(sessionStorage.getItem(key))?.request_id === data.run.request_id) {
                sessionStorage.removeItem(key); setComposerText(''); clearAttachment(); $('notice').hidden = true;
            }
        } catch (_) { /* storage is optional */ }
        attachRun(data.run, token, { messageIndex: runAnswerIndex, feedback: runFeedback });
    }
    else {
        if (!$('msgs').children.length) $('msgs').append($('welcomeTemplate').content.cloneNode(true));
        await refreshWorkflow();
    }
}
function clearAttachment() { attachment = null; $('attachmentArea').hidden = true; }
async function selectSession(id) {
    if (loading) return;
    setBusy(true); sessionId = id; rememberSession(); clearAttachment(); setComposerText(''); setView('chat'); renderSessions();
    try { await loadHistory(); } catch (error) { notice(error.message); } finally { setBusy(false); }
}
async function newSession() {
    const data = await api(`/sessions/${encodeURIComponent(username)}/new`, {method:'POST'});
    sessionId = data.session_id;
    rememberSession();
}
function attachRun(run, token, savedMeta = null) {
    clearInterval(runClock); runClock = null;
    activeRun = run;
    appendMessage('user', run.message);
    const work = createWorkSummary('后台执行中…');
    if (runIsActive()) showWorkPreview(work, run.status === 'queued' ? '等待执行' : '正在分析请求…');
    const startedAt = Number(run.started_at) || Date.now() / 1000;
    const updateSummary = () => {
        const end = Number(activeRun?.finished_at) || Date.now() / 1000;
        const seconds = Math.max(0, Math.floor(end - startedAt));
        const label = activeRun?.status === 'running' ? '后台执行中' : statusLabels[activeRun?.status] || '执行记录';
        work.timer.textContent = `${label} · ${seconds} 秒`;
    };
    updateSummary();
    if (runIsActive()) runClock = setInterval(() => {
        if (token === viewVersion && activeRun?.id === run.id) updateSummary();
    }, 1000);
    status(statusLabels[run.status]);
    setBusy(false);
    observeRun(run, token, work, updateSummary, savedMeta).catch(error => {
        if (token === viewVersion) { notice(error.message); setBusy(loading); }
    });
}
async function observeRun(run, token, work, updateSummary, savedMeta = null) {
    let cursor = 0, streamBubble = null, streamText = '';
    let beforeReconnect = null;
    let lastAgentWrapper = null, lastAgentText = '', pendingTables = [];
    function mountTablesAndFooter(wrapper, text) {
        if (!wrapper) return;
        globalThis.ChatTables?.appendBatch(pendingTables, wrapper);
        pendingTables = [];
        attachAgentFooter(wrapper, {
            text,
            messageIndex: typeof savedMeta?.messageIndex === 'number' ? savedMeta.messageIndex : -1,
            question: run.message || '',
            feedback: savedMeta?.feedback || null,
            timestamp: activeRun?.finished_at || run.finished_at || Date.now(),
        });
    }
    const current = () => token === viewVersion && sessionId === run.session_id;
    let renderTimer = null, dirty = false, renderedFirstChunk = false;
    function flushStream() {
        clearTimeout(renderTimer); renderTimer = null;
        if (!dirty || !streamBubble || !current()) return;
        const panel = $('msgs');
        const follow = panel.scrollHeight - panel.scrollTop - panel.clientHeight < 100;
        renderMarkdown(streamBubble, streamText);
        dirty = false;
        renderedFirstChunk = true;
        if (follow) scrollBottom();
    }
    function queueStreamRender() {
        dirty = true;
        if (!renderedFirstChunk) {
            flushStream();
            return;
        }
        // Coalesce token bursts and journal replay into one Markdown/layout pass.
        if (renderTimer === null) renderTimer = setTimeout(flushStream, 32);
    }
    function archiveActivity() {
        clearTimeout(renderTimer); renderTimer = null; dirty = false; renderedFirstChunk = false;
        if (streamBubble) {
            appendWorkDetail(work, streamText);
            streamBubble.parentElement.remove();
        }
        streamBubble = null; streamText = '';
    }
    function event(frame) {
        if (!current()) return;
        const lines = frame.split('\n');
        const raw = lines.filter(line => line.startsWith('data:')).map(line => line.slice(5).trimStart()).join('\n');
        if (!raw) return;
        const data = JSON.parse(raw);
        if (data.type === 'step') {
            archiveActivity(); // Also handles journals produced before audience metadata existed.
            appendToolStep(work, data);
        } else if (data.type === 'stream_start') {
            globalThis.ChatCharts?.streaming(true);
            flushStream();
            renderedFirstChunk = false;
            streamBubble = appendMessage('agent', ''); streamText = '';
        } else if (data.type === 'stream_chunk') {
            if (!streamBubble) { streamBubble = appendMessage('agent', ''); streamText = ''; }
            streamText += data.content || ''; queueStreamRender();
        } else if (data.type === 'stream_end') {
            if (data.audience === 'activity') archiveActivity();
            else {
                flushStream();
                if (streamBubble) {
                    lastAgentWrapper = streamBubble.parentElement;
                    lastAgentText = streamText;
                    mountTablesAndFooter(lastAgentWrapper, lastAgentText);
                }
                streamBubble = null;
            }
            globalThis.ChatCharts?.streaming(false);
        }
        else if (data.type === 'chart') globalThis.ChatCharts?.append(data.chart);
        else if (data.type === 'table') {
            if (lastAgentWrapper && !streamBubble) {
                const footer = lastAgentWrapper.querySelector('.msg-footer');
                globalThis.ChatTables?.append(data.table, lastAgentWrapper);
                if (footer) lastAgentWrapper.append(footer);
            } else {
                pendingTables.push(data.table);
            }
        }
        else if (data.type === 'tool_diagnostic') appendWorkDetail(work, data.details, `技术详情 · ${data.func || '工具调用'}`);
        else if (data.type === 'done' && data.reply) {
            const bubble = appendMessage('agent', data.reply);
            lastAgentWrapper = bubble.parentElement;
            lastAgentText = data.reply;
            mountTablesAndFooter(lastAgentWrapper, lastAgentText);
        }
        else if (data.type === 'error') { archiveActivity(); appendTaskError(data.message, data.details); }
        else if (data.type === 'run_state') {
            if (!activeRunStates.has(data.status)) flushStream();
            activeRun.status = data.status;
            if (!activeRunStates.has(data.status)) {
                globalThis.ChatCharts?.streaming(false);
                activeRun.finished_at ||= Date.now() / 1000;
                clearInterval(runClock); runClock = null;
                if (streamBubble) {
                    lastAgentWrapper = streamBubble.parentElement;
                    lastAgentText = streamText;
                    streamBubble = null;
                }
                if (lastAgentWrapper) mountTablesAndFooter(lastAgentWrapper, lastAgentText);
                else if (pendingTables.length) {
                    globalThis.ChatTables?.appendBatch(pendingTables);
                    pendingTables = [];
                }
            }
            if (data.message) appendMessage('agent', data.message);
            if (data.status === 'running' && !work.count) showWorkPreview(work, '正在分析请求…');
            if (data.status === 'cancelling') showWorkPreview(work, '正在停止执行…');
            status(statusLabels[data.status]); updateSummary(); setBusy(loading);
        }
        const id = lines.find(line => line.startsWith('id:'));
        if (id) cursor = Number(id.slice(3).trim());
    }
    while (current()) {
        controller = new AbortController();
        try {
            const response = await fetch(`/api/chat/runs/${encodeURIComponent(run.id)}/events?username=${encodeURIComponent(username)}&after=${cursor}`, {signal:controller.signal});
            if (!response.ok || !response.body) throw new Error(`进度连接失败（${response.status}）`);
            if (beforeReconnect !== null) {
                showWorkPreview(work, beforeReconnect);
                beforeReconnect = null;
            }
            const reader = response.body.getReader(), decoder = new TextDecoder();
            let buffer = '';
            while (current()) {
                const {done, value} = await reader.read();
                buffer += done ? decoder.decode() : decoder.decode(value, {stream:true});
                let boundary;
                while ((boundary = buffer.indexOf('\n\n')) >= 0) {
                    event(buffer.slice(0, boundary)); buffer = buffer.slice(boundary + 2);
                }
                if (done) break;
            }
            flushStream();
            if (!current()) return;
            const latest = await api(`/api/chat/runs/${encodeURIComponent(run.id)}?username=${encodeURIComponent(username)}`);
            if (!current()) return;
            activeRun = latest;
            if (!runIsActive()) {
                clearInterval(runClock); runClock = null;
                updateSummary();
                if (work.steps.textContent === '正在处理请求…') {
                    work.steps.textContent = '本次执行未记录工具调用。';
                    showWorkPreview(work, work.steps.textContent);
                }
                controller = null; setBusy(loading);
                await refreshSessions();
                if (current()) await refreshWorkflow();
                return;
            }
        } catch (error) {
            flushStream();
            if (!current() || error.name === 'AbortError') return;
            beforeReconnect ??= work.preview.textContent;
            showWorkPreview(work, '进度连接中断，正在重新连接…');
        }
        await new Promise(resolve => setTimeout(resolve, 1200));
    }
}
function requestIdentity(message, target) {
    const key = `modeling.pending.${username}.${target}`;
    let previous;
    try { previous = JSON.parse(sessionStorage.getItem(key)); } catch (_) { /* no saved request */ }
    const request_id = previous?.message === message ? previous.request_id : (crypto.randomUUID ? crypto.randomUUID() : `${Date.now()}-${Math.random()}`);
    try { sessionStorage.setItem(key, JSON.stringify({message, request_id})); } catch (_) { /* active run still prevents duplicate execution */ }
    return {key, request_id};
}
async function send(explicitText) {
    if (busy || !initialized) return;
    const text = explicitText ?? $('inputBox').value.trim();
    if (!text && !attachment) return;
    if (explicitText && attachment) { notice('请先移除附件，再确认或取消当前操作。'); return; }
    const file = attachment;
    const message = file ? `${text}\n\n(已附带上传文件 [${file.filename}]，本地路径: [${file.file_path}])` : text;
    detachRunView(); setBusy(true); setView('chat'); $('notice').hidden = true;
    let target, token;
    try {
        if (!sessionId) await newSession();
        target = sessionId; token = viewVersion;
        const identity = requestIdentity(message, target);
        const run = await api('/api/chat/runs', {method:'POST', headers:{'Content-Type':'application/json'},
            body:JSON.stringify({username, session_id:target, message, request_id:identity.request_id})});
        try { sessionStorage.removeItem(identity.key); } catch (_) { /* optional storage */ }
        if (sessionId === target && token === viewVersion) {
            setComposerText(''); clearAttachment(); $('notice').hidden = true;
            attachRun(run, token);
        }
        refreshSessions().catch(() => {});
    } catch (error) {
        // A lost POST response must not automatically submit the same action again.
        notice(`${error.message}。可重新进入此对话恢复后台进度，勿重复提交未核实的操作。`);
        if (target === sessionId && token === viewVersion) {
            try { await loadHistory(); } catch (_) { /* keep the original submission error */ }
        }
    } finally { setBusy(false); }
}
$('composerForm').onsubmit = event => { event.preventDefault(); send(); };
$('inputBox').onkeydown = event => { if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) { event.preventDefault(); send(); } };
$('stopBtn').onclick = async () => {
    if (!activeRun || !runIsActive()) return;
    const runId = activeRun.id, token = viewVersion;
    try {
        const run = await api(`/api/chat/runs/${encodeURIComponent(runId)}/cancel?username=${encodeURIComponent(username)}`, {method:'POST'});
        if (token === viewVersion) { activeRun = run; setBusy(false); status(statusLabels[run.status]); }
    } catch (error) { notice(error.message); }
};
$('approveBtn').onclick = () => send('确认执行'); $('rejectBtn').onclick = () => send('取消执行');
function renderConfirmationMode() {
    $('confirmationModeBtn').closest('.confirmation-control').hidden = !operationConfirmationEnabled;
    $('approveBtn').hidden = $('rejectBtn').hidden = !operationConfirmationEnabled &&
        !(pendingApproval && $('approvalCard').classList.contains('import-review'));
    const enabled = sessions.find(item => item.id === sessionId)?.auto_confirm === true;
    const label = enabled ? '自动确认' : '标准确认';
    $('confirmationModeLabel').textContent = label;
    $('confirmationModeBtn').classList.toggle('is-auto', enabled);
    $('confirmationModeBtn').disabled = loading || !initialized;
    $('confirmationModeBtn').setAttribute('aria-label', `操作确认方式：${label}`);
    for (const option of $('confirmationMenu').querySelectorAll('[data-confirmation]')) {
        option.setAttribute('aria-checked', String((option.dataset.confirmation === 'auto') === enabled));
    }
}
function positionConfirmationMenu() {
    const menu = $('confirmationMenu');
    if (!menu.matches(':popover-open')) return;
    const anchor = $('confirmationModeBtn').getBoundingClientRect();
    menu.style.left = `${Math.max(12, Math.min(anchor.left, window.innerWidth - menu.offsetWidth - 12))}px`;
    menu.style.top = `${Math.max(12, anchor.top - menu.offsetHeight - 8)}px`;
}
$('confirmationMenu').addEventListener('toggle', event => {
    const open = event.newState === 'open';
    $('confirmationModeBtn').setAttribute('aria-expanded', String(open));
    if (open) {
        positionConfirmationMenu();
        $('confirmationMenu').querySelector('[aria-checked="true"]').focus();
    }
});
window.addEventListener('resize', positionConfirmationMenu);
$('confirmationMenu').addEventListener('keydown', event => {
    const options = [...$('confirmationMenu').querySelectorAll('[data-confirmation]')];
    const index = options.indexOf(document.activeElement);
    if (['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) {
        event.preventDefault();
        options[event.key === 'Home' ? 0 : event.key === 'End' ? options.length - 1 :
            (index + (event.key === 'ArrowDown' ? 1 : -1) + options.length) % options.length].focus();
    }
    if (event.key === 'Escape') {
        event.preventDefault(); event.stopPropagation();
        $('confirmationMenu').hidePopover(); $('confirmationModeBtn').focus();
    }
});
$('confirmationMenu').onclick = async event => {
    const option = event.target.closest('[data-confirmation]');
    if (!option) return;
    const enabled = option.dataset.confirmation === 'auto', target = sessionId;
    if (!target || loading) return;
    $('confirmationMenu').hidePopover(); $('confirmationModeBtn').focus();
    if (enabled === (sessions.find(item => item.id === target)?.auto_confirm === true)) return;
    const resume = enabled && pendingApproval && !busy;
    setBusy(true);
    try {
        const result = await api(`/sessions/${encodeURIComponent(username)}/${encodeURIComponent(target)}/confirmation`, {
            method:'PUT', headers:{'Content-Type':'application/json'}, body:JSON.stringify({auto_confirm:enabled})
        });
        const session = sessions.find(item => item.id === target);
        if (session) session.auto_confirm = result.auto_confirm;
        $('notice').hidden = true;
    } catch (error) {
        notice(error.status === 404 && error.message === 'Not Found'
            ? '确认方式未保存：后台尚未加载此功能，请重启服务后刷新页面。'
            : error.message);
        return;
    }
    finally { setBusy(false); }
    if (resume && sessionId === target) await send('确认执行');
};
$('newChatTopBtn').onclick = async () => { if (loading) return; detachRunView(); setBusy(true); try { await newSession(); clearAttachment(); setComposerText(''); await refreshSessions(); await loadHistory(); setView('chat'); } catch(error) { notice(error.message); } finally { setBusy(false); } };
$('uploadBtn').onclick = () => $('fileInput').click();
$('removeAttachmentBtn').onclick = clearAttachment;
$('fileInput').onchange = async () => {
    const file = $('fileInput').files[0]; if (!file || busy) return;
    setBusy(true); status(`正在上传 ${file.name}…`);
    try { const body = new FormData(); body.append('file',file); const result = await api('/api/upload',{method:'POST',body}); if (!result.success) throw new Error(result.message || '上传失败'); attachment = result; $('attachmentName').textContent = result.filename; $('attachmentArea').hidden = false; status('附件已就绪，请补充操作要求'); }
    catch(error) { notice(error.message); status('附件上传失败'); }
    finally { $('fileInput').value=''; setBusy(false); }
};
for (const [id,next] of [['chatNav','chat'],['recordsNav','records']]) $(id).onclick = event => { event.preventDefault(); setView(next); };
window.onpopstate = async () => {
    if (loading) { rememberSession(); return; }
    setBusy(true);
    try {
        sessionId = new URLSearchParams(location.search).get('session_id');
        await refreshSessions(); clearAttachment(); setComposerText('');
        setView(location.pathname === '/records' ? 'records' : 'chat', false);
        await loadHistory();
    } catch (error) { notice(error.message); } finally { setBusy(false); }
};
$('guideToggle').onclick = () => { $('modelingGuide').hidden = !$('modelingGuide').hidden; $('guideToggle').setAttribute('aria-expanded',String(!$('modelingGuide').hidden)); };
$('menuToggle').onclick = () => { const open = document.body.classList.toggle('sidebar-open'); $('menuToggle').setAttribute('aria-expanded',String(open)); };
$('sidebarBackdrop').onclick = closeNavigation;
document.addEventListener('keydown',event => { if (event.key === 'Escape') closeNavigation(); });
$('msgs').onclick = event => {
    if (event.target.closest('[data-capabilities]') && !busy && initialized) {
        send('请简要介绍当前支持的系统能力，按日常业务场景说明。');
        return;
    }
    const card = event.target.closest('[data-prompt]');
    if (card && !busy) { setComposerText(card.dataset.prompt); $('inputBox').focus(); }
};
function renderAppVersion(config) {
    const badge = $('appVersion');
    if (!badge || !config?.app_version) return;
    const ver = config.app_version;
    badge.textContent = ver;
    const meta = [
        `版本 ${ver}`,
        config.app_commit ? `commit ${config.app_commit}` : '',
        config.app_committed_at ? `提交时间 ${config.app_committed_at}` : '',
        '点击复制',
    ].filter(Boolean).join(' · ');
    badge.title = meta;
    badge.setAttribute('aria-label', meta);
    badge.hidden = false;
    badge.onclick = async () => {
        try {
            await navigator.clipboard.writeText(ver);
            badge.textContent = '已复制';
            badge.classList.add('copied');
            setTimeout(() => { badge.textContent = ver; badge.classList.remove('copied'); }, 1200);
        } catch (_) { /* ignore clipboard errors in insecure origins */ }
    };
}
async function initialize() {
    setBusy(true); setView(view,false);
    try { const config = await api('/config'); username = config.username;
        renderAppVersion(config);
        operationConfirmationEnabled = config.operation_confirmation_enabled !== false;
        renderConfirmationMode();
        globalThis.ChatCharts?.configure(config.chat_charts); globalThis.ChatTables?.configure(config.chat_tables); $('username').textContent = username; $('connectionText').textContent = '服务已连接'; $('connection').classList.add('connected'); await refreshSessions(); if (!sessionId) { await newSession(); await refreshSessions(); } await loadHistory(); initialized = true; }
    catch(error) { $('connectionText').textContent = '连接失败'; $('connection').classList.add('error'); notice(`加载失败，请刷新重试：${error.message}`); }
    finally { setBusy(false); }
}
initialize().then(() => { if (initialDraft && !runIsActive()) { setComposerText(initialDraft); $('inputBox').focus(); } });

// Session badges keep updating even when another chat/records page is visible.
let refreshingSessions = false;
setInterval(async () => {
    if (!initialized || loading || refreshingSessions || document.hidden) return;
    refreshingSessions = true;
    try {
        await refreshSessions();
        const latest = sessions.find(item => item.id === sessionId)?.run;
        if (latest && latest.id !== activeRun?.id && !loading) await loadHistory();
    } catch (_) { /* reconnecting the progress stream handles transient outages */ }
    finally { refreshingSessions = false; }
}, 5000);
