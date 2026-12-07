"""Pure-Python unit tests for app.py SQL classification and Flask route guards."""

import unittest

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
        self.client = proxyweb_app.app.test_client()

    def test_non_ascii_login_does_not_500(self):
        resp = self.client.post("/login", data={"username": "admín", "password": "pässword"})
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"Invalid credentials", resp.data)

    def test_get_settings_save_returns_405(self):
        with self.client.session_transaction() as sess:
            sess["logged_in"] = True
            sess["role"] = "admin"
        resp = self.client.get("/settings/save/")
        self.assertEqual(resp.status_code, 405)

    def test_non_ascii_csrf_token_is_403_not_500(self):
        with self.client.session_transaction() as sess:
            sess["logged_in"] = True
            sess["role"] = "admin"
            sess["csrf_token"] = "valid-ascii-token"
        resp = self.client.post(
            "/api/clear_query_history",
            data={"_csrf_token": "tokén"},
        )
        self.assertEqual(resp.status_code, 403)
