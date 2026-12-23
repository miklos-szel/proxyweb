/**
 * ProxyWeb Settings Editor JavaScript
 * Handles form management, dynamic server configuration, and UI interactions
 */

// All mutable page state in one place
const formState = {
    configData: {},
    revision: null,
    uiEdits: 0,              // bumped on every structured-form edit
    rawEdits: 0,             // bumped on every raw YAML edit
    serverCount: 0,
    nextServerIndex: 0,      // monotonically increasing; never decremented
    nextDsnIndex: {},        // per serverIndex; never decremented
    nextHideTableIndex: {},  // per section; never decremented
    nextSkipVarIndex: 0,     // monotonically increasing; never decremented
    nextMiscIndex: {},       // per misc type; never decremented
    miscCount: {},           // dynamic misc section counters
    dirty: false,            // true once the user edits anything not yet saved
    rawDirty: false,         // true when raw YAML textarea has unsaved edits
};

/**
 * Reject non-2xx responses so fetch .catch() handlers report HTTP errors.
 * If the error body is JSON with an `error` field (e.g. server-side
 * validation failures), include it in the message; otherwise (HTML error
 * pages from abort()) fall back to the bare status.
 */
async function jsonOrThrow(response) {
    if (!response.ok) {
        let detail = '';
        try {
            const body = await response.json();
            if (body && body.error) {
                detail = ': ' + body.error;
            }
        } catch (e) {
            // non-JSON error body — report status only
        }
        throw new Error('HTTP ' + response.status + detail);
    }
    return response.json();
}

/**
 * Initialize the settings page
 */
document.addEventListener('DOMContentLoaded', function() {
    loadConfig();
    setupFormHandlers();
    setupDirtyTracking();
});

/**
 * Record a user edit made by a structural control (add/remove server, DSN,
 * hide-table, skip-variable or misc entry). Typing is counted by the input
 * listeners; these controls change the DOM without any input event, so they
 * must bump uiEdits too, or a reload in flight would restore the old state
 * over them. Form population never calls this.
 */
function markUiDirty() {
    formState.dirty = true;
    formState.uiEdits++;
}

/**
 * Warn before leaving the page with unsaved edits. The flag is set by user
 * input on either editor and cleared on save, reset, and import.
 */
function setupDirtyTracking() {
    const uiForm = document.getElementById('settings-form');
    if (uiForm) {
        uiForm.addEventListener('input', event => {
            if (event.target.id === 'theme') return;
            formState.dirty = true;
            formState.uiEdits++;
            const section = event.target.closest('.ui-editor-section');
            if (section) section.dataset.changed = 'true';
        });
        uiForm.addEventListener('change', event => {
            if (event.target.id !== 'theme') { formState.dirty = true; formState.uiEdits++; }
        });
    }
    const rawTextarea = document.getElementById('settings-raw');
    if (rawTextarea) {
        rawTextarea.addEventListener('input', () => { formState.dirty = true; formState.rawDirty = true; formState.rawEdits++; });
        rawTextarea.addEventListener('change', () => { formState.dirty = true; formState.rawDirty = true; formState.rawEdits++; });
    }

    // Submitting the raw YAML form is a save — don't block the navigation
    const rawForm = document.querySelector('#raw-yaml form');
    if (rawForm) {
        rawForm.addEventListener('submit', () => { formState.dirty = false; formState.rawDirty = false; });
    }

    window.addEventListener('beforeunload', function(e) {
        if (formState.dirty) {
            e.preventDefault();
            e.returnValue = '';
        }
    });

    // Close Import modal on Escape
    document.addEventListener('keydown', function(e) {
        if (e.key === 'Escape') {
            const modal = document.getElementById('importModal');
            if (modal && modal.style.display === 'flex') {
                closeImportModal();
            }
        }
    });
}

function togglePasswordVisibility(inputId, button) {
    const input = document.getElementById(inputId);
    if (!input) return;
    const isHidden = input.type === 'password';
    input.type = isHidden ? 'text' : 'password';
    const icon = button && button.querySelector('i');
    if (icon) {
        icon.classList.toggle('fa-eye', !isHidden);
        icon.classList.toggle('fa-eye-slash', isHidden);
    }
}

/**
 * Fetches the current settings from the server and applies them to the UI.
 *
 * On success, stores the loaded configuration in the module-level state and updates the form to reflect it.
 * On failure, updates the UI with an error status indicating the configuration could not be loaded.
 */
function loadConfig(keepEditsSince = null) {
    fetch('/settings/load_ui/')
        .then(jsonOrThrow)
        .then(data => {
            if (data.success) {
                // Edits made while this reload was in flight win. Then the form
                // stays on the state it was edited from, so it keeps the revision
                // it was loaded or saved with: a later save must not pair a
                // newer revision with settings that do not include that revision.
                if (keepEditsSince !== null && formState.uiEdits !== keepEditsSince) return;
                formState.revision = data.revision;
                formState.configData = data.config;
                populateForm(data.config);
            }
        })
        .catch(error => {
            showSaveStatus('error', 'Error', 'Failed to load configuration');
        });
}

