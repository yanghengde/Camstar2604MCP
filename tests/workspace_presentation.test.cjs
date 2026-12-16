const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const source = fs.readFileSync(require('node:path').join(__dirname, '../static/workspace.js'), 'utf8');
function section(start, end) { return source.slice(source.indexOf(start), source.indexOf(end)); }
class Element {
    constructor(tag) { this.tagName = tag; this.children = []; this._text = ''; this.className = ''; this.open = false; }
    append(...items) { for (const item of items) { item.parentElement = this; this.children.push(item); } }
    replaceChildren() { this.children = []; this._text = ''; }
    get textContent() { return this._text + this.children.map(c => c.textContent).join(''); }
    set textContent(value) { this.children = []; this._text = value; }
    querySelector() { return null; }
    remove() { this.parentElement.children = this.parentElement.children.filter(c => c !== this); }
}
function setup() {
    const elements = {msgs: new Element('main'), notice: new Element('aside')};
    const context = vm.createContext({
        document: {createElement: tag => new Element(tag)}, $: id => elements[id],
        renderMarkdown: (element, text) => { element.textContent = text; }, scrollBottom() {},
        sessions: [], attachAgentFooter() {},
        status() {}, setBusy() {}, refreshSessions: async () => {}, refreshWorkflow: async () => {},
        detachRunView() {}, sessionId: 's', username: 'u', viewVersion: 0, loading: false,
        activeRun: {id: 'r', session_id: 's', status: 'running'}, activeRunStates: new Set(['queued','running','cancelling']),
        statusLabels: {completed: '任务已完成'}, runClock: null,
        AbortController, TextDecoder, setTimeout, clearTimeout, clearInterval, setInterval,
        runIsActive() { return context.activeRunStates.has(context.activeRun.status); }
    });
    vm.runInContext(section('function parseEpochMs(', 'function makeActionSvg('), context);
    vm.runInContext(section('function appendMessage(', 'let scrollFrame'), context);
    vm.runInContext(section('function createWorkSummary(', 'async function refreshWorkflow'), context);
    vm.runInContext(section('async function loadHistory(', 'function clearAttachment'), context);
    vm.runInContext(section('async function observeRun(', 'function requestIdentity'), context);
    vm.runInContext(section('function attachRun(', 'async function observeRun('), context);
    return {context, elements};
}

test('execution seconds tick while running and restore the saved finished duration', () => {
    const {context, elements} = setup();
    let now = 105000, tick;
    const cleared = [];
    context.Date = {now: () => now};
    context.setInterval = callback => { tick = callback; return 42; };
    context.clearInterval = id => cleared.push(id);
    context.observeRun = async () => {};
    context.attachRun({id:'r',session_id:'s',status:'running',started_at:100,message:'查询'}, 0);
    const work = elements.msgs.children.find(el => el.tagName === 'details');
    assert.match(work.children[0].textContent, /后台执行中 · 5 秒/);
    now = 108000; tick();
    assert.match(work.children[0].textContent, /后台执行中 · 8 秒/);
    context.attachRun({id:'finished',session_id:'s',status:'completed',started_at:100,finished_at:107,message:'查询'}, 0);
    const finished = elements.msgs.children.filter(el => el.tagName === 'details').at(-1);
    assert.equal(finished.children[0].textContent, '任务已完成 · 7 秒');
    assert.ok(cleared.includes(42));
    now = 500000;
    assert.equal(finished.children[0].textContent, '任务已完成 · 7 秒');
});
test('history puts tool-call narration in closed details and keeps the answer visible', async () => {
    const {context, elements} = setup();
    context.api = async () => ({messages: [
        {role: 'user', content: '查询IQC_DEMO_AQL'},
        {role: 'assistant', content: '按持久ID再尝试。', tool_calls: [{id: 'c'}]},
        {role: 'tool', content: 'private tool response'},
        {role: 'assistant', content: '', tool_calls: [
            {label: '查询分组工具名称', function: {name: 'load_tool_group'}},
            {label: 'other_tool', function: {name: 'other_tool'}}
        ]},
        {role: 'assistant', content: '已找到该表，明细暂时无法读取。'}
    ]});
    await context.loadHistory();
    const details = elements.msgs.children.find(c => c.tagName === 'details');
    assert.equal(details.open, false);
    assert.match(details.textContent, /按持久ID再尝试/);
    assert.match(details.textContent, /第 1 步 · 查询分组工具名称（load_tool_group）/);
    assert.doesNotMatch(details.textContent, /other_tool（other_tool）/);
    const answers = elements.msgs.children.filter(c => c.className === 'msg-wrapper agent-wrapper');
    assert.equal(answers.length, 1);
    assert.match(answers[0].textContent, /已找到该表/);
    assert.doesNotMatch(answers[0].textContent, /持久ID/);
});
test('error detail is collapsed and treated as plain text', () => {
    const {context, elements} = setup();
    context.appendTaskError('明细暂时无法读取。', '<img src=x onerror=alert(1)> HTTP 500');
    const bubble = elements.msgs.children[0].children[0];
    const details = bubble.children[0];
    assert.equal(details.open, false);
    assert.equal(details.children[1].tagName, 'pre');
    assert.match(details.children[1].textContent, /<img/);
});
for (const legacy of [false, true]) test(`journal replay preserves details and hides intermediate narration (legacy=${legacy})`, async () => {
    const {context, elements} = setup();
    const frames = [{type:'stream_start'}, {type:'stream_chunk',content:'换参数再查一次。'},
        ...(!legacy ? [{type:'stream_end',audience:'activity'}] : []),
        {type:'step',func:'get_quality_reference_details'},
        {type:'tool_diagnostic',func:'get_quality_reference_details',details:'明细ID重复、字段缺失或父级不一致。'},
        {type:'stream_start'}, {type:'stream_chunk',content:'已找到该表，明细暂时无法读取。'},
        {type:'stream_end',audience:'answer'}, {type:'run_state',status:'completed'}];
    let sent = false;
    context.fetch = async () => ({ok:true,body:{getReader: () => ({read: async () => {
        if (sent) return {done:true};
        sent=true; return {done:false,value:new TextEncoder().encode(frames.map((f,i) => `id: ${i+1}\ndata: ${JSON.stringify(f)}\n\n`).join(''))};
    }})}});
    context.api = async () => ({id:'r',session_id:'s',status:'completed'});
    const work = context.createWorkSummary('正在处理');
    await context.observeRun(context.activeRun, 0, work, () => {});
    const answers = elements.msgs.children.filter(c => c.className === 'msg-wrapper agent-wrapper');
    assert.equal(answers.length, 1);
    assert.match(answers[0].textContent, /已找到该表/);
    assert.doesNotMatch(answers[0].textContent, /换参数|明细ID/);
    assert.match(work.steps.textContent, /换参数/);
    assert.match(work.steps.textContent, /父级不一致/);
    assert.equal(work.details.open, false);
});

