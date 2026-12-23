"""Pure-Python unit tests for mdb.py helpers (no ProxySQL or Docker required)."""

import unittest
from unittest.mock import MagicMock, patch

import yaml

import mdb


class TestFormatYamlValue(unittest.TestCase):
    """format_yaml_value must round-trip tricky strings through yaml.safe_load."""

    def _roundtrip(self, value):
        rendered = f"k: {mdb.format_yaml_value(value)}\n"
        return yaml.safe_load(rendered)["k"]

    def test_multiline_string_roundtrips(self):
        sql = "SELECT a, b\nFROM global_variables\nWHERE a = 'x'"
        self.assertEqual(self._roundtrip(sql), sql)

    def test_empty_string_stays_empty_not_none(self):
        self.assertEqual(self._roundtrip(""), "")

    def test_yaml_reserved_words_stay_strings(self):
        for word in ("true", "false", "null", "yes", "no", "on", "off", "~", "TRUE", "Null"):
            with self.subTest(word=word):
                res = self._roundtrip(word)
                self.assertIsInstance(res, str)
                self.assertEqual(res, word)

    def test_leading_trailing_whitespace_roundtrips(self):
        self.assertEqual(self._roundtrip("  padded  "), "  padded  ")

    def test_leading_single_quote_and_dash_roundtrip(self):
        self.assertEqual(self._roundtrip("'quoted"), "'quoted")
        self.assertEqual(self._roundtrip("-dashed"), "-dashed")

    def test_quotes_and_backslashes_roundtrip(self):
        val = r'SELECT "a", \n FROM t'
        self.assertEqual(self._roundtrip(val), val)

    def test_booleans_and_ints_preserve_types(self):
        self.assertIs(self._roundtrip(True), True)
        self.assertIs(self._roundtrip(False), False)
        self.assertEqual(self._roundtrip(6032), 6032)

    def test_numeric_and_date_looking_strings_stay_strings(self):
        """A password such as 0123 was written unquoted, so YAML read it back as
        the number 83 (octal) and the admin could no longer sign in. Anything
        YAML would not read back as the same text must be quoted."""
        for text in ("0123", "1.00", "12345", "007", "2024-01-05", "0x1F", "1_000",
                     "+5", ".5", "1e3", "0o17", "1:30", "12:30:45", "1,5", ".inf", "-.inf"):
            with self.subTest(text=text):
                res = self._roundtrip(text)
                self.assertIsInstance(res, str)
                self.assertEqual(res, text)

    def test_plain_text_is_not_quoted_needlessly(self):
        for text in ("radmin", "proxysql_mysql", "Secret-Pass_9", "main", "10.0.0.5", "a1"):
            with self.subTest(text=text):
                self.assertEqual(mdb.format_yaml_value(text), text)

    def test_numeric_text_keys_stay_text(self):
        """dict_to_yaml wrote a server named 123 as the bare key ``123:``, which
        YAML reads back as an integer."""
        cfg = {"servers": {"123": {"dsn": [{"host": "h", "passwd": "0123", "port": 6032}]}}}
        back = yaml.safe_load(mdb.dict_to_yaml(cfg))
        self.assertEqual(back, cfg)
        self.assertIsInstance(back["servers"]["123"]["dsn"][0]["port"], int)


class TestParseColumnDefinition(unittest.TestCase):
    """CREATE TABLE column parser handles ProxySQL types, defaults, and CHECKs."""

    def test_negative_integer_default(self):
        col = mdb.parse_column_definition("destination_hostgroup INT DEFAULT -1")
        self.assertIsNotNone(col)
        self.assertEqual(col["name"], "destination_hostgroup")
        self.assertEqual(col["default"], "-1")
        self.assertTrue(col["nullable"])

    def test_not_null_and_check_constraint(self):
        col = mdb.parse_column_definition(
            "status VARCHAR CHECK (status IN ('ONLINE','SHUNNED','OFFLINE_SOFT','OFFLINE_HARD')) NOT NULL DEFAULT 'ONLINE'"
        )
        self.assertIsNotNone(col)
        self.assertEqual(col["name"], "status")
        self.assertFalse(col["nullable"])
        self.assertEqual(col["default"], "ONLINE")
        self.assertIn("ONLINE", col["check_constraint"])


