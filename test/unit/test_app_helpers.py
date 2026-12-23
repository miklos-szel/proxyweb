"""Pure-Python unit tests for app.py SQL classification and Flask route guards."""

import unittest

import tempfile
import os
from pathlib import Path as _Path
from unittest.mock import patch

with patch.dict(os.environ, PROXYWEB_SECRET_KEY="test-key-" * 5, PROXYWEB_ADMIN_PASSWORD="test-pass"):
    import app as proxyweb_app


class TestSqlClassification(unittest.TestCase):
    """_split_sql_statements and _is_read_only_sql edge cases."""

    def test_single_select_allowed(self):
        self.assertTrue(proxyweb_app._is_read_only_sql("SELECT 1"))
        self.assertTrue(proxyweb_app._is_read_only_sql("  /* note */ SELECT * FROM mysql_servers; "))
        self.assertTrue(proxyweb_app._is_read_only_sql("-- comment\nSELECT ';' AS semi"))

    def test_mutations_and_smuggling_rejected(self):
        for sql in (
            "INSERT INTO mysql_servers VALUES (1, 'a', 3306)",
            "UPDATE mysql_servers SET weight=1",
            "DELETE FROM mysql_servers",
            "SELECT 1; DELETE FROM mysql_servers",
            "SELECT 'a/*'; DELETE FROM mysql_servers; SELECT '*/b'",
            "WITH cte AS (SELECT 1) DELETE FROM mysql_servers",
            "LOAD MYSQL SERVERS TO RUNTIME",
            "",
        ):
            with self.subTest(sql=sql):
                self.assertFalse(proxyweb_app._is_read_only_sql(sql))


