// Split SQL into statements at semicolons outside quotes and comments, so a
// ';' inside a value (SET comment = 'a;b') stays where it is. SQLite rules, as
// in ProxySQL's admin interface: only a doubled quote escapes one.
function splitStatements(sql) {
    const out = [];
    let cur = '';
    for (let i = 0; i < sql.length; i++) {
        const c = sql[i];
        if (c === "'" || c === '"' || c === '`') {
            let j = i + 1;
            while (j < sql.length) {
                if (sql[j] === c) { if (sql[j + 1] === c) { j += 2; continue; } break; }
                j++;
            }
            cur += sql.slice(i, j + 1); i = j;
        } else if (c === '-' && sql[i + 1] === '-' || c === '#') {
            const j = sql.indexOf('\n', i);
            const end = j < 0 ? sql.length : j;
            cur += sql.slice(i, end); i = end - 1;
        } else if (c === '/' && sql[i + 1] === '*') {
            const j = sql.indexOf('*/', i + 2);
            const end = j < 0 ? sql.length : j + 2;
            cur += sql.slice(i, end); i = end - 1;
        } else if (c === ';') {
            out.push(cur); cur = '';
        } else {
            cur += c;
        }
    }
    out.push(cur);
    return out.map(s => s.trim()).filter(Boolean);
}

// Leading comments and whitespace, which may precede a statement's verb.
const LEADING_COMMENTS = /^(?:\s+|\/\*[\s\S]*?\*\/|--[^\n]*(?:\n|$)|#[^\n]*(?:\n|$))*/;

// True when any statement in ``sql`` is a ProxySQL LOAD or SAVE command,
// also when comments precede it.
function hasLoadSave(sql) {
    return splitStatements(sql || '').some(s => /^(LOAD|SAVE)\b/i.test(s.replace(LEADING_COMMENTS, '')));
}

// One statement per line; the review dialogs use it when sql-formatter is
// unavailable or cannot parse ProxySQL-only syntax such as LOAD ... TO RUNTIME.
function statementPerLine(sql) {
    return splitStatements(sql).map(s => s + ';').join('\n');
}

function formatSqlForReview(sql) {
    if (hasLoadSave(sql) || typeof sqlFormatter === 'undefined') return statementPerLine(sql);
    try {
        return sqlFormatter.format(sql, {language: 'mysql'});
    } catch {
        return statementPerLine(sql);
    }
}

// Show a Bootstrap modal and run onConfirm when its confirm button is
// clicked. Only native activation of the button commits: Enter does not,
// and Cancel gets the initial focus. With loadSaveGuard on a production
// server (PROD_CONFIRM, see base.html) the button stays disabled until the
// server name is typed.
function bindModalConfirm(element, buttonId, onConfirm, loadSaveGuard = false) {
    if (element.dataset.active) return;
    element.dataset.active = 'true';
    const previous = document.activeElement;
    const modal = bootstrap.Modal.getOrCreateInstance(element);
    const button = document.getElementById(buttonId);
    const body = element.querySelector('.modal-body');
    const target = document.createElement('p');
    target.className = 'fw-semibold text-break';
    target.textContent = [PAGE_SERVER, PAGE_DATABASE].filter(Boolean).join(' / ') +
        (PAGE_ENV === 'production' ? ' (production)' : '');
    if (PAGE_SERVER) body.prepend(target);
    const guard = document.createElement('label');
    guard.className = 'form-label mt-3 w-100';
    button.disabled = loadSaveGuard && PROD_CONFIRM && Boolean(PAGE_SERVER);
    if (button.disabled) {
        guard.textContent = 'Type ' + PAGE_SERVER + ' to confirm';
        const input = document.createElement('input');
        input.className = 'form-control';
        input.autocomplete = 'off';
        input.oninput = () => { button.disabled = input.value !== PAGE_SERVER; };
        guard.append(input);
        body.append(guard);
    }
    element.addEventListener('shown.bs.modal', () => {
        element.querySelector('.modal-footer [data-bs-dismiss]').focus();
    }, {once: true});
    element.addEventListener('hidden.bs.modal', () => {
        delete element.dataset.active;
        button.onclick = null;
        button.disabled = false;
        target.remove();
        guard.remove();
        previous?.focus();
    }, {once: true});
    button.onclick = () => {
        if (button.disabled) return;
        button.disabled = true;
        modal.hide();
        onConfirm();
    };
    modal.show();
}

// Generic confirmation dialog backed by #confirmActionModal. ``code`` shows
// the body as a preformatted SQL block.
function confirmAction(title, body, confirmLabel, onConfirm, loadSaveGuard = false, code = false) {
    document.getElementById('confirmActionTitle').textContent = title;
    const bodyElement = document.getElementById('confirmActionBody');
    bodyElement.textContent = body;
    bodyElement.classList.toggle('modal-sql-pre', code);
    bodyElement.classList.toggle('font-monospace', code);
    document.getElementById('confirmActionBtnLabel').textContent = confirmLabel;
    bindModalConfirm(document.getElementById('confirmActionModal'), 'confirmActionBtn', onConfirm, loadSaveGuard);
}

// SQL editor: SELECTs run directly; anything else is shown for review first.
document.addEventListener('DOMContentLoaded', () => {
    const form = document.getElementById('sqlEditorForm');
    if (!form) return;
    const button = form.querySelector('[type=submit]');
    form.addEventListener('submit', async event => {
        event.preventDefault();
        if (button.disabled) return;
        const editor = form.elements.sql;
        const sql = editor.value;
        if (!sql.trim()) return showNotification('Enter a query first.', 'info');
        const submit = () => {
            editor.value = sql;
            setButtonLoading(button, true);
            HTMLFormElement.prototype.submit.call(form);
        };
        setButtonLoading(button, true);
        try {
            const response = await fetch('/api/sql_preview', {
                method: 'POST', body: new FormData(form)
            });
            const preview = await parseJsonResponse(response);
            if (editor.value !== sql) throw new Error('Query changed. Run again to review.');
            if (preview.read_only === true) return submit();
            setButtonLoading(button, false);
            if (isPageReadOnly) return showNotification('Read-only access permits single SELECT queries only.', 'warning');
            // The server's parser decides; hasLoadSave() is only a fallback.
            const loadSave = typeof preview.load_save === 'boolean' ? preview.load_save : hasLoadSave(sql);
            confirmAction('Review SQL changes', formatSqlForReview(sql), 'Execute changes', submit, loadSave, true);
        } catch (error) {
            setButtonLoading(button, false);
            showNotification(error.message, 'error');
        }
    });
});
