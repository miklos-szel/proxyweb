#!/usr/bin/python3

""" ProxyWeb - A Proxysql Web user interface

This program is free software: you can redistribute it and/or modify it under
the terms of the GNU General Public License as published by the Free Software
Foundation, either version 3 of the License, or (at your option) any later
version.
This program is distributed in the hope that it will be useful, but WITHOUT
ANY WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS
FOR A PARTICULAR PURPOSE. See the GNU General Public License for more details.
You should have received a copy of the GNU General Public License along with
this program. If not, see <http://www.gnu.org/licenses/>.
"""

__author__ = "Miklos Mukka Szel"
__contact__ = "email@miklos-szel.com"
__license__ = "GPLv3"

import hmac
import logging
import secrets
from collections import defaultdict
from datetime import datetime
from flask import Flask, g, render_template, request, session, url_for, flash, redirect, jsonify, abort, Response
from functools import wraps
import re
import os
import mdb
import oidc
import security
import config_store
import query_history as history_store
import static_files
from pathlib import Path
import time

app = Flask(__name__)

# Behind a TLS-terminating reverse proxy Flask sees plain http, so the OIDC
# redirect_uri would be built as http:// and rejected by _okta_redirect_uri.
# PROXYWEB_TRUST_PROXY=1 trusts one proxy hop's X-Forwarded-For/Proto/Host. Off by
# default: without a proxy in front, clients could spoof these headers.
if os.environ.get('PROXYWEB_TRUST_PROXY') == '1':
    from werkzeug.middleware.proxy_fix import ProxyFix
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

CHANGELOG_URL = 'https://github.com/miklos-szel/proxyweb/blob/main/CHANGELOG.md'

try:
    _changelog_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'CHANGELOG.md')
    with open(_changelog_path, 'r', encoding='utf-8') as _f:
        _version = ''
        for _line in _f:
            _m = re.match(r'##\s+\[(?!Unreleased\])([^\]]+)\]', _line)
            if _m:
                _version = _m.group(1).strip()
                break
except OSError as exc:
    logging.debug("Version lookup skipped: %s", exc)
    _version = ''

@app.context_processor
def inject_version():
    return {'app_version': _version, 'changelog_url': CHANGELOG_URL}

config = "config/config.yml"


def _get_request_config():
    """Return the env-overridden config memoised for the current request.

    Avoids calling os.stat() + copy.deepcopy() + _apply_env_overrides() 6-10
    times per HTTP request while still reflecting saves immediately (cleared
    in _backup_and_write_config).
    """
    if '_req_config' not in g:
        g._req_config = mdb.get_config(config)
    return g._req_config


def _server_environment(cfg, server):
    """``servers.<name>.environment`` when set explicitly, else 'production'
    for a name containing 'prod' (the historical prod_warning rule)."""
    server_config = (cfg.get('servers') or {}).get(server) or {}
    environment = server_config.get('environment')
    if not environment or environment == 'auto':
        environment = 'production' if 'prod' in (server or '').lower() else 'unspecified'
    return environment


@app.context_processor
def inject_prod_warning():
    try:
        cfg = _get_request_config()
        global_cfg = cfg.get('global') or {}
        prod_warning = bool(global_cfg.get('prod_warning', True))
        filter_tables = bool(global_cfg.get('filter_tables', False))
        prod_confirm = bool(global_cfg.get('prod_confirm_load_save', True))
        environment = _server_environment(cfg, session.get('server') or '')
    except Exception:
        prod_warning = True
        filter_tables = False
        prod_confirm = True
        environment = 'unspecified'
    return {
        'environment': environment,
        'export_limit': mdb.MAX_EXPORT,
        'page_rows_cap': mdb.MAX_PAGE_ROWS,
        'prod_warning_enabled': prod_warning,
        'filter_tables_enabled': filter_tables,
        'prod_confirm_enabled': prod_confirm,
    }


@app.context_processor
def inject_nav_context():
    """Provide navbar/editor metadata from per-request `g` instead of the
    4 KB client-side session cookie."""
    def admin_misc_commands():
        if 'misc_commands' not in g:
            g.misc_commands = mdb.admin_misc_commands(g.get('nav_protocols'))
        return g.misc_commands

    return {
        'nav_dblist': g.get('nav_dblist', {}),
        'nav_servers': g.get('nav_servers', []),
        'nav_misc': g.get('nav_misc', {}),
        'nav_history': g.get('nav_history', []),
        'nav_protocols': g.get('nav_protocols'),
        'admin_misc_commands': admin_misc_commands,
        'current_user_label': session.get('sso_user') or session.get('role') or '',
    }


@app.context_processor
def inject_admin_quick_queries():
    """Per-module LOAD/SAVE menus for the SQL editor's Quick Queries."""
    def admin_quick_queries():
        if session.get('read_only'):
            return []
        # Memoised per request: the template calls this twice (menu + JS vars).
        if 'quick_queries' not in g:
            g.quick_queries = mdb.admin_quick_queries(g.get('nav_protocols'))
        return g.quick_queries
    return {'admin_quick_queries': admin_quick_queries}


def _backup_and_write_config(yaml_content):
    """Validate and save ``yaml_content`` through ``config_store.save`` (lock,
    dated snapshot + config.yml.bak, atomic write, cache drop). A revision the
    page loaded with (``If-Match`` header or ``revision`` form field) that no
    longer matches the file raises ``config_store.Conflict`` (HTTP 409)."""
    expected = request.headers.get('If-Match') or request.form.get('revision') or None
    g.revision = config_store.save(config, yaml_content, app.secret_key, expected)
    g.pop('_req_config', None)


@app.errorhandler(config_store.Conflict)
def stale_configuration(error):
    return jsonify(success=False, error='Configuration changed. Reload and compare your edits before saving.'), 409


def _log_api_request(endpoint, params):
    """Emit the standard debug block for an /api/* mutation request.

    Single redaction point for all /api/* mutation logs: row data and PK
    values are dicts keyed by column name, so credential-like columns are
    masked before anything reaches the log.
    """
    logging.debug("=" * 80)
    logging.debug(f"API REQUEST: {endpoint}")
    logging.debug("=" * 80)
    for key, value in params.items():
        logging.debug(f"{key}: {mdb.redact_sensitive(value)}")
    logging.debug("=" * 80)


# Per-request connection/cursor container. gunicorn runs with --threads, so
# sharing a module-level dict here would let concurrent requests swap each
# other's cursors and connections mid-call. ``g.db`` is populated in
# ``init_db`` below and cleaned up in ``close_db``.

# read/apply the flask config from the config file
flask_custom_config = mdb.get_config(config)
for key in flask_custom_config['flask']:
    app.config[key] = flask_custom_config['flask'][key]
# Cookie/session policy and SECRET_KEY as str (YAML parses an all-digit key as
# int; Flask requires str/bytes).
security.install(app, flask_custom_config, dev_server=__name__ == '__main__')
static_files.install(app)


def _okta_redirect_uri():
    """Build the OIDC redirect_uri and hold it to the same HTTPS rule as the
    provider endpoints.

    ``url_for(..., _external=True)`` takes the scheme from the incoming
    request, so behind a TLS-terminating proxy that does not set
    ``PREFERRED_URL_SCHEME`` (or ProxyFix) Flask sees http and we would hand
    the IdP an http redirect_uri — the authorization code then comes back in
    plaintext. Fail loudly instead, unless http was explicitly opted into via
    PROXYWEB_OKTA_ALLOW_HTTP (test/dev only).
    """
    redirect_uri = url_for('okta_callback', _external=True)
    oidc.require_https(redirect_uri, 'redirect_uri')
    return redirect_uri