/**
 * Populate the settings editor UI from a configuration object.
 *
 * Resets relevant form sections and fills inputs for global settings, servers
 * (including DSNs and hide-tables), authentication, Flask settings, and misc
 * sections according to the provided config.
 *
 * @param {Object} config - Configuration object. Recognized optional keys:
 *   `global` (default_server, read_only, hide_tables), `servers` (map of
 *   serverName -> serverData), `auth` (admin_user, admin_password),
 *   `flask` (SECRET_KEY, SEND_FILE_MAX_AGE_DEFAULT, TEMPLATES_AUTO_RELOAD),
 *   and `misc` (map of miscType -> array of items).
 */
function populateForm(config) {
    // Global section — clear first so stale values don't persist on reset
    document.getElementById('global_default_server').value = '';
    document.getElementById('global_read_only').checked = false;
    document.getElementById('global_prod_warning').checked = true;
    document.getElementById('global_filter_tables').checked = false;
    document.getElementById('global_prod_confirm_load_save').checked = true;
    document.getElementById('global_readonly_hide_credentials').checked = true;
    document.getElementById('global_hide_tables_container').innerHTML = '';
    const skipVarsContainer = document.getElementById('global_skip_variables_container');
    if (skipVarsContainer) skipVarsContainer.innerHTML = '';
    formState.nextHideTableIndex = {};
    formState.nextSkipVarIndex = 0;

    if (config.global) {
        const global = config.global;

        if (global.default_server) {
            document.getElementById('global_default_server').value = global.default_server;
        }

        if (typeof global.read_only !== 'undefined') {
            document.getElementById('global_read_only').checked = global.read_only;
        }

        if (typeof global.prod_warning !== 'undefined') {
            document.getElementById('global_prod_warning').checked = Boolean(global.prod_warning);
        }

        if (typeof global.filter_tables !== 'undefined') {
            document.getElementById('global_filter_tables').checked = Boolean(global.filter_tables);
        }

        if (typeof global.prod_confirm_load_save !== 'undefined') {
            document.getElementById('global_prod_confirm_load_save').checked = Boolean(global.prod_confirm_load_save);
        }

        if (typeof global.readonly_hide_credentials !== 'undefined') {
            document.getElementById('global_readonly_hide_credentials').checked = Boolean(global.readonly_hide_credentials);
        }

        if (global.hide_tables && Array.isArray(global.hide_tables)) {
            global.hide_tables.forEach((table) => {
                addHideTable('global', table, false);
            });
        } else {
            addHideTable('global', '', false);
        }

        if (global.config_diff_skip_variable && Array.isArray(global.config_diff_skip_variable)) {
            global.config_diff_skip_variable.forEach((v) => {
                addGlobalSkipVariable(v, false);
            });
        }
    }

    // Servers section
    const serversContainer = document.getElementById('servers_container');
    if (serversContainer) serversContainer.innerHTML = '';
    formState.serverCount = 0;
    formState.nextServerIndex = 0;
    formState.nextDsnIndex = {};
    const serverCountInput = document.getElementById('server_count');
    if (serverCountInput) serverCountInput.value = 0;
    if (config.servers) {
        Object.keys(config.servers).forEach((serverName, index) => {
            addServer(serverName, config.servers[serverName]);
        });
    }

    // Auth section — clear first
    document.getElementById('auth_admin_user').value = '';
    document.getElementById('auth_admin_password').value = '';
    document.getElementById('auth_readonly_user').value = '';
    document.getElementById('auth_readonly_password').value = '';
    document.getElementById('auth_okta_enabled').checked = false;
    document.getElementById('auth_okta_issuer').value = '';
    document.getElementById('auth_okta_client_id').value = '';
    document.getElementById('auth_okta_client_secret').value = '';
    document.getElementById('auth_okta_admin_group').value = '';
    document.getElementById('auth_okta_readonly_group').value = '';
    document.getElementById('auth_okta_scopes').value = '';
    document.getElementById('auth_okta_disable_local_login').checked = false;

    if (config.auth) {
        const auth = config.auth;

        if (auth.admin_user) {
            document.getElementById('auth_admin_user').value = auth.admin_user;
        }


        if (auth.readonly_user) {
            document.getElementById('auth_readonly_user').value = auth.readonly_user;
        }


        if (auth.okta) {
            const okta = auth.okta;
            document.getElementById('auth_okta_enabled').checked = !!okta.enabled;
            document.getElementById('auth_okta_issuer').value = okta.issuer || '';
            document.getElementById('auth_okta_client_id').value = okta.client_id || '';
            // The client_secret is never sent to the browser; always leave the
            // field blank. An empty submit preserves the stored secret server-side.
            document.getElementById('auth_okta_client_secret').value = '';
            // Group settings accept a YAML list or a comma-separated string;
            // render lists as comma-separated text for the single input.
            const groupText = (v) => Array.isArray(v) ? v.join(', ') : (v || '');
            document.getElementById('auth_okta_admin_group').value = groupText(okta.admin_group);
            document.getElementById('auth_okta_readonly_group').value = groupText(okta.readonly_group);
            document.getElementById('auth_okta_scopes').value = okta.scopes || '';
            document.getElementById('auth_okta_disable_local_login').checked = !!okta.disable_local_login;
        }
    }

    // Flask section — clear first
    document.getElementById('flask_SECRET_KEY').value = '';
    document.getElementById('flask_SEND_FILE_MAX_AGE_DEFAULT').value = '';
    document.getElementById('flask_TEMPLATES_AUTO_RELOAD').checked = false;

    if (config.flask) {
        const flask = config.flask;

        if (flask.SECRET_KEY) {
            document.getElementById('flask_SECRET_KEY').value = flask.SECRET_KEY;
        }

        if (flask.SEND_FILE_MAX_AGE_DEFAULT !== undefined) {
            document.getElementById('flask_SEND_FILE_MAX_AGE_DEFAULT').value = flask.SEND_FILE_MAX_AGE_DEFAULT;
        }

        if (typeof flask.TEMPLATES_AUTO_RELOAD !== 'undefined') {
            document.getElementById('flask_TEMPLATES_AUTO_RELOAD').checked =
                flask.TEMPLATES_AUTO_RELOAD === 'True' || flask.TEMPLATES_AUTO_RELOAD === true;
        }
    }

    // Misc section - always include standard sections even when config.misc is empty
    const misc = (config.misc && typeof config.misc === 'object') ? config.misc : {};
    const miscContainer = document.getElementById('misc_sections_container');
    if (miscContainer) {
        miscContainer.innerHTML = ''; // Clear existing content

        const standardTypes = ['update_config', 'adhoc_report'];
        // Category names become element ids and handler arguments below; the
        // server only accepts identifiers, so skip anything else (hand edits).
        const existingTypes = Object.keys(misc).filter(k => Array.isArray(misc[k]) && /^[A-Za-z0-9_]+$/.test(k));
        const allTypes = [...new Set([...existingTypes, ...standardTypes])];

        allTypes.forEach(miscType => {
            createMiscSection(miscType);
            formState.miscCount[miscType] = 0;
            formState.nextMiscIndex[miscType] = 0;
            const items = Array.isArray(misc[miscType]) ? misc[miscType] : [];
            items.forEach(item => {
                addMiscCommand(miscType, item, false);
            });
        });
    }
}

