# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and the project loosely follows [Semantic Versioning](https://semver.org/).
Tagged releases live at <https://github.com/miklos-szel/proxyweb/releases>.

## [Unreleased]

### Security
- Read-only users no longer see ProxySQL credentials. Password columns and
  credential variables (`admin-admin_credentials`, `mysql-monitor_password`, …)
  are masked in table views, search, sorting and the config diff, and their
  SELECTs and reports are refused when they use a users table,
  `global_variables`, an `@@` variable or `SELECT CONFIG`. On by default; turn
  it off with `global.readonly_hide_credentials: false`.
- Query history stores `<redacted>` instead of the literals of statements that
  set a password or credential. Entries recorded by older versions stay as they
  are and are hidden from read-only users; clear the history to remove them.
- SQL changes and dumps apply the DSN's `ssl_*`/`tls_versions` options, as reads
  already did, and fail if the mysql client cannot apply one. MariaDB's client
  checks the host name as well when only `ssl_verify_cert` is set. The
  structured settings editor no longer drops these options on save.
- The mysql client programs no longer inherit ProxyWeb's environment (signing
  key, passwords, Okta secret).
- Okta sign-in uses PKCE (S256).
- The session cookie is Secure on HTTPS requests (behind a proxy with
  `PROXYWEB_TRUST_PROXY=1`); `PROXYWEB_SECURE_COOKIE=0` or `1` overrides it.
- The read-only SQL check understands SQLite's `[name]` identifiers.

### Performance
- A page of a large table and its row counts are read with one query instead of
  three or four, and a small table with one instead of two. ProxySQL rebuilds
  `stats_*` tables for every query that names them.
- The config diff sends rows only for tables that differ, and reports a table as
  too large when a layer has more than `PROXYWEB_DIFF_ROWS` (50000) rows.
- Query history files are limited to 1 MB as well as 1000 entries, and parsed
  only when they change.
- Scripts, styles and images have versioned URLs that browsers may cache for a
  year; scripts and styles are sent gzip-compressed. Pages are not compressed,
  as they carry the CSRF token.

## [2.7.0] — 2026-12-15

### Security
- Login is CSRF-protected and logout is POST-only. Rejected password attempts
  are limited per client IP (`PROXYWEB_LOGIN_ATTEMPTS` per
  `PROXYWEB_LOGIN_WINDOW`, HTTP 429), counted in a locked JSON file shared by
  all workers. Successful sign-ins do not count (users behind one shared
  address cannot lock each other out), and a blocked request costs no disk
  write.
- Sessions expire after 30 minutes idle and 8 hours in total, and end when any
  `auth` setting changes. New `PROXYWEB_SECRET_KEY` override; cookies are
  HttpOnly/SameSite=Lax (`PROXYWEB_SECURE_COOKIE=1` adds Secure).
- Security headers, a report-only Content Security Policy
  (`PROXYWEB_ENFORCE_CSP=1` to enforce), `no-store` on pages, a request size
  limit and one audit log line per change (who, what, server, result).
- SQL changes run the mysql client with `--binary-mode`, so client commands
  such as `\!` (shell) in submitted SQL are no longer executed on the host.
- The structured settings editor no longer receives stored passwords, the
  signing key or DSN passwords; a blank field keeps the stored value.
- Row writes are refused server-side outside the `main` database; LOAD/SAVE
  menus are hidden on read-only servers; reports must be a single SELECT;
  `SELECT … INTO OUTFILE/DUMPFILE` is not treated as read-only.
- Query timeouts and limits for result rows, dumps and exports
  (`PROXYWEB_QUERY_SECONDS`, `PROXYWEB_RESULT_ROWS`, `PROXYWEB_EXPORT_BYTES`).
- CSV export neutralises spreadsheet formulas (`=`, `+`, `-`, `@`) except
  plain numbers.
- Browser libraries and the Inter font are bundled under `static/vendor`
  instead of loaded from CDNs.
- The container never serves with the shipped placeholder signing key: if it
  cannot be replaced in `config.yml` (read-only or single-file mount), a random
  key is used for that run.
- Okta sign-in stamps the session with the same configuration it mapped the
  role from, so a settings change during the token exchange invalidates it.
- Fixed stored XSS in large (server-side paged) tables: cell values were
  inserted as HTML, and `digest_text`'s own escaping was overridden.
- Inline handlers in the config diff and Quick Queries passed values HTML-
  escaped inside JS strings, which the browser decodes first: a quote in a
  table, variable or `misc` category name could run script. Values are now
  JSON-encoded, and `misc` category names must be identifiers.
- SQL statement splitting follows SQLite (ProxySQL admin) quoting, where a
  backslash does not escape a quote: `SELECT '\'; DELETE …` no longer
  passes the read-only gate, and LOAD/SAVE after such a literal is detected.
- OIDC discovery, token and userinfo requests no longer follow redirects.
- Gunicorn refuses the shipped placeholder signing key (also when quoted in
  YAML); the dev server, or `PROXYWEB_ALLOW_INSECURE_SECRET=1`, uses a
  random per-process key instead.