def _redacted_error():
    """Generic client-facing error string; full detail goes to the server log.

    mysql.connector, subprocess and requests can embed connection strings or
    credentials in their messages, so unexpected-exception handlers must not
    echo ``str(e)`` back to the browser. They log the traceback and return
    this instead.
    """
    return 'Internal error — see server logs for details'


def _split_sql_statements(sql):
    """Split SQL into comment-stripped statements, ignoring ``;`` and comment
    markers that fall inside string literals.

    Walks the input character by character tracking quote state (``'``, ``"``,
    `````` `````) so that a comment delimiter or semicolon inside a quoted
    string (e.g. ``SELECT 'a/*'; DELETE ...``) is *not* mistaken for a real
    comment or statement separator. This matters because the classification
    gate must see the same statement boundaries the database will: a naive
    regex strip lets ``/* */`` markers inside string literals swallow the
    ``;`` separators and merge a smuggled mutation into one apparent SELECT.

    Returns the list of non-empty statements with comments replaced by spaces.
    """
    statements = []
    buf = []
    quote = None  # active string delimiter, or None outside any string
    i, n = 0, len(sql)
    while i < n:
        c = sql[i]
        if quote is not None:
            buf.append(c)
            # ProxySQL's admin interface is SQLite: only a doubled delimiter
            # escapes a quote and a backslash is an ordinary character, so
            # '\' ends a literal (MySQL rules would hide what follows it).
            if c == quote:
                if i + 1 < n and sql[i + 1] == quote:
                    # doubled delimiter ('' / "" / ``) is an escaped quote
                    buf.append(sql[i + 1])
                    i += 2
                    continue
                quote = None
            i += 1
            continue
        if c in ("'", '"', '`'):
            quote = c
            buf.append(c)
        elif c == '[':
            # SQLite also quotes identifiers as [name], without any escape: a
            # quote character inside must not open a string literal.
            end = sql.find(']', i + 1)
            end = end + 1 if end != -1 else n
            buf.append(sql[i:end])
            i = end
            continue
        elif c == '/' and i + 1 < n and sql[i + 1] == '*':
            end = sql.find('*/', i + 2)
            i = (end + 2) if end != -1 else n
            buf.append(' ')
            continue
        elif c == '-' and i + 1 < n and sql[i + 1] == '-':
            end = sql.find('\n', i + 2)
            i = end if end != -1 else n
            buf.append(' ')
            continue
        elif c == '#':
            end = sql.find('\n', i + 1)
            i = end if end != -1 else n
            buf.append(' ')
            continue
        elif c == ';':
            statements.append(''.join(buf))
            buf = []
        else:
            buf.append(c)
        i += 1
    statements.append(''.join(buf))
    return [s for s in statements if s.strip()]


def _is_read_only_sql(sql):
    """Return True only for a single read-only SELECT statement.

    Used to gate ad-hoc SQL execution for read-only users and read-only
    servers, and to decide whether a statement is rendered as a result set.
    Comments are stripped (respecting string literals) first; the input must
    contain exactly one non-empty statement that begins with SELECT.
    This is intentionally stricter than a bare ``SELECT ... FROM`` regex: it
    rejects ``SELECT 1; DELETE ...`` multi-statement smuggling — including the
    ``SELECT 'a/*'; DELETE; SELECT '*/b'`` comment-in-literal variant — and no
    longer requires a FROM clause.

    ``WITH``-prefixed statements are deliberately rejected: a leading CTE can
    front a mutation (``WITH x AS (SELECT 1) DELETE FROM ...`` is valid in
    both SQLite and MySQL), so until we have a parser that finds the trailing
    verb, WITH is conservatively treated as a potential write.
    """
    statements = _split_sql_statements(sql)
    if len(statements) != 1:
        return False
    # Look for an export clause in the code only, not inside literals,
    # quoted identifiers or comments (SELECT 'into outfile' is a read).
    code = _SQL_QUOTED_OR_COMMENT.sub(' ', statements[0])
    return bool(re.match(r'^\s*SELECT\b', statements[0], re.I)
                and not re.search(r'\bINTO\s+(OUTFILE|DUMPFILE)\b', code, re.I))


# String literals and quoted identifiers with SQLite escaping (doubled
# delimiter only; ProxySQL's admin interface is SQLite) and comments, for
# scanning SQL keywords outside them.
_SQL_QUOTED_OR_COMMENT = re.compile(
    r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"|`(?:[^`]|``)*`|\[[^\]]*\]|--[^\n]*|#[^\n]*|/\*.*?\*/", re.S)


# Tables and variables holding credentials. Only for free-form SQL, where an
# alias or expression (SELECT hex(password) AS x) defeats masking by column.
# Matched on the raw text, literals included: SQLite also accepts 'name' as an
# identifier, and an identifier cannot be assembled from parts.
_CREDENTIAL_SOURCE = re.compile(
    r'\b(runtime_)?((mysql|pgsql|clickhouse)_users|global_variables)\b|@@|\bsqlite_dbpage\b', re.I)


def _reads_credentials(sql):
    """True when free-form ``sql`` could return ProxySQL credentials."""
    return bool(_CREDENTIAL_SOURCE.search(sql)
                or any(re.match(r'\s*SELECT\s+CONFIG\b', s, re.I) for s in _split_sql_statements(sql)))


def _hide_credentials():
    return security.hide_credentials(_get_request_config())


def _table_metadata(server, database, table):
    return mdb.get_table_metadata(g.db, server, database, table, hide_credentials=_hide_credentials())


def login_required(f):
    """
    Decorator that requires a user to be logged in before calling the wrapped view.
    
    If the session key 'logged_in' is not present or falsy, flashes a warning message and redirects the client to the login page; otherwise invokes the original view function.
    
    Parameters:
        f (callable): The view function to wrap.
    
    Returns:
        callable: A wrapped view function that enforces the login requirement.
    """
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if session.get('logged_in') and not security.session_valid(_get_request_config()):
            session.clear()
        if not session.get('logged_in'):
            flash('You must be logged in to access this page.', 'warning')
            return redirect(url_for('login'))
        return f(*args, **kwargs)
    return decorated_function


def admin_required(f):
    """Reject the readonly role with 403. Stack under ``@login_required``."""
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if session.get('role') != 'admin':
            abort(403)
        return f(*args, **kwargs)
    return decorated_function


def _require_known_server(server):
    """Abort with 404 when ``server`` is not in the configured server list.

    ``/<server>/`` is a single-segment catch-all, so without this any unknown
    path (``/settings/``, ``/favicon.ico``) reached the table view with a bogus
    server name and produced a 500 instead of a 404.
    """
    if server not in mdb.get_servers():
        abort(404)


def _requested_server(source):
    """Server an API call targets: the one the page sent in ``source``
    (``request.args`` or ``request.form``), else the session's, else the
    default. The session is only a fallback — it holds the server visited last
    in *any* tab, so relying on it sent LOAD/SAVE to another tab's server."""
    return source.get('server') or session.get('server') or mdb.get_default_server()


def _unknown_server_response(server):
    """JSON 400 for a server that is not configured, else None (the API
    counterpart of ``_require_known_server``)."""
    g.target = server
    if server not in mdb.get_servers():
        return jsonify({'success': False, 'error': 'Invalid server'}), 400
    return None


