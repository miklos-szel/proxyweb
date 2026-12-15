// Schema information for the current table
let tableSchema = null;
let primaryKeys = [];

// Parse a JSON response or throw an informative error on non-2xx / non-JSON responses.
async function parseJsonResponse(response) {
    const contentType = response.headers.get('content-type') || '';
    const isJson = contentType.includes('application/json');
    if (!response.ok) {
        let detail = 'HTTP ' + response.status;
        if (isJson) {
            try {
                const body = await response.json();
                if (body && body.error) detail = body.error;
            } catch (e) { /* keep HTTP status */ }
        }
        throw new Error(detail);
    }
    if (response.redirected && new URL(response.url).pathname === '/login') {
        throw new Error('Session expired. Sign in again.');
    }
    if (!isJson) {
        throw new Error('Server did not return JSON response');
    }
    return response.json();
}

// One CSV field. A text value starting with = + - @ is prefixed with ' so
// spreadsheets don't run it as a formula; plain numbers such as -1 stay as is.
function csvEscapeCell(v) {
    let s = v === null || v === undefined ? '' : String(v);
    if (/^\s*[=+@-]/.test(s) && !/^[+-]?(\d+\.?\d*|\.\d+)(e[+-]?\d+)?$/i.test(s.trim())) s = "'" + s;
    return /[",\n\r]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s;
}

// Whether rows on this page can be edited, added and deleted.
function isTableEditable() {
    const database = PAGE_DATABASE;
    const tableName = PAGE_TABLE;
    const isReadOnly = isPageReadOnly;

    if (typeof isQueryResult !== 'undefined' && isQueryResult) {
        return false;
    }

    // Rows can only be edited or added if:
    // 1. Database is 'main'
    // 2. Table name does NOT start with 'runtime_'
    // 3. Not read-only
    return database === 'main' && !tableName.startsWith('runtime_') && !isReadOnly;
}

// Copy SQL is only meaningful for ProxySQL config tables — the ones
// reachable from the Disk, Memory, and Runtime menus (databases
// 'disk' and 'main'; runtime_* tables live in 'main'). Stats/monitor
// rows aren't pasteable config, so they get no copy button.
function copySqlEnabled() {
    const database = PAGE_DATABASE;
    return database === 'main' || database === 'disk';
}

// Load table schema on page load
async function loadTableSchema() {
    const tableName = PAGE_TABLE;
    try {
        const params = new URLSearchParams({
            table: tableName,
            server: PAGE_SERVER,
            database: PAGE_DATABASE,
        });
        const response = await fetch(`/api/get_schema?${params}`);
        const data = await parseJsonResponse(response);
        if (data.success) {
            tableSchema = data.schema;
            primaryKeys = data.primaryKeys || [];
        } else {
            console.error('Failed to load schema:', data.error);
        }
    } catch (error) {
        console.error('Error loading schema:', error);
    }
}

// Read a table cell's logical value: returns null for NULL cells,
// otherwise the trimmed text content.
function extractCellValue(cell) {
    if (!cell) return '';
    const nullSpan = cell.querySelector('.null-value[data-null="true"]');
    if (nullSpan) return null;
    const full = cell.querySelector('.digest-full');
    return full ? full.textContent : cell.textContent;
}

// Render a value back into a table cell (restoring the NULL pill when null).
function renderCellValue(cell, value) {
    if (value === null || value === undefined) {
        cell.innerHTML = '<span class="null-value" data-null="true">NULL</span>';
    } else {
        cell.textContent = value;
    }
}

// Parse simple SQL CHECK constraints (IN (...) or equality OR chains)
// into dropdown option values for schema-aware inline editing.
function getCheckConstraintOptions(columnName) {
    const colSchema = tableSchema && tableSchema.columns && tableSchema.columns[columnName];
    if (!colSchema || !colSchema.check_constraint) return null;
    const expr = colSchema.check_constraint;
    const inMatch = expr.match(/\bIN\s*\(([^)]+)\)/i);
    if (inMatch) {
        const opts = inMatch[1].split(',')
            .map(s => s.trim().replace(/^['"]|['"]$/g, ''))
            .filter(s => s !== '');
        if (opts.length >= 2 && opts.length <= 20) return opts;
    }
    const eqMatches = [...expr.matchAll(/=\s*(?:'([^']*)'|"([^"]*)"|(-?\d+))/g)]
        .map(m => m[1] !== undefined ? m[1] : (m[2] !== undefined ? m[2] : m[3]));
    if (eqMatches.length >= 2 && eqMatches.length <= 20 && /\bOR\b/i.test(expr)) {
        return [...new Set(eqMatches)];
    }
    return null;
}

// Build the appropriate form control (select, textarea, or text input) for a cell.
function buildCellInputHtml(columnName, value, isNull, placeholder) {
    const options = getCheckConstraintOptions(columnName);
    const strVal = isNull ? '' : String(value ?? '');
    if (options) {
        const colSchema = tableSchema && tableSchema.columns && tableSchema.columns[columnName];
        const nullable = !colSchema || colSchema.nullable !== false;
        let optsHtml = nullable
            ? `<option value=""${isNull || strVal === '' ? ' selected' : ''}>(NULL)</option>`
            : '';
        const hasCurrent = !isNull && options.includes(strVal);
        if (!isNull && strVal !== '' && !hasCurrent) {
            optsHtml += `<option value="${escapeHtmlAttr(strVal)}" selected>${escapeHtmlAttr(strVal)}</option>`;
        }
        options.forEach(opt => {
            const sel = (!isNull && strVal === opt) ? ' selected' : '';
            optsHtml += `<option value="${escapeHtmlAttr(opt)}"${sel}>${escapeHtmlAttr(opt)}</option>`;
        });
        return `<select class="form-select form-select-sm" style="min-width: 130px;">${optsHtml}</select>`;
    }
    const isLongContent = !isNull && (strVal.length > 50 || strVal.includes('\n'));
    if (isLongContent) {
        const lines = strVal.split('\n').length;
        const rows = Math.min(Math.max(lines, 3), 10);
        return `<textarea class="form-control form-control-sm" rows="${rows}" style="min-width: 300px; min-height: 80px; width: 100%;" placeholder="${escapeHtmlAttr(placeholder || '')}">${escapeHtmlAttr(strVal)}</textarea>`;
    }
    return `<input type="text" class="form-control form-control-sm" value="${escapeHtmlAttr(strVal)}" placeholder="${escapeHtmlAttr(placeholder || '')}" style="min-width: 150px;">`;
}

// Inline Editing Functions
let currentlyEditing = false;
window.addEventListener('beforeunload', event => {
    if (currentlyEditing || document.querySelector('tr[id^="new-row-"]')) {
        event.preventDefault();
        event.returnValue = '';
    }
});

// Helper function to determine if a row is a valid data row with actual content
function isValidDataRow(row) {
    // Skip template, hidden, collapsed, child rows
    if (row.classList.contains('new-row-template') ||
        row.classList.contains('d-none') ||
        row.classList.contains('collapsed') ||
        row.classList.contains('child')) {
        return false;
    }

    // Skip DataTables empty/loading placeholder rows
    if (row.classList.contains('dataTables_empty') ||
        row.classList.contains('dataTables_processing') ||
        row.querySelector('td.dataTables_empty')) {
        return false;
    }

    // Get all cells in the row
    const cells = row.querySelectorAll('td');

    // Skip if no cells found
    if (!cells || cells.length === 0) {
        return false;
    }

    // Check if all cells are empty or contain only placeholder text
    const emptyPlaceholders = [
        'Loading...',
        'No data available',
        'No data available in table',
        'No matching records found',
        'Processing...',
        ''
    ];
    let hasActualContent = false;

    cells.forEach((cell) => {
        const text = cell.textContent.trim();

        // Check if this cell has actual content
        const hasContent = !emptyPlaceholders.includes(text);
        const hasInputElements = cell.querySelector('input, select, textarea') !== null;
        const hasButtonElements = cell.querySelector('button') !== null;

        if (hasContent || hasInputElements || hasButtonElements) {
            hasActualContent = true;
        }
    });

    if (!hasActualContent) {
        return false;
    }

    return true;
}

async function enableInlineEditing() {
    // Ad-hoc SELECT query results belong to arbitrary queries, not the
    // underlying table, so never attach table edit/delete/copy controls.
    if (typeof isQueryResult !== 'undefined' && isQueryResult) return;

    const tableIsEditable = isTableEditable();

    // Tables that are neither editable nor copy-eligible (stats,
    // monitor, …) get no actions column and no row controls at all,
    // so there is nothing to set up (and no schema to fetch).
    if (!tableIsEditable && !copySqlEnabled()) return;

    // Schema is used for add-row defaults and CHECK-constraint dropdowns.
    // Fetched once per page, not on every DataTables redraw.
    if (tableIsEditable && !tableSchema) await loadTableSchema();

    const table = document.getElementById('proxywebtable');
    if (!table) return;

    // Check if table has a variable_name column
    const headerCells = table.querySelectorAll('thead th');
    const hasVariableNameColumn = Array.from(headerCells).some(th => th.textContent.trim() === 'variable_name');

    // Add header cell for actions column at the beginning (copy button lives here too).
    // Non-editable tables only ever show the copy button, so the
    // column gets a narrow 'compact' variant (width set in custom.css).
    const thead = table.querySelector('thead tr');
    if (thead && !thead.querySelector('th.actions-header')) {
        const actionsHeader = document.createElement('th');
        actionsHeader.className = tableIsEditable ? 'actions-header' : 'actions-header compact';
        actionsHeader.textContent = '';
        thead.insertBefore(actionsHeader, thead.firstChild);
    }

    // Ensure DataTables empty placeholder row spans the actions header too
    const emptyCell = table.querySelector('tbody td.dataTables_empty');
    if (emptyCell && thead) {
        emptyCell.colSpan = thead.querySelectorAll('th').length;
    }

    const rows = table.querySelectorAll('tbody tr');

    // Check if table has valid data rows - filter using our comprehensive check
    const actualDataRows = Array.from(rows).filter(row => isValidDataRow(row));

    // Show the Add Row button for non-empty tables with data (AND meets other criteria)
    if (actualDataRows.length > 0 && !hasVariableNameColumn && isTableEditable()) {
        const addRowContainer = document.getElementById('add-row-container');
        if (addRowContainer) {
            addRowContainer.style.display = 'block';
        }
    }

    // For empty tables, show Add Row button ONLY if criteria met (but NO edit buttons will be created)
    if (actualDataRows.length === 0) {
        // Show the Add Row button ONLY if:
        // 1. Table is empty
        // 2. Has no variable_name column
        // 3. Can add rows (not runtime_ table)
        if (!hasVariableNameColumn && isTableEditable()) {
            const addRowContainer = document.getElementById('add-row-container');
            if (addRowContainer) {
                addRowContainer.style.display = 'block';
            }
        }
        return;
    }

    const allHeaderCells = table.querySelectorAll('thead th');
    const dataHeaderCells = Array.from(allHeaderCells).filter(th => !th.classList.contains('actions-header'));

    rows.forEach((row) => {
        // Skip if already processed
        if (row.querySelector('.edit-controls')) {
            return;
        }

        // Use our comprehensive validation function
        if (!isValidDataRow(row)) {
            return;
        }

        const cells = row.querySelectorAll('td');
        const rowData = [];
        const columnNames = [];

        cells.forEach((cell, cellIndex) => {
            const columnName = dataHeaderCells[cellIndex]?.textContent.trim();
            columnNames.push(columnName);
            rowData.push(extractCellValue(cell));
        });

        const controlsCell = document.createElement('td');
        controlsCell.className = tableIsEditable ? 'edit-controls' : 'edit-controls compact';
        controlsCell.style.whiteSpace = 'nowrap';
        controlsCell.innerHTML = buildControlsHtml(columnNames, rowData, tableIsEditable);
        row.insertBefore(controlsCell, row.firstChild);

        // Store row data as data attributes
        row.dataset.rowData = JSON.stringify(rowData);
        row.dataset.columnNames = JSON.stringify(columnNames);
    });

    // Add hidden row for new row insertion (editable tables only)
    if (tableIsEditable) {
        const tbody = table.querySelector('tbody');
        if (tbody && !tbody.querySelector('.new-row-template')) {
            createNewRowTemplate(table);
        }
    }
}

// Build the action-buttons markup used by both the initial row render
// (enableInlineEditing) and the post-edit restore (restoreEditControls).
// Editable rows get Edit+Delete+Copy; read-only config rows get Copy
// only; non-config rows (copySqlEnabled() false) get no copy button.
function buildControlsHtml(columnNames, rowData, tableIsEditable) {
    const generatedSql = buildRowSql(columnNames, rowData, tableName);
    const copyButtonHtml = copySqlEnabled() ? `
                <button type="button" class="btn btn-icon btn-icon-secondary copy-btn" onclick="copyRowSql(this)"
                        data-sql="${escapeHtmlAttr(generatedSql)}"
                        data-bs-toggle="tooltip" data-bs-placement="top" title="Copy SQL" aria-label="Copy row SQL">
                    <i class="fas fa-copy"></i>
                </button>` : '';
    const editDeleteHtml = tableIsEditable ? `
                <button type="button" class="btn btn-icon edit-btn" onclick="editRow(this)"
                        data-bs-toggle="tooltip" data-bs-placement="top" title="Edit row" aria-label="Edit row">
                    <i class="fas fa-edit"></i>
                </button>
                <button type="button" class="btn btn-icon delete-btn" onclick="deleteRow(this)"
                        data-bs-toggle="tooltip" data-bs-placement="top" title="Delete row" aria-label="Delete row">
                    <i class="fas fa-trash"></i>
                </button>` : '';
    return `
            <div class="action-buttons">${editDeleteHtml}${copyButtonHtml}
            </div>
        `;
}

// Escape a string for safe inclusion in a double-quoted HTML attribute.
function escapeHtmlAttr(str) {
    return String(str)
        .replace(/&/g, '&amp;')
        .replace(/"/g, '&quot;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;');
}

// Build the SQL that would recreate the given row.
// Regular tables get an INSERT with single-quoted values; global_variables
// tables (memory or runtime) get a SET statement with a double-quoted value.
// For runtime_* source tables the target table name has `runtime_` stripped
// so the copied SQL is pasteable against ProxySQL (runtime_ is read-only).
function buildRowSql(columnNames, rowData, sourceTableName) {
    const targetTable = sourceTableName.startsWith('runtime_')
        ? sourceTableName.slice('runtime_'.length)
        : sourceTableName;

    if (targetTable === 'global_variables') {
        const nameIdx = columnNames.indexOf('variable_name');
        const valueIdx = columnNames.indexOf('variable_value');
        if (nameIdx === -1 || valueIdx === -1) return '';
        const name = String(rowData[nameIdx] ?? '');
        const value = String(rowData[valueIdx] ?? '').replace(/"/g, '""');
        return `SET ${name}="${value}";`;
    }

    // Skip columns whose DOM value is NULL (rendered as the literal
    // string "None" by the Jinja template). Mirrors insert_row() in
    // mdb.py which omits None values so DEFAULTs apply.
    const keptCols = [];
    const keptVals = [];
    for (let i = 0; i < columnNames.length; i++) {
        const raw = rowData[i];
        if (raw === null || raw === undefined || raw === 'None') continue;
        keptCols.push(columnNames[i]);
        keptVals.push("'" + String(raw).replace(/'/g, "''") + "'");
    }
    return `INSERT INTO ${targetTable}(${keptCols.join(',')}) VALUES (${keptVals.join(',')});`;
}

// Write `text` to the clipboard, falling back to a hidden textarea +
// document.execCommand('copy') when navigator.clipboard is unavailable
// (plain HTTP origins — ProxyWeb is commonly served on a LAN IP).
function writeToClipboard(text) {
    if (navigator.clipboard && window.isSecureContext) {
        return navigator.clipboard.writeText(text);
    }
    return new Promise((resolve, reject) => {
        const ta = document.createElement('textarea');
        ta.value = text;
        ta.setAttribute('readonly', '');
        ta.style.position = 'fixed';
        ta.style.top = '-9999px';
        ta.style.opacity = '0';
        document.body.appendChild(ta);
        ta.select();
        ta.setSelectionRange(0, text.length);
        let ok = false;
        try { ok = document.execCommand('copy'); } catch (e) { ok = false; }
        document.body.removeChild(ta);
        ok ? resolve() : reject(new Error('execCommand copy failed'));
    });
}

// Copy text to the clipboard and flash the button's copy icon to a
// check mark for ~1.5s. Shared by row copy buttons and query history;
// classList.replace() is a no-op for whichever class pair is absent.
function copyWithFeedback(button, text) {
    if (!text) return;
    writeToClipboard(text).then(() => {
        const icon = button.querySelector('i');
        if (!icon) return;
        icon.classList.replace('fa-copy', 'fa-check');
        button.classList.replace('btn-icon-secondary', 'btn-icon-success');
        button.classList.replace('btn-outline-secondary', 'btn-success');
        setTimeout(() => {
            icon.classList.replace('fa-check', 'fa-copy');
            button.classList.replace('btn-icon-success', 'btn-icon-secondary');
            button.classList.replace('btn-success', 'btn-outline-secondary');
        }, 1500);
    }).catch(err => {
        console.error('Clipboard write failed:', err);
    });
}

// Copy the SQL stored on a row copy button to the clipboard.
function copyRowSql(button) {
    copyWithFeedback(button, button.getAttribute('data-sql') || '');
}

// Attach a document-level Enter/Escape handler scoped to `row`:
// Enter clicks the save button (Shift+Enter passes through so
// textareas keep newline entry), Escape clicks the cancel button.
// Stored on row.keydownHandler so save/cancel paths can detach it.
function attachRowKeydown(row, saveSelector, cancelSelector) {
    const keydownHandler = function(e) {
        if (!row.contains(e.target)) return;

        if (e.key === 'Enter' && !e.shiftKey && !e.target.closest('button, select')) {
            e.preventDefault();
            const saveBtn = row.querySelector(saveSelector);
            if (saveBtn) saveBtn.click();
        } else if (e.key === 'Escape') {
            e.preventDefault();
            const cancelBtn = row.querySelector(cancelSelector);
            if (cancelBtn) cancelBtn.click();
        }
    };
    row.keydownHandler = keydownHandler;
    document.addEventListener('keydown', keydownHandler);
}

// Re-create the edit controls when DataTables redraws (pagination,
// search, or sort can expose rows that do not yet have .edit-controls;
// enableInlineEditing skips already-processed rows idempotently).
document.addEventListener('DOMContentLoaded', function() {
    const table = document.getElementById('proxywebtable');
    if (table && $.fn.DataTable) {
        $(table).on('draw.dt', function() {
            if (typeof serverSideMode !== 'undefined' && serverSideMode) {
                return; // server-side drawCallback already handles it
            }
            enableInlineEditing().then(() => initializeTooltips());
        });
    }
});

function editRow(button) {
    if (currentlyEditing) {
        showNotification('Please finish editing the current row first.', 'info');
        return;
    }

    const row = button.closest('tr');
    const cells = row.querySelectorAll('td:not(.edit-controls)');
    const allHeaderCells = row.closest('table').querySelectorAll('thead th');
    const headerCells = Array.from(allHeaderCells).filter(th => !th.classList.contains('actions-header'));
    const originalValues = [];

    currentlyEditing = true;
    row.classList.add('editing');

    let cellIndex = 0;
    // Iterate through header cells to properly align with cells
    headerCells.forEach((th) => {
        const cell = cells[cellIndex];
        if (!cell) return;

        const columnName = th.textContent.trim();

        // Skip if it's the controls column or variable_name column
        if (cell.classList.contains('edit-controls') || columnName === 'variable_name') {
            cellIndex++;
            return;
        }

        const value = extractCellValue(cell);
        const isNull = value === null;
        originalValues.push(value);

        cell.innerHTML = buildCellInputHtml(columnName, value, isNull, isNull ? 'NULL' : '');
        const textarea = cell.querySelector('textarea');
        if (textarea) {
            setTimeout(() => {
                textarea.style.height = 'auto';
                textarea.style.height = Math.min(textarea.scrollHeight, 300) + 'px';
            }, 10);
        }
        cellIndex++;
    });

    // Store original values on the row element for use in saveRow / cancelEdit
    row.dataset.originalValues = JSON.stringify(originalValues);

    // Replace edit controls with save/cancel icon buttons (matching addNewRow)
    const controlsCell = row.querySelector('.edit-controls');
    controlsCell.innerHTML = `
        <div class="action-buttons">
            <button type="button" class="btn btn-icon btn-icon-success save-row-btn" onclick="saveRow(this)"
                    data-bs-toggle="tooltip" data-bs-placement="top" title="Save changes (Enter)" aria-label="Save changes">
                <i class="fas fa-check"></i>
            </button>
            <button type="button" class="btn btn-icon btn-icon-secondary cancel-row-btn" onclick="cancelEdit(this)"
                    data-bs-toggle="tooltip" data-bs-placement="top" title="Cancel (Esc)" aria-label="Cancel edit">
                <i class="fas fa-times"></i>
            </button>
        </div>
    `;

    // Disable other edit buttons
    document.querySelectorAll('.edit-btn').forEach(btn => btn.disabled = true);

    // Add keyboard event listener for Enter/Esc
    attachRowKeydown(row, '.save-row-btn', '.cancel-row-btn');
    // The focused Edit button was just replaced: put focus in the row so
    // Enter/Escape (and Tab) keep working instead of starting from <body>.
    row.querySelector('td:not(.edit-controls) :is(input, select, textarea)')?.focus();
}

function cancelEdit(button) {
    const row = button.closest('tr');
    // Values come from row.dataset (set by editRow). They used to be
    // interpolated unescaped into a single-quoted data-original-values
    // attribute, so a cell containing ' broke Cancel.
    revertRowCells(row);

    // Remove keyboard event listener
    if (row.keydownHandler) {
        document.removeEventListener('keydown', row.keydownHandler);
        row.keydownHandler = null;
    }

    row.classList.remove('editing');
    restoreEditControls(row);
    currentlyEditing = false;
}

function saveRow(button) {
    const row = button.closest('tr');
    if (row.dataset.saving === 'true') return;
    const cells = row.querySelectorAll('td:not(.edit-controls)');
    const allHeaderCells = row.closest('table').querySelectorAll('thead th');
    const headerCells = Array.from(allHeaderCells).filter(th => !th.classList.contains('actions-header'));
    const tableName = PAGE_TABLE;
    const database = PAGE_DATABASE;
    const server = PAGE_SERVER;

    const updatedData = {};
    const columnNames = [];

    let cellIndex = 0;
    // Get the original values from the row
    const originalValues = JSON.parse(row.dataset.originalValues || '[]');

    let valueIndex = 0;
    // Iterate through header cells to properly align with cells
    headerCells.forEach((th) => {
        const cell = cells[cellIndex];
        if (!cell) {
            return;
        }

        const columnName = th.textContent.trim();

        if (cell.classList.contains('edit-controls')) {
            cellIndex++;
            return;
        }

        columnNames.push(columnName);

        if (columnName !== 'variable_name') {
            const input = cell.querySelector('select, input, textarea');
            const rawVal = input ? input.value : extractCellValue(cell);
            const originalValue = valueIndex < originalValues.length ? originalValues[valueIndex] : '';
            // Keep a stored empty string intact when another column changes.
            const newValue = rawVal === '' && originalValue !== '' ? null : rawVal;

            // Only send the value if it has actually changed
            if (newValue !== originalValue) {
                updatedData[columnName] = newValue;
            }

            valueIndex++;
            cellIndex++;
        } else {
            // variable_name is passed through as-is; it was not stored in
            // originalValues during edit, so valueIndex must not advance here
            updatedData[columnName] = cell.textContent.trim();
            cellIndex++;
        }
    });

    // Check if there are any changes to save (ignore variable_name-only passthrough)
    const changedKeys = Object.keys(updatedData).filter(k => k !== 'variable_name');
    if (changedKeys.length === 0) {
        showNotification('No changes made to the row', 'info');
        cancelEdit(button);
        return;
    }

    // Build PK snapshot from stored data attributes
    const storedColNames = JSON.parse(row.dataset.columnNames || '[]');
    const storedRowData  = JSON.parse(row.dataset.rowData   || '[]');
    const pkValues = {};
    storedColNames.forEach((col, i) => { pkValues[col] = storedRowData[i]; });

    // Guard against double-submit while the request is in flight
    row.dataset.saving = 'true';
    setButtonLoading(button, true);
    const cancelBtn = row.querySelector('.cancel-row-btn');
    if (cancelBtn) cancelBtn.disabled = true;

    // Send update to server
    fetch('/api/update_row', {
        method: 'POST',
        headers: {
            'Content-Type': 'application/json',
            'X-CSRF-Token': getCsrfToken(),
        },
        body: JSON.stringify({
            server: server,
            database: database,
            table: tableName,
            pkValues: pkValues,
            matchOriginal: true,
            columnNames: columnNames,
            data: updatedData
        })
    })
    .then(parseJsonResponse)
    .then(data => {
        if (data.success) {
            headerCells.forEach((th, i) => {
                const name = th.textContent.trim();
                if (Object.hasOwn(updatedData, name)) renderCellValue(cells[i], updatedData[name]);
                else renderCellValue(cells[i], storedRowData[i]);
            });
            document.removeEventListener('keydown', row.keydownHandler);
            row.keydownHandler = null;
            row.classList.remove('editing');
            restoreEditControls(row);
            currentlyEditing = false;
            showNotification('Row updated successfully!', 'success');
        } else {
            throw new Error(data.error);
        }
    })
    .catch(error => showNotification('Update failed. ' + error.message, 'error'))
    .finally(() => {
        delete row.dataset.saving;
        setButtonLoading(button, false);
        if (cancelBtn) cancelBtn.disabled = false;
    });
}

// Restore a row's data cells to the original (pre-edit) values stored
// on the row. Used when a save fails so the grid keeps reflecting the
// actual DB state without a full page reload.
function revertRowCells(row) {
    const originalValues = JSON.parse(row.dataset.originalValues || '[]');
    const cells = row.querySelectorAll('td:not(.edit-controls)');
    const headerCells = Array.from(row.closest('table').querySelectorAll('thead th'))
        .filter(th => !th.classList.contains('actions-header'));
    let cellIndex = 0;
    let valueIndex = 0;
    headerCells.forEach((th) => {
        const cell = cells[cellIndex];
        if (!cell) return;
        const columnName = th.textContent.trim();
        if (cell.classList.contains('edit-controls') || columnName === 'variable_name') {
            cellIndex++;
            return;
        }
        if (valueIndex < originalValues.length) {
            renderCellValue(cell, originalValues[valueIndex]);
        }
        valueIndex++;
        cellIndex++;
    });
}

function restoreEditControls(row) {
    const controlsCell = row.querySelector('.edit-controls');
    // Re-read values from the live cells so both row.dataset.rowData
    // (used as PK on subsequent edits/deletes) and the rebuilt Copy
    // button reflect edits just saved or originals restored by cancelEdit.
    const columnNames = JSON.parse(row.dataset.columnNames || '[]');
    const table = row.closest('table');
    const headerCells = Array.from(table.querySelectorAll('thead th'))
        .filter(th => !th.classList.contains('actions-header'));
    const dataCells = row.querySelectorAll('td:not(.edit-controls)');
    const rowData = headerCells.map((_th, i) => extractCellValue(dataCells[i]));
    row.dataset.rowData = JSON.stringify(rowData);
    const hadFocus = row.contains(document.activeElement) || document.activeElement === document.body;
    controlsCell.innerHTML = buildControlsHtml(columnNames, rowData, isTableEditable());
    document.querySelectorAll('.edit-btn').forEach(btn => btn.disabled = false);
    // Return focus to this row's Edit button after save/cancel.
    if (hadFocus) controlsCell.querySelector('.edit-btn')?.focus();

    // Re-initialize tooltips for the restored buttons
    initializeTooltips();
}

function deleteRow(button) {
    const row = button.closest('tr');
    const tableName = PAGE_TABLE;
    const database = PAGE_DATABASE;
    const server = PAGE_SERVER;
    const storedColNames = JSON.parse(row.dataset.columnNames || '[]');
    const storedRowData  = JSON.parse(row.dataset.rowData   || '[]');
    const pkValues = {};
    storedColNames.forEach((col, i) => { pkValues[col] = storedRowData[i]; });

    // Show the Bootstrap confirmation modal and execute on confirm
    const keys = primaryKeys.map(key => key + '=' + (/pass|secret|token/i.test(key) ? '••••' : pkValues[key]));
    document.getElementById('deleteTarget').textContent =
        [server, database, tableName, keys.join(', ') || 'No primary key available'].join(' / ');
    bindModalConfirm(document.getElementById('deleteRowModal'), 'confirmDeleteRow', function() {
        setButtonLoading(button, true);
        fetch('/api/delete_row', {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
                'X-CSRF-Token': getCsrfToken(),
            },
            body: JSON.stringify({
                server: server,
                database: database,
                table: tableName,
                pkValues: pkValues,
                matchOriginal: true
            })
        })
        .then(parseJsonResponse)
        .then(data => {
            if (data.success) {
                showNotification('Row deleted successfully!', 'success');
                if ($.fn.DataTable && $.fn.DataTable.isDataTable('#proxywebtable')) {
                    const dt = $('#proxywebtable').DataTable();
                    if (typeof serverSideMode !== 'undefined' && serverSideMode) {
                        dt.ajax.reload(null, false);
                    } else {
                        dt.row(row).remove().draw(false);
                    }
                } else {
                    row.remove();
                }
                const countEl = document.getElementById('table-row-count');
                if (countEl) {
                    const n = parseInt(countEl.textContent, 10);
                    if (!isNaN(n) && n > 0) countEl.textContent = String(n - 1);
                }
            } else {
                showNotification('Error deleting row: ' + data.error, 'error');
            }
        })
        .catch(error => {
            showNotification('Error deleting row: ' + error.message, 'error');
        })
        .finally(() => {
            setButtonLoading(button, false);
        });
    });
}

function createNewRowTemplate(table) {
    const tbody = table.querySelector('tbody');
    const newRowTemplate = document.createElement('tr');
    newRowTemplate.className = 'new-row-template d-none';
    const allHeaderCells = table.querySelectorAll('thead th');
    const headerCells = Array.from(allHeaderCells).filter(th => !th.classList.contains('actions-header'));

    headerCells.forEach((th) => {
        const td = document.createElement('td');
        const columnName = th.textContent.trim();

        let defaultValue = null;
        if (tableSchema && tableSchema.columns[columnName] && 'default' in tableSchema.columns[columnName]) {
            defaultValue = tableSchema.columns[columnName].default;
        }
        const isNullDefault = defaultValue === null || defaultValue === undefined;
        td.innerHTML = buildCellInputHtml(columnName, defaultValue, isNullDefault, isNullDefault ? 'Enter value' : '');
        newRowTemplate.appendChild(td);
    });
    tbody.insertBefore(newRowTemplate, tbody.firstChild);

    return newRowTemplate;
}

function addNewRow() {
    const table = document.getElementById('proxywebtable');
    if (!table) return;

    const tbody = table.querySelector('tbody');
    let newRowTemplate = table.querySelector('.new-row-template');

    // If template doesn't exist or was created before schema was loaded, create/update it
    if (!newRowTemplate || !tableSchema) {
        // Remove existing template if any
        if (newRowTemplate) {
            newRowTemplate.remove();
        }

        // Create new template with current schema
        newRowTemplate = createNewRowTemplate(table);
    }

    // Clone the template
    const newRow = newRowTemplate.cloneNode(true);
    newRow.classList.remove('d-none', 'new-row-template');
    newRow.id = 'new-row-' + Date.now();

    // Add edit controls
    const controlsCell = document.createElement('td');
    controlsCell.className = 'edit-controls';
    controlsCell.innerHTML = `
        <div class="action-buttons">
            <button type="button" class="btn btn-icon btn-icon-success" onclick="saveNewRow(this)"
                    data-bs-toggle="tooltip" data-bs-placement="top" title="Save new row" aria-label="Save new row">
                <i class="fas fa-check"></i>
            </button>
            <button type="button" class="btn btn-icon btn-icon-secondary" onclick="cancelNewRow(this)"
                    data-bs-toggle="tooltip" data-bs-placement="top" title="Cancel" aria-label="Cancel">
                <i class="fas fa-times"></i>
            </button>
        </div>
    `;
    newRow.insertBefore(controlsCell, newRow.firstChild);

    // Insert after header, as first row
    tbody.insertBefore(newRow, tbody.firstChild);

    // Focus on first input
    const firstInput = newRow.querySelector('input, select, textarea');
    if (firstInput) {
        firstInput.focus();
    }

    // Add keyboard event listener for Enter/Esc
    attachRowKeydown(newRow, '.btn-icon-success', '.btn-icon-secondary');
}

function saveNewRow(button) {
    const row = button.closest('tr');
    if (row.dataset.saving === 'true') return;
    const cells = row.querySelectorAll('td:not(.edit-controls)');
    const allHeaderCells = row.closest('table').querySelectorAll('thead th');
    const headerCells = Array.from(allHeaderCells).filter(th => !th.classList.contains('actions-header'));
    const tableName = PAGE_TABLE;
    const database = PAGE_DATABASE;
    const server = PAGE_SERVER;

    const rowData = {};
    const columnNames = [];
    let cellIndex = 0;

    // Iterate through header cells and process only data columns
    let hasValidationError = false;
    let focusInput = null;
    for (let i = 0; i < headerCells.length; i++) {
        const th = headerCells[i];
        const cell = cells[cellIndex];
        if (!cell) break;

        const columnName = th.textContent.trim();

        if (cell.classList.contains('edit-controls')) {
            continue;
        }

        columnNames.push(columnName);

        if (columnName === 'variable_name') {
            cellIndex++;
            continue;
        }

        const input = cell.querySelector('select, input, textarea');
        const value = input ? input.value : cell.textContent.trim();

        // Check if field is required (NOT NULL with no DEFAULT and not an integer autoinc PK)
        if (!value && columnName !== 'variable_name') {
            const columnSchema = tableSchema && tableSchema.columns[columnName];

            if (!tableSchema || !columnSchema) {
                rowData[columnName] = null;
                cellIndex++;
                continue;
            }

            const hasDefault = columnSchema.default !== null && columnSchema.default !== undefined;
            const isNullable = columnSchema.nullable !== false;
            const isLikelyAutoInc = (columnName === 'id' || columnName === 'rule_id')
                && /^INT/i.test(columnSchema.type || '');

            if (!isNullable && !hasDefault && !isLikelyAutoInc) {
                showNotification(`Field '${columnName}' is required`, 'error');
                focusInput = input;
                hasValidationError = true;
                break;
            }
            // Empty with default/nullable/autoinc: omit so ProxySQL applies DEFAULT/NULL
            cellIndex++;
            continue;
        }

        const processedValue = value === '' ? null : value;
        rowData[columnName] = processedValue;
        cellIndex++;
    }

    if (hasValidationError) {
        if (focusInput) focusInput.focus();
        return;
    }

    // Guard against double-submit while the request is in flight
    row.dataset.saving = 'true';
    setButtonLoading(button, true);
    const cancelBtn = row.querySelector('.btn-icon-secondary');
    if (cancelBtn) cancelBtn.disabled = true;

    // Send to server
    fetch('/api/insert_row', {
        method: 'POST',
        headers: {
            'Content-Type': 'application/json',
            'X-CSRF-Token': getCsrfToken(),
        },
        body: JSON.stringify({
            server: server,
            database: database,
            table: tableName,
            columnNames: columnNames,
            data: rowData
        })
    })
    .then(parseJsonResponse)
    .then(data => {
        if (data.success) {
            showNotification('Row added successfully!', 'success');
            // Avoid an unsaved-changes warning for the row just committed.
            document.removeEventListener('keydown', row.keydownHandler);
            row.remove();
            setTimeout(() => location.reload(), 1000);
        } else {
            showNotification('Error adding row: ' + data.error, 'error');
            delete row.dataset.saving;
            setButtonLoading(button, false);
            if (cancelBtn) cancelBtn.disabled = false;
        }
    })
    .catch(error => {
        showNotification('Error adding row: ' + error.message, 'error');
        delete row.dataset.saving;
        setButtonLoading(button, false);
        if (cancelBtn) cancelBtn.disabled = false;
    });
}

function cancelNewRow(button) {
    const row = button.closest('tr');
    // Remove keyboard event listener
    if (row.keydownHandler) {
        document.removeEventListener('keydown', row.keydownHandler);
        row.keydownHandler = null;
    }
    row.remove();
}

function showNotification(message, type) {
    // Create notification element
    const notification = document.createElement('div');
    const alertClass = type === 'success' ? 'alert-success'
                     : type === 'info' ? 'alert-info'
                     : type === 'warning' ? 'alert-warning'
                     : 'alert-danger';
    notification.className = `alert ${alertClass} notification-toast`;
    // Build via DOM nodes so server-returned text (which can include
    // mysql error output echoing user SQL) is inserted as text, never HTML.
    const wrapper = document.createElement('div');
    wrapper.className = 'd-flex align-items-center';
    const icon = document.createElement('i');
    const iconName = type === 'success' ? 'check-circle'
                   : type === 'info' ? 'info-circle'
                   : type === 'warning' ? 'exclamation-triangle'
                   : 'exclamation-circle';
    icon.className = `fas fa-${iconName} me-2`;
    const msgSpan = document.createElement('span');
    msgSpan.textContent = message;
    const closeBtn = document.createElement('button');
    closeBtn.type = 'button';
    closeBtn.className = 'btn-close ms-auto';
    closeBtn.setAttribute('aria-label', 'Close');
    closeBtn.addEventListener('click', function () { notification.remove(); });
    wrapper.append(icon, msgSpan, closeBtn);
    notification.appendChild(wrapper);

    // The aria-live toast region lets screen readers announce updates.
    const region = document.getElementById('toast-region');
    (region || document.body).appendChild(notification);

    // Different timeouts based on type:
    // - error/danger/warning: 5 seconds
    // - success/info: 3 seconds
    const timeout = (type === 'error' || type === 'danger' || type === 'warning') ? 5000 : 3000;

    setTimeout(() => {
        if (notification.parentElement) {
            notification.remove();
        }
    }, timeout);
}

// Toggle a button's loading state: disabled with a spinner while an
// async request is in flight, original content restored afterwards.
function setButtonLoading(button, isLoading) {
    if (!button) return;
    if (isLoading) {
        if (button.dataset.loading === 'true') return;
        button.dataset.loading = 'true';
        button.dataset.originalHtml = button.innerHTML;
        const label = button.textContent.trim();
        button.innerHTML = '<i class="fas fa-spinner fa-spin"></i>' + (label ? ' ' + escapeHtmlAttr(label) : '');
        button.disabled = true;
    } else {
        if (button.dataset.loading !== 'true') return;
        delete button.dataset.loading;
        button.innerHTML = button.dataset.originalHtml || button.innerHTML;
        delete button.dataset.originalHtml;
        button.disabled = false;
    }
}

// Initialize Bootstrap tooltips
// Before DataTables replaces a page of rows: dispose their tooltips while the
// elements are still attached (afterwards they leak, and an open one stays
// on screen).
function disposeTableTooltips() {
    document.querySelectorAll('#proxywebtable [data-bs-toggle="tooltip"]').forEach(el => {
        bootstrap.Tooltip.getInstance(el)?.dispose();
    });
}

function initializeTooltips() {
    // Dispose of old tooltips first to prevent duplicates
    const oldTooltips = document.querySelectorAll('[data-bs-toggle="tooltip"]');
    oldTooltips.forEach(el => {
        const tooltip = bootstrap.Tooltip.getInstance(el);
        if (tooltip) {
            tooltip.dispose();
        }
    });

    // Initialize new tooltips
    const tooltipTriggerList = [].slice.call(document.querySelectorAll('[data-bs-toggle="tooltip"]'));
    tooltipTriggerList.map(function (tooltipTriggerEl) {
        return new bootstrap.Tooltip(tooltipTriggerEl, {
            trigger: 'hover',
            delay: { show: 500, hide: 100 }
        });
    });
}

// Set up keyboard shortcuts for table actions
function setupKeyboardShortcuts() {
    let focusedRow = null;

    // Handle keyboard shortcuts
    document.addEventListener('keydown', function(e) {
        // Don't trigger shortcuts if user is typing in an input/textarea
        if (e.defaultPrevented || e.ctrlKey || e.metaKey || e.altKey ||
            document.querySelector('.modal.show, dialog[open]') ||
            e.target.closest('input, textarea, select, [contenteditable], .CodeMirror')) {
            return;
        }

        // Don't trigger if currently editing a row
        if (currentlyEditing) {
            return;
        }

        // 'e' key - Edit focused row
        if (e.key === 'e' || e.key === 'E') {
            if (focusedRow) {
                const editBtn = focusedRow.querySelector('.edit-btn');
                if (editBtn && !editBtn.disabled) {
                    e.preventDefault();
                    editBtn.click();
                }
            }
        }

        // Delete or Backspace key - Delete focused row
        if (e.key === 'Delete' || e.key === 'Backspace') {
            if (focusedRow) {
                const deleteBtn = focusedRow.querySelector('.delete-btn');
                if (deleteBtn && !deleteBtn.disabled) {
                    e.preventDefault();
                    deleteBtn.click();
                }
            }
        }
    });

    // Track the hovered row and show the visual focus indicator.
    // Short-circuit when pointer stays within the same <tr> so moving
    // across cells does not re-scan the row or query the whole DOM.
    const tableEl = document.getElementById('proxywebtable');
    if (tableEl) {
        tableEl.addEventListener('mouseover', function(e) {
            const row = e.target.closest('tbody tr');
            if (!row || row === focusedRow) return;
            if (isValidDataRow(row)) {
                if (focusedRow) focusedRow.classList.remove('keyboard-focused');
                row.classList.add('keyboard-focused');
                focusedRow = row;
            }
        });

        tableEl.addEventListener('mouseleave', function() {
            if (focusedRow) {
                focusedRow.classList.remove('keyboard-focused');
                focusedRow = null;
            }
        });
    }
}

function executeProxySQLCommand(title, sql, onSuccess) {
    // Format SQL for display - one statement per line
    const formattedSql = sql.split(';')
        .filter(s => s.trim())
        .map(s => s.trim() + ';')
        .join('\n');

    // Populate modal with command details
    document.getElementById('modalCommandTitle').textContent = title;
    document.getElementById('modalSqlCommands').textContent = formattedSql;

    // Show the confirmation modal and execute on confirm
    bindModalConfirm(document.getElementById('proxysqlCommandModal'), 'confirmProxySQLCommand', function() {
        fetch('/api/execute_proxysql_command', {
            method: 'POST',
            headers: {
                'Content-Type': 'application/x-www-form-urlencoded',
                'X-CSRF-Token': getCsrfToken(),
            },
            // The page's own server: the session's last-visited
            // server can belong to another open tab.
            body: 'sql=' + encodeURIComponent(sql)
                + '&server=' + encodeURIComponent(PAGE_SERVER)
        })
        .then(parseJsonResponse)
        .then(data => {
            if (data.success) {
                showNotification(title + ' executed successfully!', 'success');
                if (typeof onSuccess === 'function') {
                    onSuccess();
                }
            } else {
                console.error('ProxySQL command failed:', data.error);
                showNotification(title + ' failed: ' + (data.error || 'unknown error'), 'error');
            }
        })
        .catch(error => {
            console.error('Error executing ProxySQL command:', error.message);
            showNotification(title + ' failed: ' + error.message, 'error');
        });
    }, hasLoadSave(sql));
}
