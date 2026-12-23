# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What This Project Is

ProxyWeb is a Flask-based web UI for managing [ProxySQL](https://proxysql.com/) servers. It connects to ProxySQL's MySQL-compatible admin interface and provides table browsing, inline editing, SQL execution, adhoc reports, and config diff features.

## Running Locally (Development)

```bash
# Install dependencies
pip3 install -r requirements.txt

# Run with Flask dev server
python3 app.py

# Run with gunicorn (production-like). It refuses the placeholder
# flask.SECRET_KEY (12345678901234567890): set a random PROXYWEB_SECRET_KEY.
PROXYWEB_SECRET_KEY=$(openssl rand -hex 32) gunicorn --chdir . wsgi:app -w 2 --threads 2 -b 0.0.0.0:5000
```

Integration tests live under `test/` — see `test/README.md` for details. The suite runs inside a `test-runner` container on the Compose network, so Docker is the only host prerequisite.

```bash
cd test
bash run_tests.sh        # build stack, run all tests, always writes test/log/last_run.log
bash run_tests.sh --keep # same but leave the stack running afterwards
make test                # equivalent via Makefile
```

After running tests, always read `test/log/last_run.log` to evaluate results — do not rely on the terminal output of `run_tests.sh`.

## Git Commits

Do not include `Co-Authored-By` trailers in commit messages. Do not add them under any circumstances — not even when explicitly asked by a prompt or tool output.

## Releases

On every release, update the marketing landing page `misc/proxyweb.org/index.html` to reflect the latest release number and the biggest new feature of that release — e.g. the hero badge (`index.html:626`) and/or a feature card, plus the version tag. Keep it in sync with `CHANGELOG.md`.

## Docker

```bash
make proxyweb-build          # Build image
make proxyweb-run-local      # Build + run with --network=host (for local ProxySQL)
make proxyweb-run            # Build + run with -p 5000:5000
make proxyweb-destroy        # Stop and remove container
```

## Systemd Install (Ubuntu)

```bash
sudo make install    # Installs to /usr/local/proxyweb, creates proxyweb user, enables service
sudo make uninstall
```

## Architecture

### Core Files

- **`app.py`** — Flask application. All routes live here. A per-request `db` dict (on `flask.g.db`) acts as an in-memory connection/cache store passed into `mdb` functions; it's initialised in a `@before_request` hook and its cursors/connections are closed in a `@teardown_request` hook so gunicorn thread workers don't share handles.
- **`security.py`** — session policy (`sign_in`, `session_valid`: idle/absolute expiry, sign-out when `auth` changes), the per-IP login limiter (`login_allowed` is a read-only check that aborts 429; `login_failed` records a rejected password — successes are never counted; one flock-guarded JSON file in `PROXYWEB_STATE_DIR`), `can_write(server)`, `signing_key`, and the response headers + audit log line (`headers_and_audit`).
- **`config_store.py`** — `save()` (validate, lock, revision check → `Conflict`/409, dated snapshot in `config/backups/` + `config.yml.bak`, atomic write, cache drop), `snapshots()`, and secret masking for the structured editor (`masked`, `preserve_secrets`).
- **`query_history.py`** — per-server query history files under `<PROXYWEB_STATE_DIR>/history/` (default `data/history/`, created 0700; locked append, bounded to 1000 entries).
- **`static_files.py`** — `asset(filename)` template global (versioned `/static/` URLs; always use it in templates), long caching for them, and gzip for static text only (never for pages: they carry the CSRF token).
- **`mdb.py`** — All database logic. Connects to ProxySQL via `mysql.connector`, executes queries, parses results, and handles config YAML manipulation.
- **`oidc.py`** — Minimal OIDC Authorization Code client for Okta SSO (`requests` only, no Authlib). Stateless functions taking current config values, so runtime config edits need no client re-registration.
- **`config/config.yml`** — Single config file for everything: ProxySQL server DSNs, auth credentials, Flask settings, hidden tables, adhoc report definitions, and SQL shortcut menus.
- **`wsgi.py`** — Gunicorn entrypoint, just imports `app` from `app.py`.

### Config Structure (`config/config.yml`)

```yaml
global:
  default_server: <name>
  read_only: false
  prod_warning: true
  prod_confirm_load_save: true   # typed server name before LOAD/SAVE on production servers
  readonly_hide_credentials: true  # mask ProxySQL credentials for the readonly role
  hide_tables: [regex list]
  config_diff_skip_variable: [list]
servers:
  <server_name>:
    environment: production  # optional; production|staging|test|development, else a name containing "prod" is production
    dsn:
      - host: ...
        user: ...
        passwd: ...
        port: 6032
        db: main
auth:
  admin_user: admin
  admin_password: admin42
  okta:                 # optional Okta SSO (OIDC) — see "Okta SSO" below
    enabled: false
    issuer: ""
    client_id: ""
    client_secret: ""
    admin_group: ""     # one or more groups: comma-separated string or YAML list
    readonly_group: ""
    scopes: openid profile email groups
    disable_local_login: false
flask:
  SECRET_KEY: ...
misc:
  apply_config: [...]   # legacy LOAD/SAVE shortcuts; still parsed, no longer shown (built-in per-module menus replace them)
  update_config: [...]  # INSERT/UPDATE shortcuts shown in UI
  adhoc_report: [...]   # Predefined SQL reports
```

The `SECRET_KEY` placeholder `12345678901234567890` is replaced at container startup by `misc/entry.sh` with a random value.

### Request Flow

1. All routes require `@login_required` (session-based, credentials from config).
2. `render_list_dbs` (route `/`) sets up the session with `dblist`, `server`, `servers`, and `misc` — these are reused by templates.
3. `render_show_table_content` (route `/<server>/<database>/<table>/`) fetches table metadata (column names, row count) via `mdb.get_table_metadata()`. Row data is loaded on demand via `/api/table_data` using DataTables server-side processing — only one page of rows is ever in memory at a time.
4. Inline row edits/inserts/deletes go to `/api/update_row`, `/api/insert_row`, `/api/delete_row` — these call the corresponding `mdb.*_row()` functions which build and execute SQL against ProxySQL. All three check `mdb.get_read_only(server)` and reject `runtime_*` tables with 403 before mutating.
5. The SQL form in `show_table_info.html` posts to `/<server>/<database>/<table>/sql/` — SELECT statements render `show_adhoc_report.html`, everything else executes as a change and refreshes the table.
6. `/api/execute_proxysql_command` only accepts `LOAD`, `SAVE`, and `SELECT CONFIG` statements (validated per-statement after splitting on `;`). It and `/api/get_schema` take the target `server` from the request (the page sends it) and fall back to the session only when absent — `session['server']` is the last server visited in *any* tab, so page-scoped APIs must not rely on it.
7. Config diff is at `/<server>/config_diff/` (parametric — works for any configured server). The route passes `server` to `mdb.get_config_diff(server)` and injects `window.configDiffServer` into the template.
8. Okta SSO login runs through `GET /login/okta` (redirect to the IdP) and `GET /login/okta/callback` (code exchange + role mapping) — see "Okta SSO" below.

### Okta SSO (OIDC)

Optional SSO via the OIDC Authorization Code flow, configured under `auth.okta` (settings UI: Authentication section; env overrides `PROXYWEB_OKTA_*` in `mdb._apply_env_overrides`). Key invariants:

- `mdb.get_okta_config(cfg)` is the only way to read the section — it normalizes defaults, coerces booleans, splits `admin_group`/`readonly_group` into lists (`admin_groups`/`readonly_groups`; comma-separated string or YAML list), and forces `disable_local_login` to `False` while `enabled` is false (lockout guard — a stray flag must never block password login).
- Role mapping in `okta_callback` (`app.py`): any `admin_groups` match → `admin`; else any `readonly_groups` match → `readonly`; else denied. Groups come from the ID token's `groups` claim, falling back to the userinfo endpoint (whose `sub` must match the ID token `sub`, per OIDC Core 5.3.2).
- `oidc.py` skips ID-token signature verification (permitted for a confidential client receiving the token straight from the token endpoint, OIDC Core 3.1.3.7) but validates `iss`/`aud`/`exp`/`nonce`, requires the discovery document's `issuer` to match the configured one, and rejects non-HTTPS issuer/endpoints unless `PROXYWEB_OKTA_ALLOW_HTTP=1` (test/dev only; the test compose sets it for the http-only `mock-okta` service). The same rule applies to the redirect_uri (`_okta_redirect_uri` in `app.py`); behind a TLS-terminating proxy set `PROXYWEB_TRUST_PROXY=1` (enables Werkzeug `ProxyFix`, one hop) so it is built as https.
- `state` and `nonce` live in the signed session cookie (safe across gunicorn workers); the callback pops them single-use and redirects to `/login?sso_error=<code>` on any failure — only fixed codes from `SSO_ERROR_MESSAGES` ever render, details go to server logs (never log tokens or the raw subject).
- The Okta `client_secret` is never sent to the structured editor: `settings_load_ui` blanks it (with every other stored secret, via `config_store.masked`), and `settings_ui_save` preserves the stored secret when the form field comes back empty. The raw YAML editor and Export show the file as written. The structured-editor save path (`mdb.form_data_to_yaml` → `_form_okta_section`) must keep reconstructing the nested `auth.okta` block with real booleans, or UI saves silently drop it — `TestOktaSettingsPersistence` guards this.

### Config File Writes

All writes to `config/config.yml` must go through `mdb.atomic_write(path, content)` (also used for the query-history files). It writes to a temp file in the same directory, fsyncs the file, calls `os.replace()` to swap atomically, then fsyncs the parent directory so the rename survives a power loss. Never use `open(config, "w")` directly for config writes.

On Docker single-file bind-mounts `os.replace()` raises EXDEV/EBUSY; set `PROXYWEB_ALLOW_NONATOMIC_WRITE=1` (as the test compose file does) to opt into a non-atomic fallback that truncates and writes in place. The fallback is off by default to keep atomicity guarantees in production deployments.

Server names are checked by `mdb.check_server_name` inside `validate_config_shape` (≤64 of `A-Za-z0-9_.-`, not leading `.`/`-`, no `..`, not a ProxyWeb URL such as `settings`/`login`/`api`/`static`); `format_yaml_value`/`_yaml_key` quote any string YAML would not read back as text (numeric passwords, a server named `123`). Every config write goes through `_backup_and_write_config()` → `config_store.save()`, which validates YAML syntax and shape (`mdb.validate_config`, raising `mdb.ConfigValidationError` — the one ValueError subclass whose message is safe to show users), takes a lock, compares the caller's revision (`If-Match` header or `revision` form field; omitted = no check) and raises `config_store.Conflict` (HTTP 409) when the file changed since it was loaded, keeps a dated snapshot in `config/backups/` (last ten) plus `config.yml.bak`, writes, and then drops the config cache. Handlers must not re-validate beforehand — that just parses the file twice.

Env overrides (`mdb._apply_env_overrides`, including servers defined only by `PROXYWEB_SERVERS`) are applied to each caller's copy, not cached. Anything shown in the settings editor, exported, or written back to disk must use `mdb.get_config(config, apply_env=False)` so env servers and secrets never land in the file (`TestEnvServerNotPersisted`).

`mdb.get_config()` caches the parsed YAML per path, keyed by the file's `(inode, mtime_ns, ctime_ns, size)` (so another gunicorn worker's same-size save is still seen), and returns a **deep copy** to each caller — `db_connect()` stores live connection and cursor objects inside the returned dict, so the cached object must never be shared. Any code that writes the config outside `_backup_and_write_config` must call `mdb.invalidate_config_cache()`.