def _row_write_rejection(server, database, table):
    """Error response when a row API may not write ``table`` on ``server``
    (unknown server, read-only server/role, runtime_* table), else None."""
    rejection = _unknown_server_response(server)
    if rejection:
        return rejection
    if not security.can_write(server) or table.lower().startswith('runtime_') or database != 'main':
        return jsonify({'success': False, 'error': 'table is read-only'}), 403
    return None


def _prime_session(server, database=None, table=None, refresh_dblist=False):
    """Populate the per-request navbar context (on ``g``) and lightweight
    scalar session state needed by templates.

    Bulky data (``dblist``, ``misc``, ``history``, ``servers``,
    ``quick_query_protocols``) lives on ``g`` / server-side cache instead of
    the signed Flask cookie so the cookie stays well under 4 KB regardless of
    how many servers or tables are configured.
    """
    cfg = _get_request_config()
    servers = list(cfg.get('servers') or {})
    server_dbs, protocols = mdb.get_cached_nav_data(g.db, server, refresh=refresh_dblist)

    g.nav_servers = servers
    g.nav_dblist = server_dbs
    g.nav_protocols = protocols
    g.nav_misc = cfg.get('misc') or {}
    g.nav_history = [e['sql'] for e in history_store.load_query_history(
        server, limit=10, redacted_only=_hide_credentials())]

    # Drop any legacy bulky keys from older cookies to keep cookie size small.
    for stale_key in ('dblist', 'misc', 'history', 'servers', 'quick_query_protocols', 'sql'):
        session.pop(stale_key, None)

    session['server'] = server
    server_cfg = (cfg.get('servers') or {}).get(server) or {}
    if isinstance(server_cfg, dict) and 'read_only' in server_cfg:
        read_only = bool(server_cfg['read_only'])
    else:
        read_only = bool((cfg.get('global') or {}).get('read_only', False))
    if session.get('role') == 'readonly':
        read_only = True
    session['read_only'] = read_only
    if read_only:
        g.nav_misc = {'adhoc_report': g.nav_misc.get('adhoc_report', [])}
    if database is not None:
        session['database'] = database
    if table is not None:
        session['table'] = table


@app.before_request
def init_db():
    """Create a fresh per-request connection/cursor container on ``g``."""
    g.db = defaultdict(lambda: defaultdict(dict))


@app.teardown_request
def close_db(exc):
    """Close any cursors/connections the request opened via ``g.db``."""
    db_ = g.pop('db', None)
    if db_ is None:
        return
    servers = db_.get('cnf', {}).get('servers', {}) if isinstance(db_.get('cnf'), dict) else {}
    for server_info in servers.values():
        if not isinstance(server_info, dict):
            continue
        cur = server_info.get('cur')
        if cur is not None:
            try:
                cur.close()
            except Exception as e:
                logging.debug(f"close_db: ignoring cursor close error: {e}")
        conn = server_info.get('conn')
        if conn is not None:
            try:
                conn.close()
            except Exception as e:
                logging.debug(f"close_db: ignoring connection close error: {e}")


@app.before_request
def ensure_csrf_token():
    """
    Ensure a CSRF token exists in the user's session.
    
    If no token is present, generates a 32-byte random token (returned as a 64-character hexadecimal string)
    and stores it in session['csrf_token'].
    """
    if 'csrf_token' not in session:
        session['csrf_token'] = secrets.token_hex(32)


@app.before_request
def csrf_protect():
    """Protect every form and JSON POST, including password login."""
    if request.method == 'POST':
        token = (request.form.get('_csrf_token')
                 or request.headers.get('X-CSRF-Token'))
        expected = session.get('csrf_token')
        if not token or not expected or not hmac.compare_digest(str(token).encode(), str(expected).encode()):
            abort(403)

# Fixed SSO error codes → user-facing messages. The Okta routes redirect to
# /login?sso_error=<code>; only codes in this dict ever render, so no
# request-controlled text is reflected. Detailed causes go to server logs.
SSO_ERROR_MESSAGES = {
    'disabled': 'Okta sign-in is not enabled.',
    'state': 'Sign-in attempt expired — please try again.',
    'exchange': 'Could not complete Okta sign-in. Check the server logs.',
    'okta': 'Okta returned an error. Check the server logs.',
    'not_authorized': 'Your Okta account is not authorized for ProxyWeb.',
    'local_disabled': 'Password login is disabled — use Okta sign-in.',
}


@app.route('/login', methods=['GET', 'POST'])
def login():
    """
    Render the login page and authenticate the admin user.

    On POST, validates submitted credentials against the configured admin username and password; if they match, sets session['logged_in'] and redirects to the database list view. On GET or failed authentication, renders the login page and includes an error message when credentials are invalid. When Okta SSO is enabled the page also offers "Sign in with Okta"; with okta.disable_local_login set, password authentication is rejected server-side.
    Returns:
    	A Flask response: a redirect to the database list on successful authentication, or the rendered login page (login.html) with an optional error message.
    """
    message=""
    cfg = _get_request_config()
    auth_cfg = cfg['auth']
    admin_user = auth_cfg['admin_user']
    admin_password = auth_cfg['admin_password']
    readonly_user = auth_cfg.get('readonly_user', 'readonly')
    readonly_password = auth_cfg.get('readonly_password', '')
    okta_cfg = mdb.get_okta_config(cfg)
    local_login_disabled = okta_cfg['disable_local_login']

    if request.method == 'POST':
        security.login_allowed()  # 429 while over the failed-attempt limit
        if local_login_disabled:
            message = SSO_ERROR_MESSAGES['local_disabled']
        else:
            username = request.form.get('username') or ''
            password = request.form.get('password') or ''
            user_b = username.encode('utf-8')
            pass_b = password.encode('utf-8')
            if (admin_user and admin_password
                    and hmac.compare_digest(str(admin_user).encode('utf-8'), user_b)
                    and hmac.compare_digest(str(admin_password).encode('utf-8'), pass_b)):
                security.sign_in(cfg, 'admin')
                return redirect(url_for('render_list_dbs'))
            elif (readonly_user and readonly_password
                  and hmac.compare_digest(str(readonly_user).encode('utf-8'), user_b)
                  and hmac.compare_digest(str(readonly_password).encode('utf-8'), pass_b)):
                security.sign_in(cfg, 'readonly')
                return redirect(url_for('render_list_dbs'))
            security.login_failed()
            message="Invalid credentials!"
    elif request.args.get('sso_error'):
        message = SSO_ERROR_MESSAGES.get(request.args['sso_error'], '')

    show_default_creds = not local_login_disabled and (
        (admin_user == 'admin' and admin_password == 'admin42')
        or (readonly_user == 'readonly' and readonly_password == 'readonly42')
    )
    return render_template("login.html", message=message,
                           show_default_creds=show_default_creds,
                           okta_enabled=okta_cfg['enabled'],
                           local_login_disabled=local_login_disabled)


@app.route('/logout', methods=['GET', 'POST'])
def logout():
    """POST-only (with CSRF) so another site cannot sign the user out.

    GET stays routed here only to answer 405: without it Werkzeug matches the
    ``/<server>/`` catch-all and redirects ``GET /logout`` to ``/logout/``.
    """
    if request.method != 'POST':
        abort(405)
    g.actor = security.audit_identity()
    session.clear()
    return redirect(url_for('login'))


