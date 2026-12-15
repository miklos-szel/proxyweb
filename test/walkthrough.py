"""End-to-end walkthrough of ProxyWeb on the isolated Compose test stack.

Walks through what a user does in a session — sign in, browse and search a
table, hide/reset columns, edit a row, run SQL, review a change, LOAD to
runtime, compare layers, switch to the PostgreSQL server, settings with the
dark theme, query history, sign out — asserting each step and saving one
screenshot per step. Skimming the screenshots (CI uploads them as an
artifact) catches visual problems that assertions do not.

    python test/walkthrough.py                      # fast run + screenshots
    python test/walkthrough.py --video demo.mp4     # narrated recording (needs ffmpeg)

The run edits mysql3's comment and resets proxysql_mysql's query history;
both are restored or reseeded around the walkthrough. Never point it at a
live instance.
"""
import argparse
import base64
import os
import shutil
import subprocess
from pathlib import Path

from playwright.sync_api import sync_playwright, expect

URL = os.getenv('PROXYWEB_URL', 'http://127.0.0.1:5000').rstrip('/')
USER = os.getenv('PROXYWEB_USER', 'admin')
PASSWORD = os.getenv('PROXYWEB_PASS', 'admin42')
VIEW = {'width': 1440, 'height': 900}

# Captions and a visible cursor for the narrated recording.
OVERLAY = r"""
(() => {
  const install = () => {
    if (document.getElementById('__wtCursor')) return;
    const css = document.createElement('style');
    css.textContent = `
      #__wtCursor{position:fixed;left:0;top:0;width:22px;height:22px;margin:-11px 0 0 -11px;border-radius:50%;
        background:rgba(37,99,235,.35);border:2px solid #2563eb;z-index:2147483647;pointer-events:none;
        transition:transform .08s ease-out}
      #__wtCursor.down{transform:scale(.7);background:rgba(37,99,235,.6)}
      #__wtCaption{position:fixed;left:50%;bottom:28px;transform:translateX(-50%);max-width:80vw;
        padding:12px 22px;border-radius:12px;background:rgba(15,23,42,.88);color:#fff;
        font:600 20px/1.35 -apple-system,'Segoe UI',sans-serif;z-index:2147483646;pointer-events:none;
        box-shadow:0 10px 30px rgba(0,0,0,.25);text-align:center}
      #__wtCaption small{display:block;font-weight:400;font-size:15px;opacity:.85;margin-top:2px}
      #__wtCaption:empty{display:none}`;
    document.documentElement.append(css);
    const cur = document.createElement('div'); cur.id = '__wtCursor';
    const cap = document.createElement('div'); cap.id = '__wtCaption';
    document.documentElement.append(cur, cap);
    cap.innerHTML = sessionStorage.getItem('__wtCaption') || '';
    const pos = sessionStorage.getItem('__wtCursorPos');
    if (pos) { const [x, y] = JSON.parse(pos); cur.style.left = x + 'px'; cur.style.top = y + 'px'; }
    addEventListener('mousemove', e => {
      cur.style.left = e.clientX + 'px'; cur.style.top = e.clientY + 'px';
      sessionStorage.setItem('__wtCursorPos', JSON.stringify([e.clientX, e.clientY]));
    }, true);
    addEventListener('mousedown', () => cur.classList.add('down'), true);
    addEventListener('mouseup', () => cur.classList.remove('down'), true);
    window.__wtCaption = html => { cap.innerHTML = html; sessionStorage.setItem('__wtCaption', html); };
  };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', install); else install();
})();
"""


class Walk:
    def __init__(self, page, out, narrated):
        self.page, self.out, self.narrated, self.step = page, out, narrated, 0

    def pause(self, ms):
        if self.narrated:
            self.page.wait_for_timeout(ms)

    def caption(self, title, detail=''):
        if self.narrated:
            html = title + (f'<small>{detail}</small>' if detail else '')
            self.page.evaluate('html => window.__wtCaption && window.__wtCaption(html)', html)

    def shot(self, name):
        self.step += 1
        self.page.screenshot(path=str(self.out / f'{self.step:02d}-{name}.png'))

    def click(self, locator, wait=600):
        locator.scroll_into_view_if_needed()
        if self.narrated:
            box = locator.bounding_box()
            if box:
                self.page.mouse.move(box['x'] + box['width'] / 2, box['y'] + box['height'] / 2, steps=18)
            self.page.wait_for_timeout(250)
        locator.click()
        self.pause(wait)

    def type(self, text, delay=60):
        self.page.keyboard.type(text, delay=delay if self.narrated else 0)

    def open_editor(self):
        if not self.page.locator('#sqlEditorCollapse.show').count():
            self.click(self.page.locator('#sqlEditorToggle'), 900)
        expect(self.page.locator('.CodeMirror').first).to_be_visible()