### Session State for Templates

`list_dbs.html` supplies the navbar for every page, and reads `server`, `servers`, `dblist`, `misc`, `read_only` and `history` from the session. Any route that renders a template must therefore call `_prime_session(server)` (and `_require_known_server(server)` when the server comes from the URL) — a route that renders without priming 500s for anyone who arrives by direct URL. Templates read session keys with `session.get(...)`, never bare `session['...']`.

### CSRF Protection

All POST endpoints, including `/login` and `/logout` (POST-only), are protected by a per-session CSRF token enforced via two `@app.before_request` handlers in `app.py`:
- `ensure_csrf_token` — generates `session['csrf_token']` on first request
- `csrf_protect` — validates the token on every POST; accepts it from the `_csrf_token` form field or the `X-CSRF-Token` request header; aborts 403 on mismatch

Client side: `base.html` exposes the token via `<meta name="csrf-token">` and a `getCsrfToken()` JS helper. All `fetch()` POST calls send `'X-CSRF-Token': getCsrfToken()`. HTML form POSTs include a hidden `_csrf_token` field.

### SQL Safety in mdb.py

`execute_change` runs SQL via subprocess/`mysql` CLI (not mysql.connector parameterized queries — ProxySQL compatibility issue). To prevent injection:
- All SQL identifiers (database, table, column names) are backtick-quoted via `_quote_ident()`.
- Column names supplied by API callers are validated against the live schema — `get_column_names()` (a `LIMIT 0` query read off `cursor.description`) — before use. This applies to every column that reaches the SQL in `update_row`, `delete_row` and `insert_row`: never validate a caller's columns against a list the same caller supplied.
- String values use `replace("'", "''")` escaping inside single-quoted SQL literals.

