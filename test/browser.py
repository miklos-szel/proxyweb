"""Browser acceptance checks for the isolated Compose test stack."""
import os
import re
from pathlib import Path
from playwright.sync_api import sync_playwright, expect

URL = os.getenv('PROXYWEB_URL', 'http://127.0.0.1:5000')
AXE = Path(__file__).resolve().parents[1] / 'node_modules/axe-core/axe.min.js'


def audit(page, screen, include=None):
    page.mouse.move(1, 1)
    page.wait_for_timeout(350)  # let hover and focus transitions finish before contrast checks
    # Paused transitions in Firefox can leave Animation.finished pending forever.
    page.evaluate('''() => {
        for (const animation of document.getAnimations()) {
            if (animation.playbackRate && Number.isFinite(animation.effect?.getComputedTiming().endTime)) {
                animation.finish();
            }
        }
    }''')
    page.add_script_tag(path=str(AXE))
    findings = page.evaluate("""async include => (await axe.run(include ? {include} : document, {
        runOnly: {type:'tag', values:['wcag2a', 'wcag2aa','wcag21a','wcag21aa','wcag22aa']}
    })).violations.map(v => [v.id,v.impact,v.nodes.slice(0,12).map(n=>[n.target,n.failureSummary])])""", include)
    if findings:
        print(screen, findings, flush=True)
    return findings


def save_raw_yaml(page, edit):
    """Apply ``edit`` (str -> str) to config.yml through the raw YAML editor
    and return the text it replaced."""
    page.goto(URL + '/settings/edit/')
    page.click('#btn-raw-yaml')
    editor = page.locator('#settings-raw')
    expect(editor).to_be_visible()
    original = editor.input_value()
    editor.fill(edit(original))
    page.click('#raw-yaml button[type=submit]')
    page.wait_for_load_state()
    expect(page.locator('body')).not_to_contain_text('Configuration not saved')
    return original


def check_load_save_gate(page, typed_name_expected):
    """LOAD/SAVE asks for the typed server name only on a production server
    with global.prod_confirm_load_save on (the default)."""
    page.evaluate("executeProxySQLCommand('Load MySQL Servers to Runtime', 'LOAD MYSQL SERVERS TO RUNTIME')")
    modal = page.locator('#proxysqlCommandModal')
    expect(modal).to_be_visible()
    # Fully open (Cancel gets focus on shown.bs.modal); Bootstrap ignores
    # Escape while the opening transition runs.
    expect(modal.locator('.modal-footer [data-bs-dismiss]')).to_be_focused()
    confirm = page.locator('#confirmProxySQLCommand')
    if typed_name_expected:
        expect(confirm).to_be_disabled()
        modal.locator('.modal-body input').fill('wrong-server')
        expect(confirm).to_be_disabled()
        modal.locator('.modal-body input').fill('proxysql_mysql')
        expect(confirm).to_be_enabled()
    else:
        expect(modal.locator('.modal-body input')).to_have_count(0)
        expect(confirm).to_be_enabled()
    page.keyboard.press('Escape')
    expect(modal).to_be_hidden()