- Server names are checked when the configuration is saved: up to 64 letters,
  digits, `_`, `-` and `.` (not leading, not `..`), and not `login`, `logout`,
  `settings`, `api`, `static` or `favicon.ico`, which are ProxyWeb's own URLs.
  Quotes, slashes and line breaks in a name reached download headers, history
  file names and the YAML. A server already saved under another name keeps
  working, but must be renamed before the next save.
- The container records the port it listens on (for its healthcheck) in the
  private state directory instead of a fixed file in the shared `/tmp`, written
  by rename so a planted symlink is never followed, and an empty file falls
  back to `WEBSERVER_PORT`.

### Added
- Per-server `environment` (production, staging, test, development; default:
  a name containing "prod" is production), editable in Settings.
- `global.prod_confirm_load_save` (default on): on production servers LOAD/SAVE
  runs only after the server name is typed in the confirmation dialog.
- SQL editor: syntax highlighting, **Format SQL**, execution time and row count,
  and a review dialog with the formatted SQL before any non-SELECT runs.
- Table view: **Columns** menu to hide columns (remembered per table) with
  **Reset columns**, drag-to-resize headers and a viewer for long cell values.
- Dark theme (System/Light/Dark, per device) under Settings.
- Config diff: "Changed rows only" toggle, linked horizontal scrolling and a
  Change column.
- Settings keep the last ten dated snapshots in `config/backups/`;
  *Restore a backup* previews one in the raw editor. Saves ask for
  confirmation.
- A settings save or row edit/delete made against stale data is rejected with
  HTTP 409 instead of overwriting another user's change.
- The delete dialog names the row; destructive dialogs focus Cancel and Enter
  no longer confirms them; leaving a page with an unsaved row edit warns.
- GitHub Actions CI: unit and integration tests, Docker build, dependency
  audits and Playwright/axe browser checks.

### Changed
- The Docker image runs as UID 10001 on `python:3.14-slim` with Debian's
  multi-arch MySQL-compatible client. Mounted `config/` and `data/`
  directories must be writable by that UID. The entrypoint parses `.env`
  instead of sourcing it.
- The systemd unit runs with `ProtectSystem=strict` and related hardening.
- Gunicorn's worker timeout is 90 seconds (`WEBSERVER_TIMEOUT`, with a 30 second
  graceful timeout) instead of its default 30, which equalled the query
  timeout and was below the 60 second dump timeout, so a slow request got the
  whole worker killed. In the container its heartbeat files live in `/dev/shm`.
- Query history is kept under `PROXYWEB_STATE_DIR` (`<state>/history`, created
  private), like the login attempt file. The default is unchanged
  (`data/history`); if you set `PROXYWEB_STATE_DIR`, move `data/history` there
  to keep the existing history.
- Dependencies updated (Flask 3.1.3, PyYAML 6.0.5, mysql-connector-python
  9.7.0, gunicorn 26.2.0, requests 2.34.2).

### Fixed
- Editing one column of a row no longer turns another column's stored empty
  string into NULL.
- A numeric-looking password (`0123`, `1.00`, `2024-01-05`) saved from
  Settings was written unquoted, so YAML read it back as a number or date
  (`0123` became `83`) and the admin or DSN password silently changed. Any
  text YAML would not read back as the same text is now quoted, also as a
  key (a server named `123`).
- A `servers:` (or server, or `dsn:`) block left empty in `config.yml` crashed
  the settings editor and Test Connection, the place to repair it.
- Config diff compares `proxysql_servers` (ProxySQL Cluster nodes), which it
  never listed.
- Warning notices (such as "Could not format this statement") appeared as red
  errors; they are amber now, readable in both themes.
- Importing a configuration, or saving skip variables, before a revision was
  loaded sent the text `null`/`undefined` and failed with a false "changed by
  someone else" 409.
- `make proxyweb-run-mappedconf` mounted the config at the wrong path.
- Saving from the raw YAML editor stored the browser's CRLF line endings in
  `config.yml`; it is now written with LF.
- The default-credentials hint on the login page has readable contrast.
- The navbar overflowed between 1200 and about 1470 pixels wide, clipping the
  db/table breadcrumb. It now stays on one line; the breadcrumb truncates
  with the full path in its tooltip, and hides below 1320 pixels.
- In the dark theme, table headers on the query history, report and config
  diff pages stayed light, leaving their column names unreadable.
- The navbar breadcrumb showed the last table visited, possibly on another
  server, on pages that are not table views; it now appears on table views
  only.
- After a SELECT, a one-line summary (rows returned, time) replaces the
  repeated query, and longer results are scrolled into view.
- The version label sits at the bottom of each page instead of floating over
  the content.
- Dark theme: report headers, help and error blocks and SQL editor line
  numbers are readable. Outline button colours and report tables meet
  contrast and keyboard requirements.
- The typed-name guard for LOAD/SAVE on production also applies when a
  comment precedes the command; the review dialog keeps `;` inside quoted
  values intact.
- Custom Quick Queries categories (`misc.<name>`) are listed again.
- Settings: edits typed while a backup preview or the post-save reload is
  loading are kept; Test Connection finds the stored password of a renamed
  server; the page's revision always matches the text it shows.