@app.route('/login/okta')
def okta_login():
    """
    Start the Okta OIDC Authorization Code flow.

    Stores fresh state/nonce values in the (signed cookie) session so they
    survive across gunicorn workers, then redirects to Okta's authorization
    endpoint. The redirect_uri is always generated server-side.
    """
    okta_cfg = mdb.get_okta_config(mdb.get_config(config))
    if not okta_cfg['enabled']:
        return redirect(url_for('login', sso_error='disabled'))
    try:
        meta = oidc.get_provider_metadata(okta_cfg['issuer'])
        redirect_uri = _okta_redirect_uri()
    except oidc.OidcError:
        return redirect(url_for('login', sso_error='exchange'))
    state = secrets.token_urlsafe(32)
    nonce = secrets.token_urlsafe(32)
    session['oidc_state'] = state
    session['oidc_nonce'] = nonce
    session['oidc_verifier'] = verifier = secrets.token_urlsafe(48)
    return redirect(oidc.build_authorize_url(
        meta, okta_cfg['client_id'], redirect_uri, state, nonce,
        okta_cfg['scopes'], verifier))


@app.route('/login/okta/callback')
def okta_callback():
    """
    Complete the Okta OIDC flow: validate state, exchange the code, validate
    the ID token claims (iss/aud/exp/nonce), and map the Okta groups claim to
    a ProxyWeb role (any admin_group match -> admin, else any readonly_group
    match -> readonly, no match -> denied; both settings accept multiple
    comma-separated or YAML-list group names). Groups missing from the ID
    token are fetched from the userinfo endpoint as a fallback.

    Every failure redirects back to /login with a fixed sso_error code; the
    details are only logged server-side.
    """
    # One config snapshot for role mapping and the session stamp: a change
    # made during the token exchange must invalidate this grant.
    cfg = _get_request_config()
    okta_cfg = mdb.get_okta_config(cfg)
    if not okta_cfg['enabled']:
        return redirect(url_for('login', sso_error='disabled'))

    if request.args.get('error'):
        logging.error("Okta callback error: %s (%s)",
                      request.args['error'],
                      request.args.get('error_description', ''))
        return redirect(url_for('login', sso_error='okta'))

    state = request.args.get('state') or ''
    expected_state = session.pop('oidc_state', None)
    nonce = session.pop('oidc_nonce', None)
    verifier = session.pop('oidc_verifier', None) or ''
    if not expected_state or not hmac.compare_digest(str(expected_state).encode('utf-8'), str(state).encode('utf-8')):
        logging.warning("Okta callback: state missing or mismatched")
        return redirect(url_for('login', sso_error='state'))

    code = request.args.get('code') or ''
    try:
        meta = oidc.get_provider_metadata(okta_cfg['issuer'])
        redirect_uri = _okta_redirect_uri()
        tokens = oidc.exchange_code(meta, okta_cfg['client_id'],
                                    okta_cfg['client_secret'], code, redirect_uri,
                                    verifier)
        claims = oidc.decode_id_token_claims(tokens.get('id_token', ''))
        oidc.validate_claims(claims, okta_cfg['issuer'],
                             okta_cfg['client_id'], nonce)
        groups = claims.get('groups')
        if groups is None:
            groups = oidc.fetch_userinfo(
                meta, tokens.get('access_token', ''),
                claims.get('sub')).get('groups')
    except oidc.OidcError as e:
        logging.error("Okta sign-in failed: %s", e)
        return redirect(url_for('login', sso_error='exchange'))

    groups = set(groups) if isinstance(groups, list) else set()
    if groups & set(okta_cfg['admin_groups']):
        role = 'admin'
    elif groups & set(okta_cfg['readonly_groups']):
        role = 'readonly'
    else:
        logging.warning("Okta sign-in denied: authenticated user is not in "
                        "any configured admin/readonly group")
        return redirect(url_for('login', sso_error='not_authorized'))

    # Fresh session before granting access (session-fixation defense); a new
    # csrf_token is minted by ensure_csrf_token on the next request.
    security.sign_in(cfg, role, claims.get('email') or claims.get('sub'))
    return redirect(url_for('render_list_dbs'))


@app.route('/')
@login_required
def render_list_dbs():
    """
    Render the main database/table listing page and populate session state with server and UI metadata.
    
    Attempts to load the default ProxySQL server; if none is configured and the current session role is 'readonly' returns an error page with HTTP 503, otherwise flashes a warning and redirects to the settings edit page. On success, updates session keys: 'server' (selected server), 'dblist' (databases and tables), 'servers' (available servers), 'read_only' (boolean), 'misc' (misc config), and 'history' (list of up to 10 recent SQL statements), then renders the 'list_dbs.html' template for the selected server.
    
    Returns:
        A Flask response — either the rendered list_dbs page, a redirect to the settings edit view, or the error page with status 503.
    
    Raises:
        ValueError: Re-raises unexpected exceptions wrapped as ValueError.
    """
    try:
        server = mdb.get_default_server()
    except ValueError:
        if session.get('role') == 'readonly':
            return render_template("error.html", error="No servers configured. Ask an admin to set one up."), 503
        flash('No servers configured. Please add one below.', 'warning')
        return redirect(url_for('render_settings', action='edit'))
    _prime_session(server, refresh_dblist=True)

    return render_template("list_dbs.html", server=server)

@app.route('/<server>/')
@app.route('/<server>/<database>/<table>/')
@login_required
def render_show_table_content(server, database="main", table="global_variables"):
    """
    Render the table view for a given server/database/table and update session context.
    
    Updates session state (servers, server, dblist, history, table, database, misc, read_only) and loads the requested table's content, then renders the "show_table_info.html" template populated with that content.
    
    Parameters:
        server (str): Identifier of the ProxySQL server to use.
        database (str): Database name to display; defaults to "main".
        table (str): Table name to display; defaults to "global_variables".
    
    Returns:
        str: Rendered HTML of the table view.
    
    Raises:
        ValueError: If any underlying operation (data loading, processing, or rendering) fails.
    """
    _require_known_server(server)
    _prime_session(server, database=database, table=table)
    content = _table_metadata(server, database, table)
    return render_template("show_table_info.html", content=content)

@app.post('/api/sql_preview')
@login_required
def sql_preview():
    """Classify editor SQL with the server's parser (the same statement
    boundaries ProxySQL's SQLite admin will see): a single read-only SELECT
    runs directly; LOAD/SAVE gets the production typed-name confirmation."""
    sql = request.form.get("sql", "")
    statements = _split_sql_statements(sql)
    return jsonify(read_only=_is_read_only_sql(sql),
                   load_save=any(re.match(r'^\s*(LOAD|SAVE)\b', s, re.I) for s in statements))