/**
 * Add a new miscellaneous-items section to the settings UI for the given misc type.
 *
 * Appends a labeled section with an item container and an "Add Item" button to the
 * element with id "misc_sections_container". The section includes an icon chosen
 * from the misc type and a container with id `misc_{miscType}_container`.
 *
 * @param {string} miscType - The miscellaneous item category (e.g., "apply_config", "adhoc_report"); used to derive the section label, icon, and container id.
 */
function createMiscSection(miscType) {
    const container = document.getElementById('misc_sections_container');
    if (!container) return;

    // Convert misc type to readable label (e.g., "apply_config" -> "Apply Config")
    const label = miscType.split('_').map(word =>
        word.charAt(0).toUpperCase() + word.slice(1)
    ).join(' ');

    // Determine icon based on misc type
    let icon = 'fas fa-cog';
    if (miscType.includes('apply')) {
        icon = 'fas fa-play';
    } else if (miscType.includes('update')) {
        icon = 'fas fa-edit';
    } else if (miscType.includes('report') || miscType.includes('adhoc')) {
        icon = 'fas fa-chart-line';
    } else if (miscType.includes('config')) {
        icon = 'fas fa-cogs';
    }

    const sectionDiv = document.createElement('div');
    sectionDiv.className = 'form-group';
    sectionDiv.innerHTML = `
        <label>
            <i class="${icon}"></i> ${label}
        </label>
        <div id="misc_${miscType}_container"></div>
        <button type="button" class="btn btn-outline-primary btn-sm" onclick="addMiscCommand(${escapeHtmlAttr(JSON.stringify(miscType))}, null, true)" style="margin-top: 0.5rem;">
            <i class="fas fa-plus"></i> Add Item
        </button>
    `;

    container.appendChild(sectionDiv);
}

/**
 * Toggle the visible editor between the UI editor and the raw YAML editor.
 * @param {string} mode - If `'ui'`, show the UI editor; any other value shows the raw YAML editor.
 * @param {boolean} [reload=true] - When showing the raw editor, refill it from the saved config.
 */
function switchMode(mode, reload = true) {
    const uiEditor = document.getElementById('ui-editor');
    const rawYaml = document.getElementById('raw-yaml');
    const btnUiEditor = document.getElementById('btn-ui-editor');
    const btnRawYaml = document.getElementById('btn-raw-yaml');

    if (mode === 'ui') {
        uiEditor.style.display = 'block';
        rawYaml.style.display = 'none';
        btnUiEditor.classList.add('active');
        btnRawYaml.classList.remove('active');
    } else {
        uiEditor.style.display = 'none';
        rawYaml.style.display = 'block';
        btnRawYaml.classList.add('active');
        btnUiEditor.classList.remove('active');
        if (!reload || formState.rawDirty) return;
        // Refresh the textarea (and the revision it is saved against) with
        // the current saved config
        fetch('/settings/export/')
            .then(jsonOrThrow)
            .then(data => {
                // Edits typed while the request was in flight win.
                if (data.success && !formState.rawDirty) {
                    const editor = document.getElementById('settings-raw');
                    editor.value = data.yaml;
                    editor.form.elements.revision.value = data.revision;
                }
            });
    }
}

/**
 * Load a dated backup into the raw YAML editor for review. Nothing is
 * written until the user saves; the save is still checked against the
 * revision of the live file.
 */
