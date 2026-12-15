#!/usr/bin/env python3
"""Settings page: raw YAML save, structured UI form, hide_tables, recovery."""

import unittest
from testlib import csrf_for

import yaml

from testlib import (
    ProxyWebSession, BASE_URL, USERNAME, PASSWORD,
    SERVER, PG_SERVER, DATABASE,
)


class TestSettingsSave(unittest.TestCase):
    """
    Regression tests for /settings/save/.

    Primary bug guarded: _atomic_write() failed with EBUSY (errno 16) or EXDEV
    (errno 18) when the config file is a Docker bind-mount, causing every save
    to return 500.  Fixed by falling back to a direct open()+write() when
    os.replace() raises either errno.
    """

    def setUp(self):
        self.s = ProxyWebSession()
        self.s.login()
        resp = self.s.get("/settings/export/")
        body = resp.json()
        self.assertTrue(body.get("success"), f"export failed: {body.get('error')}")
        self._original_yaml = body["yaml"]

    def tearDown(self):
        if hasattr(self, "_original_yaml"):
            payload = {"settings": self._original_yaml, "_csrf_token": self.s.csrf_token}
            self.s.session.post(f"{BASE_URL}/settings/save/", data=payload, timeout=10)

    def test_export_then_save_roundtrip(self):
        """Saving the unmodified exported YAML must succeed (200).
        Catches: _atomic_write EBUSY/EXDEV fallback regression."""
        payload = {"settings": self._original_yaml, "_csrf_token": self.s.csrf_token}
        resp = self.s.session.post(f"{BASE_URL}/settings/save/", data=payload, timeout=10)
        self.assertEqual(resp.status_code, 200,
                         f"save returned {resp.status_code}; body: {resp.text!r}")

    def test_save_invalid_yaml_returns_error(self):
        """Submitting broken YAML must return HTTP 400 (not 200 or 500)."""
        payload = {"settings": "not: valid: yaml: [[[", "_csrf_token": self.s.csrf_token}
        resp = self.s.session.post(f"{BASE_URL}/settings/save/", data=payload, timeout=10)
        self.assertEqual(resp.status_code, 400,
                         f"expected 400 for broken YAML, got {resp.status_code}")

    def test_save_missing_required_section_returns_error(self):
        """YAML missing a required section (auth) must return HTTP 400."""
        bad_yaml = "global:\n  default_server: x\nflask:\n  SECRET_KEY: x\nservers:\n  x:\n    dsn: []\nmisc:\n  apply_config: []\n"
        payload = {"settings": bad_yaml, "_csrf_token": self.s.csrf_token}
        resp = self.s.session.post(f"{BASE_URL}/settings/save/", data=payload, timeout=10)
        self.assertEqual(resp.status_code, 400,
                         f"expected 400 for YAML missing auth, got {resp.status_code}")

    def test_structured_editor_never_receives_secrets(self):
        """/settings/load_ui/ (the structured editor) masks every stored secret;
        a blank field keeps the stored value on save."""
        cfg = self.s.get('/settings/load_ui/').json()['config']
        self.assertFalse(cfg['auth']['admin_password'])
        self.assertFalse(cfg['flask']['SECRET_KEY'])
        self.assertFalse(cfg['servers'][SERVER]['dsn'][0]['passwd'])

    def test_get_settings_save_is_405(self):
        """Regression: GET /settings/save/ must be rejected with 405, not run save logic."""
        resp = self.s.session.get(f"{BASE_URL}/settings/save/", timeout=10)
        self.assertEqual(resp.status_code, 405)


class TestRawSettingsInvalidYamlKeepsEdits(unittest.TestCase):
    """A rejected raw-YAML save must re-show the editor with the user's text.

    Bug guarded: /settings/save/ let the validation ValueError reach the
    global error handler, so a typo produced a generic 500 page
    ("ValueError: see server logs") and every edit in the textarea was lost.
    """

    def setUp(self):
        self.s = ProxyWebSession()
        self.s.login()
        self.s.get("/settings/edit/")

    def test_invalid_yaml_rerenders_editor_with_submitted_text(self):
        marker = "keep_this_marker_42"
        bad = f"global:\n  default_server: {marker}\n  oops: [unclosed\n"
        resp = self.s.session.post(
            f"{BASE_URL}/settings/save/",
            data={"settings": bad, "_csrf_token": self.s.csrf_token}, timeout=10)
        self.assertEqual(resp.status_code, 400)
        self.assertIn('id="settings-save-error"', resp.text)
        self.assertIn("Invalid YAML syntax", resp.text)
        self.assertIn(marker, resp.text, "submitted YAML was not kept in the editor")

    def test_missing_section_names_the_section(self):
        bad = "global:\n  default_server: x\n"
        resp = self.s.session.post(
            f"{BASE_URL}/settings/save/",
            data={"settings": bad, "_csrf_token": self.s.csrf_token}, timeout=10)
        self.assertEqual(resp.status_code, 400)
        self.assertIn("Missing required", resp.text)


class TestImportShowsValidationError(unittest.TestCase):
    """A rejected import must say why.

    Bug guarded: /settings/import/ caught the validation ValueError in its
    catch-all handler and returned the redacted "Internal error — see server
    logs", so a user importing a file missing ``auth`` had no idea what was
    wrong.
    """

    def setUp(self):
        self.s = ProxyWebSession()
        self.s.login()
        self.s.get("/settings/edit/")

    def test_missing_section_is_reported(self):
        bad = "global:\n  default_server: x\n"
        resp = self.s.session.post(
            f"{BASE_URL}/settings/import/",
            data={"yaml_content": bad},
            headers={"X-CSRF-Token": self.s.csrf_token}, timeout=10)
        self.assertEqual(resp.status_code, 400)
        body = resp.json()
        self.assertFalse(body.get("success"))
        self.assertIn("Missing required", body.get("error", ""))