@app.route('/<server>/<database>/<table>/sql/', methods=['POST'])
@login_required
def render_change(server, database, table):
    """
    Process an ad-hoc SQL statement submitted from the table view and render the table view with results.
    
    Executes the submitted SQL: runs SELECT statements as queries and executes non-SELECT statements as changes. Updates session['sql']; when a statement succeeds and is not already present, appends it to the per-server query history and persists the entry. Read-only users and read-only servers are prevented from executing non-SELECT statements; in that case the current table content is rendered with an error message.
    
    Returns:
        Rendered HTML for the table view (`show_table_info.html`) with `content`, `error`, and `message` provided to the template.
    
    Raises:
        ValueError: If an unexpected exception occurs during processing.
    """
    history_warning = None
    error = ""
    message = ""
    ret = ""
    _require_known_server(server)
    _prime_session(server, database=database, table=table)
    submitted_sql = request.form.get("sql", "")

    started = time.monotonic()
    select = _is_read_only_sql(submitted_sql)
    g.failed = True
    # Non-SELECT statements are mutations: block them for read-only users and
    # read-only servers. The SQL editor only permits SELECTs in these cases,
    # and the form endpoint enforces it independently of the template.
    if not select:
        if session.get('role') == 'readonly':
            error = "Read-only user cannot execute non-SELECT statements"
        elif not security.can_write(server):
            error = "Server is read-only; only SELECT statements are allowed"
    elif _hide_credentials() and _reads_credentials(submitted_sql):
        error = mdb.CREDENTIAL_QUERY_REFUSED
    if error:
        content = _table_metadata(server, database, table)
        return render_template("show_table_info.html", content=content, error=error,
                               message="", submitted_sql=submitted_sql)
    is_query_result = False
    if select:
        try:
            content = mdb.execute_adhoc_query(g.db, server, submitted_sql)
            content['order'] = 'true'
            is_query_result = True
        except ValueError as e:
            # A typo in the user's SELECT is not a server fault: show the
            # database's message in the editor instead of the 500 page. Only
            # mysql.connector errors reach here (wrapped by execute_adhoc_query),
            # and those describe the statement, not the connection DSN.
            content = _table_metadata(server, database, table)
            return render_template("show_table_info.html", content=content,
                                   error=str(e), message="", submitted_sql=submitted_sql)
    else:
        ret = mdb.execute_change(g.db, server, submitted_sql)
        content = _table_metadata(server, database, table)

    # execute_change returns an empty string on success and the client's error
    # output otherwise. Do not look for the substring "ERROR": two of its
    # failure returns ("mysql CLI exited with status N", a connector error)
    # do not contain it, and were reported to the user as a success.
    if ret:
        error = ret
    else:
        g.failed = False
        elapsed = (time.monotonic() - started) * 1000
        count = f"{len(content['rows'])} rows returned · " if select else ""
        message = f"{count}{elapsed:.0f} ms"
    normalized_sql = history_store.redact_sql(submitted_sql.replace("\r\n", "\n").strip())
    if normalized_sql and normalized_sql not in g.nav_history and not error:
        g.nav_history.append(normalized_sql)
        g.nav_history = g.nav_history[-10:]
        user_label = session.get('sso_user') or session.get('role', 'admin')
        try:
            history_store.append_query_history(server, normalized_sql, user_label)
        except (OSError, ValueError) as e:
            # The change itself succeeded; don't fail the page over history,
            # but say so — otherwise recording stops with no visible sign.
            logging.error("Query history not updated for %s: %s", server, e)
            history_warning = ("Query history was not updated: the history file "
                               "is unreadable. Clear the history to start a new one.")

    return render_template("show_table_info.html", content=content, error=error,
                           message=message, history_warning=history_warning,
                           submitted_sql=submitted_sql, is_query_result=is_query_result)

@app.route('/<server>/adhoc/')
@login_required
def adhoc_report(server):
    _require_known_server(server)
    _prime_session(server)
    adhoc_results = mdb.execute_adhoc_report(
        g.db, server, _is_read_only_sql,
        _reads_credentials if _hide_credentials() else lambda sql: False)
    return render_template("show_adhoc_report.html", adhoc_results=adhoc_results)


@app.route('/settings/<action>/', methods=['GET', 'POST'])
@login_required
@admin_required
def render_settings(action):
    """
    Render the settings page and optionally persist updated configuration.

    Parameters:
        action (str): 'edit' to load the current configuration file for editing, or 'save' to validate and atomically persist the submitted YAML configuration.

    Returns:
        A Flask response rendering the 'settings.html' template with `config_file_content` and `message`.

    Raises:
        ValueError: If YAML validation, file I/O, or write operations fail.
    """
    if action not in ('edit', 'save'):
        abort(404)
    if action == 'save' and request.method != 'POST':
        abort(405)
    if action == 'edit' and request.method != 'GET':
        abort(405)
    config_file_content = ""
    message = ""
    save_error = ""
    config_file_original = None
    if action == 'edit':
        with open(config, "r") as f:
            config_file_content = config_file_original = f.read()
    if action == 'save':
        # Browsers submit textarea text with CRLF line endings; store LF.
        raw = request.form.get("settings", "").replace("\r\n", "\n")
        try:
            # Validates before writing; on failure nothing was written.
            _backup_and_write_config(raw)
            message = "success"
        except mdb.ConfigValidationError as e:
            # Re-show the editor with the submitted text: a 500 page here
            # threw away everything the user had typed.
            config_file_content = raw
            save_error = str(e)
            g.failed = True
            with open(config, "r") as f:
                config_file_original = f.read()
        except config_store.Conflict:
            config_file_content = raw
            save_error = 'Configuration changed. Copy your edits and reload to compare.'
            g.failed = True
            g.conflict = True
            with open(config, "r") as f:
                config_file_original = f.read()
    # Servers that exist only because of PROXYWEB_SERVERS (not in the file),
    # so the editor can explain why they are missing from it.
    # A broken file must not stop the editor from loading (it is how the file
    # gets fixed), so fall back to listing every env server.
    try:
        file_servers = mdb.get_config(config, apply_env=False).get('servers') or {}
    except Exception:
        file_servers = {}
    env_servers = [n for n in mdb.get_env_managed_servers() if n not in file_servers]
    return render_template("settings.html", config_file_content=config_file_content, message=message,
                           env_servers=env_servers, save_error=save_error,
                           config_file_original=config_file_original,
                           # The revision of the exact text shown (not a re-read
                           # that could already include another save); a rejected
                           # save keeps the revision it was edited against.
                           revision=(request.form.get('revision', '') if save_error
                                     else g.get('revision') if action == 'save'
                                     else config_store.revision(config_file_original, app.secret_key)),
                           backups=[f.name for f in config_store.snapshots(config)]), (
                               409 if g.get('conflict') else 400 if save_error else 200)


@app.route('/settings/ui_save/', methods=['POST'])
@login_required
@admin_required
def settings_ui_save():
    """
    Save UI-submitted settings to the application's configuration after validation and backup.

    Validates the provided YAML and configuration shape, writes a backup of the current config file, and atomically replaces the config with the validated content.

    Returns:
        dict: On success, JSON {'success': True, 'message': 'Settings saved successfully'}.
        dict: On validation failure, JSON {'success': False, 'error': <message>} with HTTP 400.
        dict: On other errors, JSON {'success': False, 'error': <message>}.
    """
    try:
        # Get form data and build YAML
        form_data = request.form.to_dict()

        existing_cfg = mdb.get_config(config, apply_env=False)
        config_store.preserve_secrets(form_data, existing_cfg)
        existing_skip_vars = (existing_cfg.get('global') or {}).get('config_diff_skip_variable')

        # The Okta client_secret is never sent to the browser (settings_load_ui
        # blanks it), so an unchanged save submits it empty. When Okta is being
        # configured but the secret field is blank, preserve the stored secret
        # instead of wiping it. Only do this when Okta is actually configured in
        # the form, so a form with no Okta fields doesn't resurrect a stray block.
        okta_configured = (
            mdb._form_checkbox(form_data.get('auth_okta_enabled', '')) or
            form_data.get('auth_okta_issuer', '').strip() or
            form_data.get('auth_okta_client_id', '').strip())
        if okta_configured and not form_data.get('auth_okta_client_secret', '').strip():
            existing = (existing_cfg.get('auth', {}) or {}).get('okta') or {}
            if isinstance(existing, dict) and existing.get('client_secret'):
                form_data['auth_okta_client_secret'] = existing['client_secret']

        yaml_config = mdb.form_data_to_yaml(form_data, existing_skip_vars=existing_skip_vars)

        # _backup_and_write_config validates before touching the file; its
        # ConfigValidationError describes the config, safe to show the user.
        try:
            _backup_and_write_config(yaml_config)
        except mdb.ConfigValidationError as ve:
            logging.error(f"settings_ui_save validation failed: {ve}")
            return jsonify({'success': False, 'error': str(ve)}), 400

        return jsonify(success=True, revision=g.revision, message='Settings saved successfully')
    except config_store.Conflict:
        raise
    except mdb.ConfigValidationError as exc:
        return jsonify(success=False, error=str(exc)), 400
    except Exception as e:
        logging.exception(f"Error saving settings from UI: {e}")
        return jsonify({'success': False, 'error': _redacted_error()})