function previewBackup(snapshot) {
    const load = async () => {
        const edits = formState.rawEdits;
        try {
            const response = await fetch('/settings/export/?snapshot=' + encodeURIComponent(snapshot));
            const data = await jsonOrThrow(response);
            if (formState.rawEdits !== edits) {
                showNotification('The YAML changed while the backup was loading; your edits were kept.', 'warning');
                return;
            }
            const editor = document.getElementById('settings-raw');
            editor.value = data.yaml;
            editor.form.elements.revision.value = data.revision;
            switchMode('raw', false);
            formState.rawDirty = true;
            formState.dirty = true;
        } catch (e) { showNotification(e.message, 'error'); }
    };
    if (!formState.rawDirty) return load();
    confirmAction('Replace unsaved YAML edits?',
        'Previewing ' + snapshot + ' replaces the unsaved text in the raw editor.', 'Preview backup', load);
}

/**
 * Toggle visibility of the collapsible section immediately after a header element.
 * This flips the header's `collapsed` CSS class so the associated content can be shown or hidden.
 * @param {HTMLElement} element - The header element whose next sibling is the collapsible content.
 */
function toggleSection(element) {
    const content = element.nextElementSibling;
    element.classList.toggle('collapsed');
}

/**
 * Create and insert a new server configuration card into the settings UI.
 *
 * If provided, `serverData` populates the card's fields and any DSN or hide-table entries.
 *
 * @param {string} [serverName] - Optional initial server name to set in the card.
 * @param {Object|null} [serverData] - Optional existing server configuration to populate the card.
 *   @param {boolean} [serverData.read_only] - If present, sets the read-only override checkbox.
 *   @param {Array<Object>} [serverData.dsn] - Array of DSN objects to populate DSN entries.
 *   @param {Array<string>} [serverData.hide_tables] - Array of table names to populate hide-table entries.
 * @returns {number} The assigned monotonic server index for the newly created card.
 */
function addServer(serverName = '', serverData = null, markDirty = false) {
    const container = document.getElementById('servers_container');
    const serverIndex = formState.nextServerIndex++;
    formState.serverCount++;
    if (markDirty) markUiDirty();

    const serverCard = document.createElement('div');
    serverCard.className = 'server-card';
    serverCard.id = `server-${serverIndex}`;

    serverCard.innerHTML = `
        <div class="server-card-header">
            <h5 class="server-card-title">
                <i class="fas fa-server"></i>
                Server Configuration
            </h5>
            <div class="server-card-actions">
                <button type="button" class="btn btn-outline-success btn-sm" onclick="testServerConnection(${serverIndex}, this)">
                    <i class="fas fa-plug"></i> Test Connection
                </button>
                <button type="button" class="btn btn-outline-info btn-sm server-collapse-btn" onclick="expandServer('server-${serverIndex}', this)">
                    <i class="fas fa-compress"></i> Collapse
                </button>
                <button type="button" class="btn btn-outline-danger btn-sm" onclick="removeServer('server-${serverIndex}')">
                    <i class="fas fa-trash"></i> Remove
                </button>
            </div>
        </div>

        <div class="form-group">
            <input type="hidden" name="server_${serverIndex}_source" value="${escapeHtmlAttr(serverName || '')}">
            <label for="server_${serverIndex}_environment">Environment</label>
            <select class="form-select mb-2" id="server_${serverIndex}_environment" name="server_${serverIndex}_environment">
                <option value="auto">Detect from name</option><option value="production">Production</option>
                <option value="staging">Staging</option><option value="test">Test</option><option value="development">Development</option>
            </select>
            <label for="server_${serverIndex}_name">Server Name</label>
            <input type="text" id="server_${serverIndex}_name" name="server_${serverIndex}_name"
                   class="form-control" placeholder="proxysql" value="${escapeHtmlAttr(serverName || '')}" />
        </div>

        <div class="form-group">
            <div class="checkbox-group">
                <input type="checkbox" id="server_${serverIndex}_read_only_override" name="server_${serverIndex}_read_only_override" />
                <label for="server_${serverIndex}_read_only_override">Override Read-Only Mode</label>
            </div>
        </div>

        <div class="form-group">
            <label>
                <i class="fas fa-database"></i> DSN Configuration
            </label>
            <div id="server_${serverIndex}_dsn_container"></div>
        </div>

        <div class="form-group">
            <label>
                <i class="fas fa-eye-slash"></i> Hide Tables (Optional)
            </label>
            <div id="server_${serverIndex}_hide_tables_container"></div>
            <button type="button" class="btn btn-outline-primary btn-sm" onclick="addHideTable('server_${serverIndex}', '', true)" style="margin-top: 0.5rem;">
                <i class="fas fa-plus"></i> Add Table
            </button>
        </div>
    `;

    container.appendChild(serverCard);

    // Add hidden input for server count
    let serverCountInput = document.getElementById('server_count');
    if (!serverCountInput) {
        serverCountInput = document.createElement('input');
        serverCountInput.type = 'hidden';
        serverCountInput.id = 'server_count';
        serverCountInput.name = 'server_count';
        serverCountInput.value = '0';
        document.getElementById('settings-form').appendChild(serverCountInput);
    }
    serverCountInput.value = formState.nextServerIndex;

    // Add first DSN by default
    addDSN(serverIndex);

    // Populate with existing data if provided
    if (serverData) {
        document.getElementById(`server_${serverIndex}_name`).value = serverName;

        document.getElementById(`server_${serverIndex}_environment`).value = serverData.environment || 'auto';
        if (serverData.read_only !== undefined) {
            document.getElementById(`server_${serverIndex}_read_only_override`).checked = serverData.read_only;
        }

        if (serverData.dsn && Array.isArray(serverData.dsn)) {
            const dsnContainer = document.getElementById(`server_${serverIndex}_dsn_container`);
            dsnContainer.innerHTML = '';
            serverData.dsn.forEach((dsn, dsnIndex) => {
                addDSN(serverIndex, dsn, dsnIndex);
            });
        }

        if (serverData.hide_tables && Array.isArray(serverData.hide_tables)) {
            const hideTablesContainer = document.getElementById(`server_${serverIndex}_hide_tables_container`);
            hideTablesContainer.innerHTML = '';
            serverData.hide_tables.forEach(table => {
                addHideTable(`server_${serverIndex}`, table);
            });
        }
    }

    return serverIndex;
}