- Settings: adding or removing servers, DSNs, hide-table, skip-variable and
  misc entries counts as an edit, and edits made while a save is pending stay
  (the form stays unsaved). A reload that is skipped because of newer edits
  no longer hands the form the reloaded revision, so a later save cannot pair
  it with settings that lack that revision.
- The entrypoint and `make install` also recognise the placeholder `SECRET_KEY`
  when a comment follows it (`SECRET_KEY: 1234…  # change me`); before, the
  container refused to start instead of using the random-key fallback.
- Export CSV asks to finish a row edit first, which showed hidden columns.
- `SELECT 'into outfile'` and similar literals no longer count as a write;
  a row write is no longer reported as a conflict when its values contain
  mysql's status text.
- Server-side table page sizes respect `PROXYWEB_RESULT_ROWS`; the Docker
  healthcheck uses a `WEBSERVER_PORT` set in a mounted `.env`.
- Config diff: the Disk/Memory/Runtime columns stay pinned when scrolling
  sideways (the Change column now follows them).
- Quick Queries submenus work from the keyboard (arrows, Escape) with
  `aria-expanded` kept in sync, and stay inside the menu on phones; dark
  theme submenus, the Skip Variables modal, alerts and `NULL` pills are
  readable.
- Editing a row puts focus in the row (Enter/Escape work at once) and returns
  it to the Edit button afterwards.
- Editor scripts load deferred instead of blocking the first paint; tooltips
  of replaced table pages are disposed; the column chooser refreshes once
  per frame instead of per DOM change.

## [2.6.0] — 2026-12-07

### Added
- Quick Queries has LOAD/SAVE menus per module, following the ProxySQL
  admin-commands docs: MySQL Servers & Hostgroups, Users, Query Rules and
  Variables (and the PostgreSQL equivalents), each with TO RUNTIME, TO DISK,
  FROM DISK, TO MEMORY, FROM MEMORY and FROM CONFIG, plus an "All MySQL" /
  "All PostgreSQL" menu. A server with only MySQL backends (rows in
  `mysql_servers`) gets no PostgreSQL menus and vice versa; with both,
  everything is offered.
- The test config ships example `update_config` quick queries.
- **Schema-aware inline editing & `NULL` display:** Inline row editors now
  render `<select>` dropdowns for columns with SQL `CHECK` constraints
  (e.g., `mysql_servers.status`, boolean `0`/`1` flags), and `NULL` values
  render as styled `NULL` pills instead of raw Python `"None"`.
- **SQL editor & table browser usability:** Preserves the last submitted SQL
  in the editor, supports `Ctrl+Enter` / `Cmd+Enter` execution, auto-expands
  on errors/messages or `?sql=` links, keeps the editor available (SELECT-only)
  for admins on read-only servers, and adds a client-side **Export CSV** button.
- **Settings UI improvements:** Added a **Test Connection** button per server
  card (`POST /settings/test_connection/`), editable **Config Diff Skip
  Variables** under Global Settings, password visibility toggles, and
  Escape/backdrop dismissal for the Import modal.
- **Config diff & navigation usability:** Added full PostgreSQL (`pgsql_*`),
  hostgroup, and `restapi_routes` module mappings, one-click inline **Skip
  Variable** buttons, a **Copy SQL** button in the command confirmation modal,
  an "All configuration layers are in sync" state, optional navbar dropdown table
  filters (`global.filter_tables`, off by default), `global.prod_warning`
  enabled by default, a Read-Only indicator, logged-in user label, and route
  preservation when switching servers.
- **Query history enhancements:** Clicking a SQL cell expands/collapses full
  query text, an **Open in SQL Editor** button loads the query directly into
  the editor, and Okta SSO queries now record the user's SSO identity.
- **Local unit test suite (`test/unit/`):** Added fast pure-Python unit tests
  for `mdb.py`, `oidc.py`, `app.py` helpers, and query-history I/O, wired to
  `make test-unit` and executed inside `test/run_tests.sh`.

### Performance
- **Trimmed Flask session cookie:** Moved bulky per-server table listings
  (`dblist`), `misc` shortcuts, `history`, and `servers` out of the 4 KB
  signed cookie into a per-request context processor backed by a short-TTL
  server-side cache, preventing cookie-overflow logouts and CSRF failures.
- **Per-request ProxySQL connection reuse & config memoization:** `db_connect()`
  now reuses open handles on `g.db` within a request (eliminating repeated TCP
  handshakes and ProxySQL 3.x autocommit retries), and request-scoped config
  caching avoids repeated `os.stat()` + `deepcopy()` calls.
- Added `searchDelay: 350` to server-side DataTables, eliminated per-cell
  `mouseover` DOM scans, and replaced DOM-allocating `escapeHtml()` in
  `config_diff.html`.

### Fixed
- Multi-statement quick queries load into the SQL editor one statement per
  line, without the leading space on every line after the first; a `;`
  inside a string literal no longer splits the line.
- The Quick Queries dropdown was clipped by the SQL editor card, its floating
  submenus failed to close when the main dropdown closed, and submenus could
  overflow off-screen.