def signed_in_page(browser):
    page = browser.new_page()
    page.goto(URL + '/login')
    page.fill('#username', USER)
    page.fill('#password', PASSWORD)
    page.click('.btn-login')
    page.wait_for_url(URL + '/')
    page.goto(URL + '/proxysql_mysql/main/mysql_servers/')
    return page


def prepare(browser):
    """Remember mysql3's comment and seed the history with typical queries."""
    page = signed_in_page(browser)
    comment = page.evaluate("""async () => {
        const p = new URLSearchParams({server: 'proxysql_mysql', database: 'main', table: 'mysql_servers',
                                       draw: 1, start: 0, length: 50});
        const data = await (await fetch('/api/table_data?' + p)).json();
        const cols = data.column_names;
        const row = data.data.find(r => r[cols.indexOf('hostname')] === 'mysql3');
        return row[cols.indexOf('comment')];
    }""")
    page.evaluate("""async () => {
        const csrf = getCsrfToken();
        await fetch('/api/clear_query_history', {method: 'POST',
            headers: {'Content-Type': 'application/json', 'X-CSRF-Token': csrf},
            body: JSON.stringify({server: 'proxysql_mysql'})});
        for (const sql of [
            'SELECT hostgroup, srv_host, status, ConnUsed, ConnFree, Queries FROM stats_mysql_connection_pool',
            'SELECT rule_id, active, match_digest, destination_hostgroup FROM mysql_query_rules ORDER BY rule_id',
            'SELECT username, default_hostgroup, active FROM mysql_users']) {
            const fd = new FormData(); fd.set('_csrf_token', csrf); fd.set('sql', sql);
            await fetch('/proxysql_mysql/main/mysql_servers/sql/', {method: 'POST', body: fd});
        }
    }""")
    page.close()
    return comment


def restore(browser, comment):
    page = signed_in_page(browser)
    value = 'NULL' if comment is None else "'" + str(comment).replace("'", "''") + "'"
    result = page.evaluate("""async value => {
        const csrf = getCsrfToken();
        const fd = new FormData(); fd.set('_csrf_token', csrf);
        fd.set('sql', `UPDATE mysql_servers SET comment = ${value} WHERE hostname = 'mysql3'`);
        await fetch('/proxysql_mysql/main/mysql_servers/sql/', {method: 'POST', body: fd});
        const r = await fetch('/api/execute_proxysql_command', {method: 'POST',
            headers: {'Content-Type': 'application/x-www-form-urlencoded', 'X-CSRF-Token': csrf},
            body: 'server=proxysql_mysql&sql=' + encodeURIComponent('LOAD MYSQL SERVERS TO RUNTIME')});
        return (await r.json()).success;
    }""", value)
    page.close()
    assert result, 'could not restore mysql3 and load it to runtime'


def column_cell(page, row, name):
    # Same alignment as table.js: data headers and data cells, actions excluded.
    idx = page.evaluate("""name => [...document.querySelectorAll('#proxywebtable thead th:not(.actions-header)')]
        .findIndex(th => th.textContent.trim() === name)""", name)
    return row.locator('td:not(.edit-controls)').nth(idx)