def exercise(browser, mobile):
    page = browser.new_page(viewport={'width': 390 if mobile else 1440, 'height': 850})
    errors = []
    failures = []
    page.on('pageerror', lambda error: errors.append(str(error)))
    page.set_default_timeout(6000)
    page.goto(URL + '/login')
    expect(page.locator('body')).to_contain_text('Default credentials detected')
    failures.extend(audit(page, 'login'))
    page.fill('#username', 'admin')
    page.fill('#password', 'admin42')
    page.click('.btn-login')
    page.wait_for_url(URL + '/')
    # No server overview, context bar or shortcut guide.
    expect(page.locator('.overview, .workspace-context, #shortcutGuide')).to_have_count(0)
    failures.extend(audit(page, 'home'))
    page.goto(URL + '/proxysql_mysql/main/mysql_servers/')
    page.wait_for_selector('.delete-btn')
    expect(page.locator('.current-location')).to_contain_text('main / mysql_servers')
    if mobile:
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), 'mobile page overflow'
    assert page.evaluate("csvEscapeCell('-1') === '-1' && csvEscapeCell('=1+1') === \"'=1+1\""), \
        'CSV export must keep numbers and neutralise formulas'
    page.locator('.edit-btn').first.click()
    page.click('.save-row-btn')
    expect(page.locator('tr.editing')).to_have_count(0)
    expect(page.locator('tr:has(.edit-btn) :is(input, select, textarea)')).to_have_count(0)
    page.locator('.delete-btn').first.click()
    cancel = page.locator('#deleteRowModal .modal-footer [data-bs-dismiss]')
    expect(cancel).to_be_focused()
    expect(page.locator('#deleteTarget')).to_contain_text('mysql_servers')
    expect(page.locator('#deleteRowModal .modal-body input')).to_have_count(0)
    page.keyboard.press('Enter')
    expect(page.locator('#deleteRowModal')).to_be_hidden()
    expect(page.locator('.delete-btn').first).to_be_focused()
    # Columns: hide one, then Reset columns brings it back.
    headers = page.locator('#proxywebtable thead th:not(.actions-header)')
    visible = headers.evaluate_all('hs => hs.filter(h => !h.hidden).length')
    page.click('button:has-text("Columns")')
    page.locator('#columnOptions input[type=checkbox]').first.uncheck()
    assert headers.evaluate_all('hs => hs.filter(h => !h.hidden).length') == visible - 1
    page.click('#columnOptions button:has-text("Reset columns")')
    assert headers.evaluate_all('hs => hs.filter(h => !h.hidden).length') == visible
    page.keyboard.press('Escape')
    # A non-SELECT opens the review dialog with formatted SQL and no typed name.
    page.click('#sqlEditorToggle')
    page.evaluate("window.sqlEditor.setValue('DELETE FROM mysql_servers WHERE 1=0'); window.sqlEditor.focus()")
    page.keyboard.press('Control+Enter')
    body = page.locator('#confirmActionBody')
    expect(body).to_contain_text('DELETE FROM')
    expect(body).to_have_class(re.compile('modal-sql-pre'))
    assert '\n' in body.text_content(), 'review dialog should show formatted, multi-line SQL'
    expect(page.locator('#confirmActionModal .modal-body input')).to_have_count(0)
    expect(page.locator('#confirmActionModal .modal-footer [data-bs-dismiss]')).to_be_focused()
    page.keyboard.press('Escape')
    expect(page.locator('#confirmActionModal')).to_be_hidden()
    check_load_save_gate(page, typed_name_expected=False)
    page.evaluate("window.sqlEditor.setValue('SELECT 1')")
    page.click('#formatQuery')
    failures.extend(audit(page, 'editor'))
    page.click('#sqlEditorForm button[type=submit]')
    expect(page.locator('.alert-success')).to_contain_text('rows returned')
    page.goto(URL + '/settings/edit/')
    page.wait_for_selector('#server_0_name', state='attached')
    assert not page.locator('#auth_admin_password').input_value()
    expect(page.locator('#global_prod_confirm_load_save')).to_be_checked()
    page.select_option('#theme', 'dark')
    expect(page.locator('html')).to_have_attribute('data-bs-theme', 'dark')
    failures.extend(audit(page, 'settings dark'))
    # Raw YAML opens directly: no reveal prompt.
    page.click('#btn-raw-yaml')
    expect(page.locator('#confirmActionModal')).to_be_hidden()
    expect(page.locator('#settings-raw')).to_have_value(re.compile('servers:'))
    # Production server: LOAD/SAVE needs the typed name, row edits do not;
    # with prod_confirm_load_save off, LOAD/SAVE doesn't either.
    mark_prod = lambda text: text.replace('  proxysql_mysql:\n', '  proxysql_mysql:\n    environment: production\n', 1)
    original = save_raw_yaml(page, mark_prod)
    try:
        page.goto(URL + '/proxysql_mysql/main/mysql_servers/')
        page.wait_for_selector('.edit-btn')
        check_load_save_gate(page, typed_name_expected=True)
        page.locator('.edit-btn').first.click()
        page.click('.save-row-btn')
        expect(page.locator('tr.editing')).to_have_count(0)
        expect(page.locator('#confirmActionModal')).to_be_hidden()
        save_raw_yaml(page, lambda _: mark_prod(original).replace(
            'global:\n', 'global:\n  prod_confirm_load_save: false\n', 1))
        page.goto(URL + '/proxysql_mysql/main/mysql_servers/')
        page.wait_for_selector('.edit-btn')
        check_load_save_gate(page, typed_name_expected=False)
    finally:
        save_raw_yaml(page, lambda _: original)
    page.goto(URL + '/proxysql_mysql/config_diff/')
    expect(page.locator('#total-tables')).not_to_have_text('-')
    failures.extend(audit(page, 'config diff'))
    page.uncheck('#changesOnly')
    expect(page.locator('#changesOnly')).not_to_be_checked()
    page.goto(URL + '/proxysql_mysql/main/mysql_servers/')
    failures.extend(audit(page, 'table dark'))
    assert not errors, errors
    page.close()
    return failures