class TestFlaskRouteGuards(unittest.TestCase):
    """In-process Flask test client checks for auth, CSRF, and HTTP methods."""

    def setUp(self):
        state = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, PROXYWEB_ADMIN_PASSWORD="test-pass", PROXYWEB_STATE_DIR=state))
        self.enterContext(patch.dict(os.environ, PROXYWEB_SECRET_KEY="test-key-" * 5))
        self.enterContext(proxyweb_app.app.app_context())
        self.client = proxyweb_app.app.test_client()

    def test_non_ascii_login_does_not_500(self):
        self.client.get("/login")
        with self.client.session_transaction() as sess:
            token = sess["csrf_token"]
        resp = self.client.post("/login", data={"_csrf_token": token, "username": "admín", "password": "pässword"})
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"Invalid credentials", resp.data)

    def test_get_settings_save_returns_405(self):
        with self.client.session_transaction() as sess:
            sess["logged_in"] = True
            sess["role"] = "admin"
            sess["version"] = proxyweb_app.security.auth_version(proxyweb_app.mdb.get_config())
            sess["issued"] = proxyweb_app.time.time()
        resp = self.client.get("/settings/save/")
        self.assertEqual(resp.status_code, 405)

    def test_non_ascii_csrf_token_is_403_not_500(self):
        with self.client.session_transaction() as sess:
            sess["logged_in"] = True
            sess["role"] = "admin"
            sess["version"] = proxyweb_app.security.auth_version(proxyweb_app.mdb.get_config())
            sess["issued"] = proxyweb_app.time.time()
            sess["csrf_token"] = "valid-ascii-token"
        resp = self.client.post(
            "/api/clear_query_history",
            data={"_csrf_token": "tokén"},
        )
        self.assertEqual(resp.status_code, 403)

    def test_login_and_logout_require_csrf(self):
        self.assertEqual(self.client.post('/login').status_code, 403)
        self.assertEqual(self.client.get('/logout').status_code, 405)
        self.assertEqual(self.client.post('/logout').status_code, 403)

    def test_login_limiter_and_headers(self):
        with patch.dict(os.environ, PROXYWEB_LOGIN_ATTEMPTS='1'):
            page = self.client.get('/login')
            self.assertEqual(page.headers['Cache-Control'], 'no-store')
            self.assertIn('Content-Security-Policy-Report-Only', page.headers)
            with self.client.session_transaction() as sess:
                data = {'_csrf_token': sess['csrf_token']}
            self.assertEqual(self.client.post('/login', data=data).status_code, 200)
            self.assertEqual(self.client.post('/login', data=data).status_code, 429)

    def test_signing_key_is_str_and_never_empty(self):
        """YAML parses the shipped all-digit placeholder as int; Flask needs str.
        An empty key is refused (config save turns that into a 400)."""
        with self.assertLogs(level='WARNING'):
            self.assertEqual(proxyweb_app.security.signing_key({'flask': {'SECRET_KEY': 12345678901234567890}}),
                             '12345678901234567890')
        self.assertEqual(proxyweb_app.security.signing_key({'flask': {'SECRET_KEY': 'k' * 32}}, warn=False), 'k' * 32)
        for key in (None, '', '   '):
            with self.assertRaises(proxyweb_app.mdb.ConfigValidationError):
                proxyweb_app.security.signing_key({'flask': {'SECRET_KEY': key}})

    def test_default_credentials_hint_is_shown(self):
        """The login page shows the default-credentials hint while admin42/readonly42 are in use."""
        cfg = proxyweb_app.mdb.get_config()
        cfg['auth'].update(admin_user='admin', admin_password='admin42')
        with patch.object(proxyweb_app, '_get_request_config', return_value=cfg):
            self.assertIn(b'Default credentials detected', self.client.get('/login').data)
            cfg['auth']['admin_password'] = 'changed'
            cfg['auth']['readonly_password'] = ''
            self.assertNotIn(b'Default credentials detected', self.client.get('/login').data)

    def test_login_limiter_is_shared_and_prunes_expired_entries(self):
        """Login attempts are counted in a JSON file under PROXYWEB_STATE_DIR, so
        every worker (here: two independent clients) shares one counter."""
        import json
        state = os.environ['PROXYWEB_STATE_DIR']
        path = os.path.join(state, 'login_attempts.json')
        with open(path, 'w') as f:
            json.dump({'10.0.0.9': [1, 99]}, f)  # expired long ago
        other = proxyweb_app.app.test_client()
        with patch.dict(os.environ, PROXYWEB_LOGIN_ATTEMPTS='2'):
            for client in (self.client, other):
                client.get('/login')
            def attempt(client):
                with client.session_transaction() as sess:
                    token = sess['csrf_token']
                return client.post('/login', data={'_csrf_token': token, 'username': 'x', 'password': 'y'})
            self.assertEqual(attempt(self.client).status_code, 200)
            self.assertEqual(attempt(other).status_code, 200)
            self.assertEqual(attempt(self.client).status_code, 429)
        with open(path) as f:
            stored = json.load(f)
        self.assertNotIn('10.0.0.9', stored)
        # The blocked third attempt is refused without being recorded.
        self.assertEqual(stored['127.0.0.1'][1], 2)

    def _post_login(self, client, username='x', password='y'):
        client.get('/login')
        with client.session_transaction() as sess:
            token = sess['csrf_token']
        return client.post('/login', data={'_csrf_token': token, 'username': username, 'password': password})

    def test_blocked_login_attempts_cost_no_disk_write(self):
        """Every refused POST /login still rewrote the attempts file (two fsyncs
        under a global lock), so a flood of blocked requests became disk I/O."""
        with patch.dict(os.environ, PROXYWEB_LOGIN_ATTEMPTS='2'):
            self.assertEqual(self._post_login(self.client).status_code, 200)
            self.assertEqual(self._post_login(self.client).status_code, 200)
            with patch.object(proxyweb_app.mdb, 'atomic_write') as write:
                for _ in range(5):
                    self.assertEqual(self._post_login(self.client).status_code, 429)
            write.assert_not_called()

    def test_successful_logins_do_not_use_up_the_limit(self):
        """Every attempt was counted, so users signing in correctly from one
        shared address (an office NAT) were locked out after ten logins. Only
        rejected passwords count; a success neither counts nor resets them."""
        import json
        state = os.environ['PROXYWEB_STATE_DIR']
        with patch.dict(os.environ, PROXYWEB_LOGIN_ATTEMPTS='2'):
            for _ in range(6):
                other = proxyweb_app.app.test_client()
                resp = self._post_login(other, 'admin', 'test-pass')
                self.assertEqual(resp.status_code, 302, resp.data[:200])
            self.assertEqual(self._post_login(self.client).status_code, 200)  # 1st failure
            self.assertEqual(self._post_login(proxyweb_app.app.test_client(), 'admin', 'test-pass').status_code, 302)
            self.assertEqual(self._post_login(self.client).status_code, 200)  # 2nd failure
            # A success in between does not give the failures back.
            self.assertEqual(self._post_login(proxyweb_app.app.test_client(), 'admin', 'test-pass').status_code, 429)
            self.assertEqual(self._post_login(self.client).status_code, 429)
        with open(os.path.join(state, 'login_attempts.json')) as f:
            self.assertEqual(json.load(f)['127.0.0.1'][1], 2)

    def test_posts_with_local_login_disabled_are_not_counted(self):
        """With local login disabled no password is ever checked, so such posts
        cannot be guesses and must not use up the limit."""
        cfg = proxyweb_app.mdb.get_config()
        cfg['auth']['okta'] = {'enabled': True, 'issuer': 'https://idp.example', 'client_id': 'c',
                               'client_secret': 's', 'disable_local_login': True}
        with patch.dict(os.environ, PROXYWEB_LOGIN_ATTEMPTS='1'), \
                patch.object(proxyweb_app, '_get_request_config', return_value=cfg):
            for _ in range(4):
                self.assertEqual(self._post_login(self.client).status_code, 200)
        self.assertFalse(os.path.exists(os.path.join(os.environ['PROXYWEB_STATE_DIR'], 'login_attempts.json')))

    def test_corrupt_login_attempt_file_does_not_block_login(self):
        state = os.environ['PROXYWEB_STATE_DIR']
        with open(os.path.join(state, 'login_attempts.json'), 'w') as f:
            f.write('{not json')
        self.client.get('/login')
        with self.client.session_transaction() as sess:
            token = sess['csrf_token']
        with self.assertLogs(level='WARNING'):
            resp = self.client.post('/login', data={'_csrf_token': token, 'username': 'x', 'password': 'y'})
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b'Invalid credentials', resp.data)

    def test_prod_confirm_load_save_defaults_on(self):
        """global.prod_confirm_load_save is on when omitted and can be turned off."""
        cfg = {'global': {}, 'servers': {'prod-1': {}}}
        with proxyweb_app.app.test_request_context(), \
                patch.object(proxyweb_app, '_get_request_config', return_value=cfg):
            proxyweb_app.session['server'] = 'prod-1'
            self.assertIs(proxyweb_app.inject_prod_warning()['prod_confirm_enabled'], True)
            cfg['global']['prod_confirm_load_save'] = False
            self.assertIs(proxyweb_app.inject_prod_warning()['prod_confirm_enabled'], False)

    def test_auto_environment_uses_name_but_explicit_environment_wins(self):
        server = {'environment': 'auto'}
        cfg = {'servers': {'Production-1': server}}
        with proxyweb_app.app.test_request_context(), patch.object(proxyweb_app, '_get_request_config', return_value=cfg):
            proxyweb_app.session['server'] = 'Production-1'
            self.assertEqual(proxyweb_app.inject_prod_warning()['environment'], 'production')
            server['environment'] = 'test'
            self.assertEqual(proxyweb_app.inject_prod_warning()['environment'], 'test')

    def test_audit_identifies_local_user_without_logging_the_password(self):
        with patch.dict(os.environ, PROXYWEB_ADMIN_USER='operator'):
            self.client.get('/login')
            with self.client.session_transaction() as sess:
                token = sess['csrf_token']
            with self.assertLogs(level='INFO') as logs:
                response = self.client.post('/login', data={
                    'username': 'operator', 'password': 'test-pass', '_csrf_token': token,
                })
                self.assertEqual(response.status_code, 302)
                self.client.get('/login')
                with self.client.session_transaction() as sess:
                    self.client.post('/logout', data={'_csrf_token': sess['csrf_token']})
            events = [entry for entry in logs.output if 'audit ' in entry]
            self.assertEqual(len(events), 2)
            for entry in events:
                self.assertIn('"identity": "operator"', entry)
                self.assertNotIn('test-pass', entry)

    def test_expiry_roles_and_credentials(self):
        cfg = proxyweb_app.mdb.get_config()
        with proxyweb_app.app.test_request_context():
            proxyweb_app.security.sign_in(cfg, 'admin')
            self.assertTrue(proxyweb_app.security.session_valid(cfg))
            proxyweb_app.session['role'] = 'unknown'
            self.assertFalse(proxyweb_app.security.session_valid(cfg))
            proxyweb_app.session['role'] = 'admin'
            self.assertFalse(proxyweb_app.security.session_valid({'auth': {}}))
            proxyweb_app.session['issued'] = 1
            self.assertFalse(proxyweb_app.security.session_valid(cfg))

    def test_select_into_outfile_is_not_read_only(self):
        self.assertFalse(proxyweb_app._is_read_only_sql("SELECT CONFIG INTO OUTFILE 'file'"))
        self.assertFalse(proxyweb_app._is_read_only_sql("SELECT 1 INTO DUMPFILE '/tmp/x'"))
        self.assertFalse(proxyweb_app._is_read_only_sql("SELECT 'it''s' INTO OUTFILE '/tmp/y'"))
        # The words inside literals, quoted identifiers or comments are not a clause.
        for sql in ("SELECT 'into outfile' AS x", 'SELECT "a INTO DUMPFILE b"',
                    "SELECT `into outfile` FROM t", "SELECT 1 /* into outfile */"):
            with self.subTest(sql=sql):
                self.assertTrue(proxyweb_app._is_read_only_sql(sql))

    def _admin_session(self, cfg=None):
        cfg = cfg or proxyweb_app.mdb.get_config()
        with self.client.session_transaction() as sess:
            sess.update(logged_in=True, role='admin', issued=proxyweb_app.time.time(),
                        version=proxyweb_app.security.auth_version(cfg), csrf_token='t')

    def test_sqlite_quoting_in_read_only_gate(self):
        """ProxySQL's admin is SQLite: a backslash does not escape a quote. With
        MySQL rules '\\' looked like an unfinished literal, hiding a second
        statement or an export clause from the read-only gate."""
        for sql in ("SELECT '\\'; DELETE FROM mysql_servers; -- '",
                    "SELECT '\\' INTO OUTFILE '/tmp/pwn' -- '"):
            with self.subTest(sql=sql):
                self.assertFalse(proxyweb_app._is_read_only_sql(sql))
        self.assertTrue(proxyweb_app._is_read_only_sql("SELECT 'C:\\dir\\' AS path"))

    def test_connection_test_uses_the_tls_options_a_save_keeps(self):
        self._admin_session()
        cfg = proxyweb_app.mdb.get_config()
        cfg['servers'] = {'s': {'dsn': [{'host': 'old', 'port': 1, 'user': 'u', 'passwd': 'stored', 'ssl_ca': '/ca.pem'}]}}
        with patch.object(proxyweb_app.mdb, 'get_config', return_value=cfg), \
             patch.object(proxyweb_app.mdb, 'test_server_connection', return_value={'success': True}) as probe:
            self.client.post('/settings/test_connection/', headers={'X-CSRF-Token': 't'},
                             json={'server': 's', 'host': 'new', 'port': '1', 'user': 'u', 'passwd': ''})
        data, tls = probe.call_args.args
        self.assertEqual(tls, {'ssl_ca': '/ca.pem'})
        self.assertFalse(data['passwd'], 'the stored password must not go to a changed host')

    def test_bracket_identifiers_in_read_only_gate(self):
        """SQLite also quotes identifiers as [name]. The quote inside looked like
        the start of a literal and hid the second statement. (ProxySQL 3.0.6
        ignores that statement, so this was not exploitable there.)"""
        self.assertFalse(proxyweb_app._is_read_only_sql("SELECT 1 AS [']; DELETE FROM scheduler; --']"))
        self.assertTrue(proxyweb_app._is_read_only_sql("SELECT 1 AS [a;b]"))
        self.assertFalse(proxyweb_app._is_read_only_sql("SELECT 1 AS ['] INTO OUTFILE '/tmp/x'"))

    def test_credential_queries_are_recognised(self):
        reads = proxyweb_app._reads_credentials
        for sql in ('SELECT * FROM main."mysql_users"', "SELECT 1 FROM RUNTIME_PGSQL_USERS",
                    "SELECT @@admin-stats_credentials", "SELECT /* x */ CONFIG FILE"):
            with self.subTest(sql=sql):
                self.assertTrue(reads(sql))
        for sql in ("SELECT * FROM mysql_servers", "SELECT * FROM stats_mysql_users", "SELECT 1"):
            with self.subTest(sql=sql):
                self.assertFalse(reads(sql))

    def test_readonly_role_sees_credentials_only_when_the_setting_is_off(self):
        hide = proxyweb_app.security.hide_credentials
        with proxyweb_app.app.test_request_context():
            proxyweb_app.session['role'] = 'readonly'
            self.assertTrue(hide({}))
            self.assertFalse(hide({'global': {'readonly_hide_credentials': False}}))
            proxyweb_app.session['role'] = 'admin'
            self.assertFalse(hide({}))

    def test_session_cookie_is_secure_on_https(self):
        """Behind a TLS proxy the cookie lacked Secure unless
        PROXYWEB_SECURE_COOKIE=1 was set as well."""
        for scheme, setting, expected in (("https", None, True), ("http", None, False),
                                          ("http", "1", True), ("https", "0", False)):
            with self.subTest(scheme=scheme, setting=setting), patch.dict(os.environ):
                os.environ.pop("PROXYWEB_SECURE_COOKIE", None)
                if setting:
                    os.environ["PROXYWEB_SECURE_COOKIE"] = setting
                resp = proxyweb_app.app.test_client().get("/login", base_url=f"{scheme}://localhost")
                self.assertEqual("Secure" in resp.headers["Set-Cookie"], expected)

    def test_sql_preview_reports_load_save(self):
        """The production typed-name guard depends on this: LOAD/SAVE must be
        found after comments and after a literal ending in a backslash."""
        self._admin_session()
        for sql, expected in (("LOAD MYSQL SERVERS TO RUNTIME", True),
                              ("/* fix */ SAVE MYSQL USERS TO DISK", True),
                              ("UPDATE mysql_query_rules SET match_pattern = '^/foo\\'; "
                               "LOAD MYSQL QUERY RULES TO RUNTIME", True),
                              ("UPDATE t SET c = '; LOAD x'", False)):
            with self.subTest(sql=sql):
                body = self.client.post('/api/sql_preview', data={'sql': sql, '_csrf_token': 't'}).get_json()
                self.assertIs(body['load_save'], expected)

    def test_misc_category_names_must_be_identifiers(self):
        """misc category names end up in element ids and inline handlers; a
        quote in one ran script on every table page."""
        import yaml
        from pathlib import Path
        cfg = yaml.safe_load(Path('test/config/config.yml').read_text())
        cfg['misc']['diagnostics'] = [{'title': 'Pool', 'sql': 'SELECT 1'}]
        proxyweb_app.mdb.validate_config(yaml.safe_dump(cfg))
        cfg['misc']["x');alert(1);//"] = [{'title': 't', 'sql': 'SELECT 1'}]
        with self.assertRaises(proxyweb_app.mdb.ConfigValidationError):
            proxyweb_app.mdb.validate_config(yaml.safe_dump(cfg))

    def test_placeholder_signing_key_is_refused_outside_the_dev_server(self):
        """The shipped placeholder key is public, so a session could be forged.
        Gunicorn must refuse it; the dev server gets a random per-process key."""
        from flask import Flask
        placeholder = proxyweb_app.security.PLACEHOLDER_SECRET_KEY
        with patch.dict(os.environ):
            os.environ.pop('PROXYWEB_ALLOW_INSECURE_SECRET', None)
            for value in (int(placeholder), placeholder):  # unquoted and quoted YAML
                with self.subTest(value=value), self.assertLogs(level='WARNING'):
                    with self.assertRaises(proxyweb_app.mdb.ConfigValidationError):
                        proxyweb_app.security.install(Flask('t'), {'flask': {'SECRET_KEY': value}})
            dev = Flask('dev')
            with self.assertLogs(level='WARNING'):
                proxyweb_app.security.install(dev, {'flask': {'SECRET_KEY': placeholder}}, dev_server=True)
            self.assertNotEqual(dev.config['SECRET_KEY'], placeholder)
        with patch.dict(os.environ, PROXYWEB_ALLOW_INSECURE_SECRET='1'), self.assertLogs(level='WARNING'):
            opted = Flask('opt')
            proxyweb_app.security.install(opted, {'flask': {'SECRET_KEY': placeholder}})
        self.assertNotEqual(opted.config['SECRET_KEY'], placeholder)

    def test_okta_session_uses_the_config_the_role_came_from(self):
        """The callback mapped the role from one config read and stamped the
        session from another, made after the token exchange: a settings change
        in between left the new session valid under the new config."""
        cfg = proxyweb_app.mdb.get_config()
        cfg['auth']['okta'] = {'enabled': True, 'issuer': 'https://idp.example.com', 'client_id': 'c',
                               'client_secret': 's', 'admin_group': 'admins'}
        meta = {'issuer': 'https://idp.example.com', 'token_endpoint': 'https://idp.example.com/t'}
        with self.client.session_transaction() as sess:
            sess.update(oidc_state='st', oidc_nonce='n')
        with patch.object(proxyweb_app, '_get_request_config', side_effect=lambda: __import__('copy').deepcopy(cfg)), \
             patch.object(proxyweb_app, '_okta_redirect_uri', return_value='https://app/cb'), \
             patch.object(proxyweb_app.oidc, 'get_provider_metadata', return_value=meta), \
             patch.object(proxyweb_app.oidc, 'exchange_code', return_value={'id_token': 'x'}), \
             patch.object(proxyweb_app.oidc, 'decode_id_token_claims', return_value={'groups': ['admins'], 'sub': 'u'}), \
             patch.object(proxyweb_app.oidc, 'validate_claims'), \
             patch.object(proxyweb_app.mdb, 'get_okta_config', wraps=proxyweb_app.mdb.get_okta_config) as okta, \
             patch.object(proxyweb_app.security, 'sign_in') as sign_in:
            self.client.get('/login/okta/callback?state=st&code=c')
        sign_in.assert_called_once()
        self.assertIs(sign_in.call_args.args[0], okta.call_args_list[0].args[0])

    def test_settings_revision_matches_the_text_shown(self):
        """The raw editor's revision must belong to the exact text it shows; it
        was computed from a second read, which could already include another
        worker's save, so saving would silently overwrite that save."""
        import pathlib
        import re as _re
        import config_store
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / 'config.yml'
            text = pathlib.Path('test/config/config.yml').read_text()
            path.write_text(text)
            real = pathlib.Path.read_text

            def concurrent_save(p, *args, **kwargs):
                data = real(p, *args, **kwargs)
                return data + '# saved by another worker\n' if pathlib.Path(p) == path else data

            with patch.object(proxyweb_app, 'config', str(path)):
                self._admin_session(proxyweb_app.mdb.get_config(str(path)))
                with patch.object(pathlib.Path, 'read_text', concurrent_save):
                    html = self.client.get('/settings/edit/').get_data(as_text=True)
        shown = _re.search(r'name="revision" value="([0-9a-f]*)"', html).group(1)
        self.assertEqual(shown, config_store.revision(text, proxyweb_app.app.secret_key))

    def test_table_page_sizes_respect_the_row_cap(self):
        """DataTables offered 500-row pages even when PROXYWEB_RESULT_ROWS made
        the server return fewer, so it asked for rows it never got."""
        with patch.object(proxyweb_app.mdb, 'MAX_PAGE_ROWS', 50), proxyweb_app.app.test_request_context():
            html = proxyweb_app.render_template('base.html')
        self.assertIn('const pageCap = 50;', html)

    def test_raw_save_writes_lf_line_endings(self):
        """Browsers submit textarea text with CRLF line endings, and the raw
        YAML save wrote them into config.yml unchanged. The file must be LF."""
        from pathlib import Path
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'config.yml'
            path.write_text(Path('test/config/config.yml').read_text())
            with patch.object(proxyweb_app, 'config', str(path)):
                cfg = proxyweb_app.mdb.get_config(str(path))
                with self.client.session_transaction() as sess:
                    sess.update(logged_in=True, role='admin', issued=proxyweb_app.time.time(),
                                version=proxyweb_app.security.auth_version(cfg), csrf_token='t')
                crlf = path.read_text().replace('\n', '\r\n')
                resp = self.client.post('/settings/save/', data={'settings': crlf, '_csrf_token': 't'})
                self.assertEqual(resp.status_code, 200, resp.data[:300])
            data = path.read_bytes()
            self.assertNotIn(b'\r', data)
            self.assertIn(b'\n', data)

    def _config_file_with(self, **changes):
        """A temporary copy of the test config with top-level sections replaced."""
        import pathlib
        import yaml
        directory = pathlib.Path(self.enterContext(tempfile.TemporaryDirectory()))
        cfg = yaml.safe_load(pathlib.Path('test/config/config.yml').read_text())
        cfg.update(changes)
        path = directory / 'config.yml'
        path.write_text(yaml.safe_dump(cfg))
        return path

    def test_empty_servers_block_does_not_crash_the_settings_editor(self):
        """A ``servers:`` (or server, or ``dsn:``) block left empty in the file
        parses as None; masked() and preserve_secrets() called .values()/.get()
        on it, so the settings form could not load or save and the file could
        not be repaired there."""
        import config_store
        for servers in (None, {'s': None}, {'s': {'dsn': None}}, {'s': {'dsn': [None]}}):
            with self.subTest(servers=servers):
                path = self._config_file_with(servers=servers)
                with patch.object(proxyweb_app, 'config', str(path)):
                    self._admin_session(proxyweb_app.mdb.get_config(str(path)))
                    body = self.client.get('/settings/load_ui/').get_json()
                    self.assertTrue(body['success'], body)
                    form = {'server_0_name': 's', 'server_0_dsn_0_host': 'h'}
                    config_store.preserve_secrets(form, proxyweb_app.mdb.get_config(str(path), apply_env=False))
                    with patch.object(proxyweb_app.mdb, 'test_server_connection',
                                      return_value={'success': True}) as test:
                        resp = self.client.post('/settings/test_connection/',
                                                json={'server': 's', 'host': 'h', 'port': '6032'},
                                                headers={'X-CSRF-Token': 't'})
                        self.assertEqual(resp.status_code, 200, resp.data[:200])
                        test.assert_called_once()

    def test_reserved_or_unsafe_server_name_is_rejected_on_save(self):
        """A server named ``settings`` was saved and then shadowed (or was
        shadowed by) the /settings/ pages; a name with a quote or a line break
        reached a Content-Disposition header and the YAML."""
        import yaml
        path = self._config_file_with()
        original = path.read_text()
        cfg = yaml.safe_load(original)
        dsn = cfg['servers']['proxysql_mysql']

        def save(name):
            text = yaml.safe_dump({**cfg, 'servers': {name: dsn}})
            return self.client.post('/settings/save/', data={'settings': text, '_csrf_token': 't'})

        with patch.object(proxyweb_app, 'config', str(path)):
            self._admin_session(proxyweb_app.mdb.get_config(str(path)))
            for name in ('settings', 'login', 'api', 'a b', 'a"b', 'a\nb'):
                with self.subTest(name=name):
                    self.assertEqual(save(name).status_code, 400)
                    self.assertEqual(path.read_text(), original)
            self.assertEqual(save('pg.example-2').status_code, 200)

    def test_masking_and_revision_guard(self):
        from pathlib import Path
        import config_store
        import yaml
        cfg = yaml.safe_load(Path('test/config/config.yml').read_text())
        key = cfg['flask']['SECRET_KEY']
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'config.yml'
            original = yaml.safe_dump(cfg)
            path.write_text(original)
            version = config_store.revision(original, key)
            for i in range(12):
                version = config_store.save(path, original + f'# change {i}', key, version)
            self.assertEqual(len(config_store.snapshots(path)), 10)
            with self.assertRaises(config_store.Conflict):
                config_store.save(path, original, key, 'outdated')
            self.assertIn('# change 11', path.read_text())
        form = {'server_0_name': 'proxysql_mysql', 'server_0_dsn_0_host': 'proxysql2', 'server_0_dsn_0_user': 'radmin',
                'server_0_dsn_0_port': '6032'}
        config_store.preserve_secrets(form, cfg)
        self.assertEqual(form['server_0_dsn_0_passwd'], 'radmin')
        self.assertEqual(form['flask_SECRET_KEY'], key)
        masked = config_store.masked(cfg)
        self.assertEqual(masked['flask']['SECRET_KEY'], '')
        self.assertEqual(masked['auth']['admin_password'], '')
        self.assertEqual(masked['servers']['proxysql_mysql']['dsn'][0]['passwd'], '')

    def test_conflicting_row_updates(self):
        import subprocess
        import mdb
        stub = subprocess.CompletedProcess([], 0, stdout=b'Query OK, 0 rows affected', stderr=b'')
        with patch.object(mdb, 'get_column_names', return_value=['id', 'v']), \
             patch.object(mdb, 'get_primary_key_columns', return_value=['id']), \
             patch.object(mdb, '_run_mysql_cli', return_value=stub) as cli:
            result = mdb.update_row({}, 'server', 'main', 't', {'id': '1', 'v': 'old'}, {'v': 'new'}, True)
            self.assertTrue(result['conflict'])
            self.assertIn(" = 'old'", cli.call_args.kwargs['input_sql'])