test('desktop table hints distinguish status, numbers, identifiers and uncertain text', () => {
    const ctx = vm.createContext({});
    vm.runInContext(section('function answerColumn(', 'function decorateAnswerTable('), ctx);
    assert.equal(ctx.answerColumn('生产数量（PCS）'), 'number');
    assert.equal(ctx.answerColumn('数量 ▼'), 'number');
    assert.equal(ctx.answerColumn('工单编号'), '');
    assert.equal(ctx.answerColumn('设备状态 ▲'), 'status');
    assert.equal(ctx.answerStatus('未冻结'), 'good');
    assert.equal(ctx.answerStatus('冻结'), 'attention');
    assert.equal(ctx.answerStatus('结果未知'), 'attention');
    assert.equal(ctx.answerStatus('执行失败'), 'bad');
    assert.equal(ctx.answerStatus('未确认是否成功'), '');
    assert.equal(ctx.answerStatus('OK-020'), '');
});

test('progress preview follows the latest step without erasing elapsed time or diagnostics', () => {
    const {context} = setup();
    const work = context.createWorkSummary('后台执行中 · 3 秒');
    context.appendToolStep(work, {func:'get_capabilities',label:'读取能力目录'});
    context.appendToolStep(work, {func:'run_camstar_read_template',label:'查询在制容器'});
    context.appendWorkDetail(work,'private error','技术详情');
    assert.equal(work.preview.textContent,'第 2 步 · 查询在制容器（run_camstar_read_template）');
    assert.equal(work.preview.children.length,1);
    assert.equal(work.timer.textContent,'后台执行中 · 3 秒');
    assert.match(work.steps.textContent,/读取能力目录.*查询在制容器.*private error/);
    assert.equal(work.details.open,false);
});

test('composer hides routine run states and keeps upload feedback', () => {
    const node = {};
    const ctx = vm.createContext({$: () => node});
    vm.runInContext(section('const statusLabels =', 'async function api('),ctx);
    vm.runInContext(section('const HIDDEN_STATUS_MESSAGES =', 'function formatRelativeTime('),ctx);
    for (const key of ['running','queued','cancelling','completed','idle']) {
        vm.runInContext(`status(statusLabels.${key})`,ctx);
        assert.equal(node.hidden,true);
    }
    ctx.status('附件已就绪，请补充操作要求');
    assert.equal(node.hidden,false);
});
