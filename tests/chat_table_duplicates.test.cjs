const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const src = fs.readFileSync(require.resolve('../static/chat-tables.js'), 'utf8');
const {mirrorsSnapshot, removeMirrors} = vm.runInNewContext(
    src.slice(src.indexOf('    function mirrorsSnapshot'), src.indexOf('    async function loadPage')) +
    '\n({mirrorsSnapshot, removeMirrors})', {URLSearchParams});
const row = values => ({cells: values.map(textContent => ({textContent}))});
const table = (values, labels = ['名称', '版本', '描述']) => ({
    tHead: {rows: [row(labels)]}, tBodies: [{rows: values.map(row)}],
});
const snapshot = {
    columns: ['Name','Revision','Description'].map((key,i) => ({key,label:['名称','版本','描述'][i]})),
    rows: [{Name:'WF', Revision:'1', Description:''}, {Name:'测试',Revision:'A',Description:'装配'}]
};

test('matches only rows already visible in the interactive result, regardless of row order', () => {
    assert.ok(mirrorsSnapshot(table([['测试','A','装配'], ['WF','1','—']]), snapshot));
    assert.ok(mirrorsSnapshot(table([['1','WF']], ['序号','路线名称']), snapshot));
    assert.ok(!mirrorsSnapshot(table([['规格','A','装配']]), snapshot));
    assert.ok(!mirrorsSnapshot(table([['WF','2','—']]), snapshot));
    assert.ok(!mirrorsSnapshot(table([['WF','1','额外分析']]), snapshot));
    assert.ok(!mirrorsSnapshot(table([['WF','低']], ['名称','风险']), snapshot));
    assert.ok(!mirrorsSnapshot(table([['WF'],['WF']], ['名称']), snapshot));
});

test('removes the duplicate export control together with its table and preserves unrelated results', async () => {
    const removed = [];
    const duplicate = table([['WF','1','—']]);
    const other = table([['规格','1','—']]);
    duplicate.parentElement = {
        previousElementSibling: {classList:{contains: x=>x==='answer-export'}, remove:()=>{removed.push('button'); duplicate.parentElement.previousElementSibling = null;}},
        remove:()=>removed.push('table')
    };
    const node = {isConnected:true, closest:()=>({querySelectorAll:()=>[duplicate,other]})};
    await removeMirrors({node,page:1}, snapshot, {aborted:false});
    assert.deepEqual(removed,['button','table']);
});

test('tab selection preserves independent panels; workbook export ignores paging and search', async () => {
    let request;
    const ctx = {
        owner:'demo', session:'s', questionFor:()=> '查询路线和规范',
        fetch: async (path, options) => { request = {path, body:JSON.parse(options.body)}; },
        downloadFile: async () => {}
    };
    vm.runInNewContext(src.slice(src.indexOf('    function selectTab'), src.indexOf('    function renderTabs')),ctx);
    const entries = ['route','spec'].map(id => ({
        id, node:{hidden:false}, tab:{setAttribute(k,v){this[k]=v;}},
        q:'sample', page:3
    }));
    const group = {entries};
    ctx.selectTab(group,entries[1]);
    assert.equal(entries[0].node.hidden,true);
    assert.equal(entries[1].tab['aria-selected'],'true');
    ctx.selectTab(group,entries[0]);
    assert.equal(entries[0].page,3);
    assert.equal(entries[1].q,'sample');
    await ctx.exportGroup(group,{}, {});
    assert.equal(request.path, '/api/chat/tables/workbook');
    assert.deepEqual(request.body.sheets,[{table_id:'route'},{table_id:'spec'}]);
    assert.equal(request.body.question,'查询路线和规范');
});