@app.route('/settings/load_ui/', methods=['GET'])
@login_required
@admin_required
def settings_load_ui():
    """
    Return the current application configuration formatted for the UI.

    Returns:
        Response: JSON object with either:
            - {'success': True, 'config': <dict>} on success, or
            - {'success': False, 'error': '<error message>'} on failure.
    """
    try:
        raw = Path(config).read_text()
        cfg = config_store.masked(mdb.yaml.safe_load(raw))
        return jsonify(success=True, config=cfg, revision=config_store.revision(raw, app.secret_key))
    except Exception as e:
        logging.exception(f"Error loading config for UI: {e}")
        return jsonify({'success': False, 'error': _redacted_error()})


@app.route('/settings/export/', methods=['GET'])
@login_required
@admin_required
def settings_export():
    """
    Provide the YAML representation of the current configuration.

    Returns:
        dict: JSON-serializable payload with either:
            - {'success': True, 'yaml': <str>} on success, where <str> is the config YAML, or
            - {'success': False, 'error': <str>} on failure, where <str> is the error message.
    """
    # Export the file as written (comments kept), not the env-overridden view:
    # an exported file may be imported straight back. ``?snapshot=<name>``
    # returns one of the dated backups for the restore preview instead.
    snapshot = request.args.get('snapshot')
    path = Path(config)
    if snapshot:
        path = next((f for f in config_store.snapshots(config) if f.name == snapshot), None)
        if path is None:
            abort(404)
    try:
        raw = path.read_text()
        if len(raw.encode()) > mdb.MAX_EXPORT:
            return jsonify(success=False, error='Configuration exceeds export size limit.'), 413
        filename = f"config-{datetime.now().strftime('%Y%m%d-%H%M%S')}.yml"
        # Always the live file's revision: a save made from a snapshot preview
        # must still be checked against the current config.
        current = raw if not snapshot else Path(config).read_text()
        return jsonify(success=True, yaml=raw, filename=filename,
                       revision=config_store.revision(current, app.secret_key))
    except Exception as e:
        logging.exception(f"Error exporting config: {e}")
        return jsonify({'success': False, 'error': _redacted_error()})


@app.route('/settings/import/', methods=['POST'])
@login_required
@admin_required
def settings_import():
    """
    Import a new application configuration from uploaded YAML content.

    Validates the uploaded YAML for syntax and required configuration shape before modifying persistent state, creates a backup of the existing config file as "<config>.bak", then atomically replaces the configuration file with the provided YAML. On success returns a JSON object indicating success; on failure returns a JSON object with an error message and logs the exception.

    Returns:
        dict: JSON-serializable mapping. On success: `{'success': True, 'message': 'Configuration imported successfully'}`.
              On error: `{'success': False, 'error': '<error message>'}`.
    """
    try:
        # Get uploaded YAML content
        yaml_content = request.form.get('yaml_content', '')

        # _backup_and_write_config validates syntax and shape before writing.
        # Its ConfigValidationError describes the uploaded file, so report it instead of
        # the generic redacted error — otherwise the user can't tell why the
        # import was refused.
        try:
            _backup_and_write_config(yaml_content)
        except mdb.ConfigValidationError as ve:
            logging.error(f"settings_import validation failed: {ve}")
            return jsonify({'success': False, 'error': str(ve)}), 400

        return jsonify(success=True, message='Configuration imported successfully')
    except config_store.Conflict:
        raise
    except mdb.ConfigValidationError as exc:
        return jsonify(success=False, error=str(exc)), 400
    except Exception as e:
        logging.exception(f"Error importing config: {e}")
        return jsonify({'success': False, 'error': _redacted_error()})


@app.route('/settings/test_connection/', methods=['POST'])
@login_required
@admin_required
def settings_test_connection():
    """Test a ProxySQL DSN submitted from the Settings UI before saving."""
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({'success': False, 'error': 'Invalid request'}), 400
    dsns = config_store.dsn_list(mdb.get_config(config, apply_env=False), data.get('server'))
    # The page tests the server's first DSN, and a save keeps that entry's TLS
    # options even when the host, port or user changed.
    tls = mdb.tls_options(dsns[0]) if dsns and isinstance(dsns[0], dict) else {}
    for dsn in dsns:
        if isinstance(dsn, dict) and all(str(dsn.get(k, '')) == str(data.get(k, '')) for k in ('host', 'port', 'user')):
            data['passwd'] = data.get('passwd') or dsn.get('passwd', '')
            break
    result = mdb.test_server_connection(data, tls)
    return jsonify(result)


@app.route('/<server>/config_diff/')
@login_required
def render_config_diff(server):
    """
    Render the configuration-diff page for the specified server.
    
    Parameters:
        server (str): Identifier of the server whose configuration diff will be displayed.
    
    Returns:
        flask.Response: Rendered HTML response for the configuration diff page.
    """
    _require_known_server(server)
    _prime_session(server)
    return render_template('config_diff.html', server=server, protocols=g.get('nav_protocols'))


@app.route('/<server>/config_diff/get', methods=['POST'])
@login_required
def get_config_diff(server):
    """
    Return configuration differences for the given ProxySQL server.
    
    Parameters:
        server (str): Identifier of the server whose Disk/Memory/Runtime configuration differences should be retrieved.
    
    Returns:
        Response: JSON object with `success` (bool) and:
            - `diff` (object) when `success` is True: the configuration differences grouped by source.
            - `error` (str) when `success` is False: error message explaining the failure.
    """
    _require_known_server(server)
    try:
        version = config_store.revision(Path(config).read_text(), app.secret_key)
        diff_data = mdb.get_config_diff(server, hide_credentials=_hide_credentials())
        # Lets the skip-variable editor send If-Match on its config write.
        diff_data['revision'] = version
        return jsonify({'success': True, 'diff': diff_data})
    except Exception as e:
        logging.exception(f"Error getting config diff: {e}")
        return jsonify({'success': False, 'error': _redacted_error()})