class TestFormDataToYaml(unittest.TestCase):
    """form_data_to_yaml preserves skip variables, sorts indexed lists, and coerces ints."""

    def _base_form(self):
        return {
            "global_default_server": "srv1",
            "server_count": "1",
            "server_0_name": "srv1",
            "server_0_dsn_count": "1",
            "server_0_dsn_0_host": "127.0.0.1",
            "server_0_dsn_0_user": "radmin",
            "server_0_dsn_0_passwd": "radmin",
            "server_0_dsn_0_port": "6032",
            "server_0_dsn_0_db": "main",
            "auth_admin_user": "admin",
            "auth_admin_password": "secret",
            "flask_SECRET_KEY": "abc123",
            "flask_SEND_FILE_MAX_AGE_DEFAULT": "0",
        }

    def test_preserves_existing_skip_vars_when_not_submitted(self):
        yaml_text = mdb.form_data_to_yaml(
            self._base_form(), existing_skip_vars=["mysql-server_capabilities"]
        )
        cfg = yaml.safe_load(yaml_text)
        self.assertEqual(cfg["global"]["config_diff_skip_variable"], ["mysql-server_capabilities"])
        self.assertIsInstance(cfg["servers"]["srv1"]["dsn"][0]["port"], int)
        self.assertIsInstance(cfg["flask"]["SEND_FILE_MAX_AGE_DEFAULT"], int)

    def test_numeric_looking_secrets_survive_a_settings_save(self):
        form = self._base_form()
        form.update({"auth_admin_password": "0123", "auth_readonly_user": "readonly",
                     "auth_readonly_password": "2024-01-05", "server_0_dsn_0_passwd": "12345",
                     "flask_SECRET_KEY": "1" * 32})
        cfg = yaml.safe_load(mdb.form_data_to_yaml(form))
        self.assertEqual(cfg["auth"]["admin_password"], "0123")
        self.assertEqual(cfg["auth"]["readonly_password"], "2024-01-05")
        self.assertEqual(cfg["servers"]["srv1"]["dsn"][0]["passwd"], "12345")
        self.assertEqual(cfg["flask"]["SECRET_KEY"], "1" * 32)
        self.assertEqual(cfg["servers"]["srv1"]["dsn"][0]["port"], 6032)  # still an int

    def test_updates_skip_vars_in_numeric_order_when_submitted(self):
        form = self._base_form()
        form["global_skip_variables_submitted"] = "1"
        form["global_skip_variables_10"] = "var_ten"
        form["global_skip_variables_2"] = "var_two"
        cfg = yaml.safe_load(mdb.form_data_to_yaml(form, existing_skip_vars=["old"]))
        self.assertEqual(cfg["global"]["config_diff_skip_variable"], ["var_two", "var_ten"])

    def test_hide_tables_non_sequential_indices_preserved_in_order(self):
        form = self._base_form()
        form["global_hide_tables_5"] = "second_tbl"
        form["global_hide_tables_1"] = "first_tbl"
        cfg = yaml.safe_load(mdb.form_data_to_yaml(form))
        self.assertEqual(cfg["global"]["hide_tables"], ["first_tbl", "second_tbl"])

    def test_filter_tables_defaults_false_and_persists_true(self):
        cfg_off = yaml.safe_load(mdb.form_data_to_yaml(self._base_form()))
        self.assertIs(cfg_off["global"]["filter_tables"], False)
        form_on = self._base_form()
        form_on["global_filter_tables"] = "on"
        cfg_on = yaml.safe_load(mdb.form_data_to_yaml(form_on))
        self.assertIs(cfg_on["global"]["filter_tables"], True)


class TestGetReadOnlyOptionalGlobal(unittest.TestCase):
    """get_read_only defaults to False when global.read_only is omitted."""

    def test_missing_global_read_only_defaults_false(self):
        fake_cfg = {"global": {"default_server": "s1"}, "servers": {"s1": {"dsn": []}}}
        with patch.object(mdb, "get_config", return_value=fake_cfg):
            self.assertIs(mdb.get_read_only("s1"), False)

    def test_per_server_read_only_overrides_global(self):
        fake_cfg = {"global": {"read_only": False}, "servers": {"s1": {"read_only": True}}}
        with patch.object(mdb, "get_config", return_value=fake_cfg):
            self.assertIs(mdb.get_read_only("s1"), True)


