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