- An unreadable or malformed query-history file was treated as empty when
  appending, so the next query overwrote the whole history. Appends now
  leave the file alone and log the error; a missing file still starts a
  new history.
- A `servers:` key with no entries (hand-edited config) crashed login with a
  TypeError instead of redirecting the admin to settings.
- When the query history can't be updated, the table page now says so
  instead of silently no longer recording.
- Clearing the query history while another query was being recorded could
  bring the old history back; both now take the same lock.
- A failing Quick Queries backend probe no longer empties the navigation.
- Non-ASCII characters in CSRF tokens, login credentials, or OIDC `state`
  parameters returned 500 instead of 403/invalid credentials/state error.
- An invalid `PROXYWEB_SERVER_<NAME>_PORT` is logged once, not on every
  config read.
- A raw-YAML draft restored after a rejected save is marked unsaved, so
  leaving the page warns before discarding it.
- Navbar Misc menu's "Load Runtime to Memory" sent invalid `LOAD ... TO MEMORY`
  syntax (fixed to `SAVE ... TO MEMORY`) and hardcoded `MYSQL` commands even
  on PostgreSQL-only servers.
- Saving from the structured Settings UI silently wiped
  `global.config_diff_skip_variable`, dropped `hide_tables` patterns on
  delete+add index collision, failed on multiline SQL/info values or YAML
  reserved words in `format_yaml_value()`, and ignored structural removals in
  dirty tracking.
- Mixed-page DataTables redraws (e.g. searching/sorting `global_variables`)
  could omit the actions cell and shift columns left by one; `saveRow()` now
  updates `row.dataset.rowData` so consecutive edits/deletes on edited PKs
  work; `deleteRow()` removes rows through DataTables so they don't reappear;
  `addNewRow()`/`saveNewRow()` now apply column-0 defaults and real NOT NULL
  validation.
- Ad-hoc `SELECT` results rendered in `show_table_info.html` no longer attach
  table Edit/Delete/Copy controls for the underlying table.
- Config Diff hid mutating controls for read-only users/servers, replaced the
  blind 3-second refresh timer with a post-execution callback, fixed split
  `mysql_users` row collisions, raised the Skip Variables modal above the
  fixed navbar, isolated Cancel drafts, and fixed sticky table borders.
- Flashed messages (`login_required`, dump errors, empty-servers warning) are
  now rendered in templates instead of being dropped or trapped in cookies;
  `GET /login` no longer clears active sessions/flash messages.
- Fixed `GET /settings/save/` returning 400 instead of 405, optional missing
  `global.read_only` crashing `get_read_only()`, negative SQL `DEFAULT`
  parsing (`DEFAULT -1`), broken `fa-rows` icon, mobile `.btn { width: 100% }`
  stretching table icon buttons, and `misc/entry.sh` missing `exec` on
  `gunicorn`.
- Fixed `test/run_tests.sh` exiting `0` even when tests failed, and
  strengthened weak/tautological integration tests.
- Fixed bare-metal systemd installation (`Makefile` + `misc/proxyweb.service`):
  now installs `default-mysql-client` (required for writes & backups), creates
  and `chown`s `data/history` for query history, handles missing `mysql` /
  `mysqldump` binaries gracefully, makes `sudo make install` idempotent without
  clobbering existing `config.yml`, runs `systemctl daemon-reload` on
  `uninstall`, uses `Restart=on-failure`, and supports `/usr/local/proxyweb/.env`
  overrides (`WEBSERVER_PORT`, `WEBSERVER_WORKERS`, `WEBSERVER_THREADS`,
  `PROXYWEB_*`).

### Security
- Debug logging of row edits and other writes records the server and the
  operation keyword only, not the SQL (which can contain passwords).
- `/api/execute_proxysql_command` now returns HTTP 403 (matching other write
  endpoints) when invoked by a read-only user or against a read-only server.

## [2.5.0] — 2026-11-12

### Security
- Credentials no longer reach the debug log: the startup dump of the whole
  config (admin/readonly passwords, DSN passwords, `SECRET_KEY`, Okta client
  secret) is gone, and the per-connection DSN log is redacted.
- Saving the config-diff "skip variables" list read the env-overridden
  config, so env-only servers and `PROXYWEB_*` secrets were written into
  `config.yml`. It now reads the file as written and validates the payload.
- The CSRF token is compared in constant time.

### Fixed
- LOAD/SAVE commands and the inline-edit schema lookup now act on the page's
  own server. They used the server last visited in any tab, so with two tabs
  open a LOAD/SAVE could run against the wrong ProxySQL.
- Cancelling an inline row edit failed (and left the row stuck in edit mode)
  when a cell contained an apostrophe, e.g. a comment `it's prod`.
- Concurrent SQL submissions could lose query-history entries or 500 on a
  shared temp file. History writes are now locked, use unique temp files,
  and keep the newest 1000 entries.
- A SELECT with an error in the SQL editor shows the database's message
  inline instead of the generic error page.
- Saving invalid YAML in the raw settings editor keeps your edits and shows
  the validation error instead of a 500 page that discarded them.
