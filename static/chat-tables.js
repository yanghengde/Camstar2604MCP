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
            for (const row of rows) {
                const tr = el('tr');
                for (const col of data.columns || []) {
                    const val = row[col.key];
                    tr.append(el('td', '', val === undefined || val === null ? '' : String(val)));
                }
                tbody.append(tr);
            }
        }
        table.append(tbody);
        globalThis.decorateAnswerTable?.(table);
        card.wrap.replaceChildren(table);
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
        search.placeholder = '表内搜索（容器号、工单、产品、事务类型…）';
        search.setAttribute('aria-label', '表内搜索');

        const sizeSelect = el('select', 'chat-table-select');
        sizeSelect.setAttribute('aria-label', '每页条数');
        for (const size of [20, 50, 100]) {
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
            pageSize: 20,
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

        loadPage(card);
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

    globalThis.ChatTables = { append, reset, configure, downloadFile, questionFor };
})();