def signed_in(browser, theme='light', width=1440):
    ctx = browser.new_context(viewport={'width': width, 'height': 900})
    ctx.add_init_script(f"localStorage.setItem('proxyweb.theme', '{theme}')")
    page = ctx.new_page()
    page.set_default_timeout(8000)
    page.goto(URL + '/login')
    page.fill('#username', 'admin')
    page.fill('#password', 'admin42')
    page.click('.btn-login')
    page.wait_for_url(URL + '/')
    return ctx, page


XSS = '<img src=x onerror="window.__xss=1">'


def regressions(browser):
    """One check per bug found by the walkthrough and the code reviews, so
    none of them comes back. Returns axe findings for dark-theme states."""
    findings = []
    ctx, page = signed_in(browser)
    errors = []
    page.on('pageerror', lambda error: errors.append(str(error)))

    # Stored XSS: server-side table cells were inserted as HTML, and the
    # catch-all renderer overrode digest_text's escaping.
    def inject(route):
        response = route.fetch()
        body = response.json()
        if body.get('data'):
            body['data'][0] = [XSS] * len(body['data'][0])
        route.fulfill(response=response, json=body)
    page.route('**/api/table_data*', inject)
    page.goto(URL + '/proxysql_mysql/stats/stats_mysql_query_digest/')
    page.wait_for_selector('#proxywebtable tbody tr td:not(.dataTables_empty)')
    page.wait_for_timeout(300)
    assert page.evaluate('window.__xss') is None, 'server-side cell value executed as HTML'
    assert page.locator('#proxywebtable tbody img').count() == 0, 'server-side cell value rendered as an element'
    assert XSS in page.locator('#proxywebtable tbody tr').first.inner_text(), 'escaped value is shown as text'
    page.unroute('**/api/table_data*')

    # Tooltips of replaced rows leaked (and an open one stayed on screen).
    page.evaluate("""() => {
        const el = document.querySelector('#proxywebtable tbody td');
        el.setAttribute('data-bs-toggle', 'tooltip'); el.title = 'probe';
        new bootstrap.Tooltip(el).show();
    }""")
    page.wait_for_selector('.tooltip')
    page.evaluate("$('#proxywebtable').DataTable().page('next').draw('page')")
    page.wait_for_timeout(800)
    assert page.locator('.tooltip').count() == 0, 'tooltip of a replaced row left on screen'

    # Editor scripts must not block the first paint.
    for src in ('codemirror/lib/codemirror.js', 'codemirror/mode/sql/sql.js', 'sql-formatter/dist/sql-formatter.min.js'):
        assert page.locator(f'script[src*="{src}?v="][defer]').count() == 1, f'{src} is not deferred'

    # SQL splitting follows SQLite (ProxySQL admin) rules; LOAD/SAVE is found
    # after comments; review text keeps ';' inside values.
    page.goto(URL + '/proxysql_mysql/main/mysql_servers/')
    page.wait_for_selector('.edit-btn')
    checks = page.evaluate("""() => [
        hasLoadSave("/* x */ LOAD MYSQL SERVERS TO RUNTIME"),
        hasLoadSave("UPDATE mysql_query_rules SET match_pattern = '^/foo\\\\'; LOAD MYSQL QUERY RULES TO RUNTIME"),
        hasLoadSave("UPDATE t SET c = '; LOAD x'"),
        statementPerLine("UPDATE t SET c = 'a;b'; SELECT 1")]""")
    assert checks == [True, True, False, "UPDATE t SET c = 'a;b';\nSELECT 1;"], checks

    # Keyboard: editing focuses the row; Escape cancels and returns focus.
    page.locator('.edit-btn').first.click()
    assert page.evaluate("!!document.activeElement.closest('tr.editing')"), 'edit mode did not focus the row'
    page.keyboard.press('Escape')
    expect(page.locator('tr.editing')).to_have_count(0)
    assert page.evaluate("document.activeElement.classList.contains('edit-btn')"), 'focus not returned to Edit'
    # Export CSV while editing would include hidden columns.
    page.locator('.edit-btn').first.click()
    page.locator('button', has_text='Export CSV').click()
    expect(page.locator('#toast-region')).to_contain_text('before exporting')
    page.locator('tr.editing .cancel-row-btn').click()
    expect(page.locator('tr.editing')).to_have_count(0)

    # Quick Queries submenus work from the keyboard and keep aria-expanded in sync.
    page.click('#sqlEditorToggle') if not page.locator('#sqlEditorCollapse.show').count() else None
    page.click('#quickQueriesBtn')
    trigger = page.locator('ul[aria-labelledby="quickQueriesBtn"] .dropdown-submenu > .has-submenu').first
    trigger.focus()
    page.keyboard.press('ArrowRight')
    page.wait_for_timeout(200)
    assert page.evaluate("!!document.activeElement.closest('.submenu')"), 'ArrowRight did not enter the submenu'
    assert trigger.get_attribute('aria-expanded') == 'true'
    page.keyboard.press('ArrowLeft')
    assert page.evaluate("document.activeElement.classList.contains('has-submenu')"), 'ArrowLeft did not return'
    assert trigger.get_attribute('aria-expanded') == 'false'
    page.keyboard.press('Escape')

    # After a SELECT the result rows are on screen.
    page.evaluate("""() => { const f = document.getElementById('sqlEditorForm');
        f.elements.sql.value = 'SELECT hostgroup_id, hostname, status FROM mysql_servers';
        HTMLFormElement.prototype.submit.call(f); }""")
    page.wait_for_load_state()
    page.wait_for_timeout(500)
    assert page.evaluate("document.querySelector('#proxywebtable tbody').getBoundingClientRect().bottom <= innerHeight"), \
        'query result rows below the fold'
    assert page.locator('.alert-success pre').count() == 0, 'success box repeats the query again'

    # Config diff: the comparison columns stay first (sticky CSS pins 1-3);
    # inline handler arguments are JSON-encoded so a quote cannot escape.
    page.goto(URL + '/proxysql_mysql/config_diff/')
    expect(page.locator('#total-tables')).not_to_have_text('-')
    page.wait_for_selector('.unified-config-table')
    heads = page.locator('.unified-config-table').first.locator('thead th')
    assert [heads.nth(i).inner_text().strip() for i in range(4)] == ['Disk', 'Memory', 'Runtime', 'Change']
    assert heads.nth(0).evaluate("e => getComputedStyle(e).position") == 'sticky'
    probe = "x');window.__xss=1;//\"'"
    result = page.evaluate("""probe => { const d = document.createElement('div');
        d.innerHTML = `<button onclick="window.__arg = (${jsArg(probe)})">b</button>`;
        d.firstChild.click(); return [window.__xss || null, window.__arg]; }""", probe)
    assert result == [None, probe], result

    # Saving skip variables with no revision loaded (the diff failed or has not
    # finished) must send no If-Match: the text "undefined" was a spurious 409.
    sent = []
    def record_save(route):
        sent.append(route.request.headers)
        route.fulfill(json={'success': True})
    page.route('**/api/update_config_skip_variables', record_save)
    page.evaluate("window.configRevision = undefined; persistSkipVariables(['probe'], 'probe saved')")
    page.wait_for_function('window.configDiffSkipVariables && window.configDiffSkipVariables.includes("probe")')
    page.evaluate("window.configRevision = 'rev-1'; persistSkipVariables(['probe'], 'probe saved')")
    page.wait_for_function('window.configRevision === "rev-1"')
    page.wait_for_timeout(300)
    page.unroute('**/api/update_config_skip_variables')
    assert 'if-match' not in sent[0], sent[0]
    assert sent[1].get('if-match') == 'rev-1', sent[1]

    # A warning toast is amber, not the red of an error, and readable.
    page.evaluate("showNotification('Heads up', 'warning'); showNotification('Failed', 'error')")
    expect(page.locator('.notification-toast.alert-warning')).to_have_count(1)
    background = lambda kind: page.locator(f'.notification-toast.alert-{kind}').last.evaluate(
        'e => getComputedStyle(e).backgroundColor')
    assert background('warning') != background('danger'), 'warning toast looks like an error'
    findings.extend(audit(page, 'regressions light toasts', include=[['#toast-region']]))
    ctx.close()

    # Settings: Test Connection looks up the stored password under the saved
    # name, even after the name field was edited.
    ctx, page = signed_in(browser)
    page.goto(URL + '/settings/edit/')
    page.wait_for_selector('#server_0_name', state='attached')
    original = page.locator('#server_0_name').input_value()
    if not page.locator('#server_0_name').is_visible():   # server cards start expanded
        page.locator('.server-collapse-btn').first.click()
    page.fill('#server_0_name', original + '_renamed')
    with page.expect_request('**/settings/test_connection/') as request:
        page.locator('button', has_text='Test Connection').first.click()
    assert request.value.post_data_json['server'] == original, request.value.post_data_json
    page.goto(URL + '/settings/edit/')   # discard the rename
    page.wait_for_selector('#server_0_name', state='attached')

    # Import with no revision loaded sends none: the text "null" was a spurious
    # 409 on exactly the page used to replace a broken file.
    bodies = []
    def record_import(route):
        bodies.append(route.request.post_data or '')
        route.fulfill(json={'success': False, 'error': 'probe'})
    page.route('**/settings/import/', record_import)
    page.evaluate("document.getElementById('importYamlContent').value = 'a: 1'")
    page.evaluate("formState.revision = null; importConfig()")
    page.wait_for_function('document.querySelectorAll("#importConfirmBtn[disabled]").length === 0')
    page.evaluate("formState.revision = 'rev-1'; importConfig()")
    page.wait_for_timeout(500)
    page.unroute('**/settings/import/')
    assert 'name="revision"' not in bodies[0], bodies[0]
    assert 'name="revision"' in bodies[1] and 'rev-1' in bodies[1], bodies[1]

    # Structural controls count as edits (a reload in flight must not restore the
    # old state over them); filling the form from a config must not.
    edits = page.evaluate('formState.uiEdits')
    page.evaluate("addGlobalSkipVariable('probe_var', true)")
    assert page.evaluate('formState.uiEdits') == edits + 1, 'adding a list entry is not counted as an edit'
    page.evaluate("removeArrayItem(document.querySelector('#global_skip_variables_container .array-item button'))")
    assert page.evaluate('formState.uiEdits') == edits + 2, 'removing a list entry is not counted as an edit'
    page.evaluate('populateForm(formState.configData)')
    assert page.evaluate('formState.uiEdits') == edits + 2, 'populating the form counted as an edit'

    # A reload that is skipped because of newer edits must not hand the form
    # the reloaded revision (it would pair it with settings that lack it).
    def newer_revision(route):
        body = route.fetch().json()
        body['revision'] = 'newer-rev'
        route.fulfill(json=body)
    page.route('**/settings/load_ui/', newer_revision)
    page.evaluate("formState.revision = 'mine'; loadConfig(formState.uiEdits - 1)")
    page.wait_for_timeout(500)
    assert page.evaluate('formState.revision') == 'mine', 'skipped reload replaced the revision'
    page.evaluate('loadConfig(formState.uiEdits)')
    page.wait_for_function("formState.revision === 'newer-rev'")
    page.unroute('**/settings/load_ui/')

    # Edits typed while a save is pending stay, and the form stays unsaved.
    def save_with_concurrent_edit(route):
        page.evaluate('formState.uiEdits++')
        route.fulfill(json={'success': True, 'revision': 'saved-rev'})
    page.route('**/settings/ui_save/', save_with_concurrent_edit)
    page.evaluate('formState.dirty = false; saveSettings()')
    page.wait_for_function("formState.revision === 'saved-rev'")
    assert page.evaluate('formState.dirty') is True, 'edits made during the save were marked as saved'
    page.route('**/settings/ui_save/', lambda route: route.fulfill(json={'success': True, 'revision': 'saved-rev-2'}))
    page.evaluate('saveSettings()')
    # Not the revision: a clean save reloads the real one, which may already
    # have replaced 'saved-rev-2'. This times out if the form stays dirty.
    page.wait_for_function('formState.dirty === false')
    page.unroute('**/settings/ui_save/')
    page.evaluate('formState.dirty = false')

    # A backup preview arriving after the user typed must not replace the text.
    page.click('#btn-raw-yaml')
    expect(page.locator('#settings-raw')).to_have_value(re.compile('servers:'))
    def slow_snapshot(route):
        page.wait_for_timeout(700)
        route.continue_()
    page.route('**/settings/export/?snapshot=*', slow_snapshot)
    if page.locator('#snapshot option').count():
        page.evaluate("previewBackup(document.getElementById('snapshot').value)")
        page.locator('#settings-raw').press('End')
        page.keyboard.type('# typed meanwhile')
        page.wait_for_timeout(1200)
        assert '# typed meanwhile' in page.locator('#settings-raw').input_value(), 'preview replaced typed text'
    page.unroute('**/settings/export/?snapshot=*')
    ctx.close()

    # Clear works even when CodeMirror fails to load.
    ctx, page = signed_in(browser)
    page.route('**/codemirror/lib/codemirror.js*', lambda route: route.abort())
    page.goto(URL + '/proxysql_mysql/main/mysql_servers/')
    page.click('#sqlEditorToggle') if not page.locator('#sqlEditorCollapse.show').count() else None
    page.fill('#sql', 'SELECT 1')
    page.click('#clearQuery')
    assert page.locator('#sql').input_value() == '', 'Clear does nothing without CodeMirror'
    ctx.close()

    # Dark theme: open menus and the Skip Variables modal stay readable.
    ctx, page = signed_in(browser, theme='dark')
    page.goto(URL + '/proxysql_mysql/main/mysql_servers/')
    page.click('#sqlEditorToggle') if not page.locator('#sqlEditorCollapse.show').count() else None
    page.click('#quickQueriesBtn')
    page.locator('ul[aria-labelledby="quickQueriesBtn"] .dropdown-submenu > .has-submenu').first.focus()
    page.keyboard.press('ArrowRight')
    page.wait_for_timeout(300)
    # Only the open menu: it covers the editor buttons below, which axe would
    # report as too-small targets.
    findings.extend(audit(page, 'regressions dark quick-queries submenu',
                          include=[['#quickQueriesBtn'], ['ul[aria-labelledby="quickQueriesBtn"]'], ['.submenu.show']]))
    page.keyboard.press('Escape')
    page.goto(URL + '/proxysql_mysql/config_diff/')
    expect(page.locator('#total-tables')).not_to_have_text('-')
    page.evaluate('showSkipVariablesModal()')
    page.wait_for_selector('#skip-variables-modal')
    findings.extend(audit(page, 'regressions dark skip-variables modal'))
    page.evaluate('closeSkipVariablesModal()')
    page.evaluate("showNotification('Heads up', 'warning')")
    expect(page.locator('.notification-toast.alert-warning')).to_have_count(1)
    findings.extend(audit(page, 'regressions dark warning toast', include=[['#toast-region']]))
    ctx.close()

    # Phones: the submenu stays inside its menu (the mobile CSS lays it out).
    ctx, page = signed_in(browser, width=390)
    page.goto(URL + '/proxysql_mysql/main/mysql_servers/')
    page.click('#sqlEditorToggle') if not page.locator('#sqlEditorCollapse.show').count() else None
    page.click('#quickQueriesBtn')
    page.locator('ul[aria-labelledby="quickQueriesBtn"] .dropdown-submenu > .has-submenu').first.click()
    page.wait_for_timeout(300)
    assert page.evaluate("[...document.querySelectorAll('.submenu.show')].every(s => s.closest('.dropdown-submenu'))"), \
        'submenu moved out of its menu on a phone'
    ctx.close()

    real_errors = [e for e in errors if 'CodeMirror' not in e]
    assert not real_errors, real_errors
    return findings