class TestHideTables(unittest.TestCase):
    """Verify that the hide_tables config removes tables from the nav and restores them."""

    def setUp(self):
        self.s = ProxyWebSession()
        self.s.login()
        resp = self.s.get("/settings/export/")
        body = resp.json()
        self.assertTrue(body.get("success"), f"settings/export failed: {body.get('error')}")
        self._original_yaml = body["yaml"]

    def tearDown(self):
        if hasattr(self, "_original_yaml"):
            self.s.post_form("/settings/save/", {"settings": self._original_yaml})

    def _save_with_extra_hide_pattern(self, pattern):
        """Prepend *pattern* to the global hide_tables list and save the config."""
        # dict_to_yaml always indents list items under hide_tables with 4 spaces
        modified = self._original_yaml.replace(
            "hide_tables:\n",
            f"hide_tables:\n    - {pattern}\n",
            1,  # only the first occurrence (global section)
        )
        payload = {"settings": modified, "_csrf_token": self.s.csrf_token}
        raw = self.s.session.post(f"{BASE_URL}/settings/save/", data=payload, timeout=10)
        self.assertEqual(raw.status_code, 200,
                         f"POST /settings/save/ returned {raw.status_code}; "
                         f"body: {raw.text!r}")

    def test_hidden_table_absent_from_nav(self):
        """Adding a table to hide_tables must remove its nav link from the home page."""
        # Precondition: mysql_servers appears in the Memory dropdown before hiding
        resp = self.s.get("/")
        self.assertIn("/main/mysql_servers/", resp.text)

        self._save_with_extra_hide_pattern("mysql_servers")

        # GET / always rebuilds session['dblist'] from the updated config
        resp = self.s.get("/")
        self.assertNotIn("/main/mysql_servers/", resp.text)

    def test_unhidden_table_returns_to_nav(self):
        """Restoring the original config brings a previously hidden table back to the nav."""
        self._save_with_extra_hide_pattern("mysql_servers")

        # Confirm it is gone
        resp = self.s.get("/")
        self.assertNotIn("/main/mysql_servers/", resp.text)

        # Restore original config (hide_tables back to its previous state)
        self.s.post_form("/settings/save/", {"settings": self._original_yaml})

        resp = self.s.get("/")
        self.assertIn("/main/mysql_servers/", resp.text)


class TestSettingsEditRecovery(unittest.TestCase):
    """
    Regression tests for the unrecoverable-state bug in base.html.

    Bug guarded: base.html used bare session['misc'], session['history'],
    session['server'], session['database'], session['table'] which raise
    KeyError when the session lacks those keys (e.g. after a broken config
    save or when navigating directly to /settings/edit/ without first
    visiting / to populate the session via render_list_dbs).

    Fixed by replacing all session['key'] accesses with session.get('key', default).
    """

    def test_settings_edit_accessible_without_prior_navigation(self):
        """GET /settings/edit/ with a fresh session (no / visit) must return 200.

        Before the fix, base.html raised KeyError on session['misc'] because
        render_list_dbs had never run, leaving the session empty.  This left
        the user with no way to fix a broken config — navigating to /settings/edit/
        itself crashed with a 500.
        """
        s = ProxyWebSession()
        s.login()
        # Do NOT visit / first — session has no server/table/misc keys
        resp = s.get("/settings/edit/")
        self.assertEqual(resp.status_code, 200,
                         f"/settings/edit/ returned {resp.status_code} on fresh session; "
                         f"body: {resp.text[:300]!r}")
        self.assertIn("settings", resp.text.lower(),
                      "/settings/edit/ response does not look like the settings page")

    def test_settings_edit_accessible_after_nav(self):
        """GET /settings/edit/ also works after visiting / (normal flow)."""
        s = ProxyWebSession()
        s.login()
        s.get("/")  # populate session via render_list_dbs
        resp = s.get("/settings/edit/")
        self.assertEqual(resp.status_code, 200,
                         f"/settings/edit/ returned {resp.status_code} after /; "
                         f"body: {resp.text[:300]!r}")