class TestEntrypoint(unittest.TestCase):
    """misc/entry.sh must never start Gunicorn with the public placeholder
    signing key (quoted or not, writable config or not), must record the
    port it binds for the healthcheck in the private state directory, and must
    give workers more time than the longest request."""

    PLACEHOLDER = '12345678901234567890'

    def run_entry(self, config_text, env=None, writable=True):
        """Run entry.sh with gunicorn replaced by an echo of its arguments;
        returns the effective signing key. ``self.args`` / ``self.state`` hold
        the gunicorn arguments and the stand-in for /app/data."""
        import pathlib
        import stat
        import subprocess
        directory = pathlib.Path(self.enterContext(tempfile.TemporaryDirectory()))
        cfg = directory / 'config.yml'
        cfg.write_text(config_text)
        if not writable:
            cfg.chmod(stat.S_IRUSR)
        envfile = directory / '.env'
        envfile.write_text('WEBSERVER_PORT=5055\n')
        self.state = directory / 'app-data'  # never the real /app/data of a container running the tests
        script = pathlib.Path('misc/entry.sh').read_text()
        script = script.replace('CONFIG="/app/config/config.yml"', f'CONFIG="{cfg}"')
        script = script.replace('/app/data', str(self.state))
        script = script.replace('exec gunicorn', 'echo "KEY=${PROXYWEB_SECRET_KEY:-}"; printf "ARG=%s\\n"')
        out = subprocess.run(['bash', '-c', script], capture_output=True, text=True, timeout=20,
                             env={'PATH': os.environ['PATH'], 'PROXYWEB_ENV_FILE': str(envfile), **(env or {})})
        self.assertEqual(out.returncode, 0, out.stderr)
        self.args = [l[4:] for l in out.stdout.splitlines() if l.startswith('ARG=')]
        key = [l[4:] for l in out.stdout.splitlines() if l.startswith('KEY=')][-1]
        file_key = [l.split(':', 1)[1].strip().strip('"\'') for l in cfg.read_text().splitlines()
                    if 'SECRET_KEY:' in l][0]
        return key or file_key

    def option(self, name):
        return self.args[self.args.index(name) + 1]

    def test_placeholder_never_in_effect(self):
        # A trailing comment is still the placeholder (YAML ignores it), so the
        # fallback must apply there too; gunicorn would otherwise refuse to start.
        for value in (self.PLACEHOLDER, f'"{self.PLACEHOLDER}"', f"'{self.PLACEHOLDER}'",
                      f'{self.PLACEHOLDER}  # change me', f'"{self.PLACEHOLDER}" # change me'):
            for writable in (True, False):
                with self.subTest(value=value, writable=writable):
                    effective = self.run_entry(f'flask:\n  SECRET_KEY: {value}\n', writable=writable)
                    self.assertNotEqual(effective, self.PLACEHOLDER)
                    self.assertGreaterEqual(len(effective), 32)

    def test_explicit_key_is_kept(self):
        key = 'k' * 40
        self.assertEqual(self.run_entry(f'flask:\n  SECRET_KEY: {self.PLACEHOLDER}\n',
                                        env={'PROXYWEB_SECRET_KEY': key}), key)

    def test_port_from_env_file_is_recorded_for_the_healthcheck(self):
        """The port went to a fixed path in the shared /tmp (a planted symlink
        there was followed). It is now written into the private state dir."""
        import stat
        self.run_entry('flask:\n  SECRET_KEY: ' + 'r' * 40 + '\n')
        port_file = self.state / 'proxyweb.port'
        self.assertEqual(port_file.read_text().strip(), '5055')
        self.assertEqual(stat.S_IMODE(port_file.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.state.stat().st_mode), 0o700)
        self.assertEqual([f.name for f in self.state.iterdir()], ['proxyweb.port'])  # no temp leftovers
        self.assertNotIn('/tmp/proxyweb.port', open('misc/entry.sh').read())

    def test_port_is_also_recorded_in_a_custom_state_dir(self):
        custom = _Path(self.enterContext(tempfile.TemporaryDirectory())) / 'state'
        self.run_entry('flask:\n  SECRET_KEY: ' + 'r' * 40 + '\n', env={'PROXYWEB_STATE_DIR': str(custom)})
        self.assertEqual((custom / 'proxyweb.port').read_text().strip(), '5055')
        self.assertEqual((self.state / 'proxyweb.port').read_text().strip(), '5055')  # where the healthcheck falls back

    def test_port_file_never_follows_a_planted_symlink(self):
        import pathlib
        victim = pathlib.Path(self.enterContext(tempfile.TemporaryDirectory())) / 'victim'
        victim.write_text('precious')
        state = pathlib.Path(self.enterContext(tempfile.TemporaryDirectory()))
        (state / 'proxyweb.port').symlink_to(victim)
        self.run_entry('flask:\n  SECRET_KEY: ' + 'r' * 40 + '\n', env={'PROXYWEB_STATE_DIR': str(state)})
        self.assertEqual(victim.read_text(), 'precious')
        self.assertFalse((state / 'proxyweb.port').is_symlink())
        self.assertEqual((state / 'proxyweb.port').read_text().strip(), '5055')

    def test_unwritable_state_dir_still_starts_and_leaves_no_empty_file(self):
        import pathlib
        if os.geteuid() == 0:
            self.skipTest('root ignores directory permissions')
        locked = pathlib.Path(self.enterContext(tempfile.TemporaryDirectory()))
        locked.chmod(0o500)
        try:
            self.run_entry('flask:\n  SECRET_KEY: ' + 'r' * 40 + '\n', env={'PROXYWEB_STATE_DIR': str(locked)})
        finally:
            locked.chmod(0o700)
        self.assertEqual(list(locked.iterdir()), [])

    def healthcheck_port(self, env, fallback_dir):
        """Port the HEALTHCHECK would probe: its python code with the request
        replaced by a print and /app/data replaced by ``fallback_dir`` (the
        real one holds the port of the container running these tests)."""
        import pathlib
        import re as _re
        import subprocess
        import sys
        code = _re.search(r'HEALTHCHECK .*? CMD python -c "(.*)"$',
                          pathlib.Path('Dockerfile').read_text(), _re.M).group(1)
        code = _re.sub(r"urllib\.request\.urlopen\(.*\)$", "print(port)", code)
        code = code.replace('/app/data', str(fallback_dir))
        self.assertIn('print(port)', code)
        out = subprocess.run([sys.executable, '-I', '-c', code], capture_output=True, text=True, timeout=20,
                             env={'PATH': os.environ['PATH'], **env})
        self.assertEqual(out.returncode, 0, out.stderr)
        return out.stdout.strip()

    def test_healthcheck_reads_the_recorded_port_and_survives_an_empty_file(self):
        """An empty port file (a write that failed half-way) made the
        healthcheck probe ``http://127.0.0.1:/login`` forever."""
        import pathlib
        state = pathlib.Path(self.enterContext(tempfile.TemporaryDirectory()))
        default = pathlib.Path(self.enterContext(tempfile.TemporaryDirectory()))
        env = {'PROXYWEB_STATE_DIR': str(state), 'WEBSERVER_PORT': '6000'}
        self.assertEqual(self.healthcheck_port(env, default), '6000')   # no file yet
        (state / 'proxyweb.port').write_text('')
        self.assertEqual(self.healthcheck_port(env, default), '6000')   # empty file
        (state / 'proxyweb.port').write_text('5055\n')
        self.assertEqual(self.healthcheck_port(env, default), '5055')   # recorded port wins
        # PROXYWEB_STATE_DIR set only in .env: the healthcheck cannot see it and
        # looks in the default directory entry.sh also wrote to.
        (default / 'proxyweb.port').write_text('5056\n')
        self.assertEqual(self.healthcheck_port({'WEBSERVER_PORT': '6000'}, default), '5056')

    def test_gunicorn_timeout_exceeds_the_longest_request(self):
        """Gunicorn's default 30 s worker timeout equalled the 30 s query
        timeout and was below the 60 s dump timeout, so a slow request got the
        whole worker (and its other threads) killed."""
        import mdb
        self.run_entry('flask:\n  SECRET_KEY: ' + 'r' * 40 + '\n')
        timeout = int(self.option('--timeout'))
        self.assertEqual(timeout, 90)
        self.assertGreater(timeout, max(mdb.QUERY_TIMEOUT, 60))
        self.assertEqual(self.option('--graceful-timeout'), '30')
        self.assertEqual(self.option('--worker-tmp-dir'), '/dev/shm')
        self.run_entry('flask:\n  SECRET_KEY: ' + 'r' * 40 + '\n', env={'WEBSERVER_TIMEOUT': '150'})
        self.assertEqual(self.option('--timeout'), '150')

    def test_systemd_unit_passes_the_same_timeout(self):
        import pathlib
        unit = pathlib.Path('misc/proxyweb.service').read_text()
        self.assertIn('Environment=WEBSERVER_TIMEOUT=90', unit)
        self.assertIn('--timeout ${WEBSERVER_TIMEOUT}', unit)