# Every main page, as (path, (database, table) for table views else None).
# The long table name exercises breadcrumb truncation.
TOUR = [
    ('/', None),
    ('/proxysql_mysql/main/mysql_servers/', ('main', 'mysql_servers')),
    ('/proxysql_mysql/main/mysql_query_rules_fast_routing/', ('main', 'mysql_query_rules_fast_routing')),
    ('/proxysql_mysql/stats/stats_mysql_query_digest/', ('stats', 'stats_mysql_query_digest')),
    ('/proxysql_mysql/config_diff/', None),
    ('/proxysql_mysql/adhoc/', None),
    ('/proxysql_mysql/query_history/', None),
    ('/settings/edit/', None),
    ('/proxysql_postgres/main/pgsql_servers/', ('main', 'pgsql_servers')),
]
TOUR_WIDTHS = (390, 1280, 1440, 1920)   # 390 collapses the navbar; the rest expand it
AUDIT_WIDTHS = (390, 1440)


def layout_problems(page, width, table_view):
    """Layout invariants a human would notice but flow assertions don't:
    the expanded navbar fits on one line, nothing overflows horizontally on a
    phone, and the breadcrumb names this page's table (and only on table views)."""
    m = page.evaluate("""() => {
        const bar = document.querySelector('.navbar .container-fluid');
        const crumb = document.querySelector('.current-location');
        const r = crumb && crumb.getBoundingClientRect();
        return {navOverflow: bar ? bar.scrollWidth - bar.clientWidth : 0,
                navHeight: document.querySelector('.navbar')?.offsetHeight || 0,
                pageOverflow: document.documentElement.scrollWidth - innerWidth,
                crumbs: document.querySelectorAll('.current-location').length,
                crumbText: crumb ? crumb.textContent.trim() : '',
                crumbVisible: !!(r && r.width), crumbHeight: r ? r.height : 0,
                crumbRight: r ? r.right : 0};
    }""")
    problems = []
    if width >= 1200:
        if m['navOverflow'] > 1:
            problems.append(f"navbar overflows by {m['navOverflow']}px")
        if m['navHeight'] > 90:
            problems.append(f"navbar wraps ({m['navHeight']}px tall)")
        if m['crumbVisible'] and (m['crumbHeight'] > 40 or m['crumbRight'] > width):
            problems.append('breadcrumb wraps or is clipped')
    elif m['pageOverflow'] > 1:
        problems.append(f"page overflows horizontally by {m['pageOverflow']}px")
    problems += version_problems(page)
    if not table_view and m['crumbs']:
        problems.append(f"breadcrumb {m['crumbText']!r} on a page that is not a table view")
    if table_view:
        expected = ' / '.join(table_view)
        if m['crumbs'] != 1 or m['crumbText'] != expected:
            problems.append(f"breadcrumb {m['crumbText']!r}, expected {expected!r}")
    return problems