class TestSettingsUIServer(unittest.TestCase):
    """
    Regression tests for the structured settings editor — server card bugs.

    Bugs guarded:
    1. dict_to_yaml() rendered DSN list entries as inline JSON-like mappings
       ({"host": ..., "port": ...}) instead of proper YAML block style.
       Fixed by replacing dict_to_yaml_inline() with block rendering in dict_to_yaml().

    2. addServer() in settings.js created a nameless card when the user clicked
       "Add Server" without typing a name — the backend silently dropped the whole
       server entry. Fixed by prompting for the name before card creation and
       aborting if it is empty.
    """

    def setUp(self):
        self.s = ProxyWebSession()
        self.s.login()
        resp = self.s.get("/settings/export/")
        body = resp.json()
        self.assertTrue(body.get("success"), f"export failed: {body.get('error')}")
        self._original_yaml = body["yaml"]

    def tearDown(self):
        if hasattr(self, "_original_yaml"):
            self.s.post_form("/settings/save/", {"settings": self._original_yaml})

    def test_add_server_via_ui_form_produces_block_yaml(self):
        """Submitting a newly added server via /settings/ui_save/ must emit block YAML."""
        form_data = {
            "global_default_server": "ui_block_srv",
            "server_count": "1",
            "server_0_name": "ui_block_srv",
            "server_0_dsn_count": "1",
            "server_0_dsn_0_host": "proxysql2",
            "server_0_dsn_0_user": "radmin",
            "server_0_dsn_0_passwd": "radmin",
            "server_0_dsn_0_port": "6032",
            "server_0_dsn_0_db": "main",
            "auth_admin_user": USERNAME,
            "auth_admin_password": PASSWORD,
            "flask_SECRET_KEY": "",
        }
        resp = self.s.post_form("/settings/ui_save/", form_data)
        self.assertTrue(resp.json().get("success"), resp.text)

        export = self.s.get("/settings/export/").json()
        self.assertTrue(export.get("success"), f"export failed: {export.get('error')}")
        yaml_text = export["yaml"]

        self.assertIn("ui_block_srv:", yaml_text)
        self.assertIn("dsn:", yaml_text, "No DSN section found in exported YAML")
        for line in yaml_text.splitlines():
            stripped = line.lstrip()
            self.assertFalse(stripped.startswith("- {"),
                             f"Found inline dict in YAML output: {line!r}")
        self.assertRegex(yaml_text, r"- host: proxysql2",
                         "DSN host not found in block format (expected '- host: proxysql2')")
        parsed = yaml.safe_load(yaml_text)
        self.assertEqual(parsed["servers"]["ui_block_srv"]["dsn"][0]["port"], 6032)

    def test_add_server_with_empty_name_is_rejected_or_ignored(self):
        """A server submitted with an empty name must not appear in the saved config.

        Before the UI prompt fix, addServer() could create a card with an empty name
        field. The backend's form_data_to_yaml() silently skipped it (if not server_name:
        continue), but the DSN data was lost. This test guards the backend behaviour:
        an empty server name must never produce a config entry.
        """
        form_data = {
            "server_count": "2",
            "server_0_name": "proxysql",
            "server_0_dsn_count": "1",
            "server_0_dsn_0_host": "proxysql",
            "server_0_dsn_0_user": "radmin",
            "server_0_dsn_0_passwd": "radmin",
            "server_0_dsn_0_port": "6032",
            "server_0_dsn_0_db": "main",
            "server_1_name": "",          # empty — should be skipped
            "server_1_dsn_count": "1",
            "server_1_dsn_0_host": "1.2.3.4",
            "server_1_dsn_0_user": "radmin",
            "server_1_dsn_0_passwd": "secret",
            "server_1_dsn_0_port": "6032",
            "server_1_dsn_0_db": "main",
            "global_default_server": "proxysql",
            "auth_admin_user": "admin",
            "auth_admin_password": "admin42",
            "flask_SECRET_KEY": "",
        }
        # Use raw session post to avoid raise_for_status — the endpoint may
        # reject or accept the form; we care about the resulting config.
        resp = self.s.session.post(
            f"{BASE_URL}/settings/ui_save/",
            data={**form_data, "_csrf_token": self.s.csrf_token},
            timeout=10,
        )
        # 5xx responses are failures (server error)
        self.assertFalse(500 <= resp.status_code < 600,
                         f"ui_save returned {resp.status_code} (5xx server error)")
        # Either rejected (4xx) or accepted (200/302) — both are valid outcomes
        if resp.status_code in (200, 302):
            export = self.s.get("/settings/export/").json()
            self.assertTrue(export.get("success"),
                            f"settings export failed after ui_save accepted the form: {export.get('error')}")
            yaml_text = export["yaml"]
            # An empty key would appear as "'': " or bare ": "
            self.assertNotIn("\n  '': ", yaml_text,
                             "Empty server name appeared as quoted empty key in YAML")
            self.assertNotRegex(yaml_text, r"\n  : ",
                                "Empty server name appeared as bare empty key in YAML")
            # The phantom DSN host (1.2.3.4) must not appear
            self.assertNotIn("1.2.3.4", yaml_text,
                             "DSN from empty-named server leaked into the YAML output")
        elif resp.status_code in (400, 403, 422):
            # Expected rejection — the form was invalid
            pass
        else:
            self.fail(f"Unexpected response status: {resp.status_code}")

class TestCheckboxOnValueSaved(unittest.TestCase):
    """
    Regression test for checkbox handling in form_data_to_yaml().

    Bug guarded: the UI checkboxes (global read_only, per-server read_only
    override, flask TEMPLATES_AUTO_RELOAD) have no value attribute, so the
    browser submits "on" when checked — but the backend only recognised the
    string "true", so checking "Read-Only Mode" in the settings UI silently
    saved read_only: false. Fixed by normalising checkbox values ('on',
    'true', '1', 'yes', case-insensitive) via mdb._form_checkbox().
    """

    def setUp(self):
        self.s = ProxyWebSession()
        self.s.login()
        resp = self.s.get("/settings/export/")
        body = resp.json()
        self.assertTrue(body.get("success"), f"export failed: {body.get('error')}")
        self._original_yaml = body["yaml"]

    def tearDown(self):
        if hasattr(self, "_original_yaml"):
            payload = {"settings": self._original_yaml, "_csrf_token": self.s.csrf_token}
            self.s.session.post(f"{BASE_URL}/settings/save/", data=payload, timeout=10)

    def test_browser_style_checkbox_on_persists_true(self):
        """Posting the UI form with checkbox value 'on' must save booleans as true."""
        form_data = {
            "global_default_server": SERVER,
            "global_read_only": "on",          # browser-style checked checkbox
            "server_count": "1",
            "server_0_name": SERVER,
            "server_0_dsn_count": "1",
            "server_0_dsn_0_host": "proxysql2",
            "server_0_dsn_0_user": "radmin",
            "server_0_dsn_0_passwd": "radmin",
            "server_0_dsn_0_port": "6032",
            "server_0_dsn_0_db": "main",
            "server_0_read_only_override": "on",
            "auth_admin_user": USERNAME,
            "auth_admin_password": PASSWORD,
            "flask_SECRET_KEY": "",
            "flask_TEMPLATES_AUTO_RELOAD": "on",
        }
        resp = self.s.session.post(
            f"{BASE_URL}/settings/ui_save/",
            data={**form_data, "_csrf_token": self.s.csrf_token},
            timeout=10,
        )
        self.assertEqual(resp.status_code, 200,
                         f"ui_save returned {resp.status_code}; body: {resp.text!r}")
        self.assertTrue(resp.json().get("success"),
                        f"ui_save failed: {resp.json().get('error')}")

        export = self.s.get("/settings/export/").json()
        self.assertTrue(export.get("success"), f"export failed: {export.get('error')}")
        yaml_text = export["yaml"]
        self.assertIn("read_only: true", yaml_text,
                      "checked read_only checkbox ('on') was not saved as true")
        self.assertNotIn("read_only: false", yaml_text,
                         "a checked read_only checkbox ('on') was saved as false")
        self.assertIn("TEMPLATES_AUTO_RELOAD: true", yaml_text,
                      "checked TEMPLATES_AUTO_RELOAD ('on') was not saved as boolean true")

        # Parse the YAML and assert the booleans landed in the right places as
        # real booleans — the global checkbox and the per-server override are
        # distinct keys produced by different code paths (_form_global_section
        # vs _form_servers_section), so verify each independently.
        cfg = yaml.safe_load(yaml_text)
        self.assertIs(cfg["global"]["read_only"], True,
                      "global read_only ('on') did not persist as boolean true")
        self.assertIs(cfg["servers"][SERVER]["read_only"], True,
                      "per-server read_only override ('on') did not persist as "
                      "boolean true under servers[SERVER]")
        self.assertIs(cfg["flask"]["TEMPLATES_AUTO_RELOAD"], True,
                      "TEMPLATES_AUTO_RELOAD ('on') did not persist as boolean true")