@app.route('/<server>/dump/', methods=['GET'])
@login_required
@admin_required
def dump_database(server):
    """
    Download a data-only mysqldump of the server's `main` database
    (runtime_* tables excluded) as a timestamped .sql attachment.

    Admin-only: readonly users get 403. Unknown servers get 404.

    Parameters:
        server (str): Identifier of the ProxySQL server to dump.

    Returns:
        flask.Response: The dump as an `application/sql` attachment named
        `proxysql_<server>_<yyyymmdd-hhmmss>.sql`, or a redirect to the
        main page with a flashed error if the dump fails.
    """
    if server not in mdb.get_servers():
        abort(404)
    try:
        sql_text = mdb.dump_database(g.db, server)
    except Exception as e:
        g.failed = True
        if isinstance(e, OverflowError):
            return str(e), 413
        logging.exception(f"Error dumping database for server {server}: {e}")
        flash(f'Database dump failed: {_redacted_error()}', 'danger')
        return redirect(url_for('render_list_dbs'))
    filename = f"proxysql_{server}_{datetime.now().strftime('%Y%m%d-%H%M%S')}.sql"
    return Response(
        sql_text,
        mimetype='application/sql',
        headers={'Content-Disposition': f'attachment; filename="{filename}"'},
    )


@app.route('/api/update_config_skip_variables', methods=['POST'])
@login_required
@admin_required
def update_config_skip_variables():
    """
    Update the list of variables to skip when computing configuration differences.

    Expects a JSON request body containing a `skip_variables` array of variable names to store
    under the config's `global.config_diff_skip_variable` key. Persists the updated configuration
    to disk (creates a `.bak` backup of the existing config before writing).

    Returns:
        dict: JSON response with `{'success': True}` on success, or
              `{'success': False, 'error': <message>}` on failure describing the error.
    """
    try:
        data = request.get_json(silent=True)
        if not data:
            return jsonify({'success': False, 'error': 'Invalid request'}), 400
        skip_variables = data.get('skip_variables', [])
        if (not isinstance(skip_variables, list)
                or not all(isinstance(v, str) for v in skip_variables)):
            return jsonify({'success': False,
                            'error': 'skip_variables must be a list of strings'}), 400

        # Read the file as written: this dict is saved back to disk, so the
        # env-overridden view would persist PROXYWEB_* servers and secrets.
        config_data = mdb.get_config(config, apply_env=False)

        # Update skip_variables in global section
        if 'global' not in config_data:
            config_data['global'] = {}
        config_data['global']['config_diff_skip_variable'] = skip_variables

        try:
            _backup_and_write_config(mdb.dict_to_yaml(config_data))
        except mdb.ConfigValidationError as ve:
            return jsonify({'success': False, 'error': str(ve)}), 400

        logging.info(f"Updated config_diff_skip_variable: {skip_variables}")
        return jsonify({'success': True})
    except config_store.Conflict:
        raise
    except mdb.ConfigValidationError as exc:
        return jsonify(success=False, error=str(exc)), 400
    except Exception as e:
        logging.exception(f"Error updating config skip variables: {e}")
        return jsonify({'success': False, 'error': _redacted_error()})


# API Routes for Inline Editing
@app.route('/api/update_row', methods=['POST'])
@login_required
def api_update_row():
    """
    Handle an API request to update a single row in a table.
    
    Expects a JSON payload with the following keys in the request body:
    - server (str): target server identifier.
    - database (str): target database name.
    - table (str): target table name.
    - pkValues (dict): primary key column -> value for the row to update; every PK column must be present (send null for a NULL key).
    - columnNames (list): column names corresponding to the data values.
    - data (list): values to write for the specified columns.
    
    Behavior:
    - Rejects requests with missing/invalid JSON with a 400 response.
    - Rejects updates if the server/table is read-only or the table name starts with "runtime_" with a 403 response.
    - Delegates the update to mdb.update_row and returns its result as JSON.
    - On unexpected errors returns a JSON object with `{'success': False, 'error': <message>}`.
    
    Returns:
    A JSON response produced by the update operation or an error object; HTTP status codes:
    - 200 for successful update responses from mdb.update_row,
    - 400 for invalid requests,
    - 403 for attempts to modify read-only/runtime tables.
    """
    try:
        data = request.get_json(silent=True)
        if not data:
            return jsonify({'success': False, 'error': 'Invalid request'}), 400
        server = data['server']
        database = data['database']
        table = data['table']
        pk_values = data['pkValues']
        column_names = data['columnNames']
        row_data = data['data']

        rejection = _row_write_rejection(server, database, table)
        if rejection:
            return rejection

        _log_api_request('/api/update_row', {
            'Server': server, 'Database': database, 'Table': table,
            'PK Values': pk_values, 'Column Names': column_names, 'Row Data': row_data,
        })

        result = mdb.update_row(g.db, server, database, table, pk_values, row_data, data.get('matchOriginal'))
        logging.debug(f"Update result: {result}")
        return jsonify(result), 409 if result.get('conflict') else 200
    except Exception as e:
        logging.exception(f"API error in update_row: {str(e)}")
        return jsonify({'success': False, 'error': _redacted_error()})


@app.route('/api/delete_row', methods=['POST'])
@login_required
def api_delete_row():
    """
    Delete a single row from the specified table on the given server.
    
    Expects a JSON payload with the following keys in the request body:
        server (str): Server identifier to operate on.
        database (str): Database/schema name containing the table.
        table (str): Table name from which to delete the row.
        pkValues (dict): Mapping of primary key column names to their values identifying the row.
    
    Behavior:
        - Rejects the request with HTTP 400 if the JSON payload is missing or invalid.
        - Rejects the request with HTTP 403 if the target server/table is read-only or if the table name starts with "runtime_".
        - Calls the underlying data layer to perform the delete; on success returns that result as JSON.
        - On unexpected errors returns JSON with `{'success': False, 'error': <message>}`.
    
    Returns:
        JSON object with the operation result (e.g., `{'success': True, ...}` on success or `{'success': False, 'error': <message>}` on failure).
    """
    try:
        data = request.get_json(silent=True)
        if not data:
            return jsonify({'success': False, 'error': 'Invalid request'}), 400
        server = data['server']
        database = data['database']
        table = data['table']
        pk_values = data['pkValues']

        rejection = _row_write_rejection(server, database, table)
        if rejection:
            return rejection

        _log_api_request('/api/delete_row', {
            'Server': server, 'Database': database, 'Table': table,
            'PK Values': pk_values,
        })

        result = mdb.delete_row(g.db, server, database, table, pk_values, data.get('matchOriginal'))
        logging.debug(f"Delete result: {result}")
        return jsonify(result), 409 if result.get('conflict') else 200
    except Exception as e:
        logging.exception(f"API error in delete_row: {str(e)}")
        return jsonify({'success': False, 'error': _redacted_error()})


@app.route('/api/insert_row', methods=['POST'])
@login_required
def api_insert_row():
    """
    Insert a new row into the specified table on the given server.
    
    Expects a JSON request body with these keys:
    - server (str): target server identifier.
    - database (str): database/schema name.
    - table (str): target table name.
    - columnNames (list[str]): list of column names for the new row.
    - data (list|dict): values for the new row (format expected by the underlying DB helper).
    
    If the target server or table is read-only or the table name starts with "runtime_", the request is rejected with a 403 response. If the request body is missing or invalid, a 400 response is returned. On success, returns the JSON result produced by the underlying insert operation; on error returns JSON with {'success': False, 'error': <message>}.
    """
    try:
        data = request.get_json(silent=True)
        if not data:
            return jsonify({'success': False, 'error': 'Invalid request'}), 400
        server = data['server']
        database = data['database']
        table = data['table']
        column_names = data['columnNames']
        row_data = data['data']

        rejection = _row_write_rejection(server, database, table)
        if rejection:
            return rejection

        _log_api_request('/api/insert_row', {
            'Server': server, 'Database': database, 'Table': table,
            'Column Names': column_names, 'Row Data': row_data,
        })

        result = mdb.insert_row(g.db, server, database, table, column_names, row_data)
        logging.debug(f"Insert result: {result}")
        return jsonify(result)
    except Exception as e:
        logging.exception(f"API error in insert_row: {str(e)}")
        return jsonify({'success': False, 'error': _redacted_error()})