class TestAdminMiscCommands(unittest.TestCase):
    """Misc menu commands use valid ProxySQL syntax and respect server protocols."""

    def test_mysql_uses_save_to_memory_not_load_to_memory(self):
        cmds = mdb.admin_misc_commands(["mysql"])
        all_sql = "\n".join(c["sql"] for c in cmds)
        self.assertIn("SAVE MYSQL USERS TO MEMORY", all_sql)
        self.assertNotIn("LOAD MYSQL USERS TO MEMORY", all_sql)
        self.assertNotIn("PGSQL", all_sql)

    def test_pgsql_uses_pgsql_modules(self):
        cmds = mdb.admin_misc_commands(["pgsql"])
        all_sql = "\n".join(c["sql"] for c in cmds)
        self.assertIn("LOAD PGSQL SERVERS TO RUNTIME", all_sql)
        self.assertIn("SAVE PGSQL USERS TO MEMORY", all_sql)
        self.assertNotIn("MYSQL", all_sql)


class TestConfigDiffHelpers(unittest.TestCase):
    """Row normalization, user folding, and inactive-row filtering."""

    def test_inactive_row_not_flagged_missing_from_runtime(self):
        row = {"rule_id": 10, "active": 0, "match_digest": "^SELECT"}
        diffs, has_diffs = mdb._calculate_table_differences([row], [row], [], "mysql_query_rules")
        self.assertFalse(has_diffs)
        self.assertEqual(diffs["memory_vs_runtime"]["only_in_memory"], [])

    def test_split_runtime_user_rows_merge_cleanly(self):
        mem = [{"username": "u1", "frontend": 1, "backend": 1, "default_schema": None, "active": 1}]
        rt = [
            {"username": "u1", "frontend": 1, "backend": 0, "default_schema": "", "active": 1},
            {"username": "u1", "frontend": 0, "backend": 1, "default_schema": "", "active": 1},
        ]
        diffs, has_diffs = mdb._calculate_table_differences(mem, mem, rt, "mysql_users")
        self.assertFalse(has_diffs)
        self.assertEqual(diffs["memory_vs_runtime"]["only_in_memory"], [])
        self.assertEqual(diffs["memory_vs_runtime"]["only_in_runtime"], [])


    def test_proxysql_cluster_nodes_table_is_diffed(self):
        """_list_config_tables matched mysql_/pgsql_/admin_/global_/scheduler/
        restapi only, so proxysql_servers (ProxySQL Cluster nodes) was never
        compared although the diff knows its identity columns."""
        names = ["mysql_servers", "runtime_mysql_servers", "proxysql_servers",
                 "runtime_proxysql_servers", "scheduler", "stats_mysql_global", "sqlite_sequence"]
        cur = MagicMock()
        cur.fetchall.return_value = [(n,) for n in names]
        query_db = {"cnf": {"servers": {"s": {"conn": MagicMock(), "cur": cur}}}}
        tables = mdb._list_config_tables(query_db, "s", [])
        self.assertIn("proxysql_servers", tables)
        self.assertEqual(sorted(tables), ["mysql_servers", "proxysql_servers", "scheduler"])