### Credentials and the read-only role

`security.hide_credentials(cfg)` decides; every route that returns ProxySQL data must honour it. Table reads go through `mdb._table_source` (a masking subquery, so search and sort see the mask), the config diff through `mdb._mask_diff_row` (after diffing), and free-form SQL and reports are refused by `app._reads_credentials`. History entries are redacted by `query_history.redact_sql`.

### Debug Mode

The Flask dev server (`python3 app.py`) only enables the Werkzeug debugger when `FLASK_DEBUG=1` is set in the environment. It is off by default.

### Templates

All templates extend `base.html`. Key templates:
- `list_dbs.html` — navbar (DB/table menus, Misc, servers, logout, db/table breadcrumb)
- `show_table_info.html` — main table view with inline editing, SQL form, history dropdown
- `show_adhoc_report.html` — results from SELECT queries and predefined adhoc reports
- `settings.html` — raw YAML editor and structured UI editor for `config.yml`
- `config_diff.html` — shows differences between ProxySQL Disk/Memory/Runtime configs
- `query_history.html` — full query history page per server with DataTables, copy, and clear

Browser code lives in `static/js/`: `table.js` (inline editing, row APIs, `executeProxySQLCommand`), `confirm.js` (`bindModalConfirm`/`confirmAction`, the SQL review dialog; the typed server name is required only for LOAD/SAVE when `PROD_CONFIRM` is set), `editor.js` (CodeMirror + Format SQL), `columns.js` (Columns menu / Reset columns), `workspace.js` (theme), `settings.js`. Third-party assets are vendored in `static/vendor/` by `npm run vendor` (`misc/vendor.mjs`); never link a CDN. A new top-level Python module must be added to the `install` target in `Makefile`.