def version_problems(page):
    """The version label belongs at the bottom-right of the page, below the
    content, not floating over it (position: fixed) or beside it."""
    m = page.evaluate("""() => {
        const v = document.querySelector('.version-link');
        if (!v) return null;
        const r = v.getBoundingClientRect();
        return {position: getComputedStyle(v).position, right: innerWidth - r.right, left: r.left,
                gap: document.documentElement.scrollHeight - (r.bottom + scrollY)};
    }""")
    if m and (m['position'] == 'fixed' or m['gap'] > 12 or m['right'] < 0 or m['left'] < page.viewport_size['width'] / 2):
        return [f'version label not at the bottom-right of the page: {m}']
    return []


def login_problems(page):
    off = page.evaluate("""() => {
        const card = document.querySelector('.login-card').getBoundingClientRect();
        return Math.abs(card.left + card.width / 2 - innerWidth / 2);
    }""")
    problems = [f'login card is {off:.0f}px off centre'] if off > 2 else []
    return problems + version_problems(page)


def tour(browser):
    """Visit every main page in both themes at phone and desktop widths and
    check accessibility (axe) and layout on each."""
    findings, problems, errors = [], [], []
    for theme in ('light', 'dark'):
        ctx = browser.new_context(viewport={'width': 1440, 'height': 900})
        ctx.add_init_script(f"localStorage.setItem('proxyweb.theme', '{theme}')")
        page = ctx.new_page()
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.set_default_timeout(8000)
        for width in AUDIT_WIDTHS:
            page.set_viewport_size({'width': width, 'height': 900})
            page.goto(URL + '/login')
            problems += [f'{theme} {width} /login: {p}' for p in login_problems(page)]
            findings.extend(audit(page, f'tour {theme} {width} /login'))
        page.fill('#username', 'admin')
        page.fill('#password', 'admin42')
        page.click('.btn-login')
        page.wait_for_url(URL + '/')
        for path, table_view in TOUR:
            for width in TOUR_WIDTHS:
                page.set_viewport_size({'width': width, 'height': 900})
                page.goto(URL + path)
                expect(page.locator('html')).to_have_attribute('data-bs-theme', theme)
                if 'config_diff' in path:
                    expect(page.locator('#total-tables')).not_to_have_text('-')
                if table_view:
                    page.wait_for_selector('#proxywebtable')
                page.wait_for_timeout(300)
                problems += [f'{theme} {width} {path}: {p}' for p in layout_problems(page, width, table_view)]
                if width in AUDIT_WIDTHS:
                    findings.extend(audit(page, f'tour {theme} {width} {path}'))
        ctx.close()
    for problem in problems:
        print('layout:', problem, flush=True)
    assert not errors, errors
    return findings, problems


if __name__ == '__main__':
    issues = []
    with sync_playwright() as pw:
        # The installed Google Chrome (Playwright's "chrome" channel), so no
        # browser download is needed; PLAYWRIGHT_CHANNEL picks another one.
        channel = os.getenv('PLAYWRIGHT_CHANNEL', 'chrome')
        browser = pw.chromium.launch(channel=channel)
        for mobile in (False, True):
            print(channel, 'mobile' if mobile else 'desktop', flush=True)
            issues.extend(exercise(browser, mobile))
        print(channel, 'page tour', flush=True)
        tour_findings, layout = tour(browser)
        issues.extend(tour_findings)
        print(channel, 'regressions', flush=True)
        issues.extend(regressions(browser))
        browser.close()
    assert not layout, 'Layout problems reported above'
    assert not issues, 'Accessibility violations reported above'