/**
 * Remove the DOM card for a server and update the UI server count.
 *
 * If a server element with the provided id exists, it is removed from the DOM
 * and the global `formState.serverCount` is decremented; no action is taken if the
 * element is not found.
 *
 * @param {string} serverId - The DOM id of the server card to remove.
 */
function removeServer(serverId) {
    const serverCard = document.getElementById(serverId);
    if (serverCard) {
        serverCard.remove();
        formState.serverCount--;
        markUiDirty();
        // formState.nextServerIndex is not decremented; server_count input keeps the
        // highest-ever-assigned index + 1 so the backend's range() covers all
        // remaining entries even when they are non-sequential
    }
}

function testServerConnection(serverIndex, button) {
    const getVal = (field) => {
        const el = document.getElementById(`server_${serverIndex}_dsn_0_${field}`);
        return el ? el.value.trim() : '';
    };
    const payload = {
        host: getVal('host'),
        port: getVal('port') || '6032',
        user: getVal('user'),
        // Stored passwords are keyed by the saved name, which a rename changes.
        server: (document.querySelector(`[name="server_${serverIndex}_source"]`) || {}).value
            || document.getElementById(`server_${serverIndex}_name`).value,
        passwd: (document.getElementById(`server_${serverIndex}_dsn_0_passwd`) || {}).value || '',
        db: getVal('db') || 'main',
    };
    setButtonLoading(button, true);
    fetch('/settings/test_connection/', {
        method: 'POST',
        headers: {
            'Content-Type': 'application/json',
            'X-CSRF-Token': getCsrfToken(),
        },
        body: JSON.stringify(payload),
    })
    .then(jsonOrThrow)
    .then(data => {
        if (data.success) {
            showSaveStatus('success', 'Connection OK', data.message || 'Connected successfully');
        } else {
            showSaveStatus('error', 'Connection Failed', data.error || 'Could not connect');
        }
    })
    .catch(err => {
        showSaveStatus('error', 'Connection Failed', err.message);
    })
    .finally(() => {
        setButtonLoading(button, false);
    });
}

function expandServer(serverId, button) {
    const serverCard = document.getElementById(serverId);
    if (serverCard) {
        const collapsed = serverCard.dataset.collapsed === 'true';
        const nextCollapsed = !collapsed;
        serverCard.dataset.collapsed = String(nextCollapsed);
        const allFormGroups = serverCard.querySelectorAll('.form-group');
        allFormGroups.forEach(group => {
            group.style.display = nextCollapsed ? 'none' : 'block';
        });
        const btn = button || serverCard.querySelector('.server-collapse-btn');
        if (btn) {
            btn.innerHTML = nextCollapsed
                ? '<i class="fas fa-expand"></i> Expand'
                : '<i class="fas fa-compress"></i> Collapse';
        }
    }
}

/**
 * Create and insert a DSN configuration block for the specified server and return its assigned index.
 *
 * Appends a new DSN card to the server's DSN container in the DOM, ensures the server's monotonic
 * DSN index counter is updated, and refreshes the server's DSN count tracking.
 *
 * @param {number} serverIndex - The server's index identifying which server to attach the DSN to.
 * @param {Object|null} [dsnData=null] - Optional initial values for the DSN fields (keys: `host`, `port`, `user`, `passwd`, `db`).
 * @param {number|null} [dsnIndex=null] - Optional explicit index to assign to this DSN; when omitted a monotonic index is used.
 * @returns {number} The index assigned to the newly created DSN block.
 */
