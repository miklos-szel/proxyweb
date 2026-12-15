// Keep every column in the DOM. Row editing uses the original column order.
$(function () {
    const table = document.getElementById('proxywebtable');
    const menu = document.getElementById('columnOptions');
    const key = 'proxyweb.columns.' + JSON.stringify([tableServer, tableDatabase, tableName]);
    const hidden = new Set(isQueryResult ? [] : JSON.parse(localStorage.getItem(key) || '[]'));
    const headers = [...table.querySelectorAll('thead th:not(.actions-header)')];
    const viewer = document.createElement('dialog');
    viewer.setAttribute('aria-label', 'Full cell value');
    viewer.innerHTML = '<form method="dialog"><button class="btn btn-secondary">Close</button></form><pre></pre>';
    document.body.append(viewer);

    function refresh() {
        const editing = table.querySelector('.editing, tr[id^="new-row-"]');
        const visible = headers.map((header, i) => editing || !hidden.has(i));
        headers.forEach((header, i) => { header.hidden = !visible[i]; });
        for (const row of table.tBodies[0].rows) {
            if (row.querySelector('.dataTables_empty')) continue;
            const cells = row.querySelectorAll('td:not(.edit-controls)');
            cells.forEach((cell, i) => {
                cell.hidden = !visible[i];
                if (!editing && cell.textContent.length > 60 && !cell.querySelector('a')) {
                    cell.classList.add('inspect-value');
                    cell.tabIndex = 0;
                    cell.title = 'Open full value';
                }
            });
        }
    }

    const checkboxes = [];
    const reset = document.createElement('button');
    reset.type = 'button';
    reset.className = 'btn btn-sm btn-outline-secondary w-100 mb-2';
    reset.textContent = 'Reset columns';
    reset.title = 'Show every column and restore the default widths';
    reset.onclick = () => {
        hidden.clear();
        if (!isQueryResult) localStorage.removeItem(key);
        checkboxes.forEach(checkbox => { checkbox.checked = true; });
        headers.forEach(header => { header.style.minWidth = ''; });
        refresh();
    };
    menu.append(reset);

    headers.forEach((header, i) => {
        const label = document.createElement('label');
        label.className = 'd-flex align-items-center gap-2 py-1';
        const checkbox = document.createElement('input');
        checkbox.type = 'checkbox';
        checkbox.checked = !hidden.has(i);
        checkboxes.push(checkbox);
        checkbox.onchange = () => {
            if (!checkbox.checked && hidden.size >= headers.length - 1) {
                checkbox.checked = true;
                return;
            }
            if (checkbox.checked) hidden.delete(i);
            else hidden.add(i);
            if (!isQueryResult) localStorage.setItem(key, JSON.stringify([...hidden]));
            refresh();
        };
        label.append(checkbox, header.textContent);
        menu.append(label);
        const grip = document.createElement('span');
        grip.className = 'column-grip';
        grip.title = 'Drag to resize';
        grip.onclick = event => event.stopPropagation();
        grip.onpointerdown = event => {
            event.preventDefault();
            grip.setPointerCapture(event.pointerId);
            const left = event.clientX, width = header.offsetWidth;
            grip.onpointermove = move => {
                header.style.minWidth = Math.max(70, width + move.clientX - left) + 'px';
            };
            grip.onlostpointercapture = () => { grip.onpointermove = null; };
        };
        header.append(grip);
    });
    function inspect(event) {
        if (event.type === 'keydown' && event.key !== 'Enter') return;
        if (!event.target.matches('td.inspect-value') || event.target.closest('.editing')) return;
        viewer.querySelector('pre').textContent = event.target.textContent;
        viewer.showModal();
    }
    table.addEventListener('click', inspect);
    table.addEventListener('keydown', inspect);
    // One refresh per frame however many redraw/edit mutations arrive: each
    // refresh walks every cell, so running it per mutation was O(rows x cols)
    // several times per draw.
    let scheduled = false;
    const schedule = () => {
        if (scheduled) return;
        scheduled = true;
        requestAnimationFrame(() => { scheduled = false; refresh(); });
    };
    $(table).on('draw.dt', schedule);
    new MutationObserver(schedule).observe(table.tBodies[0], {childList:true, subtree:true});
    refresh();
});