class TestProdWarningCheckboxSaved(unittest.TestCase):
    """
    Coverage for the optional global.prod_warning checkbox.

    The setting drives a red border around the shared page header when the
    selected server's name contains "prod". Like the other UI checkboxes it is
    normalised through mdb._form_checkbox() in _form_global_section, so a
    checked box ('on') must persist as boolean true and an omitted box (unchecked
    checkboxes are not submitted at all) must persist as boolean false.
    """

    def setUp(self):
        self.s = ProxyWebSession()
        self.s.login()
        resp = self.s.get("/settings/export/")
        body = resp.json()
        self.assertTrue(body.get("success"), f"export failed: {body.get('error')}")
        self._original_yaml = body["yaml"]

    def tearDown(self):
        if hasattr(self, "_original_yaml"):
            payload = {"settings": self._original_yaml, "_csrf_token": self.s.csrf_token}
            self.s.session.post(f"{BASE_URL}/settings/save/", data=payload, timeout=10)

    def _base_form(self):
        return {
            "global_default_server": SERVER,
            "server_count": "1",
            "server_0_name": SERVER,
            "server_0_dsn_count": "1",
            "server_0_dsn_0_host": "proxysql2",
            "server_0_dsn_0_user": "radmin",
            "server_0_dsn_0_passwd": "radmin",
            "server_0_dsn_0_port": "6032",
            "server_0_dsn_0_db": "main",
            "auth_admin_user": USERNAME,
            "auth_admin_password": PASSWORD,
            "flask_SECRET_KEY": "",
        }

    def _ui_save(self, form_data):
        resp = self.s.session.post(
            f"{BASE_URL}/settings/ui_save/",
            data={**form_data, "_csrf_token": self.s.csrf_token},
            timeout=10,
        )
        self.assertEqual(resp.status_code, 200,
                         f"ui_save returned {resp.status_code}; body: {resp.text!r}")
        self.assertTrue(resp.json().get("success"),
                        f"ui_save failed: {resp.json().get('error')}")

    def test_prod_warning_checkbox_on_persists_true(self):
        """A checked prod_warning checkbox ('on') must persist as boolean true."""
        form_data = self._base_form()
        form_data["global_prod_warning"] = "on"
        self._ui_save(form_data)

        export = self.s.get("/settings/export/").json()
        self.assertTrue(export.get("success"), f"export failed: {export.get('error')}")
        yaml_text = export["yaml"]
        self.assertIn("prod_warning: true", yaml_text,
                      "checked prod_warning checkbox ('on') was not saved as true")
        cfg = yaml.safe_load(yaml_text)
        self.assertIs(cfg["global"]["prod_warning"], True,
                      "global prod_warning ('on') did not persist as boolean true")

    def test_prod_warning_checkbox_omitted_persists_false(self):
        """An omitted prod_warning checkbox must persist as boolean false."""
        form_data = self._base_form()  # no global_prod_warning key at all
        self._ui_save(form_data)

        export = self.s.get("/settings/export/").json()
        self.assertTrue(export.get("success"), f"export failed: {export.get('error')}")
        yaml_text = export["yaml"]
        self.assertIn("prod_warning: false", yaml_text,
                      "omitted prod_warning checkbox was not saved as false")
        cfg = yaml.safe_load(yaml_text)
        self.assertIs(cfg["global"]["prod_warning"], False,
                      "omitted global prod_warning did not persist as boolean false")

    def test_filter_tables_defaults_off_and_toggles_navbar_input(self):
        """Filter tables defaults to off (no filter input in navbar) and appears when enabled."""
        # Baseline: default config omits filter_tables -> no filter input in navbar
        page = self.s.get(f"/{SERVER}/main/mysql_servers/")
        self.assertEqual(page.status_code, 200)
        self.assertNotIn('class="dropdown-table-filter"', page.text)

        # Enable via Settings UI checkbox
        form_data = self._base_form()
        form_data["global_filter_tables"] = "on"
        self._ui_save(form_data)
        cfg = yaml.safe_load(self.s.get("/settings/export/").json()["yaml"])
        self.assertIs(cfg["global"]["filter_tables"], True)

        page_on = self.s.get(f"/{SERVER}/main/mysql_servers/")
        self.assertEqual(page_on.status_code, 200)
        self.assertIn('class="dropdown-table-filter"', page_on.text)

        # Disable again (omitted checkbox -> false)
        self._ui_save(self._base_form())
        cfg_off = yaml.safe_load(self.s.get("/settings/export/").json()["yaml"])
        self.assertIs(cfg_off["global"]["filter_tables"], False)

        page_off = self.s.get(f"/{SERVER}/main/mysql_servers/")
        self.assertNotIn('class="dropdown-table-filter"', page_off.text)

    def test_prod_confirm_load_save_defaults_on_and_persists(self):
        """global.prod_confirm_load_save (typed server name before LOAD/SAVE on
        production servers) defaults to on when omitted, persists the checkbox
        and reaches the page as PROD_CONFIRM only for a production server."""
        page = self.s.get(f"/{SERVER}/main/mysql_servers/")
        self.assertIn("const PROD_CONFIRM = false;", page.text,
                      "a non-production server must not ask for the typed name")

        form_data = self._base_form()
        form_data["server_0_environment"] = "production"
        form_data["global_prod_confirm_load_save"] = "on"
        self._ui_save(form_data)
        cfg = yaml.safe_load(self.s.get("/settings/export/").json()["yaml"])
        self.assertIs(cfg["global"]["prod_confirm_load_save"], True)
        self.assertEqual(cfg["servers"][SERVER]["environment"], "production")
        self.assertIn("const PROD_CONFIRM = true;", self.s.get(f"/{SERVER}/main/mysql_servers/").text)

        # Unchecked (omitted) -> false, and the page stops asking.
        form_data.pop("global_prod_confirm_load_save")
        self._ui_save(form_data)
        cfg = yaml.safe_load(self.s.get("/settings/export/").json()["yaml"])
        self.assertIs(cfg["global"]["prod_confirm_load_save"], False)
        self.assertIn("const PROD_CONFIRM = false;", self.s.get(f"/{SERVER}/main/mysql_servers/").text)

        # Key omitted from the file -> default on.
        del cfg["global"]["prod_confirm_load_save"]
        self.s.post_form("/settings/save/", {"settings": yaml.safe_dump(cfg, default_flow_style=False)})
        self.assertIn("const PROD_CONFIRM = true;", self.s.get(f"/{SERVER}/main/mysql_servers/").text)


