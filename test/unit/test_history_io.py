"""Local history I/O regressions; run with `python3 -m unittest discover -s test/unit`."""

import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import query_history


class TestQueryHistoryReadFailures(unittest.TestCase):
    """Appending must preserve history when a read fails, while display stays tolerant."""

    def test_append_propagates_read_errors_without_writing(self):
        import query_history

        with tempfile.TemporaryDirectory() as directory, patch.object(query_history, 'HISTORY_DIR', directory):
            path = Path(directory) / 'test.json'
            path.write_text('[{"sql": "SELECT 1"}]')
            original = path.read_bytes()
            for error in (PermissionError('denied'), OSError('read failed'), ValueError('bad JSON')):
                with self.subTest(error=type(error).__name__), patch.object(query_history.json, 'load', side_effect=error):
                    with self.assertRaises(type(error)):
                        query_history.append_query_history('test', 'SELECT 2')
                    self.assertEqual(query_history.load_query_history('test'), [])
                self.assertEqual(path.read_bytes(), original)

    def test_append_initializes_missing_history(self):
        import query_history

        with tempfile.TemporaryDirectory() as directory, patch.object(query_history, 'HISTORY_DIR', directory):
            self.assertEqual(query_history.load_query_history('test'), [])
            query_history.append_query_history('test', 'SELECT 1')
            self.assertEqual([entry['sql'] for entry in query_history.load_query_history('test')], ['SELECT 1'])

    def test_invalid_server_name_is_rejected(self):
        import query_history

        with tempfile.TemporaryDirectory() as directory, patch.object(query_history, 'HISTORY_DIR', directory):
            for bad in ('', '../escape', 'a/b', 'a\\b'):
                query_history.append_query_history(bad, 'SELECT 1')
                self.assertEqual(query_history.load_query_history(bad), [])
            self.assertEqual(list(Path(directory).iterdir()), [])


class TestHistoryRedaction(unittest.TestCase):
    """Query history stored passwords in plain text and showed them to
    read-only users."""

    def test_credentials_are_removed(self):
        for sql in (
            "INSERT INTO mysql_users(username,password) VALUES ('bob','s3cret')",
            "REPLACE INTO pgsql_users VALUES ('bob', \"s3cret\", 1)",
            "UPDATE mysql_users SET password = 's3''cret' WHERE username='bob'",
            "UPDATE mysql_users SET `password`=s3cret WHERE username='bob'",
            "SET admin-admin_credentials='admin:s3cret'",
            "SET mysql-monitor_password=s3cret; LOAD MYSQL VARIABLES TO RUNTIME",
            "UPDATE global_variables SET variable_value='s3cret' WHERE variable_name='mysql-monitor_password'",
        ):
            with self.subTest(sql=sql):
                redacted = query_history.redact_sql(sql)
                self.assertNotIn("cret", redacted.replace("credentials", ""))
                self.assertIn("<redacted>", redacted)

    def test_unusual_forms_are_removed(self):
        """Numbers outside VALUES were kept, and a quote inside a comment made
        the password look like plain SQL."""
        for sql in (
            "INSERT INTO mysql_users VALUES ('bob', 5317)",
            "INSERT INTO mysql_users(username,password) SELECT 'bob', 5317",
            "UPDATE global_variables SET variable_value=5317 WHERE variable_name='mysql-monitor_password'",
            'UPDATE mysql_users SET "password"=5317',
            "UPDATE mysql_users SET password=/* a quote: ' */'5317' WHERE username='bob'",
            "UPDATE mysql_users SET password= -- it's\n '5317'",
            "UPDATE mysql_users SET password=# it's\n '5317'",
            "UPDATE mysql_users SET [password]='5317', `it's`=1",
            "SET admin-admin_credentials=admin:5317",
        ):
            with self.subTest(sql=sql):
                self.assertNotIn("5317", query_history.redact_sql(sql))
        self.assertEqual(query_history.redact_sql("UPDATE mysql_users SET password='x' WHERE username='bob'"),
                         "UPDATE mysql_users SET password=<redacted> WHERE username=<redacted>")

    def test_long_statements_take_linear_time(self):
        """The first patterns took seconds for a few thousand characters."""
        started = time.monotonic()
        for sql in ("SELECT '" + "a" * 300_000 + "'", "SELECT password, '" + "a" * 300_000,
                    "INSERT " * 40_000, "password " + "a " * 100_000):
            query_history.redact_sql(sql)
        self.assertLess(time.monotonic() - started, 5)

    def test_other_sql_is_unchanged(self):
        for sql in ("SELECT * FROM mysql_users WHERE username='bob'",
                    "UPDATE mysql_users SET active=0 WHERE username='bob'",
                    "INSERT INTO mysql_servers(hostname) VALUES ('db1')"):
            self.assertEqual(query_history.redact_sql(sql), sql)

    def test_older_entries_are_hidden_from_readonly_users(self):
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(query_history, "HISTORY_DIR", directory):
            with open(os.path.join(directory, "s.json"), "w") as f:
                json.dump([{"sql": "old", "timestamp": "t", "user": "admin"}], f)
            query_history.append_query_history("s", "SELECT 1")
            self.assertEqual([e["sql"] for e in query_history.load_query_history("s", redacted_only=True)], ["SELECT 1"])
            self.assertEqual(len(query_history.load_query_history("s")), 2)


