"""Local history I/O regressions; run with `python3 -m unittest discover -s test/unit`."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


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