class TestYamlValueEscaping(unittest.TestCase):
    """
    Regression test for format_yaml_value() quote/backslash escaping.

    Bug guarded: when a config value needed quoting (because it contained a
    YAML-significant character such as a comma or colon) format_yaml_value
    emitted f'"{value}"' WITHOUT escaping embedded double-quotes or
    backslashes. A value like an adhoc-report SQL `SELECT a, "b"` produced
    `"SELECT a, "b""`, which is invalid YAML, so validate_yaml rejected the
    whole save and the user could not persist a legitimate value. Fixed by
    escaping `\\` and `"` when double-quoting.
    """

    def setUp(self):
        self.s = ProxyWebSession()
        self.s.login()
        resp = self.s.get("/settings/export/")
        body = resp.json()
        self.assertTrue(body.get("success"), f"export failed: {body.get('error')}")
        self._original_yaml = body["yaml"]

    def tearDown(self):
        if hasattr(self, "_original_yaml"):
            payload = {"settings": self._original_yaml, "_csrf_token": self.s.csrf_token}
            self.s.session.post(f"{BASE_URL}/settings/save/", data=payload, timeout=10)

    def test_value_with_comma_and_quotes_round_trips(self):
        """An adhoc-report SQL containing both a comma and double quotes must
        save (not 500/400 on invalid YAML) and round-trip byte-for-byte."""
        tricky_sql = 'SELECT id, "weird name" FROM global_variables WHERE x IN (1, 2)'
        form_data = {
            "global_default_server": SERVER,
            "server_count": "1",
            "server_0_name": SERVER,
            "server_0_dsn_count": "1",
            "server_0_dsn_0_host": "proxysql2",
            "server_0_dsn_0_user": "radmin",
            "server_0_dsn_0_passwd": "radmin",
            "server_0_dsn_0_port": "6032",
            "server_0_dsn_0_db": "main",
            "auth_admin_user": USERNAME,
            "auth_admin_password": PASSWORD,
            "flask_SECRET_KEY": "",
            "misc_adhoc_report_count": "1",
            "misc_adhoc_report_0_title": "Tricky, \"quoted\" report",
            "misc_adhoc_report_0_info": "info, with comma",
            "misc_adhoc_report_0_sql": tricky_sql,
        }
        resp = self.s.session.post(
            f"{BASE_URL}/settings/ui_save/",
            data={**form_data, "_csrf_token": self.s.csrf_token},
            timeout=10,
        )
        self.assertEqual(resp.status_code, 200,
                         f"ui_save returned {resp.status_code}; body: {resp.text!r}")
        self.assertTrue(resp.json().get("success"),
                        f"ui_save rejected a value with comma+quotes: {resp.json().get('error')}")

        export = self.s.get("/settings/export/").json()
        self.assertTrue(export.get("success"), f"export failed: {export.get('error')}")
        cfg = yaml.safe_load(export["yaml"])
        report = cfg["misc"]["adhoc_report"][0]
        self.assertEqual(report["sql"], tricky_sql,
                         "adhoc SQL with comma+quotes did not round-trip intact")
        self.assertEqual(report["title"], 'Tricky, "quoted" report',
                         "adhoc title with comma+quotes did not round-trip intact")

    def test_multiline_sql_round_trips(self):
        """Regression: multiline SQL in adhoc_report previously emitted unquoted
        raw newlines, causing YAML validation to reject the save."""
        multiline_sql = "SELECT variable_name\nFROM global_variables\nLIMIT 5"
        form_data = {
            "global_default_server": SERVER,
            "server_count": "1",
            "server_0_name": SERVER,
            "server_0_dsn_count": "1",
            "server_0_dsn_0_host": "proxysql2",
            "server_0_dsn_0_user": "radmin",
            "server_0_dsn_0_passwd": "radmin",
            "server_0_dsn_0_port": "6032",
            "server_0_dsn_0_db": "main",
            "auth_admin_user": USERNAME,
            "auth_admin_password": PASSWORD,
            "flask_SECRET_KEY": "",
            "misc_adhoc_report_count": "1",
            "misc_adhoc_report_0_title": "Multiline report",
            "misc_adhoc_report_0_info": "line one\nline two",
            "misc_adhoc_report_0_sql": multiline_sql,
        }
        resp = self.s.post_form("/settings/ui_save/", form_data)
        self.assertTrue(resp.json().get("success"), resp.text)
        cfg = yaml.safe_load(self.s.get("/settings/export/").json()["yaml"])
        self.assertEqual(cfg["misc"]["adhoc_report"][0]["sql"], multiline_sql)
        self.assertEqual(cfg["misc"]["adhoc_report"][0]["info"], "line one\nline two")