- Import reports why a config was rejected (e.g. a missing required section)
  instead of "Internal error".
- One failing adhoc report no longer breaks the whole adhoc page; it shows its
  own error and the other reports still render.
- Row APIs reject an unknown server with a clear 400.
- Writes no longer open an unused admin connection before shelling out to the
  `mysql` client.
- An empty `servers:` key or a non-numeric `PROXYWEB_SERVER_<NAME>_PORT` no
  longer surfaces as "Error opening or parsing the file".

## [2.4.0] — 2026-09-23

### Added
- **Env-defined servers**: `PROXYWEB_SERVERS=name1,name2` defines servers
  entirely from the environment. Each listed name that `config.yml` doesn't
  define starts from ProxySQL's default admin DSN and is filled in by the
  existing `PROXYWEB_SERVER_<NAME>_*` variables. Useful for Kubernetes sidecars
  configured through a mounted `.env`. These servers live only in memory and
  are listed in a note on the settings page.
- **Okta SSO (OIDC)**: optional "Sign in with Okta" login via the OIDC
  Authorization Code flow (`auth.okta` config section, `/login/okta` +
  `/login/okta/callback` routes). Roles are mapped from Okta group
  membership: `admin_group` / `readonly_group` each accept one or more
  groups (comma-separated or YAML list) and membership in any of them
  grants the role; users matching none are denied. Includes
  `PROXYWEB_OKTA_*` environment overrides for supplying
  the client secret via `.env`, an optional `disable_local_login` flag
  (ignored while Okta is disabled, so admins can't lock themselves out),
  structured settings-UI fields, a mock Okta IdP service in the test stack,
  and a hermetic integration suite (`test/cases/test_okta.py`). See the
  README's "Okta SSO (OIDC)" section for the Okta-side setup guide.
  Hardening: OIDC endpoints must use HTTPS (opt out for local/dev only via
  `PROXYWEB_OKTA_ALLOW_HTTP=1`), the discovery document's `issuer` must match
  the configured issuer, the userinfo `sub` must match the ID token `sub`
  (OIDC Core 5.3.2), and the client secret is never sent to the browser by the
  settings UI (left blank preserves the stored value).

### Fixed
- Every page that renders the navbar now primes its session state itself, so
  bookmarked URLs and sessions that outlived a restart no longer 500. Unknown
  servers and paths (`/favicon.ico`, `/settings/<unknown>/`) return 404. An
  unreachable server leaves the nav empty instead of failing the page.
- Row APIs (`update_row`, `delete_row`, `insert_row`) validate every column
  against the live table schema. A primary key column missing from
  `pkValues` is rejected instead of silently matching zero rows.
- Failed writes from the SQL editor were sometimes reported as "Success" and
  added to query history; failure is now detected from any error output.
- Config diff no longer reports inactive rows (`active = 0`), `NULL` vs `''`
  `default_schema`, or backend-only `mysql_users` rows as drift. It uses one
  admin connection per diff, and flags layers it could not read (the sync
  card shows "Unknown" when no table could be read). A changed `mysql_users`
  `frontend`/`backend` flag is now reported: runtime's split per-role rows are
  merged into one row per user instead of the flags being ignored.
- Optional config keys (`global.hide_tables`, adhoc report `info`) no longer
  crash the pages that read them.
- The parsed config is cached per file and invalidated on change, instead of
  being re-read on every connection.
- OIDC: the `redirect_uri` follows the HTTPS rule. Behind a TLS-terminating
  proxy, set `PROXYWEB_TRUST_PROXY=1`. Malformed ID tokens are rejected
  cleanly.
- The structured settings editor, Export and the Okta secret-preserving UI
  save read the env-overridden config, so saving from the UI (or exporting
  and re-importing) wrote `PROXYWEB_*` passwords into `config.yml`. They now
  read the file as written.

## [2.2.1] — 2026-07-07

### Security
- The read-only SQL gate no longer classifies `WITH …` statements as
  read-only: a leading CTE can front a mutation
  (`WITH x AS (SELECT 1) DELETE FROM t` is valid in both SQLite and MySQL),
  so WITH-prefixed input is conservatively rejected for read-only users and
  read-only servers until a trailing-verb parser exists.
- The ad-hoc SQL form (`/<server>/<db>/<table>/sql/`) now blocks non-SELECT
  statements on **read-only servers**, not just for the read-only *role*.
  Previously the editor was only hidden in the UI, so an admin could POST a
  write directly to a `read_only: true` server.
- Inline row editing escapes cell values through `escapeHtmlAttr()` before
  injecting them into `<input>`/`<textarea>` markup, and `showNotification`
  builds DOM nodes with `textContent` instead of `innerHTML` — closes a
  stored-DOM-XSS path where a value containing HTML executed on Edit.
- `get_table_schema` and `get_primary_key_columns` backtick-quote the
  `SHOW CREATE TABLE` target via `_quote_ident()`.
- The SELECT/non-SELECT classifier strips SQL comments and requires a single
  `SELECT`/`WITH` statement, rejecting `SELECT 1; DELETE …` multi-statement
  smuggling (and no longer requiring a `FROM`). Statement splitting now tracks
  string literals, so a comment delimiter inside a quoted string
  (`SELECT 'a/*'; DELETE …; SELECT '*/b'`) can no longer swallow the `;`
  separators and disguise a mutation as one SELECT — the read-only gate sees
  the same statement boundaries the database does.
- JSON API handlers return a redacted error to the client on unexpected
  exceptions instead of echoing `str(e)`; full detail still goes to the log.
- The config-diff skip-variables modal escapes quotes when interpolating a
  variable name into the remove button's `aria-label` (new `escapeAttr()`
  helper) — `escapeHtml()` alone allowed attribute injection via `"` in a
  skip-variable name.