function addDSN(serverIndex, dsnData = null, dsnIndex = null) {
    const container = document.getElementById(`server_${serverIndex}_dsn_container`);
    if (!(serverIndex in formState.nextDsnIndex)) formState.nextDsnIndex[serverIndex] = 0;
    const index = dsnIndex !== null ? dsnIndex : formState.nextDsnIndex[serverIndex];
    formState.nextDsnIndex[serverIndex] = Math.max(formState.nextDsnIndex[serverIndex], index + 1);

    const dsnCard = document.createElement('div');
    dsnCard.className = 'dsn-card';
    dsnCard.id = `server_${serverIndex}_dsn_${index}`;

    dsnCard.innerHTML = `
        <div class="row">
            <div class="col-md-6">
                <div class="form-group">
                    <label for="server_${serverIndex}_dsn_${index}_host">Host</label>
                    <input type="text" id="server_${serverIndex}_dsn_${index}_host" name="server_${serverIndex}_dsn_${index}_host"
                           class="form-control" placeholder="host.docker.internal" />
                </div>
            </div>
            <div class="col-md-6">
                <div class="form-group">
                    <label for="server_${serverIndex}_dsn_${index}_port">Port</label>
                    <input id="server_${serverIndex}_dsn_${index}_port" name="server_${serverIndex}_dsn_${index}_port"
                           class="form-control" type="number" min="1" max="65535" placeholder="6032" />
                </div>
            </div>
        </div>

        <div class="row">
            <div class="col-md-6">
                <div class="form-group">
                    <label for="server_${serverIndex}_dsn_${index}_user">User</label>
                    <input type="text" id="server_${serverIndex}_dsn_${index}_user" name="server_${serverIndex}_dsn_${index}_user"
                           class="form-control" placeholder="radmin" />
                </div>
            </div>
            <div class="col-md-6">
                <div class="form-group">
                    <label for="server_${serverIndex}_dsn_${index}_passwd">Password</label>
                    <div class="input-group">
                        <input type="password" id="server_${serverIndex}_dsn_${index}_passwd" name="server_${serverIndex}_dsn_${index}_passwd"
                               class="form-control" placeholder="Unchanged if blank" autocomplete="new-password" />
                        <button type="button" class="btn btn-outline-secondary" onclick="togglePasswordVisibility('server_${serverIndex}_dsn_${index}_passwd', this)" aria-label="Toggle password visibility" title="Show/hide password">
                            <i class="fas fa-eye"></i>
                        </button>
                    </div>
                </div>
            </div>
        </div>

        <div class="form-group">
            <label for="server_${serverIndex}_dsn_${index}_db">Database</label>
            <input type="text" id="server_${serverIndex}_dsn_${index}_db" name="server_${serverIndex}_dsn_${index}_db"
                   class="form-control" placeholder="main" />
        </div>
    `;

    container.appendChild(dsnCard);

    // Update DSN count
    updateDSNCount(serverIndex);

    // Populate with existing data if provided
    if (dsnData) {
        Object.keys(dsnData).forEach(key => {
            const element = document.getElementById(`server_${serverIndex}_dsn_${index}_${key}`);
            if (element) {
                element.value = dsnData[key];
            }
        });
    }

    return index;
}


/**
 * Ensure the hidden DSN-count input exists for a server and set it to the server's monotonic DSN index.
 *
 * Creates a hidden input named `server_<serverIndex>_dsn_count` if missing and sets its value to the
 * monotonic next DSN index for the given server (or `0` if none), so backend range-processing covers
 * non-sequential DSN indices.
 *
 * @param {number|string} serverIndex - The server's index used to build the hidden input's id and name.
 */
function updateDSNCount(serverIndex) {
    let countInput = document.getElementById(`server_${serverIndex}_dsn_count`);
    if (!countInput) {
        countInput = document.createElement('input');
        countInput.type = 'hidden';
        countInput.id = `server_${serverIndex}_dsn_count`;
        countInput.name = `server_${serverIndex}_dsn_count`;
        document.getElementById('settings-form').appendChild(countInput);
    }
    // Use the monotonic counter so the backend's range() covers non-sequential indices
    countInput.value = formState.nextDsnIndex[serverIndex] || 0;
}

/**
 * Append a new hide-table input row to the specified section's hide-tables container.
 *
 * If a container with id `${section}_hide_tables_container` exists, this creates an `.array-item`
 * containing a text input (pre-filled with `value`) and a remove button, then appends it to the container.
 *
 * @param {string} section - The section prefix whose hide-tables container to target (used to build the container id).
 * @param {string} [value=''] - Initial value for the new hide-table input.
 */
function addHideTable(section, value = '', markDirty = false) {
    const containerId = `${section}_hide_tables_container`;
    const container = document.getElementById(containerId);

    if (!container) return;

    // Monotonic index prevents key collisions after removing an earlier entry
    if (!(section in formState.nextHideTableIndex)) {
        formState.nextHideTableIndex[section] = 0;
    }
    const index = formState.nextHideTableIndex[section]++;
    if (markDirty) markUiDirty();

    const item = document.createElement('div');
    item.className = 'array-item';
    item.innerHTML = `
        <input type="text" name="${section}_hide_tables_${index}" class="form-control"
               placeholder="table_name or regex" value="${escapeHtmlAttr(value)}" style="padding-right: 40px;" />
        <button type="button" class="array-item-remove" onclick="removeArrayItem(this)" aria-label="Remove table pattern">
            <i class="fas fa-times"></i>
        </button>
    `;

    container.appendChild(item);
}