class TestServerNameValidation(unittest.TestCase):
    """A server name is a URL segment, a history file name, a download file name
    and a YAML key, and /settings/ or /login/ must not be shadowed by it."""

    def _cfg(self, *names):
        cfg = yaml.safe_load(open("test/config/config.yml"))
        cfg["servers"] = {name: {"dsn": [{"host": "h"}]} for name in names}
        return cfg

    def test_ordinary_names_are_accepted(self):
        for name in ("proxysql", "proxysql_mysql", "prod-1", "10.0.0.5", "db.example.com", "_x", "9lives", "a" * 64):
            with self.subTest(name=name):
                mdb.validate_config_shape(self._cfg(name))

    def test_unsafe_or_reserved_names_are_rejected(self):
        bad = ["", "a b", "a/b", 'a"b', "a\nb", "a\r\nSet-Cookie: x=1", "a:b", "a#b", "a%2Fb", "../x", "a..b",
               ".hidden", "-lead", "a?b", "naïve", "a" * 65,
               "settings", "Settings", "login", "logout", "api", "static", "favicon.ico"]
        for name in bad:
            with self.subTest(name=name):
                with self.assertRaises(mdb.ConfigValidationError):
                    mdb.validate_config_shape(self._cfg(name))

    def test_unquoted_numeric_name_asks_for_quotes(self):
        with self.assertRaisesRegex(mdb.ConfigValidationError, "quotes"):
            mdb.validate_config_shape(self._cfg(123))

    def test_raw_yaml_with_a_reserved_server_name_is_rejected(self):
        text = open("test/config/config.yml").read().replace("proxysql_postgres:", "settings:")
        with self.assertRaisesRegex(mdb.ConfigValidationError, "reserved"):
            mdb.validate_config(text)

    def test_env_servers_use_the_same_reserved_names(self):
        with patch.dict("os.environ", {"PROXYWEB_SERVERS": "good,settings,api"}):
            self.assertEqual(mdb.get_env_managed_servers(), ["good"])


class TestMysqlCliMissingBinary(unittest.TestCase):
    """execute_change and dump_database report actionable errors when mysql CLI is missing."""

    def test_execute_change_missing_mysql_binary_returns_error(self):
        with patch("mdb._run_mysql_cli", side_effect=FileNotFoundError("mysql")):
            err = mdb.execute_change({}, "proxysql", "LOAD MYSQL SERVERS TO RUNTIME")
        self.assertIn("mysql client binary not found", err)

    def test_dump_database_missing_mysqldump_binary_raises_value_error(self):
        fake_cur = MagicMock()
        fake_cur.fetchall.return_value = [{"tables": "mysql_servers"}]
        fake_db = {"cnf": {"servers": {"proxysql": {"cur": fake_cur}}}}
        with patch("mdb.db_connect"), \
             patch("mdb._run_mysql_cli", side_effect=FileNotFoundError("mysqldump")):
            with self.assertRaises(ValueError) as ctx:
                mdb.dump_database(fake_db, "proxysql")
        self.assertIn("mysqldump client binary not found", str(ctx.exception))


class TestQueriesPerTablePage(unittest.TestCase):
    """ProxySQL rebuilds a stats_* table for every statement naming it, and a
    page of a large digest table took three or four."""

    def setUp(self):
        mdb.invalidate_config_cache()
        self.addCleanup(mdb.invalidate_config_cache)
        self.cur = MagicMock()
        self.cur.description = [("a",), ("b",), ("total",), ("filtered",)]
        self.db = {"cnf": {"servers": {"s": {"cur": self.cur}}}}
        self.enterContext(patch("mdb.db_connect"))
        mdb._remember_column_names("s", "stats", "t", ["a", "b"])

    def test_page_and_counts_are_one_statement(self):
        self.cur.fetchall.return_value = [("1", "2", "50", "7")]
        page = mdb.get_table_content_paginated(self.db, "s", "stats", "t", search_value="x")
        self.assertEqual(self.cur.execute.call_count, 1)
        self.assertEqual((page["recordsTotal"], page["recordsFiltered"], page["data"]), (50, 7, [["1", "2"]]))

    def test_empty_page_still_reports_the_counts(self):
        self.cur.fetchall.return_value = []
        self.cur.fetchone.return_value = ("50", "0")
        page = mdb.get_table_content_paginated(self.db, "s", "stats", "t", search_value="x")
        self.assertEqual((page["recordsTotal"], page["recordsFiltered"], page["data"]), (50, 0, []))

    def test_small_table_view_is_one_statement(self):
        self.cur.description = [("a",), ("b",), ("n",)]
        self.cur.fetchall.return_value = [("1", "2", "1")]
        content = mdb.get_table_metadata(self.db, "s", "main", "t")
        self.assertEqual(self.cur.execute.call_count, 1)
        self.assertEqual((content["rows"], content["row_count"], content["column_names"]), ([("1", "2")], 1, ["a", "b"]))