- `_query_config_layer` no longer sends raw exception text (which can embed
  connector/DSN details) to the browser via the config-diff API; it logs the
  real error and returns a generic `layer query failed` marker.
- `/api/*` mutation debug logs redact credential-like values (`password`,
  `passwd`, `token`, `secret`, `auth`) in row payloads and PK values, so
  editing rows in tables like `mysql_users` no longer writes passwords to
  the log.

### Fixed
- The Quick Queries dropdown no longer sporadically grows a horizontal
  scrollbar: `.dropdown-menu` used `overflow-x: visible`, which CSS computes
  as `auto` when `overflow-y` is non-visible, so the 2px `translateX`
  item-hover effect spawned a scrollbar. Now `overflow-x: hidden`; submenus
  are unaffected because they are repositioned onto `<body>`.
- Settings UI checkboxes (global read-only, per-server read-only override,
  `TEMPLATES_AUTO_RELOAD`) are parsed with a shared normaliser accepting the
  browser-submitted `on` (plus `true`/`1`/`yes`); previously only the literal
  string `true` counted, so checking **Read-Only Mode** silently saved
  `read_only: false`. `TEMPLATES_AUTO_RELOAD` is stored as a real boolean.
- Settings-page fetch errors now surface the server's JSON validation message
  (e.g. why a save was rejected) instead of a bare `HTTP 400`.
- `format_yaml_value` escapes embedded `"` and `\` when it double-quotes a
  value, so a config value that both requires quoting and contains a quote or
  backslash (e.g. an adhoc-report SQL `SELECT a, "b"`) produces valid YAML
  instead of being rejected by validation on save.

### Changed
- The per-row **Copy SQL** button is now limited to the tables it was designed
  for — the Disk / Memory / Runtime config tables (databases `disk` and
  `main`). Stats, monitor and stats_history views no longer render the button
  or an empty actions column, since their rows aren't pasteable ProxySQL
  config.
- **Export YAML** on the settings page downloads as a timestamped
  `config-<yyyymmdd-hhmmss>.yml` (filename provided by the server) instead of
  always `config.yml`.
- `_backup_and_write_config` validates the new YAML before touching anything
  and writes the `.bak` backup via `_atomic_write` too — this also closes a
  gap where the skip-variables endpoint wrote the config without validation.
- Failed inline row saves now revert the edited cells in place instead of
  silently reloading the whole page after a delay.
- `format_yaml_value` no longer wraps values containing a hyphen in quotes
  (ordinary hostnames like `my-db-host` round-trip unquoted); a leading dash
  and `#` are still quoted.
- Removed debug `console.log` noise from the table view and dead conditional
  blocks; hardened connection cleanup on error paths in `mdb.py`.
- The settings page's **Import/Export YAML** actions moved into the page header
  next to the "Settings" title; the standalone "Configuration Management" bar
  was removed to reduce visual clutter.

### Added
- **Dump Database** under the Misc menu (admin-only): `GET /<server>/dump/`
  streams a data-only `mysqldump` of ProxySQL's `main` database — excluding
  the read-only `runtime_*` tables — as a downloadable attachment named
  `proxysql_<server>_<yyyymmdd-hhmmss>.sql`. Runs the dump via argv-list
  subprocess with `MYSQL_PWD` in the env and a 60 s timeout; flags are kept
  portable across MySQL and MariaDB `mysqldump` builds. Readonly users get
  403 and don't see the menu item.
- Integration tests for the new/changed behaviour: `test_dump.py`
  (`TestDumpDatabaseDownload`, `TestDumpDatabaseAccessControl`),
  `TestCopySqlScopedToConfigDatabases`, and `TestExportTimestampedFilename`.
- Regression tests: CSRF rejection for token-less/wrong-token POSTs, the
  read-only-server SQL-form block, and HTML escaping of stored cell values.
- Regression test `TestCheckboxOnValueSaved` for the browser-style checkbox
  `on` value round-trip through `/settings/ui_save/`, asserting the global and
  per-server `read_only` booleans land in their respective config blocks.
- Regression test `TestReadOnlyUser.test_readonly_sql_comment_in_literal_smuggling_blocked`
  for the comment-in-string-literal read-only-gate bypass.
- Regression test `TestYamlValueEscaping` for round-tripping config values that
  contain commas plus double quotes.
- `PyYAML` added to the test-runner requirements (the new settings tests parse
  exported YAML).