@app.route('/api/get_schema', methods=['GET'])
@login_required
def api_get_schema():
    """
    Retrieve schema information for a table, including CHECK constraints and default values.
    
    Parameters:
        table (str, query param): Name of the table to inspect; required.
    
    Returns:
        dict: JSON object with `success` (bool). On success includes `schema` containing the table schema details; on failure includes `error` with an error message.
    """
    try:
        table_name = request.args.get('table', '')
        if not table_name:
            return jsonify({'success': False, 'error': 'Table name required'})

        server = _requested_server(request.args)
        rejection = _unknown_server_response(server)
        if rejection:
            return rejection
        database = request.args.get('database') or session.get('database', 'main')

        schema_info = mdb.get_table_schema(g.db, server, database, table_name)
        return jsonify(success=True, schema=schema_info,
                       primaryKeys=mdb.get_primary_key_columns(g.db, server, database, table_name))
    except Exception as e:
        logging.exception(f"Schema extraction error: {e}")
        return jsonify({'success': False, 'error': _redacted_error()})


_ALLOWED_PROXYSQL_CMD = re.compile(r'^\s*(LOAD|SAVE|SELECT\s+CONFIG)\b', re.IGNORECASE)

@app.route('/api/table_data')
@login_required
def api_table_data():
    """Serve paginated table data for DataTables server-side processing."""
    try:
        server = request.args.get('server', session.get('server', ''))
        database = request.args.get('database', 'main')
        table = request.args.get('table', '')
        try:
            draw = int(request.args.get('draw', 1))
            start = int(request.args.get('start', 0))
            length = int(request.args.get('length', 100))
            order_col = int(request.args.get('order[0][column]', 0))
        except (ValueError, TypeError):
            return jsonify({'draw': 1, 'recordsTotal': 0,
                            'recordsFiltered': 0, 'data': [],
                            'error': 'Invalid numeric pagination parameter'}), 400
        search_value = request.args.get('search[value]', '')
        order_dir = request.args.get('order[0][dir]', 'asc')

        if not server or not table or server not in mdb.get_servers():
            return jsonify({'draw': draw, 'recordsTotal': 0,
                            'recordsFiltered': 0, 'data': [],
                            'error': 'Missing or invalid server/table parameter'})

        result = mdb.get_table_content_paginated(
            g.db, server, database, table,
            start=start, length=length,
            search_value=search_value,
            order_column=order_col, order_dir=order_dir,
            hide_credentials=_hide_credentials(),
        )
        result['draw'] = draw
        return jsonify(result)
    except Exception as e:
        logging.exception(f"API error in table_data: {e}")
        try:
            safe_draw = int(request.args.get('draw', 1))
        except (ValueError, TypeError):
            safe_draw = 1
        return jsonify({'draw': safe_draw,
                        'recordsTotal': 0, 'recordsFiltered': 0,
                        'data': [], 'error': _redacted_error()})


@app.route('/api/execute_proxysql_command', methods=['POST'])
@login_required
def api_execute_proxysql_command():
    """
    Execute allowed ProxySQL administrative commands submitted via the request form.
    
    Reads the 'sql' form field, validates that each statement is an allowed ProxySQL administrative command (e.g., LOAD, SAVE, or SELECT CONFIG), executes the commands against the server from the session (falling back to the configured default server), and returns execution status.
    
    Returns:
        dict: JSON-serializable object: `{'success': True}` on success; `{'success': False, 'error': <message>}` on failure or validation error.
    """
    try:
        sql = request.form.get('sql', '')
        if not sql:
            return jsonify({'success': False, 'error': 'SQL command required'})

        statements = _split_sql_statements(sql)
        if not statements or not all(_ALLOWED_PROXYSQL_CMD.match(s) for s in statements):
            logging.warning(f"Rejected disallowed command in execute_proxysql_command: {sql[:200]}")
            return jsonify({'success': False, 'error': 'Only ProxySQL LOAD/SAVE administrative commands are allowed'})

        server = _requested_server(request.form)
        rejection = _unknown_server_response(server)
        if rejection:
            return rejection

        if not security.can_write(server):
            return jsonify({'success': False, 'error': 'Server is in read-only mode'}), 403

        # Execute the SQL commands
        error = mdb.execute_change(g.db, server, sql)

        if error:
            # Convert error to string if it's an exception object
            error_msg = str(error)
            logging.error(f"ProxySQL command execution error: {error_msg}")
            return jsonify({'success': False, 'error': error_msg})
        else:
            logging.info(f"ProxySQL command executed successfully: {sql[:100]}")
            return jsonify({'success': True})

    except Exception as e:
        logging.exception(f"API error in execute_proxysql_command: {str(e)}")
        return jsonify({'success': False, 'error': _redacted_error()})


@app.route('/<server>/query_history/')
@login_required
def query_history(server):
    """
    Render the query history page for the specified ProxySQL server.
    
    Loads server context (servers list, databases/tables, misc config, and read-only flag), retrieves recent query history for the server, and renders the query_history.html template with that history.
    
    Parameters:
        server (str): Identifier of the ProxySQL server whose query history to display.
    
    Returns:
        A Flask response rendering the `query_history.html` template with the server and its reversed history list.
    """
    _require_known_server(server)
    _prime_session(server)
    history = history_store.load_query_history(server, redacted_only=_hide_credentials())
    history.reverse()
    return render_template("query_history.html", server=server, history=history)


@app.route('/api/clear_query_history', methods=['POST'])
@login_required
def api_clear_query_history():
    """
    Clear the saved query history for a ProxySQL server and reset the in-session history.
    
    Validates the provided server (from JSON 'server' field or session) and enforces that the server exists and the caller is not read-only. On success, clears the server's persisted query history via history_store.clear_query_history and sets session['history'] to an empty list.
    
    Returns:
    	JSON object indicating success or error. On success: {'success': True}. On invalid server: {'success': False, 'error': 'Invalid server'} with HTTP 400. If the caller or server is read-only: aborts with HTTP 403.
    """
    data = request.get_json(silent=True) or {}
    server = data.get('server', session.get('server'))
    rejection = _unknown_server_response(server)
    if rejection:
        return rejection
    if not security.can_write(server):
        abort(403)
    history_store.clear_query_history(server)
    session.pop('history', None)
    return jsonify({'success': True})


@app.errorhandler(Exception)
def handle_exception(e):
    """Render a redacted error page; full traceback goes to the log."""
    from werkzeug.exceptions import HTTPException
    if isinstance(e, HTTPException):
        return e.get_response()
    logging.exception(e)
    # Avoid echoing raw exception text — mysql.connector, subprocess and
    # requests can embed connection strings or credentials in their messages.
    return render_template(
        "error.html",
        error=f"{type(e).__name__}: see server logs for details",
    ), 500


if __name__ == '__main__':
    debug = os.environ.get('FLASK_DEBUG', '0') == '1'
    app.run(host='0.0.0.0', debug=debug)