class TestUiSavePreservesSkipVariables(unittest.TestCase):
    """Regression: saving via /settings/ui_save/ previously wiped global.config_diff_skip_variable."""

    def setUp(self):
        self.s = ProxyWebSession()
        self.s.login()
        body = self.s.get("/settings/export/").json()
        self.assertTrue(body.get("success"), body.get("error"))
        self._original_yaml = body["yaml"]
        self.addCleanup(self._restore)

    def _restore(self):
        self.s.session.post(
            f"{BASE_URL}/settings/save/",
            data={"settings": self._original_yaml, "_csrf_token": self.s.csrf_token},
            timeout=10,
        )

    def test_ui_save_preserves_existing_skip_variables_when_omitted(self):
        # Seed skip variables first
        res = self.s.post_json("/api/update_config_skip_variables",
                               {"skip_variables": ["mysql-server_capabilities", "pgsql-interfaces"]}).json()
        self.assertTrue(res.get("success"), res)

        # Save from UI form without global_skip_variables_submitted
        form_data = {
            "global_default_server": SERVER,
            "server_count": "1",
            "server_0_name": SERVER,
            "server_0_dsn_count": "1",
            "server_0_dsn_0_host": "proxysql2",
            "server_0_dsn_0_user": "radmin",
            "server_0_dsn_0_passwd": "radmin",
            "server_0_dsn_0_port": "6032",
            "server_0_dsn_0_db": "main",
            "auth_admin_user": USERNAME,
            "auth_admin_password": PASSWORD,
            "flask_SECRET_KEY": "",
        }
        save_resp = self.s.post_form("/settings/ui_save/", form_data).json()
        self.assertTrue(save_resp.get("success"), save_resp)

        cfg = yaml.safe_load(self.s.get("/settings/export/").json()["yaml"])
        self.assertEqual(cfg["global"].get("config_diff_skip_variable"),
                         ["mysql-server_capabilities", "pgsql-interfaces"])

    def test_ui_save_updates_skip_variables_when_submitted(self):
        form_data = {
            "global_default_server": SERVER,
            "global_skip_variables_submitted": "1",
            "global_skip_variables_0": "admin-version",
            "global_skip_variables_2": "mysql-threads",
            "server_count": "1",
            "server_0_name": SERVER,
            "server_0_dsn_count": "1",
            "server_0_dsn_0_host": "proxysql2",
            "server_0_dsn_0_user": "radmin",
            "server_0_dsn_0_passwd": "radmin",
            "server_0_dsn_0_port": "6032",
            "server_0_dsn_0_db": "main",
            "auth_admin_user": USERNAME,
            "auth_admin_password": PASSWORD,
            "flask_SECRET_KEY": "",
        }
        save_resp = self.s.post_form("/settings/ui_save/", form_data).json()
        self.assertTrue(save_resp.get("success"), save_resp)

        cfg = yaml.safe_load(self.s.get("/settings/export/").json()["yaml"])
        self.assertEqual(cfg["global"].get("config_diff_skip_variable"),
                         ["admin-version", "mysql-threads"])


class TestSettingsTestConnection(unittest.TestCase):
    """POST /settings/test_connection/ validates a ProxySQL DSN from Settings UI."""

    def setUp(self):
        self.s = ProxyWebSession()
        self.s.login()
        self.s.get("/settings/edit/")

    def test_valid_dsn_succeeds(self):
        body = self.s.post_json("/settings/test_connection/", {
            "host": "proxysql2", "port": "6032",
            "user": "radmin", "passwd": "radmin", "db": "main",
        }).json()
        self.assertTrue(body.get("success"), body.get("error"))
        self.assertIn("proxysql2:6032", body.get("message", ""))

    def test_unreachable_dsn_fails_without_leaking_password(self):
        secret = "super-secret-probe-pass"
        body = self.s.post_json("/settings/test_connection/", {
            "host": "unreachable-host.invalid", "port": "6032",
            "user": "radmin", "passwd": secret, "db": "main",
        }).json()
        self.assertFalse(body.get("success"))
        self.assertNotIn(secret, str(body))


class TestExportTimestampedFilename(unittest.TestCase):
    """Config export must advertise a timestamped download filename.

    Bug guarded: the settings Export YAML button always saved the download
    as a hardcoded 'config.yml'. The route now returns a 'filename' field
    (config-<yyyymmdd-hhmmss>.yml) that the frontend uses for the download.
    """

    def setUp(self):
        self.s = ProxyWebSession()
        self.s.login()

    def test_export_json_includes_timestamped_filename(self):
        body = self.s.get("/settings/export/").json()
        self.assertTrue(body.get("success"), f"export failed: {body.get('error')}")
        self.assertRegex(body.get("filename", ""),
                         r"^config-\d{8}-\d{6}\.yml$")