def walkthrough(w):
    page = w.page
    errors = []
    page.on('pageerror', lambda error: errors.append(str(error)))

    page.goto(URL + '/login')
    w.caption('ProxyWeb', 'A web UI for ProxySQL with MySQL and PostgreSQL backends')
    w.pause(2600)
    w.caption('Sign in', 'The hint shows while the default credentials are still in use')
    expect(page.locator('body')).to_contain_text('Default credentials detected')
    w.shot('login')
    w.click(page.locator('#username'), 200); w.type(USER, 90)
    w.click(page.locator('#password'), 200); w.type(PASSWORD, 90)
    w.click(page.locator('.btn-login'), 1200)
    expect(page).to_have_url(URL + '/')

    w.caption('Disk, Memory and Runtime menus', 'Every ProxySQL admin table, one click away')
    w.click(page.locator('#navbarMemory'), 900)
    w.shot('memory-menu')
    w.click(page.locator('ul[aria-labelledby="navbarMemory"] a', has_text='mysql_servers').first, 1500)
    expect(page.locator('#proxywebtable')).to_be_visible()
    expect(page.locator('.current-location')).to_have_text('main / mysql_servers')

    w.caption('Browse and search tables', 'Server-side paging keeps even large stats tables fast')
    w.click(page.locator('.dataTables_filter input').first, 200)
    w.type('mysql3', 120)
    # Data rows only: table.js keeps a hidden new-row template in the tbody.
    rows = page.locator('#proxywebtable tbody tr:not(.new-row-template)')
    expect(rows).to_have_count(1)
    w.pause(1600)
    w.shot('search')
    page.locator('.dataTables_filter input').first.fill('')
    page.locator('.dataTables_filter input').first.dispatch_event('input')
    expect(rows).to_have_count(2)

    w.caption('Show only the columns you need', 'Choices are remembered per table; Reset columns restores them')
    headers = page.locator('#proxywebtable thead th:not(.actions-header)')
    visible = lambda: headers.evaluate_all('hs => hs.filter(h => !h.hidden).length')
    total = visible()
    w.click(page.get_by_role('button', name='Columns', exact=True), 800)
    for name in ('gtid_port', 'compression', 'use_ssl'):
        w.click(page.locator('#columnOptions label', has_text=name).first.locator('input'), 500)
    assert visible() == total - 3, 'hiding three columns'
    w.shot('columns')
    w.click(page.locator('#columnOptions button', has_text='Reset columns'), 1200)
    assert visible() == total, 'Reset columns'
    page.keyboard.press('Escape')

    w.caption('Edit rows inline', 'Schema-aware inputs; a stale edit is rejected instead of overwriting')
    w.click(page.locator('#proxywebtable tbody tr', has_text='mysql3').first.locator('.edit-btn'), 900)
    row = page.locator('#proxywebtable tbody tr.editing')
    comment = column_cell(page, row, 'comment').locator('input, textarea').first
    w.click(comment, 200)
    comment.fill('')
    w.type('read replica', 80)
    w.shot('edit-row')
    w.click(row.locator('.save-row-btn'), 1800)
    expect(page.locator('#proxywebtable tbody tr.editing')).to_have_count(0)
    expect(page.locator('#proxywebtable tbody tr', has_text='mysql3')).to_contain_text('read replica')

    w.caption('SQL editor with highlighting and formatting', 'Ctrl/Cmd+Enter runs the query')
    w.open_editor()
    w.click(page.locator('.CodeMirror').first, 200)
    w.type("select hostgroup_id, hostname, status, weight, comment from mysql_servers "
           "where status = 'ONLINE' order by hostgroup_id", 25)
    w.click(page.locator('#formatQuery'), 1500)
    assert page.evaluate('window.sqlEditor.lineCount()') > 3, 'Format SQL spreads the query over lines'
    w.shot('sql-formatted')
    w.click(page.locator('#sqlEditorForm button[type=submit]'), 2200)
    expect(page.locator('.alert-success')).to_contain_text('rows returned')
    expect(page.locator('#proxywebtable tbody tr:not(.new-row-template)').first).to_be_in_viewport()
    w.caption('Query results', 'Row count and execution time, results right below')
    w.pause(1500)
    if w.narrated:
        # Bring the result card up so the caption at the bottom cannot cover the rows.
        page.evaluate("document.getElementById('tableCard').scrollIntoView({behavior: 'smooth', block: 'center'})")
    w.pause(2500)
    w.shot('sql-results')

    page.goto(URL + '/proxysql_mysql/main/mysql_servers/')
    w.caption('Changes are reviewed before they run', 'Any non-SELECT statement opens a formatted preview first')
    w.open_editor()
    w.click(page.locator('.CodeMirror').first, 200)
    page.evaluate("window.sqlEditor.setValue('')")
    w.type('update mysql_servers set max_connections = 500 where hostgroup_id = 2', 25)
    w.click(page.locator('#sqlEditorForm button[type=submit]'), 2600)
    body = page.locator('#confirmActionBody')
    expect(body).to_contain_text('max_connections = 500')
    assert '\n' in body.text_content(), 'review dialog shows formatted SQL'
    w.shot('review-dialog')
    w.click(page.locator('#confirmActionModal .modal-footer [data-bs-dismiss]'), 900)
    expect(page.locator('#confirmActionModal')).to_be_hidden()

    w.caption('LOAD and SAVE commands', 'From the Misc and Quick Queries menus, always with a confirmation')
    w.click(page.locator('#navbarMisc'), 900)
    w.click(page.locator('ul[aria-labelledby="navbarMisc"] button', has_text='Load Memory to Runtime').first, 2200)
    expect(page.locator('#proxysqlCommandModal')).to_be_visible()
    w.shot('load-confirm')
    w.click(page.locator('#confirmProxySQLCommand'), 2200)
    expect(page.locator('.toast-region, #toast-region')).to_contain_text('executed successfully')

    w.caption('Compare Disk, Memory and Runtime', 'Spot configuration drift before it bites')
    w.click(page.locator('#navbarMisc'), 700)
    w.click(page.locator('ul[aria-labelledby="navbarMisc"] a', has_text='Configuration Diff').first, 2500)
    expect(page.locator('#total-tables')).not_to_have_text('-')
    w.shot('config-diff')
    page.mouse.wheel(0, 500); w.pause(2000)
    w.click(page.locator('#changesOnly'), 1800)
    w.click(page.locator('#changesOnly'), 1200)
    page.mouse.wheel(0, -500); w.pause(800)

    w.caption('Several ProxySQL servers, MySQL and PostgreSQL', 'Switch from the server menu')
    w.click(page.locator('#navbarServers'), 900)
    w.click(page.locator('ul[aria-labelledby="navbarServers"] a', has_text='proxysql_postgres').first, 1800)
    w.click(page.locator('#navbarMemory'), 900)
    w.click(page.locator('ul[aria-labelledby="navbarMemory"] a', has_text='pgsql_servers').first, 2400)
    expect(page.locator('.current-location')).to_have_text('main / pgsql_servers')
    w.shot('postgres')

    w.caption('Settings: a form or raw YAML', 'Passwords are never sent to the form; ten dated backups are kept')
    w.click(page.locator('a[href="/settings/edit/"]').first, 1800)
    expect(page.locator('#auth_admin_password')).to_have_value('')
    w.click(page.locator('.ui-editor-section-header', has_text='Global Settings').first, 1800)
    page.mouse.wheel(0, 450); w.pause(1800)
    page.mouse.wheel(0, -450); w.pause(600)
    w.caption('Light, dark or system theme')
    page.select_option('#theme', 'dark')
    expect(page.locator('html')).to_have_attribute('data-bs-theme', 'dark')
    w.pause(2200)
    w.shot('settings-dark')

    page.goto(URL + '/proxysql_mysql/query_history/')
    w.caption('Query history per server', 'Recall or re-run earlier statements')
    expect(page.locator('#historyTable tbody tr').first).to_be_visible()
    expect(page.locator('.current-location')).to_have_count(0)
    w.pause(2600)
    w.shot('history-dark')
    page.evaluate("localStorage.removeItem('proxyweb.theme'); applyTheme()")
    w.pause(1200)

    w.caption('ProxyWeb', 'github.com/miklos-szel/proxyweb · proxyweb.org')
    w.click(page.locator('form[action="/logout"] button'), 1800)
    expect(page).to_have_url(URL + '/login')
    w.pause(2400)
    w.shot('signed-out')
    assert not errors, errors