class TestStaticFiles(unittest.TestCase):
    """Browsers revalidated every script and stylesheet on every page and got
    them uncompressed."""

    def get(self, path, **headers):
        resp = proxyweb_app.app.test_client().get(path, headers=headers)
        self.addCleanup(resp.close)
        return resp

    def test_versioned_urls_are_cached_for_good_and_others_are_not(self):
        with proxyweb_app.app.test_request_context():
            url = proxyweb_app.app.jinja_env.globals['asset']('js/table.js')
        self.assertIn('immutable', self.get(url).headers['Cache-Control'])
        for path in ('/static/js/table.js', '/static/js/table.js?v=outdated'):
            self.assertNotIn('immutable', self.get(path).headers.get('Cache-Control', ''))

    def test_gzip_only_for_static_text_when_accepted(self):
        import gzip
        path = '/static/js/table.js'
        plain = self.get(path)
        self.assertNotIn('Content-Encoding', plain.headers)
        packed = self.get(path, **{'Accept-Encoding': 'gzip'})
        self.assertEqual(packed.headers['Content-Encoding'], 'gzip')
        self.assertIn('Accept-Encoding', packed.headers['Vary'])
        self.assertEqual(gzip.decompress(packed.data), plain.data)
        self.assertEqual(int(packed.headers['Content-Length']), len(packed.data))
        again = self.get(path, **{'Accept-Encoding': 'gzip', 'If-None-Match': packed.headers['ETag']})
        self.assertEqual(again.status_code, 304)
        # Pages carry the CSRF token, so they must never be compressed.
        self.assertNotIn('Content-Encoding', self.get('/login', **{'Accept-Encoding': 'gzip'}).headers)
        self.assertNotIn('Content-Encoding', self.get('/static/favicon.ico', **{'Accept-Encoding': 'gzip'}).headers)

    def test_make_install_copies_every_module(self):
        import pathlib
        makefile = pathlib.Path('Makefile').read_text()
        for module in pathlib.Path('.').glob('*.py'):
            with self.subTest(module=module.name):
                self.assertIn(module.name, makefile)


class TestInlineHandlers(unittest.TestCase):
    """A value quoted inside a double-quoted inline handler is unsafe even when
    HTML-escaped: the browser decodes &#39; back to ' before running the code,
    so a quote in the value ends the JS string (config_diff, misc categories).
    Pass values as JSON (attribute-escaped) or via |tojson in single quotes."""

    def test_no_quoted_interpolation_in_inline_handlers(self):
        import pathlib
        import re as _re
        pattern = _re.compile(r"""on[a-z]+="[^"]*'(\$\{|\{\{)""")
        for path in [*pathlib.Path('templates').glob('*.html'), *pathlib.Path('static/js').glob('*.js')]:
            for number, line in enumerate(path.read_text().splitlines(), 1):
                with self.subTest(file=str(path), line=number):
                    self.assertIsNone(pattern.search(line), line.strip())