class TestHistoryBoundsAndCache(unittest.TestCase):
    """Every page parsed the whole history file, whose size had no limit."""

    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(query_history, "HISTORY_DIR", directory))

    def test_file_size_is_bounded_and_the_newest_entry_kept(self):
        with patch.object(query_history, "HISTORY_MAX_BYTES", 1000):
            for i in range(10):
                query_history.append_query_history("s", f"SELECT {i} -- " + "x" * 300)
            kept = [e["sql"].split()[1] for e in query_history.load_query_history("s")]
            self.assertEqual(kept, ["8", "9"])
            query_history.append_query_history("s", "SELECT 'big' -- " + "x" * 5000)
            self.assertEqual(len(query_history.load_query_history("s")), 1)

    def test_unchanged_file_is_parsed_once_and_changes_are_seen(self):
        query_history.append_query_history("s", "SELECT 1")
        with patch.object(query_history.json, "load", wraps=json.load) as load:
            for _ in range(3):
                query_history.load_query_history("s").reverse()
            self.assertEqual(load.call_count, 1)
        query_history.append_query_history("s", "SELECT 2")
        self.assertEqual([e["sql"] for e in query_history.load_query_history("s")], ["SELECT 1", "SELECT 2"])
        query_history.clear_query_history("s")
        self.assertEqual(query_history.load_query_history("s"), [])


class TestHistoryFollowsStateDir(unittest.TestCase):
    """Query history lived under ``data/history`` next to the code whatever
    PROXYWEB_STATE_DIR said, so a relocated state directory (or a read-only
    install with only that directory writable) broke saving history, and the
    directory was created with default permissions instead of 0700."""

    def test_history_is_stored_under_the_state_dir_privately(self):
        import os
        import stat
        import query_history

        with tempfile.TemporaryDirectory() as parent:
            state = Path(parent) / 'state'
            with patch.dict(os.environ, PROXYWEB_STATE_DIR=str(state)), patch.object(query_history, 'HISTORY_DIR', None):
                query_history.append_query_history('srv', 'SELECT 1')
                self.assertEqual(sorted(p.name for p in (state / 'history').iterdir()), ['srv.json', 'srv.lock'])
                self.assertEqual(stat.S_IMODE((state / 'history').stat().st_mode), 0o700)
                self.assertEqual([e['sql'] for e in query_history.load_query_history('srv')], ['SELECT 1'])
                query_history.clear_query_history('srv')
                self.assertEqual(query_history.load_query_history('srv'), [])
                self.assertFalse((state / 'history' / 'srv.json').exists())

    def test_default_location_is_data_history_next_to_the_code(self):
        import os
        import query_history

        with patch.dict(os.environ, clear=False), patch.object(query_history, 'HISTORY_DIR', None):
            os.environ.pop('PROXYWEB_STATE_DIR', None)
            expected = Path(query_history.__file__).resolve().parent / 'data' / 'history'
            self.assertEqual(Path(query_history._history_dir()).resolve(), expected)

    def test_reading_never_creates_the_directory(self):
        import os
        import query_history

        with tempfile.TemporaryDirectory() as parent:
            state = Path(parent) / 'absent'
            with patch.dict(os.environ, PROXYWEB_STATE_DIR=str(state)), patch.object(query_history, 'HISTORY_DIR', None):
                self.assertEqual(query_history.load_query_history('srv'), [])
                query_history.clear_query_history('srv')
            self.assertFalse(state.exists())

