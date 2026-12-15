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
        browser.close()
    assert not issues, 'Accessibility violations reported above'