class TestOptionalConfigSections(unittest.TestCase):
    """Optional config keys must not break the pages that read them.

    Two regressions, both reachable from the settings UI:
      * `global.hide_tables` is only written when the list is non-empty
        (_form_global_section), but get_all_dbs_and_tables did
        len(cfg['global']['hide_tables']) — a KeyError on the main nav path.
      * adhoc report items have optional title/info/sql (_form_misc_items), but
        execute_adhoc_report bare-subscripted all three, so a report saved with
        an empty Info box made /<server>/adhoc/ raise KeyError.
    """

    def setUp(self):
        self.s = ProxyWebSession()
        self.s.login()
        body = self.s.get("/settings/export/").json()
        self.assertTrue(body.get("success"), f"export failed: {body.get('error')}")
        self._original_yaml = body["yaml"]
        self.addCleanup(self._restore_config)

    def _restore_config(self):
        resp = self.s.session.post(
            f"{BASE_URL}/settings/save/",
            data={"settings": self._original_yaml, "_csrf_token": self.s.csrf_token},
            timeout=10,
        )
        self.assertEqual(resp.status_code, 200,
                         f"restoring the original config returned {resp.status_code}")

    def _save_config(self, cfg):
        yaml_text = yaml.safe_dump(cfg, default_flow_style=False, sort_keys=False)
        resp = self.s.session.post(
            f"{BASE_URL}/settings/save/",
            data={"settings": yaml_text, "_csrf_token": self.s.csrf_token},
            timeout=10,
        )
        self.assertEqual(resp.status_code, 200,
                         f"settings/save returned {resp.status_code}")

    def test_nav_renders_without_global_hide_tables(self):
        cfg = yaml.safe_load(self._original_yaml)
        cfg["global"].pop("hide_tables", None)
        for server_cfg in cfg.get("servers", {}).values():
            server_cfg.pop("hide_tables", None)
        self._save_config(cfg)

        resp = self.s.session.get(f"{BASE_URL}/", timeout=10)
        self.assertEqual(resp.status_code, 200,
                         "nav failed to render with no global.hide_tables key")

    def test_adhoc_report_renders_without_info_field(self):
        cfg = yaml.safe_load(self._original_yaml)
        cfg.setdefault("misc", {})["adhoc_report"] = [
            {"title": "No info field", "sql": "SELECT 1 AS one"}
        ]
        self._save_config(cfg)

        resp = self.s.session.get(f"{BASE_URL}/{SERVER}/adhoc/", timeout=10)
        self.assertEqual(resp.status_code, 200,
                         "adhoc report 500s when an item has no info field")

    def test_adhoc_report_partial_failure_renders_others(self):
        """Bug guarded: the first failing report raised out of
        execute_adhoc_report, so one bad query (e.g. a table missing on this
        ProxySQL version) turned the whole adhoc page into a 500."""
        cfg = yaml.safe_load(self._original_yaml)
        cfg.setdefault("misc", {})["adhoc_report"] = [
            {"title": "Broken report", "sql": "SELECT * FROM no_such_table_xyz"},
            {"title": "Working report", "sql": "SELECT 1 AS working_marker"},
        ]
        self._save_config(cfg)

        resp = self.s.session.get(f"{BASE_URL}/{SERVER}/adhoc/", timeout=10)
        self.assertEqual(resp.status_code, 200)
        self.assertIn("adhoc-report-error", resp.text)
        self.assertIn("working_marker", resp.text)

    def test_table_view_renders_without_info_field(self):
        """show_table_info.html serialises every misc item's sql/info with
        |tojson; a missing info key is Jinja Undefined, which tojson cannot
        serialise, so every table view 500'd once such an item was saved."""
        cfg = yaml.safe_load(self._original_yaml)
        cfg.setdefault("misc", {})["adhoc_report"] = [
            {"title": "No info field", "sql": "SELECT 1 AS one"}
        ]
        self._save_config(cfg)

        resp = self.s.session.get(f"{BASE_URL}/{SERVER}/main/global_variables/", timeout=10)
        self.assertEqual(resp.status_code, 200,
                         "table view 500s when a misc item has no info field")


class TestSchemaApiWithoutSessionServer(unittest.TestCase):
    """/api/get_schema must resolve the server without a session['server'].

    Regression: it used session.get('server', 'default') — the last instance of
    the hardcoded-fallback bug class TestDefaultServerFallback guards. 'default'
    is not a configured server, so the lookup failed and the endpoint returned
    a redacted error instead of the schema.
    """

    def test_get_schema_on_fresh_session(self):
        s = ProxyWebSession()
        s.session.post(
            f"{BASE_URL}/login",
            data={"_csrf_token": csrf_for(s.session), "username": USERNAME, "password": PASSWORD},
            allow_redirects=False,
            timeout=10,
        )
        resp = s.session.get(
            f"{BASE_URL}/api/get_schema",
            params={"table": "mysql_servers"},
            timeout=10,
        )
        body = resp.json()
        self.assertTrue(body.get("success"),
                        f"get_schema failed on a session with no server: {body.get('error')}")
        self.assertIn("columns", body.get("schema", {}))


if __name__ == "__main__":
    unittest.main()


class TestCustomQuickQueryCategories(unittest.TestCase):
    """Custom misc categories (e.g. misc.diagnostics) must be listed in Quick
    Queries; a change had limited them to adhoc_report/update_config. Category
    names reach element ids and inline handlers, so non-identifiers are refused."""

    def setUp(self):
        self.s = ProxyWebSession()
        self.s.login()
        self._original_yaml = self.s.get("/settings/export/").json()["yaml"]

    def tearDown(self):
        self.s.session.post(f"{BASE_URL}/settings/save/",
                            data={"settings": self._original_yaml, "_csrf_token": self.s.csrf_token}, timeout=10)

    def _save(self, cfg):
        return self.s.session.post(f"{BASE_URL}/settings/save/", timeout=10, data={
            "settings": yaml.safe_dump(cfg, default_flow_style=False), "_csrf_token": self.s.csrf_token})

    def test_custom_category_listed(self):
        cfg = yaml.safe_load(self._original_yaml)
        cfg["misc"]["diagnostics"] = [{"title": "Connection pool check", "info": "pool",
                                       "sql": "SELECT * FROM stats_mysql_connection_pool"}]
        self.assertEqual(self._save(cfg).status_code, 200)
        html = self.s.get(f"/{SERVER}/main/mysql_servers/").text
        self.assertIn("Connection pool check", html)
        self.assertIn('window["diagnostics_item_1"]', html)

    def test_unsafe_category_name_rejected(self):
        cfg = yaml.safe_load(self._original_yaml)
        cfg["misc"]["x');alert(1);//"] = [{"title": "t", "sql": "SELECT 1"}]
        resp = self._save(cfg)
        self.assertEqual(resp.status_code, 400)
        self.assertNotIn("alert(1)", self.s.get(f"/{SERVER}/main/mysql_servers/").text)