function addGlobalSkipVariable(value = '', markDirty = false) {
    const container = document.getElementById('global_skip_variables_container');
    if (!container) return;

    const index = formState.nextSkipVarIndex++;
    if (markDirty) markUiDirty();

    const item = document.createElement('div');
    item.className = 'array-item';
    item.innerHTML = `
        <input type="text" name="global_skip_variables_${index}" class="form-control"
               placeholder="e.g. mysql-server_capabilities" value="${escapeHtmlAttr(value)}" style="padding-right: 40px;" />
        <button type="button" class="array-item-remove" onclick="removeArrayItem(this)" aria-label="Remove skip variable">
            <i class="fas fa-times"></i>
        </button>
    `;

    container.appendChild(item);
}

function removeArrayItem(button) {
    button.parentElement.remove();
    markUiDirty();
}

function addMiscCommand(type, data = null, markDirty = false) {
    const containerId = `misc_${type}_container`;
    const container = document.getElementById(containerId);

    if (!container) {
        return;
    }

    // Initialize counters for this type if they don't exist
    if (!formState.miscCount[type]) formState.miscCount[type] = 0;
    if (!formState.nextMiscIndex[type]) formState.nextMiscIndex[type] = 0;

    const index = formState.nextMiscIndex[type]++;
    formState.miscCount[type]++;
    if (markDirty) markUiDirty();

    // Create hidden counter if it doesn't exist
    let counter = document.getElementById(`misc_${type}_count`);
    if (!counter) {
        counter = document.createElement('input');
        counter.type = 'hidden';
        counter.id = `misc_${type}_count`;
        counter.name = `misc_${type}_count`;
        counter.value = '0';
        document.getElementById('settings-form').appendChild(counter);
    }
    counter.value = formState.nextMiscIndex[type];

    const item = document.createElement('div');
    item.className = 'array-item';
    item.innerHTML = `
        <div class="form-group">
            <label for="misc_${type}_${index}_title">Title</label>
            <input type="text" id="misc_${type}_${index}_title" name="misc_${type}_${index}_title"
                   class="form-control" placeholder="Command Title" />
        </div>

        <div class="form-group">
            <label for="misc_${type}_${index}_info">Info</label>
            <textarea id="misc_${type}_${index}_info" name="misc_${type}_${index}_info"
                      class="form-control" placeholder="Description (use \\n for new lines)" rows="2"></textarea>
        </div>

        <div class="form-group">
            <label for="misc_${type}_${index}_sql">SQL Command</label>
            <textarea id="misc_${type}_${index}_sql" name="misc_${type}_${index}_sql"
                      class="form-control" placeholder="SQL command or query" rows="3"></textarea>
        </div>

        <button type="button" class="array-item-remove" onclick="removeMiscCommand(this, ${escapeHtmlAttr(JSON.stringify(type))})" aria-label="Remove item">
            <i class="fas fa-times"></i>
        </button>
    `;

    container.appendChild(item);

    // Populate with existing data if provided
    if (data) {
        document.getElementById(`misc_${type}_${index}_title`).value = data.title || '';
        document.getElementById(`misc_${type}_${index}_info`).value = data.info || '';
        document.getElementById(`misc_${type}_${index}_sql`).value = data.sql || '';
    }
}

/**
 * Remove a misc command/query UI block and update its counters.
 *
 * Removes the misc item that contains the given remove button from the DOM
 * and decrements the visible item count for the specified misc `type`.
 * Note: `formState.nextMiscIndex[type]` is intentionally not decremented; the hidden
 * counter preserves the highest-ever-assigned index + 1 so the backend's
 * range() covers any non-sequential remaining entries.
 *
 * @param {HTMLElement} button - The remove button element inside the misc item to delete.
 * @param {string} type - The misc command type whose count should be decremented.
 */
function removeMiscCommand(button, type) {
    button.parentElement.remove();
    formState.miscCount[type]--;
    markUiDirty();
    // formState.nextMiscIndex[type] is not decremented; the hidden counter keeps the
    // highest-ever-assigned index + 1 so the backend's range() covers all
    // remaining entries even when they are non-sequential
}

/**
 * Setup form submission handlers
 */
function setupFormHandlers() {
    const form = document.getElementById('settings-form');
    if (form) {
        form.addEventListener('submit', function(e) {
            e.preventDefault();
            if (!formState.revision) return showNotification('Reload settings before saving.', 'error');
            const groups = [...form.querySelectorAll('.ui-editor-section')].filter(section =>
                section.dataset.changed).map(section => section.querySelector('h4')?.innerText.trim());
            confirmAction('Save configuration?', 'Review changes in ' + (groups.join(', ') || 'server or list settings') +
                '. Authentication changes require signing in again.', 'Save', saveSettings);
        });
    }
}

/**
 * Submit the current settings form to the server and update the UI status based on the response.
 *
 * Sends the data from the form with id "settings-form" to the server endpoint for saving and
 * displays success or error messages using the page's status UI.
 */
