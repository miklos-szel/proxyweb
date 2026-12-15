"""Browser acceptance checks for the isolated Compose test stack."""
import os
import re
from pathlib import Path
from playwright.sync_api import sync_playwright, expect

URL = os.getenv('PROXYWEB_URL', 'http://127.0.0.1:5000')
AXE = Path(__file__).resolve().parents[1] / 'node_modules/axe-core/axe.min.js'


def audit(page, screen):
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
    findings = page.evaluate("""async () => (await axe.run(document, {
        runOnly: {type:'tag', values:['wcag2a', 'wcag2aa','wcag21a','wcag21aa','wcag22aa']}
    })).violations.map(v => [v.id,v.impact,v.nodes.slice(0,12).map(n=>[n.target,n.failureSummary])])""")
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
    if not table_view and m['crumbs']:
        problems.append(f"breadcrumb {m['crumbText']!r} on a page that is not a table view")
    if table_view:
        expected = ' / '.join(table_view)
        if m['crumbs'] != 1 or m['crumbText'] != expected:
            problems.append(f"breadcrumb {m['crumbText']!r}, expected {expected!r}")
    return problems


def login_problems(page):
    m = page.evaluate("""() => {
        const card = document.querySelector('.login-container, .login-card').getBoundingClientRect();
        const v = document.querySelector('.version-link');
        const vr = v && v.getBoundingClientRect();
        return {offCentre: Math.abs(card.left + card.width / 2 - innerWidth / 2),
                version: v ? [getComputedStyle(v).position, vr.right <= innerWidth, vr.bottom <= innerHeight,
                              vr.left > innerWidth / 2] : null};
    }""")
    problems = []
    if m['offCentre'] > 2:
        problems.append(f"login card is {m['offCentre']:.0f}px off centre")
    if m['version'] and m['version'] != ['fixed', True, True, True]:
        problems.append(f"version label not fixed in the bottom-right corner: {m['version']}")
    return problems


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
        browser.close()
    assert not layout, 'Layout problems reported above'
    assert not issues, 'Accessibility violations reported above'
