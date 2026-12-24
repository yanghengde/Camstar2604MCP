/* Interactive paginated, searchable, sortable, exportable table cards for large read results. */
(function() {
    'use strict';
    let owner = '', session = '', generation = 0, enabled = true;
    const cards = new Map();
    const panel = () => document.getElementById('msgs');

    function el(tag, css, text) {
        const node = document.createElement(tag);
        if (css) node.className = css;
        if (text !== undefined) node.textContent = text;
        return node;
    }

    function partialCount(data) {
        return data.total_rows > data.stored_rows
            ? `已载入 ${data.stored_rows} / ${data.total_rows} 条`
            : `已载入 ${data.stored_rows} 条（未确认完整）`;
    }

    function questionFor(element) {
        const messages = panel();
        let item = element;
        while (item && item.parentElement !== messages) item = item.parentElement;
        for (let prev = item?.previousElementSibling; prev; prev = prev.previousElementSibling) {
            if (!prev.classList.contains('user-wrapper')) continue;
            const text = prev.querySelector('.user-bubble')?.textContent.trim().replace(/\s+/g, ' ') || '';
            const chars = Array.from(text);
            return chars.length > 160 ? chars.slice(0, 108).join('') + '…' + chars.slice(-48).join('') : text;
        }
        return '';
    }

    async function downloadFile(response, fallback) {
        if (!response.ok) throw new Error((await response.json()).detail || '导出失败');
        const name = response.headers.get('Content-Disposition')?.match(/filename\*=UTF-8''([^;]+)/i);
        const link = document.createElement('a');
        link.download = name ? decodeURIComponent(name[1]) : fallback;
        link.href = URL.createObjectURL(await response.blob());
        document.body.append(link);
        link.click();
        link.remove();
        setTimeout(() => URL.revokeObjectURL(link.href), 30000);
    }

    function buildQuery(card) {
        const params = new URLSearchParams({
            username: owner,
            session_id: session,
            page: String(card.page),
            page_size: String(card.pageSize),
        });
        if (card.q) params.set('q', card.q);
        if (card.sortBy) {
            params.set('sort_by', card.sortBy);
            params.set('sort_dir', card.sortDir);
        }
        return params.toString();
    }

    // Only compare records inside this answer. A shared heading or count is not an identity.
    function mirrorsSnapshot(table, data) {
        const headers = Array.from(table.tHead?.rows[0]?.cells || [], c => c.textContent.trim());
        const rows = Array.from(table.tBodies[0]?.rows || []);
        if (!headers.length || !rows.length || rows.length > data.rows.length) return false;
        const fields = headers.map(label => {
            const column = data.columns.find(c => c.label === label || c.key === label);
            if (column) return column.key;
            if (/^(序号|#|No\.?)$/i.test(label)) return null;
            if (/^(工艺路线|工作流|路线|规范|规格|工艺规范|工艺规格|工序|产品|设备|工单)?名称(?:[（(]Name[）)])?$/i.test(label)) return 'Name';
            if (/^(当前生效|生效版本|是否当前生效版本|是否当前版本|是否生效)$/.test(label)) return 'IsRevOfRcd';
            if (/^(说明|描述信息)$/.test(label)) return 'Description';
            return undefined;
        });
        if (fields.includes(undefined) || !fields.some(k => k === 'Name' || k === 'InstanceID')) return false;
        const normalize = value => String(value ?? '').trim().replace(/\s+/g, ' ').replace(/^(—|–|-|空|无|N\/A)$/i, '');
        const signature = values => JSON.stringify(values.map(normalize));
        const counts = new Map();
        for (const item of data.rows) {
            const key = signature(fields.filter(Boolean).map(k => item[k]));
            counts.set(key, (counts.get(key) || 0) + 1);
        }
        return rows.every(row => {
            if (row.cells.length !== fields.length) return false;
            const key = signature(Array.from(row.cells, c => c.textContent).filter((_, i) => fields[i]));
            if (!counts.get(key)) return false;
            counts.set(key, counts.get(key) - 1);
            return true;
        });
    }

    async function removeMirrors(card, data, signal) {
        const wrapper = card.node.closest('.agent-wrapper');
        if (!wrapper || card.q || card.page !== 1 || card.sortBy) return;
        const tables = [...wrapper.querySelectorAll('.agent-bubble .table-scroll > table')];
        if (!tables.length) return;
        // A Markdown copy can span multiple pages. Read from the saved snapshot only.
        const longest = Math.max(...tables.map(t => t.tBodies[0]?.rows.length || 0));
        if (longest > data.rows.length && data.total_pages > 1) {
            const params = new URLSearchParams(buildQuery(card));
            params.set('page_size', '200');
            const rows = [];
            for (let page = 1; rows.length < Math.min(longest, data.stored_rows); page++) {
                params.set('page', String(page));
                const res = await fetch('/api/chat/tables/' + encodeURIComponent(card.id) + '?' + params, {signal});
                if (!res.ok) return;
                const batch = await res.json();
                rows.push(...batch.rows);
                if (!batch.rows.length || page >= batch.total_pages) break;
            }
            data = {...data, rows};
        }
        if (!card.node.isConnected || signal.aborted) return;
        for (const table of tables) {
            if (!mirrorsSnapshot(table, data)) continue;
            const wrap = table.parentElement;
            const button = wrap.previousElementSibling;
            if (button?.classList.contains('answer-export')) button.remove();
            const caption = wrap.previousElementSibling;
            if (caption?.tagName === 'P' && /^(?:共|返回|共返回)\s*\d+\s*条[：:。]?$/.test(caption.textContent.trim())) caption.remove();
            const heading = wrap.previousElementSibling;
            if (heading?.matches('h1,h2,h3,h4,h5,h6') &&
                /^(?:工艺路线|工作流|工艺规范|工艺规格|规格|规范|产品|工序|工单)(?:[（(](?:Workflow|Spec)s?[）)])?(?:概览|清单|列表|明细)?(?:[，,]?返回\d+条)?$/i.test(heading.textContent.replace(/\s/g, ''))) heading.remove();
            wrap.remove();
        }
    }


    async function loadPage(card) {
        if (!enabled || !owner || !session || !card.node.isConnected) return;
        const token = generation;
        card.controller?.abort();
        const controller = new AbortController();
        card.controller = controller;
        card.status.textContent = '明细加载中…';
        try {
            const resp = await fetch(
                `/api/chat/tables/${encodeURIComponent(card.id)}?${buildQuery(card)}`,
                { signal: controller.signal }
            );
            if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
            const data = await resp.json();
            if (token !== generation || !card.node.isConnected) return;
            card.page = data.page;
            card.totalPages = data.total_pages;
            card.columns = data.columns || [];
            renderTable(card, data);
            if (!card.checkedCopies) {
                // Optional cleanup must not affect the working interactive card.
                await removeMirrors(card, data, controller.signal).catch(() => {});
                if (!controller.signal.aborted) card.checkedCopies = true;
            }
        } catch (err) {
            if (token === generation && err.name !== 'AbortError') {
                card.status.textContent = '表格明细加载失败，原文字汇总仍可查看。';
            }
        } finally {
            if (card.controller === controller) card.controller = null;
        }
    }

    function renderTable(card, data) {
        card.subtitle.textContent = data.subtitle || '';
        card.note.textContent = data.note || '';
        const filterText = card.q
            ? `筛选命中 ${data.filtered_rows} / ${data.stored_rows} 条`
            : (data.complete ? `共 ${data.stored_rows} 条（完整）` : partialCount(data));
        card.badge.textContent = filterText;
        card.status.textContent = `第 ${data.page} / ${data.total_pages} 页 · ${filterText}`;
        card.prevBtn.disabled = data.page <= 1;
        card.nextBtn.disabled = data.page >= data.total_pages;

        const table = el('table', 'chart-data-table chat-paged-table');
        const thead = el('thead');
        const headRow = el('tr');
        for (const col of data.columns || []) {
            const th = el('th', 'sortable-th');
            const active = card.sortBy === col.key;
            const arrow = active ? (card.sortDir === 'asc' ? ' ▲' : ' ▼') : '';
            th.textContent = col.label + arrow;
            th.title = `按「${col.label}」排序`;
            th.addEventListener('click', () => {
                if (card.sortBy === col.key) {
                    card.sortDir = card.sortDir === 'desc' ? 'asc' : 'desc';
                } else {
                    card.sortBy = col.key;
                    card.sortDir = 'desc';
                }
                card.page = 1;
                loadPage(card);
            });
            headRow.append(th);
        }
        thead.append(headRow);
        table.append(thead);

        const tbody = el('tbody');
        const rows = data.rows || [];
        if (!rows.length) {
            const tr = el('tr');
            const td = el('td', 'chat-table-empty', card.q ? '没有匹配筛选条件的记录。' : '暂无明细数据。');
            td.colSpan = Math.max(1, (data.columns || []).length);
            tr.append(td);
            tbody.append(tr);
        } else {
            const bilingualCols = new Set(['字段名称', '字段说明']);
            for (const row of rows) {
                const tr = el('tr');
                for (const col of data.columns || []) {
                    const val = row[col.key];
                    const text = val === undefined || val === null ? '' : String(val);
                    if (bilingualCols.has(col.key) && text) {
                        const td = el('td', col.key === '字段说明' ? 'cell-bilingual cell-field-desc' : 'cell-bilingual cell-field-name');
                        const lines = text.split('\n').filter(Boolean);
                        if (lines.length >= 2) {
                            td.append(el('div', 'cell-zh', lines[0]));
                            td.append(el('div', 'cell-en', lines.slice(1).join(' ')));
                        } else {
                            td.append(el('div', 'cell-single', lines[0]));
                        }
                        tr.append(td);
                    } else {
                        tr.append(el('td', '', text));
                    }
                }
                tbody.append(tr);
            }
        }
        table.append(tbody);
        globalThis.decorateAnswerTable?.(table);
        card.wrap.replaceChildren(table);
    }

    const groups = new WeakMap();
    let nextPanel = 0;

    function groupFor(wrapper) {
        if (!groups.has(wrapper)) groups.set(wrapper, {wrapper, entries: [], pending: 0});
        return groups.get(wrapper);
    }

    function selectTab(group, selected) {
        for (const entry of group.entries) {
            const active = entry === selected;
            entry.node.hidden = !active;
            entry.tab.setAttribute('aria-selected', String(active));
            entry.tab.tabIndex = active ? 0 : -1;
        }
        group.selected = selected;
    }

    async function exportGroup(group, button, status) {
        button.disabled = true;
        status.textContent = '正在生成工作簿…';
        const sheets = group.entries.map(entry => entry.id ? {table_id: entry.id} : {
            title: entry.title.slice(0, 200),
            rows: Array.from(entry.table.rows, r => Array.from(r.cells, c => c.textContent.trim()))
        });
        try {
            const response = await fetch('/api/chat/tables/workbook', {
                method: 'POST', headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({username: owner, session_id: session, sheets,
                    question: questionFor(group.wrapper)})
            });
            await downloadFile(response, '全部查询结果.xlsx');
            status.textContent = '';
        } catch (error) {
            status.textContent = '无法导出全部结果。' + error.message;
        } finally {
            button.disabled = false;
        }
    }

    function renderTabs(group) {
        if (group.entries.length < 2) return;
        if (!group.tabs) {
            const bar = el('div', 'answer-table-bar');
            const tabs = el('div', 'answer-table-tabs');
            tabs.setAttribute('role', 'tablist');
            tabs.setAttribute('aria-label', '本次回答的表格');
            const button = el('button', 'chat-table-btn chat-table-export', '导出全部 Excel');
            button.type = 'button';
            button.title = '每个页签一个工作表，包含所有已载入记录，不受搜索或分页影响';
            const status = el('div', 'answer-export-status');
            status.setAttribute('role', 'status');
            button.addEventListener('click', () => exportGroup(group, button, status));
            bar.append(tabs, button);
            group.entries[0].node.before(bar, status);
            group.tabs = tabs;
            group.button = button;
        }
        group.button.disabled = group.pending > 0;
        for (const entry of group.entries) {
            if (entry.tab) continue;
            const tab = el('button', 'answer-table-tab', entry.title);
            tab.type = 'button';
            tab.id = 'answer-tab-' + ++nextPanel;
            tab.setAttribute('role', 'tab');
            entry.node.id = 'answer-panel-' + nextPanel;
            tab.setAttribute('aria-controls', entry.node.id);
            entry.node.setAttribute('role', 'tabpanel');
            entry.node.setAttribute('aria-labelledby', tab.id);
            if (entry.count != null) tab.append(el('span', 'answer-tab-count', String(entry.count)));
            tab.addEventListener('click', () => selectTab(group, entry));
            tab.addEventListener('keydown', event => {
                const i = group.entries.indexOf(entry), n = group.entries.length;
                const next = {ArrowLeft: (i + n - 1) % n, ArrowRight: (i + 1) % n, Home: 0, End: n - 1}[event.key];
                if (next == null) return;
                event.preventDefault();
                selectTab(group, group.entries[next]);
                group.selected.tab.focus();
            });
            entry.tab = tab;
            group.tabs.append(tab);
        }
        selectTab(group, group.selected || group.entries[0]);
    }

    function finish(wrapper) {
        const group = groupFor(wrapper);
        if (group.pending || !wrapper.isConnected) return;
        const plain = [...wrapper.querySelectorAll('.agent-bubble:not(.answer-inline-panel) .table-scroll > table')];
        if (plain.length + group.entries.length < 2) return;
        for (const table of plain) {
            const wrap = table.parentElement;
            const button = wrap.previousElementSibling;
            const heading = button?.classList.contains('answer-export') ? button.previousElementSibling : button;
            const title = heading?.matches('h1,h2,h3,h4,h5,h6') ? heading.textContent.trim() :
                table.caption?.textContent || '明细表 ' + (group.entries.length + 1);
            if (heading?.matches('h1,h2,h3,h4,h5,h6')) heading.remove();
            const node = el('section', 'chat-table-card agent-bubble answer-inline-panel');
            if (button?.classList.contains('answer-export')) node.append(button);
            node.append(wrap);
            wrapper.insertBefore(node, wrapper.querySelector(':scope > .msg-footer'));
            group.entries.push({node, title, table, count: table.tBodies[0]?.rows.length});
        }
        renderTabs(group);
    }

    function appendBatch(items, wrapper) {
        if (!wrapper && items.length) {
            wrapper = el('div', 'msg-wrapper agent-wrapper');
            panel().append(wrapper);
        }
        for (const item of items) append(item, wrapper);
        if (wrapper) finish(wrapper);
    }


    function append(meta, targetContainer) {
        if (!enabled || !meta || !meta.id || cards.has(meta.id)) return;
        const container = targetContainer || panel();
        if (!container) return;

        const node = el('section', 'chat-table-card');
        node.dataset.tableId = meta.id;

        const header = el('div', 'chat-table-header');
        const titleWrap = el('div', 'chat-table-title-wrap');
        const h3 = el('h3', '', meta.title || '查询明细表');
        const badge = el(
            'span',
            'chat-table-badge',
            meta.complete ? `共 ${meta.stored_rows ?? meta.total_rows ?? 0} 条` : partialCount(meta)
        );
        titleWrap.append(h3, badge);
        const toggleBtn = el('button', 'chat-table-btn', '收起');
        toggleBtn.type = 'button';
        header.append(titleWrap, toggleBtn);

        const subtitle = el('p', 'chart-status', meta.subtitle || '');

        const toolbar = el('div', 'chat-table-toolbar');
        const search = el('input', 'chat-table-search');
        search.type = 'search';
        search.placeholder = '搜索当前清单…';
        search.setAttribute('aria-label', '表内搜索');

        const sizeSelect = el('select', 'chat-table-select');
        sizeSelect.setAttribute('aria-label', '每页条数');
        for (const size of [10, 20, 50, 100]) {
            const opt = document.createElement('option');
            opt.value = String(size);
            opt.textContent = `每页 ${size} 条`;
            sizeSelect.append(opt);
        }

        const exportBtn = el('button', 'chat-table-btn chat-table-export', '导出 CSV');
        exportBtn.type = 'button';
        const excelBtn = el('button', 'chat-table-btn chat-table-export', '导出 Excel');
        excelBtn.type = 'button';
        excelBtn.title = '导出当前筛选和排序下的所有已载入页';
        toolbar.append(search, sizeSelect, excelBtn, exportBtn);

        const body = el('div', 'chat-table-body');
        const wrap = el('div', 'chart-table-wrap');
        const footer = el('div', 'chart-table-controls');
        const prevBtn = el('button', 'chat-table-btn', '上一页');
        prevBtn.type = 'button';
        const nextBtn = el('button', 'chat-table-btn', '下一页');
        nextBtn.type = 'button';
        const status = el('span', 'chat-table-page-status', '正在准备明细…');
        footer.append(prevBtn, nextBtn, status);
        const note = el('p', 'chart-note', '');
        body.append(toolbar, wrap, footer, note);

        node.append(header, subtitle, body);
        container.append(node);

        const card = {
            id: meta.id,
            node,
            badge,
            subtitle,
            wrap,
            status,
            note,
            prevBtn,
            nextBtn,
            page: 1,
            pageSize: 10,
            totalPages: 1,
            q: '',
            sortBy: '',
            sortDir: 'desc',
            columns: [],
            controller: null,
            searchTimer: null,
        };
        cards.set(meta.id, card);

        toggleBtn.addEventListener('click', () => {
            body.hidden = !body.hidden;
            toggleBtn.textContent = body.hidden ? '展开明细' : '收起';
        });
        prevBtn.addEventListener('click', () => {
            if (card.page > 1) {
                card.page -= 1;
                loadPage(card);
            }
        });
        nextBtn.addEventListener('click', () => {
            if (card.page < card.totalPages) {
                card.page += 1;
                loadPage(card);
            }
        });
        sizeSelect.addEventListener('change', () => {
            card.pageSize = Number(sizeSelect.value) || 20;
            card.page = 1;
            loadPage(card);
        });
        search.addEventListener('input', () => {
            clearTimeout(card.searchTimer);
            card.searchTimer = setTimeout(() => {
                card.q = search.value.trim();
                card.page = 1;
                loadPage(card);
            }, 220);
        });
        async function download(format) {
            const params = new URLSearchParams({ username: owner, session_id: session });
            params.set('format', format);
            if (card.q) params.set('q', card.q);
            if (card.sortBy) {
                params.set('sort_by', card.sortBy);
                params.set('sort_dir', card.sortDir);
            }
            const url = `/api/chat/tables/${encodeURIComponent(card.id)}/export?${params.toString()}`;
            const button = format === 'xlsx' ? excelBtn : exportBtn;
            button.disabled = true;
            try {
                const headers = format === 'xlsx' ? {'X-Export-Question': encodeURIComponent(questionFor(node))} : {};
                await downloadFile(await fetch(url, {headers}), '查询结果.' + format);
            } catch (error) {
                card.status.textContent = '导出失败，请重试。' + error.message;
            } finally {
                button.disabled = false;
            }
        }
        exportBtn.addEventListener('click', () => download('csv'));
        excelBtn.addEventListener('click', () => download('xlsx'));

        if (!targetContainer) {
            loadPage(card);
            return;
        }
        const group = groupFor(container);
        group.entries.push({id:meta.id, node, title:h3.textContent, count:meta.stored_rows});
        group.pending++;
        renderTabs(group);
        loadPage(card).finally(() => {
            group.pending--;
            finish(container);
        });
    }

    function reset(username, sessionId) {
        generation += 1;
        owner = username || '';
        session = sessionId || '';
        for (const card of cards.values()) {
            clearTimeout(card.searchTimer);
            card.controller?.abort();
        }
        cards.clear();
    }

    function configure(flag) {
        enabled = flag !== false;
    }

    globalThis.ChatTables = { append, appendBatch, reset, configure, downloadFile, questionFor };
})();