class TestNumericPasswordSavedAsText(unittest.TestCase):
    """A numeric-looking password must survive a save from the settings editor.

    Bug guarded: format_yaml_value wrote ``0123`` unquoted, YAML read it back as
    the octal number 83 (``1.00`` as 1.0, ``2024-01-05`` as a date), so a DSN or
    admin password silently changed on the next save and sign-in broke.
    """

    PASSWORDS = ("0123", "1.00", "12345", "2024-01-05")

    def setUp(self):
        self.s = ProxyWebSession()
        self.s.login()
        self._original_yaml = self.s.get("/settings/export/").json()["yaml"]

    def tearDown(self):
        self.s.session.post(f"{BASE_URL}/settings/save/",
                            data={"settings": self._original_yaml, "_csrf_token": self.s.csrf_token}, timeout=10)

    def test_dsn_password_round_trips_through_ui_save(self):
        for password in self.PASSWORDS:
            with self.subTest(password=password):
                resp = self.s.post_form("/settings/ui_save/", {
                    "global_default_server": "numpw_srv", "server_count": "1",
                    "server_0_name": "numpw_srv", "server_0_dsn_count": "1",
                    "server_0_dsn_0_host": "proxysql2", "server_0_dsn_0_user": "radmin",
                    "server_0_dsn_0_passwd": password, "server_0_dsn_0_port": "6032",
                    "server_0_dsn_0_db": "main",
                    "auth_admin_user": USERNAME, "auth_admin_password": PASSWORD,
                    "flask_SECRET_KEY": "",
                })
                self.assertTrue(resp.json().get("success"), resp.text)
                saved = yaml.safe_load(self.s.get("/settings/export/").json()["yaml"])
                dsn = saved["servers"]["numpw_srv"]["dsn"][0]
                self.assertEqual(dsn["passwd"], password)
                self.assertIsInstance(dsn["passwd"], str)
                self.assertEqual(dsn["port"], 6032)  # ports stay numbers


class TestServerNameValidation(unittest.TestCase):
    """Server names are validated when the configuration is saved.

    Bug guarded: any name was accepted, so a server called ``settings`` clashed
    with the /settings/ pages and names with quotes or line breaks reached the
    Content-Disposition header, the history file name and the YAML.
    """

    def setUp(self):
        self.s = ProxyWebSession()
        self.s.login()
        self._original_yaml = self.s.get("/settings/export/").json()["yaml"]

    def tearDown(self):
        self.s.session.post(f"{BASE_URL}/settings/save/",
                            data={"settings": self._original_yaml, "_csrf_token": self.s.csrf_token}, timeout=10)

    def _save_raw(self, cfg):
        return self.s.session.post(f"{BASE_URL}/settings/save/", timeout=10, data={
            "settings": yaml.safe_dump(cfg, default_flow_style=False), "_csrf_token": self.s.csrf_token})

    def _saved_servers(self):
        return yaml.safe_load(self.s.get("/settings/export/").json()["yaml"])["servers"]

    def test_reserved_name_is_rejected_and_settings_stay_reachable(self):
        for name in ("settings", "login", "api", "static"):
            with self.subTest(name=name):
                cfg = yaml.safe_load(self._original_yaml)
                cfg["servers"][name] = cfg["servers"][SERVER]
                resp = self._save_raw(cfg)
                self.assertEqual(resp.status_code, 400)
                self.assertIn("reserved", resp.text)
                self.assertNotIn(name, self._saved_servers())
                self.assertEqual(self.s.get("/settings/edit/").status_code, 200)

    def test_unsafe_names_are_rejected_by_both_editors(self):
        for name in ('a b', 'a"b', "a\r\nSet-Cookie: x=1", "../x", "a/b"):
            with self.subTest(name=name):
                cfg = yaml.safe_load(self._original_yaml)
                cfg["servers"][name] = cfg["servers"][SERVER]
                self.assertEqual(self._save_raw(cfg).status_code, 400)
                # session.post, not post_form: that helper raises on the 400 expected here.
                resp = self.s.session.post(f"{BASE_URL}/settings/ui_save/", timeout=10, data={
                    "_csrf_token": self.s.csrf_token,
                    "global_default_server": name, "server_count": "1",
                    "server_0_name": name, "server_0_dsn_count": "1",
                    "server_0_dsn_0_host": "proxysql2", "server_0_dsn_0_user": "radmin",
                    "server_0_dsn_0_passwd": "radmin", "server_0_dsn_0_port": "6032",
                    "server_0_dsn_0_db": "main",
                    "auth_admin_user": USERNAME, "auth_admin_password": PASSWORD,
                    "flask_SECRET_KEY": "",
                })
                self.assertEqual(resp.status_code, 400, resp.text)
                self.assertFalse(resp.json().get("success"))
                self.assertNotIn(name, self._saved_servers())

    def test_hostname_like_and_numeric_names_are_still_accepted(self):
        cfg = yaml.safe_load(self._original_yaml)
        cfg["servers"]["pg.example-2"] = cfg["servers"][PG_SERVER]
        cfg["servers"]["10.0.0.5"] = cfg["servers"][PG_SERVER]
        self.assertEqual(self._save_raw(cfg).status_code, 200)
        self.assertIn("pg.example-2", self._saved_servers())
        # A numeric name added in the structured editor is quoted, so it stays text.
        resp = self.s.post_form("/settings/ui_save/", {
            "global_default_server": "123", "server_count": "1",
            "server_0_name": "123", "server_0_dsn_count": "1",
            "server_0_dsn_0_host": "proxysql2", "server_0_dsn_0_user": "radmin",
            "server_0_dsn_0_passwd": "radmin", "server_0_dsn_0_port": "6032",
            "server_0_dsn_0_db": "main",
            "auth_admin_user": USERNAME, "auth_admin_password": PASSWORD,
            "flask_SECRET_KEY": "",
        })
        self.assertTrue(resp.json().get("success"), resp.text)
        self.assertIn("123", self._saved_servers())