def encode(frames_dir, stamps, video):
    """Frames arrive only on repaints: hold each until the next timestamp."""
    lines = []
    for (name, ts), (_, nxt) in zip(stamps, stamps[1:] + [(None, stamps[-1][1] + 2.0)]):
        lines += [f"file '{frames_dir / name}'", f'duration {max(nxt - ts, 0.001):.4f}']
    lines.append(f"file '{frames_dir / stamps[-1][0]}'")
    listing = frames_dir / 'list.txt'
    listing.write_text('\n'.join(lines) + '\n')
    subprocess.run(['ffmpeg', '-loglevel', 'error', '-y', '-f', 'concat', '-safe', '0', '-i', str(listing),
                    '-vf', 'fps=30,format=yuv420p', '-c:v', 'libx264', '-crf', '20', '-preset', 'medium',
                    '-movflags', '+faststart', str(video)], check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--out', default=str(Path(__file__).parent / 'log' / 'walkthrough'),
                        help='directory for the step screenshots (default: test/log/walkthrough)')
    parser.add_argument('--video', metavar='MP4', help='record a narrated video (slower pace, needs ffmpeg)')
    args = parser.parse_args()
    out = Path(args.out)
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)
    narrated = bool(args.video)
    if narrated and not shutil.which('ffmpeg'):
        parser.error('--video needs ffmpeg on PATH')

    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel=os.getenv('PLAYWRIGHT_CHANNEL', 'chrome'),
                                     slow_mo=60 if narrated else 0)
        original = prepare(browser)
        ctx = browser.new_context(viewport=VIEW)
        if narrated:
            ctx.add_init_script(OVERLAY)
        page = ctx.new_page()
        page.set_default_timeout(15000)
        stamps, frames = [], out / 'frames'
        if narrated:
            # Chrome DevTools screencast: one JPEG per repaint, with its timestamp.
            frames.mkdir()
            cdp = ctx.new_cdp_session(page)

            def on_frame(params):
                name = f'{len(stamps):06d}.jpg'
                (frames / name).write_bytes(base64.b64decode(params['data']))
                stamps.append((name, params['metadata']['timestamp']))
                cdp.send('Page.screencastFrameAck', {'sessionId': params['sessionId']})

            cdp.on('Page.screencastFrame', on_frame)
            cdp.send('Page.startScreencast', {'format': 'jpeg', 'quality': 90,
                                              'maxWidth': VIEW['width'], 'maxHeight': VIEW['height']})
        try:
            walkthrough(Walk(page, out, narrated))
        finally:
            ctx.close()
            restore(browser, original)
            browser.close()
    if narrated:
        encode(frames, stamps, Path(args.video))
        shutil.rmtree(frames)
        print('video:', args.video)
    print('screenshots:', out)


if __name__ == '__main__':
    main()