- **Prod-server header highlight** (optional, off by default): a new
  `global.prod_warning` setting draws a thin red border around the page header
  whenever the selected server's name contains `prod` (case-insensitive), as a
  visual guard against acting on a production instance. Toggle it from the
  settings UI ("Highlight Prod Servers"). Covered by
  `TestProdWarningCheckboxSaved` and
  `TestProdWarningHeaderBorder`.

## [2.1.5] — 2026-05-26

### Added
- Per-row **Copy SQL** button on the disk / memory / runtime config tables
  that copies an `INSERT … ON DUPLICATE KEY UPDATE` (or equivalent) statement
  for the row to the clipboard, so a row can be replayed against another
  ProxySQL instance. The button is preserved across inline edit save/cancel
  cycles. Landing-page feature card added. (PR #19)

### Changed
- Default `global.hide_tables` in `config/config.yml` no longer hides
  `.*aurora.*`, `.*galera.*`, `.*pgsql.*`, or `.*mysql_firewall.*` tables —
  only `mysql_collations` remains hidden by default, so fresh installs see
  the full table set out of the box.

### Security
- `mdb.execute_change` no longer spawns the `mysql` CLI with `shell=True` and
  the password on `argv`; it now runs argv-list `subprocess.run(shell=False)`
  with `MYSQL_PWD` in the env, SQL piped over stdin, and a 30 s timeout.
  Removes the shell-metachar injection surface and hides the password from
  `ps`/`/proc`.
- Admin and read-only login checks use `hmac.compare_digest` so credential
  comparisons are constant-time.
- DataTables `search[value]` is now escaped with `ESCAPE '!'` before it hits
  the LIKE clause in `get_table_content_paginated`, so searching for `%` or
  `_` matches literal characters instead of expanding into SQL wildcards.
- Uncaught route exceptions render a redacted `"{ExceptionType}: see server
  logs for details"` page instead of leaking the raw exception text to the
  browser; full traceback still goes to the server log.

### Changed
- Bottom-right build stamp in the app now shows the released version parsed
  from `CHANGELOG.md` (e.g. `v2.1.4`) as a link to the GitHub changelog,
  instead of the short git SHA. Works inside Docker images where the
  `.git` directory is absent, so the tag no longer silently disappears.
- `misc/proxyweb.org/index.html` mirrors the same treatment: the
  bottom-right tag now hits the GitHub `releases/latest` API and renders
  the tag name (e.g. `v2.1.4`) linked to `CHANGELOG.md`, instead of the
  short commit SHA from `/commits/main`.
- Request-scoped connection/cache state moved from a module-level `db` dict
  to `flask.g.db`, initialised in `@before_request` and torn down in
  `@teardown_request`. Gunicorn thread workers no longer share cursors or
  connections.
- `_atomic_write` now fsyncs the parent directory after `os.replace` so the
  rename survives a power loss. The EXDEV/EBUSY fallback for Docker
  single-file bind-mounts is gated behind `PROXYWEB_ALLOW_NONATOMIC_WRITE=1`
  (set by the test compose file) so production deployments keep full
  atomicity by default.
- `misc/entry.sh` SECRET_KEY replacement is now idempotent: the `sed`
  pattern is anchored to the shipped placeholder line, so typing
  `12345678901234567890` in an unrelated field no longer rotates the key on
  every container restart.
- `datetime.utcfromtimestamp` (deprecated in 3.12) replaced with
  timezone-aware `datetime.fromtimestamp(..., tz=timezone.utc)`.
- Integration test suite split out of the monolithic `test/test_proxyweb.py`
  into topical modules under `test/cases/` (auth, crud, navigation, pgsql,
  proxysql_backend, query_history, settings, sql_and_api, tables_display).
  `test_proxyweb.py` is now a thin entrypoint that waits for the stack and
  discovers the package; shared fixtures (`ProxyWebSession`, constants,
  `wait_for_proxyweb`, `ColoredRunner`) live in `test/testlib.py`. Each
  topical file can also be run standalone.
- Integration test suite now runs inside a dedicated `test-runner` container
  (`test/Dockerfile.runner`, Compose profile: `tests`) on the
  `proxyweb-test` network, so Docker is the only host prerequisite. The
  prior host-side `apt-get install python3-requests python3-pymysql` step
  in `run_tests.sh` is gone; `pymysql` is declared in
  `test/requirements.txt` and `psql` ships in the runner image.
- `TestPgSQLReplication._psql` reaches Postgres over the Compose network
  (`psql -h postgres …`) instead of shelling out to
  `docker compose exec`, which does not work from inside the runner.

### Added
- `TestInlinePrimaryKeyUpdate.test_delete_persists_with_browser_style_pkvalues`
  guards the DELETE counterpart of the inline-PK regression: when the browser
  sends every column in `pkValues` (NULLs rendered by Jinja as the literal
  `"None"`), the WHERE clause must still narrow to the real PK or the API
  returns `success=True` while the row stays.
- `TestCrossPkStyleEditing` covers the two PK declaration styles the existing
  inline-PK test does not exercise: block-form composite (`mysql_servers`)
  and inline autoinc (`scheduler`).

### Fixed
- Restored `@unittest.skipUnless(HAS_PYMYSQL, …)` decorators on
  `TestProxySQL2BackendSQL`, `TestDigestTextDisplay`, and `TestZPagination`
  (dropped by the initial slicer pass during the test split).
- `TestAPIRowOperations.test_insert_row` now cleans up the inserted row in a
  `try/finally`, so a failed assertion no longer leaves state behind.
- `TestSettingsUIServer` asserts that `/settings/export/` returns
  `success=True` instead of silently skipping the YAML-shape checks.
- Reverted CodeRabbit auto-rename of the row-API request fields in the test
  suite (`pkValues` → `pk_values`, `data` → `changes`, dropped `columnNames`)
  — `app.py`'s handlers still expect the camelCase names, so every CRUD test
  failed with `KeyError: 'pkValues'` after the auto-fix landed. Also reverted
  the tightened `/settings/save/` assertions back to `assertNotEqual(200)`,
  since the route raises `ValueError` on bad input and Flask returns 500.

### Removed
- Orphaned `test/test_mdb.py` (never wired into the suite run).

## [2.1.4] — 2026-04-16

### Fixed
- Inline-PK editing silently failed to persist: `mdb.get_primary_key_columns`
  only matched block-form `PRIMARY KEY (...)` definitions, so ProxySQL's
  SQLite-style inline `col TYPE PRIMARY KEY` tables (e.g.
  `mysql_query_rules.rule_id`) fell back to a WHERE clause built from every
  column. NULL cells rendered as the literal string `"None"` by Jinja and
  converted timestamps then caused zero-row matches with `success=True`
  responses. Added inline-PK parsing plus the `TestInlinePrimaryKeyUpdate`
  regression test. (PR #14)

## [2.1.3] — 2026-04-16

### Fixed
- DataTables: use `textContent` instead of `innerHTML` in the ajax error
  handler to avoid HTML injection from server error messages.
- `mdb.get_table_metadata` now casts the ProxySQL `COUNT(*)` result to `int`
  — previously it was compared as a string against a numeric threshold,
  raising `TypeError` and breaking the grid.
- Small tables now use client-side DataTables mode so an ajax failure
  doesn't leave the grid empty. (PR #13)

## [2.1.2] — 2026-04-14

### Added
- Server-side DataTables pagination for large tables via `/api/table_data`,
  so `stats_mysql_query_digest` with high row counts no longer OOMs.

### Changed
- `db` container is now request-local with explicit cursor cleanup; tests
  are stricter about this lifecycle.

### Fixed
- Config diff now respects per-server `hide_tables` and includes PgSQL
  tables.
- Removed `postgres2` from the seeded `pgsql_servers` (mismatched creds).

## [2.1.1] — 2026-03-30

### Fixed
- ProxySQL 3.x admin rejects `SET @@session.autocommit`; the unnecessary
  autocommit setter was removed so `db_connect()` no longer crashes on
  every page load against a 3.x admin. (PR #8)

## [2.1] — 2026-03-18

### Added
- Persistent per-server query history: dropdown of recent queries, a full
  history page with DataTables, copy-to-clipboard, and per-server clear.
- Query-history feature card on the landing page.

### Fixed
- Restored safe JSON parsing in `clear_query_history`; corrupted history
  files are handled gracefully. (PR #6)

## [2.0] — 2026-03-10

### Added
- PostgreSQL ProxySQL support: `proxysql_postgres` target with dedicated
  ProxySQL instance, pgsql admin, and logical-replication test backends.
- Structured settings UI editor for `config/config.yml` alongside the raw
  YAML editor.
- Read-only user role.
- Adhoc report definitions in `config.yml`.
- CSRF protection on all POST endpoints except `/login`.

See the git history for earlier milestones.

[Unreleased]: https://github.com/miklos-szel/proxyweb/compare/v2.7.0...HEAD
[2.7.0]: https://github.com/miklos-szel/proxyweb/compare/v2.6.0...v2.7.0
[2.6.0]: https://github.com/miklos-szel/proxyweb/compare/v2.2.1...v2.6.0
[2.4.0]: https://github.com/miklos-szel/proxyweb/compare/v2.2.1...v2.4.0
[2.2.1]: https://github.com/miklos-szel/proxyweb/compare/v2.1.5...v2.2.1
[2.1.5]: https://github.com/miklos-szel/proxyweb/compare/v2.1.4...v2.1.5
[2.1.4]: https://github.com/miklos-szel/proxyweb/compare/v2.1.3...v2.1.4
[2.1.3]: https://github.com/miklos-szel/proxyweb/compare/2.1.2...v2.1.3
[2.1.2]: https://github.com/miklos-szel/proxyweb/compare/v2.1.1...2.1.2
[2.1.1]: https://github.com/miklos-szel/proxyweb/compare/v2.1...v2.1.1
[2.1]: https://github.com/miklos-szel/proxyweb/compare/v2...v2.1
[2.0]: https://github.com/miklos-szel/proxyweb/releases/tag/v2
