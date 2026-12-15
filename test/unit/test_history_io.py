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