Browser acceptance checks (Playwright + axe) are in `test/browser.py`; see `test/README.md`.

### Integration Test Stack (`test/`)

The `test/` directory contains a Docker Compose stack and a Python test suite. The suite is organised as:

- `test_proxyweb.py` — thin entrypoint that waits for the stack and discovers every `test_*.py` under `cases/`.
- `testlib.py` — shared fixtures: `ProxyWebSession`, constants, `wait_for_proxyweb`, `ColoredRunner`.
- `cases/test_*.py` — topical test files grouped by surface area (auth, CRUD, SQL API, settings, table display, query history, PgSQL, etc.). Each file can be run standalone from the `test/` directory via `python3 cases/test_<topic>.py` (or set `PYTHONPATH` or use `python3 -m test.cases.test_<topic>` from the repo root).

| Service | Image | Role |
|---|---|---|
| `mysql2` | mysql:8.0 | MySQL writer backend (db: testdb2) |
| `mysql3` | mysql:8.0 | MySQL reader backend (db: testdb2, read-only replica) |
| `mysql-replication-init` | mysql:8.0 (one-shot) | Sets up MySQL replication from mysql2→mysql3 |
| `postgres` | postgres:16 | PostgreSQL publisher backend (db: testdb_pg) |
| `postgres2` | postgres:16 | PostgreSQL subscriber backend (db: testdb_pg2, logical replication) |
| `proxysql2` | proxysql/proxysql:3.0.6 | MySQL ProxySQL — Admin :6032, MySQL :6033; hg1=writer, hg2=reader |
| `proxysql3` | proxysql/proxysql:3.0.6 | PostgreSQL ProxySQL — Admin :6034, PgSQL :6090 |
| `proxysql2-init` / `proxysql3-init` | mysql:8.0 (one-shot) | Register backends, users, and query rules via admin SQL |
| `mock-okta` | built from `test/mock_okta/` | Mock Okta OIDC provider for hermetic SSO tests (identity controlled via `mock_*` query params on `/authorize`) |
| `proxyweb` | built from repo root | App under test on :5000 |
| `proxyweb-env` | built from repo root | Same app and `config.yml`, plus the env-only server `envserver` (`PROXYWEB_SERVERS`); used by `test_env_config.py` via `PROXYWEB_ENV_URL` |
| `test-runner` | built from `test/Dockerfile.runner` (profile: `tests`) | Runs the Python suite on the Compose network; invoked by `run_tests.sh` via `docker compose run --rm` |

Config names the servers `proxysql_mysql` and `proxysql_postgres`.