class TestConfigDiffPayload(unittest.TestCase):
    """The diff sent every row of every layer, also for tables in sync, and
    read layers without any limit."""

    def _diff(self, layers, limit=100):
        def read(_db, _server, query):
            layer = "disk" if "disk." in query else "runtime" if "runtime_" in query else "memory"
            rows = layers[layer]
            if len(rows) > limit:
                return {"row_count": 0, "data": [], "column_order": [], "error": f"more than {limit} rows"}
            return {"row_count": len(rows), "data": rows, "column_order": ["hostname"]}
        with patch("mdb.db_connect"), patch("mdb.get_config", return_value={"servers": {"s": {}}}), \
             patch("mdb._list_config_tables", return_value=["mysql_servers"]), \
             patch("mdb._query_config_layer", side_effect=read):
            return mdb.get_config_diff("s")["tables"][0]

    def test_rows_are_sent_only_for_tables_that_differ(self):
        a, b = {"hostname": "a"}, {"hostname": "b"}
        same = self._diff({"disk": [a], "memory": [a], "runtime": [a]})
        self.assertEqual([same["databases"][k]["data"] for k in ("disk", "memory", "runtime")], [[], [], []])
        self.assertEqual(same["stats"]["disk_rows"], 1)
        changed = self._diff({"disk": [a], "memory": [a, b], "runtime": [a, b]})
        self.assertEqual(changed["databases"]["memory"]["data"], [a, b])

    def test_oversized_layer_is_reported_not_compared(self):
        a, b = {"hostname": "a"}, {"hostname": "b"}
        table = self._diff({"disk": [a], "memory": [a, b], "runtime": [a]}, limit=1)
        self.assertTrue(table["stats"]["comparison_unavailable"])
        self.assertTrue(table["stats"]["too_large"])
        self.assertEqual(table["stats"]["failed_layers"], ["memory"])


class TestCliConnectionSafety(unittest.TestCase):
    """The mysql client got ProxyWeb's whole environment (signing key, Okta
    secret) and none of the DSN's TLS options, so writes could travel
    unprotected although reads verified the server."""

    def _run(self, dsn, mariadb=True):
        import subprocess
        dsn = {'host': 'h', 'port': 6032, 'user': 'u', 'passwd': 'p', **dsn}
        done = subprocess.CompletedProcess([], 0, stdout=b'', stderr=b'')
        with patch.object(mdb, 'get_config', return_value={'servers': {'s': {'dsn': [dsn]}}}), \
             patch.object(mdb, '_is_mariadb_client', return_value=mariadb), \
             patch.dict('os.environ', PROXYWEB_SECRET_KEY='signing-key'), \
             patch.object(mdb.subprocess, 'run', return_value=done) as run:
            error = mdb.execute_change({}, 's', 'SELECT 1')
        return run, error

    def test_environment_is_minimal(self):
        run, _ = self._run({})
        env = run.call_args.kwargs['env']
        self.assertEqual(env['MYSQL_PWD'], 'p')
        self.assertIn('PATH', env)
        self.assertFalse([k for k in env if k.startswith('PROXYWEB_')])

    def test_version_probe_environment_is_minimal(self):
        mdb._is_mariadb_client.cache_clear()
        self.addCleanup(mdb._is_mariadb_client.cache_clear)
        with patch.dict('os.environ', PROXYWEB_SECRET_KEY='signing-key'), patch.object(mdb.subprocess, 'run') as run:
            run.return_value.stdout = b'mysql from MariaDB'
            self.assertTrue(mdb._is_mariadb_client('mysql'))
        self.assertNotIn('PROXYWEB_SECRET_KEY', run.call_args.kwargs['env'])

    def test_tls_options_reach_the_client(self):
        dsn = {'ssl_ca': '/ca.pem', 'ssl_verify_cert': True, 'ssl_verify_identity': True, 'tls_versions': ['TLSv1.3']}
        cmd = self._run(dsn)[0].call_args.args[0]
        for arg in ('--ssl-ca=/ca.pem', '--ssl-verify-server-cert', '--tls-version=TLSv1.3'):
            self.assertIn(arg, cmd)
        self.assertIn('--ssl-mode=VERIFY_IDENTITY', self._run(dsn, mariadb=False)[0].call_args.args[0])
        self.assertIn('--skip-ssl', self._run({'ssl_disabled': True})[0].call_args.args[0])
        self.assertFalse([a for a in self._run({})[0].call_args.args[0] if 'ssl' in a])

    def test_an_option_the_client_lacks_stops_the_write(self):
        run, error = self._run({'tls_ciphersuites': ['TLS_AES_256_GCM_SHA384']})
        run.assert_not_called()
        self.assertIn('tls_ciphersuites', error)

    def test_structured_save_keeps_tls_options(self):
        """The settings editor has no TLS fields; saving dropped the options."""
        import config_store
        tls = {'ssl_ca': '/ca.pem', 'ssl_verify_cert': True, 'tls_versions': ['TLSv1.2', 'TLSv1.3']}
        cfg = {'auth': {}, 'flask': {}, 'servers': {'s': {'dsn': [
            {'host': 'h', 'port': 1, 'user': 'u', 'passwd': 'p', **tls, 'ssl_key': None}]}}}
        form = {'server_count': '1', 'server_0_name': 's', 'server_0_dsn_count': '1', 'server_0_dsn_0_host': 'h',
                'server_0_dsn_0_port': '1', 'server_0_dsn_0_user': 'u', 'server_0_dsn_0_tls': 'from-browser'}
        config_store.preserve_secrets(form, cfg)
        saved = yaml.safe_load(mdb.form_data_to_yaml(form))
        self.assertEqual(saved['servers']['s']['dsn'][0], {'host': 'h', 'port': 1, 'user': 'u', 'passwd': 'p', **tls})