function saveSettings() {
    const form = document.getElementById('settings-form');
    const formData = new FormData(form);
    // The edit count the submitted values correspond to; anything counted
    // after this was typed while the request was pending.
    const editsAtSubmit = formState.uiEdits;
    formData.set('revision', formState.revision);
    const submitBtn = form.querySelector('button[type="submit"]');

    setButtonLoading(submitBtn, true);

    fetch('/settings/ui_save/', {
        method: 'POST',
        headers: {
            'X-CSRF-Token': getCsrfToken(),
        },
        body: formData
    })
    .then(jsonOrThrow)
    .then(data => {
        if (data.success) {
            formState.rawDirty = false;
            formState.revision = data.revision;
            if (formState.uiEdits === editsAtSubmit) {
                formState.dirty = false;
                // Reload to clear the password fields and refresh the form.
                loadConfig(editsAtSubmit);
            } else {
                // Edited while saving: keep those edits and leave the form
                // unsaved. The revision is that of our own save, which they
                // were made on top of, so saving them again is checked against it.
                formState.dirty = true;
            }
            showSaveStatus('success', 'Success!', 'Your settings have been saved successfully');
        } else {
            showSaveStatus('error', 'Error', data.error || 'Failed to save settings');
        }
    })
    .catch(error => {
        showSaveStatus('error', 'Error', 'Failed to save settings: ' + error.message);
    })
    .finally(() => {
        setButtonLoading(submitBtn, false);
    });
}

/**
 * Show a save status message. Thin wrapper around the shared toast helper
 * in base.html (kept under its old name so all call sites stay unchanged).
 *
 * @param {string} type - One of `'success'`, `'error'`, or any other value interpreted as `'info'`.
 * @param {string} title - Short title text.
 * @param {string} message - Detailed message text.
 */
function showSaveStatus(type, title, message) {
    const toastType = type === 'success' ? 'success' : type === 'error' ? 'error' : 'info';
    showNotification(title + ' — ' + message, toastType);
}

/**
 * Fetches the server-side configuration as YAML and initiates a browser download.
 *
 * If the export succeeds, a timestamped file (e.g. `config-20260612-143205.yml`,
 * name generated server-side) is downloaded containing the YAML.
 * On failure, a UI error status is shown.
 */
function exportConfig() {
    fetch('/settings/export/')
        .then(jsonOrThrow)
        .then(data => {
            if (data.success) {
                const filename = data.filename || 'config.yml';
                const blob = new Blob([data.yaml], { type: 'text/yaml' });
                const url = URL.createObjectURL(blob);
                const a = document.createElement('a');
                a.href = url;
                a.download = filename;
                a.click();
                URL.revokeObjectURL(url);

                showSaveStatus('success', 'Export Complete', 'Configuration has been exported to ' + filename);
            } else {
                showSaveStatus('error', 'Export Failed', data.error || 'Failed to export configuration');
            }
        })
        .catch(error => {
            showSaveStatus('error', 'Export Failed', 'Failed to export configuration');
        });
}

/**
 * Displays the import modal dialog.
 *
 * Makes the DOM element with id "importModal" visible.
 */
function showImportModal() {
    const modal = document.getElementById('importModal');
    modal.style.display = 'flex';
}

/**
 * Hide the import modal and clear its YAML input.
 *
 * Hides the element with id "importModal" and resets the value of the textarea/input
 * with id "importYamlContent" to an empty string.
 */
function closeImportModal() {
    const modal = document.getElementById('importModal');
    modal.style.display = 'none';
    document.getElementById('importYamlContent').value = '';
}

/**
 * Import YAML configuration provided in the import modal and apply it on the server.
 *
 * Reads YAML from the import textarea, validates it is not empty, and posts it to /settings/import/
 * (including an `X-CSRF-Token` header if a meta token is present). On success, shows a success status,
 * closes the import modal, and reloads the page after 1.5 seconds. On failure, shows an error status
 * using the server-provided message or the network error message.
 */
function importConfig() {
    const yamlContent = document.getElementById('importYamlContent').value;

    if (!yamlContent.trim()) {
        showSaveStatus('error', 'Error', 'Please paste YAML content to import');
        return;
    }

    const formData = new FormData();
    formData.append('yaml_content', yamlContent);
    // No revision loaded (e.g. the editor could not parse a broken file):
    // send none rather than the text "null", which the server would answer
    // with a 409. Importing is how a broken file gets replaced.
    if (formState.revision) formData.set('revision', formState.revision);

    const importBtn = document.getElementById('importConfirmBtn');
    setButtonLoading(importBtn, true);

    fetch('/settings/import/', {
        method: 'POST',
        headers: {
            'X-CSRF-Token': getCsrfToken(),
        },
        body: formData
    })
    .then(jsonOrThrow)
        .then(data => {
            if (data.success) {
                formState.dirty = false;
                showSaveStatus('success', 'Import Complete', 'Configuration has been imported successfully');
                closeImportModal();

                // Reload the page to refresh all data
                setTimeout(() => {
                    window.location.reload();
                }, 1500);
            } else {
                showSaveStatus('error', 'Import Failed', data.error || 'Failed to import configuration');
                setButtonLoading(importBtn, false);
            }
        })
        .catch(error => {
            showSaveStatus('error', 'Import Failed', 'Failed to import configuration: ' + error.message);
            setButtonLoading(importBtn, false);
        });
}

/**
 * Restore the form to the originally loaded configuration after user confirmation.
 *
 * Asks for confirmation via the shared modal; if confirmed, reloads the original
 * configuration into the form and displays a success status message.
 */
function resetForm() {
    confirmAction(
        'Reset Settings Form',
        'Are you sure you want to reset all changes? This will reload the original configuration.',
        'Reset',
        function() {
            loadConfig();
            formState.dirty = false;
            showSaveStatus('success', 'Reset Complete', 'Form has been reset to original values');
        }
    );
}