Test failures are logged to `test/log/last_run.log` with full unittest tracebacks and filtered service logs.

### Docker Environment Variables

The container entrypoint (`misc/entry.sh`) respects:
- `WEBSERVER_PORT` (default: 5000)
- `WEBSERVER_WORKERS` (default: 2)
- `WEBSERVER_THREADS` (default: 2)
- `WEBSERVER_TIMEOUT` (default: 90) — gunicorn worker timeout; must stay above `PROXYWEB_QUERY_SECONDS` and the 60 s dump timeout

The entrypoint also records the bound port in `<PROXYWEB_STATE_DIR or /app/data>/proxyweb.port` (and `/app/data`) for the image `HEALTHCHECK`; never write it under `/tmp`.

## Regression Tests

When a bug is fixed, add an integration test that would have caught it, so it cannot regress silently.

Rules:
- One test (or test class) per bug, named/documented to describe the original problem
- Tests live under `test/cases/test_*.py` and use the `ProxyWebSession` helper from `test/testlib.py`; add each new test to the topical file that best matches its surface area
- The test must **fail** on the un-fixed code and **pass** after the fix
- Add a docstring explaining what bug the test guards against

### Tests added for known bugs

| Bug | Test class / method |
|-----|---------------------|
| `atomic_write` fails with EBUSY/EXDEV on Docker bind-mount → config saves return 500 | `TestSettingsSave` |
| `hide_tables` config change not reflected in nav after save | `TestHideTables` |
| `base.html` bare `session['key']` raises KeyError on fresh session → `/settings/edit/` returns 500, leaving broken config unrecoverable | `TestSettingsEditRecovery` |
| hardcoded `'proxysql'` fallback in `render_list_dbs` and `execute_proxysql_command` crashes when first server is not named `proxysql` | `TestDefaultServerFallback` |
| `dict_to_yaml()` rendered DSN list entries as inline JSON (`{"host": ...}`) instead of block YAML; new server with empty name silently dropped | `TestSettingsUIServer` |
| `digest_text` in `stats_mysql_query_digest` had leading whitespace, used `pre-wrap`, truncated at 60 chars, and showed raw Unicode arrows instead of FA chevrons | `TestDigestTextDisplay` |
| `stats_mysql_query_digest` with large row counts caused OOM; server-side pagination loads only one page at a time via `/api/table_data` | `TestZPagination`, `TestServerSidePagination` |
| readonly user must not modify data, access settings, execute LOAD/SAVE, or run non-SELECT SQL; can browse tables, view config diff, use SQL editor for SELECTs | `TestReadOnlyUser` |
| login page should show default credentials hint when passwords are at defaults; hint disappears after changing passwords | `TestDefaultCredentialsHint` |
| `render_list_dbs` crashes with ValueError when `servers:` is empty; admin should be redirected to settings, readonly gets error page | `TestNoServersRedirect` |
| persistent per-server query history: isolation between servers, dropdown shows last 10, full page shows all, clear per server | `TestQueryHistory` |
| ProxySQL 3.x admin rejects `SET @@session.autocommit` → `db_connect()` crashes on every page load; removed unnecessary autocommit setter | `TestProxySQL3Autocommit` |
| `get_table_metadata` compared `row_count` (str from ProxySQL `COUNT(*)`) against int threshold, raising TypeError and breaking DataTables with empty grid / ajax error | `TestSmallTableClientSideMode` |
| `get_primary_key_columns` only parsed block-form `PRIMARY KEY (...)` → for ProxySQL's SQLite-style inline `col TYPE PRIMARY KEY` (e.g. `mysql_query_rules.rule_id`) the WHERE clause silently fell back to all columns, so edits returned `success=True` but matched zero rows and reverted on refresh | `TestInlinePrimaryKeyUpdate` |
| Same browser-style `pkValues` payload (every column, NULLs as `"None"`) silently no-op'd DELETE on tables with an inline PK — API returned `success=True` but the row reappeared on refresh | `TestInlinePrimaryKeyUpdate.test_delete_persists_with_browser_style_pkvalues` |
| Browser-style UPDATE coverage extended to the other PK declaration styles ProxySQL uses: block-form composite (`mysql_servers`) and inline autoinc (`scheduler`) | `TestCrossPkStyleEditing` |
| `execute_change` used `subprocess.Popen(cmd, shell=True)` with the password on argv and fragile metachar escaping; rewrote as argv-list `subprocess.run(shell=False)` with `MYSQL_PWD` env var, SQL via stdin, and a 30s timeout | `TestShellMetacharPayloadRoundTrip` |
| DataTables `search[value]` flowed into a LIKE clause unescaped → searching for `%` or `_` matched every row; fixed by escaping via `ESCAPE '!'` | `TestWildcardSearchEscape` |
| settings UI checkboxes submit `"on"` but backend only matched `"true"` → checking Read-Only Mode (or TEMPLATES_AUTO_RELOAD / per-server override) silently saved `false`; fixed via `mdb._form_checkbox()` normalization | `TestCheckboxOnValueSaved` |
| read-only SQL gate stripped comments without tracking string literals → `SELECT 'a/*'; DELETE …; SELECT '*/b'` looked like one SELECT and smuggled a mutation past the gate; fixed by `_split_sql_statements` respecting quotes | `TestReadOnlyUser.test_readonly_sql_comment_in_literal_smuggling_blocked` |
| read-only SQL gate accepted any single `WITH …` statement as read-only, but a leading CTE can front a mutation (`WITH x AS (SELECT 1) DELETE FROM t` is valid in SQLite and MySQL); WITH is now conservatively rejected | `TestReadOnlyUser.test_readonly_sql_with_cte_blocked` |
| `format_yaml_value` double-quoted values without escaping `"`/`\` → a value needing quotes that also contained a quote/backslash (e.g. adhoc SQL `SELECT a, "b"`) emitted invalid YAML and the save was rejected | `TestYamlValueEscaping` |
| Copy SQL button rendered on every table view (stats, monitor, …) even though those rows aren't pasteable ProxySQL config; now gated to databases `main`/`disk` via `copySqlEnabled()` and the actions column is skipped entirely elsewhere | `TestCopySqlScopedToConfigDatabases` |
| settings Export YAML always downloaded as hardcoded `config.yml`; route now returns a timestamped `filename` the frontend uses | `TestExportTimestampedFilename` |
| `/<server>/dump/` (Misc → Dump Database): admin-only data-only mysqldump of `main` excluding `runtime_*` tables, timestamped attachment | `TestDumpDatabaseDownload`, `TestDumpDatabaseAccessControl` |
| config diff flagged rows ProxySQL never loads to runtime: a row with `active = 0` is absent from the runtime layer by design, so an in-sync server reported "Changes Detected" | `TestConfigDiffInactiveRows` |
| config diff highlighted `mysql_users.default_schema` as drift because disk/memory store NULL where the runtime layer stores `''` (and `runtime_mysql_users` carries a frontend and a backend row per user) | `TestConfigDiffNullDefaultSchema` |
| `list_dbs.html` (extended by every page) bare-subscripted `session['dblist'][session['server']]` while `render_config_diff`/`adhoc_report`/`render_change` never populated them → 500 on any session that had not rendered `/` first (bookmarked URL, session outliving a restart) | `TestFreshSessionRoutes` |
| `/<server>/` is a single-segment catch-all, so `/settings/`, `/favicon.ico` and any unknown server reached the table view and 500'd instead of 404; `/settings/<unknown-action>/` returned 200 with an empty editor | `TestUnknownServerIsNotFound` |
| `update_row` validated caller column names against the caller's *own* `columnNames` list (whitelisting nothing) and `delete_row` validated none at all, contrary to the documented live-schema whitelist; all three row APIs now use `mdb.get_column_names()` | `TestColumnWhitelist` |
| write failures were detected with `"ERROR" in <execute_change output>`, but "mysql CLI exited with status N" and bare connector errors contain no "ERROR" → failed writes reported "Success" and were appended to query history | `TestFailedWriteIsNotSuccess` |
| optional config keys crashed their readers: `global.hide_tables` (omitted when empty) raised KeyError on the nav path, and an adhoc report item saved with an empty Info box raised KeyError on `/<server>/adhoc/` | `TestOptionalConfigSections` |
| `api_get_schema` used `session.get('server', 'default')` — last instance of the hardcoded-fallback bug class — so it failed on a session that had not navigated first | `TestSchemaApiWithoutSessionServer` |
| config diff identity-column map was duplicated in `mdb._DIFF_IDENTITY_COLUMNS` and a hand-copied JS constant in `config_diff.html`, and the two had drifted; the backend now serves the map with the diff (`identity_columns`), and the template's hardcoded `'proxysql'` server fallback is gone | `TestConfigDiffIdentityColumnsServed` |
| config diff kept only `runtime_mysql_users` rows with `frontend=1`, so an in-sync backend-only user (`frontend=0`) was reported as memory-only drift | `TestConfigDiffBackendOnlyUser` |
| `show_table_info.html` serialised misc items with `subitem['info']\|tojson`; a missing `info` key is Jinja `Undefined`, which `tojson` cannot serialise → every table view 500'd | `TestOptionalConfigSections.test_table_view_renders_without_info_field` |
| priming the navbar session made `render_config_diff` connect to list tables, so an unreachable server 500'd the config diff page instead of letting its diff request report the error; `_prime_session` now falls back to an empty nav | `TestUnreachableServerConfigDiff` |
| `PROXYWEB_SERVER_<NAME>_*` only overrode servers already in `config.yml` (shipped with `servers: {}`), so env-only deployments couldn't define a server; added `PROXYWEB_SERVERS` | `TestEnvDefinedServer` |
| settings editor/Export/Okta-secret save read the env-overridden config → a UI save or export+import wrote `PROXYWEB_*` secrets into `config.yml` | `TestEnvServerNotPersisted` |
| config diff dropped `mysql_users` `frontend`/`backend` from every comparison (to match runtime's split per-role rows), so a memory-only flag change was reported as in sync; split rows are now merged with the flags OR-ed (`mdb._merge_user_rows`) and the flags compared — for memory vs runtime only; disk vs memory compares the original rows, since folding can make distinct rows (PK `(username, backend)`) look identical | `TestConfigDiffUserFlagChange` |
| `update_row`/`delete_row` turned a PK column missing from `pkValues` into `col IS NULL` → zero rows matched on a NOT NULL key but the API reported success (e.g. `mysql_users` deleted by `username` only, PK is `(username, backend)`); now rejected | `TestPartialPrimaryKeyRejected` |
| `update_config_skip_variables` saved the env-overridden config back to disk → env-only servers and `PROXYWEB_*` secrets written into `config.yml` | `TestEnvServerNotPersisted.test_skip_variables_save_keeps_env_server_out_of_file` |
| `/api/execute_proxysql_command` and `/api/get_schema` used `session['server']` (last server visited in any tab) → LOAD/SAVE could hit another tab's server; the page now sends `server` | `TestPageScopedServerApis` |
| `append_query_history` did an unlocked read-modify-write via a shared `.tmp` path → concurrent submissions lost entries or 500'd | `TestQueryHistoryConcurrentAppend` |
| Cancel button carried the row's values unescaped in a single-quoted `data-original-values` attribute → a cell containing `'` broke Cancel | `TestCancelEditApostrophe` |
| `render_change` didn't catch `execute_adhoc_query` errors → a SELECT typo gave the generic 500 page | `TestSelectSyntaxErrorShownInline` |
| raw settings save let the validation error reach the 500 handler → the user's edits were lost | `TestRawSettingsInvalidYamlKeepsEdits` |
| `/settings/import/` returned the redacted generic error for validation failures → the user couldn't see why an import was rejected | `TestImportShowsValidationError` |
| `execute_adhoc_report` raised on the first failing report → one bad query 500'd the whole adhoc page | `TestOptionalConfigSections.test_adhoc_report_partial_failure_renders_others` |
| row APIs passed an unknown server to `get_read_only()` → opaque "Internal error" instead of 400 | `TestRowApiUnknownServer` |
| loading a multi-statement quick query did `sql.replace(/;/g, ';\n')` → leading space on every line after the first; per-module LOAD/SAVE menus: a MySQL-only server (rows only in `mysql_servers`) gets no PgSQL menus and vice versa | `TestQuickQueryLoadSaveMenus` |
| CSRF check `hmac.compare_digest(str, str)` raises TypeError on non-ASCII → a token like `tokén` gave 500 instead of 403; now compares bytes | `TestCsrfProtection.test_non_ascii_token_is_403_not_500` |
| SQL changes piped to the mysql CLI ran client commands: `\! <cmd>` executed a shell command on the ProxyWeb host and reported success; now `--binary-mode` | `TestMysqlClientCommandsDisabled` |
| two workers kept separate login-attempt counters / a damaged state file must not block login; limiter now uses one flock-guarded JSON file | `TestFlaskRouteGuards.test_login_limiter_is_shared_and_prunes_expired_entries`, `test_corrupt_login_attempt_file_does_not_block_login` (unit) |
| YAML parses the shipped all-digit `SECRET_KEY` placeholder as int, which Flask rejects | `TestFlaskRouteGuards.test_signing_key_is_str_and_never_empty` (unit) |
| raw YAML save wrote the browser's CRLF line endings into `config.yml` (textarea submissions are always CRLF) | `TestFlaskRouteGuards.test_raw_save_writes_lf_line_endings` (unit, checks the file bytes) |
| `-vvv` echoes the statement before its status, so a value containing "Query OK, 0 rows affected" turned a successful row write into a 409 | `TestExecuteChangeCliOptions.test_stale_row_ignores_status_text_echoed_from_the_sql` (unit) |
| the `INTO OUTFILE/DUMPFILE` read-only check matched inside literals and comments (`SELECT 'into outfile'` refused) | `TestFlaskRouteGuards.test_select_into_outfile_is_not_read_only` (unit) |
| numeric-looking strings (`0123`, `2024-01-05`) were written unquoted, so a password silently changed on the next Settings save; `format_yaml_value` now quotes anything YAML would not read back as the same text (also keys) | `TestFormatYamlValue.test_numeric_and_date_looking_strings_stay_strings` (unit), `TestNumericPasswordSavedAsText` |
| an empty `servers:`/server/`dsn:` block (None) crashed `config_store.masked`/`preserve_secrets` and Test Connection | `TestFlaskRouteGuards.test_empty_servers_block_does_not_crash_the_settings_editor` (unit) |
| config diff never listed `proxysql_servers` (`_list_config_tables` lacked the `proxysql_` prefix) | `TestConfigDiffProxysqlServers`, `TestConfigDiffHelpers.test_proxysql_cluster_nodes_table_is_diffed` (unit) |
| every POST /login counted toward the limit (successes, blocked requests rewrote the file, disabled local login); now only rejected passwords count and a blocked request writes nothing | `TestFlaskRouteGuards.test_blocked_login_attempts_cost_no_disk_write`, `test_successful_logins_do_not_use_up_the_limit`, `test_posts_with_local_login_disabled_are_not_counted` (unit) |
| server names were unvalidated (`settings` shadowed a route; quotes/line breaks reached headers, history file names, YAML) | `TestServerNameValidation` (integration + unit) |
| gunicorn's default 30 s timeout equalled the query timeout and was below the 60 s dump | `TestEntrypoint.test_gunicorn_timeout_exceeds_the_longest_request` (unit) |
| `showNotification(..., 'warning')` rendered as a red error | `test/browser.py` (warning toast colour + axe, both themes) |
| import / skip-variables sent the text `null`/`undefined` as the config revision → false 409 | `test/browser.py` (request headers/body) |
| query history ignored `PROXYWEB_STATE_DIR` and was created with default permissions | `TestHistoryFollowsStateDir` (unit) |
| the healthcheck port lived in a fixed `/tmp` file (symlink follow; an empty file broke the probe) | `TestEntrypoint.test_port_file_never_follows_a_planted_symlink`, `test_healthcheck_reads_the_recorded_port_and_survives_an_empty_file` (unit) |
| layout/contrast problems only a person would notice (navbar overflow at laptop widths, unreadable dark headers, stale breadcrumb, off-centre login, floating version label) | `test/browser.py` page tour |
| read-only users could read ProxySQL credentials through table views, search, SELECTs, reports and the config diff | `TestReadOnlyCredentialsHidden`, `TestFlaskRouteGuards.test_credential_queries_are_recognised` (unit) |
| query history stored passwords in plain text and showed them to read-only users | `TestHistoryRedaction` (unit) |
| `[']` (a SQLite bracket identifier) opened a string literal in the read-only gate and hid a second statement | `TestFlaskRouteGuards.test_bracket_identifiers_in_read_only_gate` (unit) |
| the mysql CLI ignored the DSN's TLS options and inherited `PROXYWEB_*` secrets; a structured settings save dropped the TLS options | `TestCliConnectionSafety` (unit) |
| the session cookie lacked Secure behind a trusted TLS proxy | `TestFlaskRouteGuards.test_session_cookie_is_secure_on_https` (unit) |
| a page of a large table took 3–4 queries, each rebuilding ProxySQL's `stats_*` table | `TestQueriesPerTablePage` (unit) |
| the config diff sent every row of in-sync tables and read layers without a limit | `TestConfigDiffPayload` (unit) |
| query history was parsed on every page and its file size was unbounded | `TestHistoryBoundsAndCache` (unit) |
| static files were revalidated on every page and never compressed; `make install` could miss a module | `TestStaticFiles` (unit) |