class TestReadonlyHideCredentialsSetting(unittest.TestCase):
    def test_only_an_explicit_uncheck_turns_it_off(self):
        """A form without the marker (an older client) must not disable it."""
        saved = lambda form: yaml.safe_load(mdb.form_data_to_yaml(form))['global'].get('readonly_hide_credentials')
        marker = {'global_readonly_hide_credentials_submitted': '1'}
        self.assertIsNone(saved({}))
        self.assertIs(saved(marker), False)
        self.assertIs(saved({**marker, 'global_readonly_hide_credentials': 'on'}), True)


class TestExecuteChangeCliOptions(unittest.TestCase):
    """execute_change must run the mysql client with --binary-mode, which turns
    off client commands such as ``\\!`` (shell) in the submitted SQL."""

    def test_binary_mode_is_passed(self):
        import subprocess
        done = subprocess.CompletedProcess([], 0, stdout=b'', stderr=b'')
        with patch.object(mdb, '_run_mysql_cli', return_value=done) as cli:
            mdb.execute_change({}, 'server', 'UPDATE t SET a = 1')
            mdb.execute_change({}, 'server', 'UPDATE t SET a = 1', check_match=True)
        for call in cli.call_args_list:
            self.assertEqual(call.args[1], 'mysql')
            self.assertIn('--binary-mode', call.args[2])

    def test_stale_row_ignores_status_text_echoed_from_the_sql(self):
        """-vvv echoes the statement before its status; only the last status
        line counts, so a value containing "Query OK, 0 rows affected" cannot
        turn a successful write into a conflict."""
        import subprocess
        out = (b"--------------\nUPDATE t SET c = 'x\nQuery OK, 0 rows affected\n' WHERE id = 1\n"
               b"--------------\n\nQuery OK, 1 row affected\n\nBye\n")
        done = subprocess.CompletedProcess([], 0, stdout=out, stderr=b'')
        with patch.object(mdb, '_run_mysql_cli', return_value=done):
            self.assertFalse(mdb.execute_change({}, 'server', 'UPDATE t ...', check_match=True))
        stale = subprocess.CompletedProcess([], 0, stdout=out.replace(b'1 row affected', b'0 rows affected'), stderr=b'')
        with patch.object(mdb, '_run_mysql_cli', return_value=stale):
            self.assertEqual(mdb.execute_change({}, 'server', 'UPDATE t ...', check_match=True), mdb.STALE_ROW)
