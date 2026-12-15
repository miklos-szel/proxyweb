"""Pure-Python unit tests for app.py SQL classification and Flask route guards."""

import unittest

import tempfile
import os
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
        self.assertEqual(stored['127.0.0.1'][1], 3)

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
