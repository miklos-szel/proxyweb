# ProxyWeb

A modern, open-source web UI for managing [ProxySQL](https://proxysql.com/) servers — **MySQL and PostgreSQL**.

![ProxyWeb — table browser with pagination and search](misc/images/table_browser.png)

## Overview

ProxyWeb gives you full control over ProxySQL through a clean web interface — browse tables, edit rows inline, run SQL queries, compare configurations across layers, and manage multiple ProxySQL instances from a single dashboard.

**Works with both MySQL and PostgreSQL backends.** ProxySQL 3.x added native PostgreSQL support, and ProxyWeb fully supports managing `pgsql_servers`, `pgsql_users`, `pgsql_query_rules`, and all other PostgreSQL-related ProxySQL tables. You can run dedicated MySQL and PostgreSQL ProxySQL instances side by side and manage them all from one ProxyWeb dashboard.

## Features

- **MySQL + PostgreSQL** — manage both MySQL and PostgreSQL backends via ProxySQL 3.x
- **Multi-server management** — switch between ProxySQL instances from the nav bar
- **Table browser** — view, search, sort, and paginate any ProxySQL table with server-side pagination
- **Inline editing** — insert, update, and delete rows directly in the browser
- **SQL query editor** — syntax highlighting, formatting and quick-query shortcuts; changes are shown for review before they run
- **Query history** — persistent per-server history with dropdown recall and full history page
- **Config diff** — compare Disk / Memory / Runtime layers side by side, spot drift instantly
- **Role-based access** — admin and read-only users with separate credentials
- **Okta SSO (OIDC)** — optional "Sign in with Okta" with group-based admin/read-only role mapping
- **Environment variable overrides** — inject credentials and DSN settings without editing files
- **Settings UI** — edit `config.yml` through a structured form or raw YAML editor, with dated backups you can preview and restore
- **Hide tables** — filter out unused tables globally or per server
- **Configurable reports** — define reusable SQL reports in config

| Config diff view | SQL editor with quick queries |
|:---:|:---:|
| ![Config diff](misc/images/config_diff.png) | ![SQL editor](misc/images/sql_editor.png) |

## Quick Start

```bash
docker run -h proxyweb --name proxyweb -p 5000:5000 -d proxyweb/proxyweb:latest
```

Then open `http://<host>:5000` and log in with the default credentials (`admin` / `admin42`).

> [!IMPORTANT]
> ProxySQL's admin port (default **6032**) must be reachable from the ProxyWeb container. Configure the connection in Settings after first login.
>
> [!WARNING]
> **macOS users:** port **5000** is used by the AirPlay Receiver (Control Center → AirDrop & Handoff), so `http://localhost:5000` may fail or hit macOS instead of ProxyWeb. Either disable AirPlay Receiver or map a different host port, e.g. `-p 5001:5000`, and open `http://localhost:5001`.
>
> [!NOTE]
> The login page shows a hint when default credentials are still in use.
> Change them in Settings or via environment variables after first login.

## Setup

### Prerequisites

- Docker (or Python 3 + pip for bare-metal)
- A running ProxySQL instance with admin interface enabled

### Docker

```bash
docker run -h proxyweb --name proxyweb -p 5000:5000 -d proxyweb/proxyweb:latest
```

After starting, visit `/settings/edit/` to configure your ProxySQL server connection.

> [!NOTE]
> If ProxyWeb runs on the same host as ProxySQL you can use `--network="host"` instead of `-p 5000:5000`.

To keep the configuration across container re-creation, mount a volume or directory at `/app/config` (and `/app/data` for query history). Mount the directory, not the single `config.yml` file, so saves can be written atomically. The container runs as UID 10001, which needs write access to both. On first start a random `SECRET_KEY` replaces the shipped placeholder; set `PROXYWEB_SECRET_KEY` to manage it yourself.

### Building from source

```bash
make proxyweb-build                        # linux/amd64, tag: latest
make proxyweb-build PLATFORM=linux/arm64   # cross-compile for ARM
make proxyweb-build TAG=1.2.3              # custom tag
```

| Variable   | Default       | Description                                              |
|------------|---------------|----------------------------------------------------------|
| `PLATFORM` | `linux/amd64` | Target architecture passed to `docker build --platform`  |
| `TAG`      | `latest`      | Docker image tag (`proxyweb/proxyweb:<TAG>`)             |

Browser libraries and fonts are served from `static/vendor` (no CDN at runtime). To update them, change `package.json`, then run `npm install --ignore-scripts` and `npm run vendor` and commit the result. Node is not needed to run ProxyWeb.

### Systemd service (Ubuntu)

```bash
git clone https://github.com/miklos-szel/proxyweb
cd proxyweb
sudo make install
```

Visit `http://<host>:5000/settings/edit/` to configure the server connection. Optional environment overrides (such as `WEBSERVER_PORT` or `PROXYWEB_*` variables) can be placed in `/usr/local/proxyweb/.env` and applied with `sudo systemctl restart proxyweb`. To remove the service and installation directory, run `sudo make uninstall`.

The service runs with `ProtectSystem=strict` and may only write `/usr/local/proxyweb/config` and `/usr/local/proxyweb/data`. If you set `PROXYWEB_STATE_DIR` (login attempt counter and query history) to another directory, create it for the `proxyweb` user and allow it in a drop-in:

```bash
sudo install -d -o proxyweb -g proxyweb -m 0700 /var/lib/proxyweb
sudo systemctl edit proxyweb      # add the two lines below, then save
#   [Service]
#   ReadWritePaths=/var/lib/proxyweb
sudo systemctl restart proxyweb
```

### Remote ProxySQL access

ProxySQL only allows local admin connections by default. To enable remote access:

```sql
SET admin-admin_credentials="admin:admin;radmin:radmin";
LOAD ADMIN VARIABLES TO RUNTIME;
SAVE ADMIN VARIABLES TO DISK;
```

Then configure ProxyWeb with `host`, `user: radmin`, `passwd: radmin`, `port: 6032`.

## Configuration

### Default credentials

| Role      | Username   | Password     |
|-----------|------------|--------------|
| Admin     | `admin`    | `admin42`    |
| Read-only | `readonly` | `readonly42` |

### Environment variable overrides

Override sensitive values from `config/config.yml` without editing the file.

**Web UI credentials:**

| Variable                     | Overrides              |
|------------------------------|------------------------|
| `PROXYWEB_ADMIN_USER`        | `auth.admin_user`      |
| `PROXYWEB_ADMIN_PASSWORD`    | `auth.admin_password`  |
| `PROXYWEB_READONLY_USER`     | `auth.readonly_user`   |
| `PROXYWEB_READONLY_PASSWORD` | `auth.readonly_password` |
| `PROXYWEB_SECRET_KEY`        | `flask.SECRET_KEY` (session signing key) |

**Per-server DSN** (replace `<SERVERNAME>` with the uppercase server key from config):

| Variable                                | Overrides    |
|-----------------------------------------|--------------|
| `PROXYWEB_SERVER_<SERVERNAME>_USER`     | DSN `user`   |
| `PROXYWEB_SERVER_<SERVERNAME>_PASSWORD` | DSN `passwd` |
| `PROXYWEB_SERVER_<SERVERNAME>_HOST`     | DSN `host`   |
| `PROXYWEB_SERVER_<SERVERNAME>_PORT`     | DSN `port`   |
| `PROXYWEB_SERVER_<SERVERNAME>_DATABASE` | DSN `db`     |

Example:
```bash
export PROXYWEB_SERVER_PROXYSQL_USER=myuser
export PROXYWEB_SERVER_PROXYSQL_PASSWORD=mypassword
```

**Servers defined entirely from the environment:** the variables above only override servers that already exist in `config.yml`. To add servers without editing the file (e.g. a Kubernetes sidecar configured through a mounted `.env`), list them in `PROXYWEB_SERVERS` (comma-separated). Each listed server that `config.yml` doesn't already define starts from ProxySQL's default admin DSN (`127.0.0.1:6032`, `admin`/`admin`, db `main`). The `PROXYWEB_SERVER_<NAME>_*` variables then override individual fields.

```bash
PROXYWEB_SERVERS=core_0
PROXYWEB_SERVER_CORE_0_HOST=127.0.0.1
PROXYWEB_SERVER_CORE_0_PORT=6032
PROXYWEB_SERVER_CORE_0_USER=admin
PROXYWEB_SERVER_CORE_0_PASSWORD=secret
```

Env-defined servers exist only in memory. They never appear in the settings editor or Export, and are never written to `config.yml`. Server names may contain only letters, digits, `_` and `-`. Environment variable names can't contain `-`, so use `_` in names you want to configure. If `global.default_server` doesn't name an existing server, the first server is used.

When running in Docker, place variables in a `.env` file mounted at `/app/.env` (or set `PROXYWEB_ENV_FILE` to a custom path). The entrypoint loads its `PROXYWEB_*` and `WEBSERVER_*` lines automatically before startup. The file is parsed as `KEY=value` lines (one pair of surrounding quotes is removed), never run as a shell script.

### Security and safety settings

| Variable | Default | Meaning |
|---|---:|---|
| `PROXYWEB_SESSION_IDLE_SECONDS` | 1800 | Sign out after this much inactivity |
| `PROXYWEB_SESSION_MAX_SECONDS` | 28800 | Absolute session lifetime |
| `PROXYWEB_LOGIN_ATTEMPTS` | 10 | Rejected passwords per client IP and window; more get HTTP 429 (successful sign-ins are not counted) |
| `PROXYWEB_LOGIN_WINDOW` | 60 | Window in seconds. Counted in `data/login_attempts.json`, shared by all workers |
| `PROXYWEB_STATE_DIR` | `data/` | Where the login attempt file and the query history (`history/`) live |
| `WEBSERVER_TIMEOUT` | 90 | Gunicorn worker timeout in seconds; keep it above `PROXYWEB_QUERY_SECONDS` and the 60 s dump limit |
| `PROXYWEB_REQUEST_BYTES` | 2097152 | Maximum request size |
| `PROXYWEB_QUERY_SECONDS` | 30 | Read/write timeout for queries and SQL changes |
| `PROXYWEB_RESULT_ROWS` | 5000 | Maximum rows returned by an editor query or report |
| `PROXYWEB_DIFF_ROWS` | 50000 | Maximum rows per table and layer the config diff compares |
| `PROXYWEB_EXPORT_BYTES` | 16777216 | Maximum size of a YAML export, database dump or CSV |
| `PROXYWEB_SECURE_COOKIE` | automatic | The session cookie is Secure on HTTPS requests (behind a TLS proxy this needs `PROXYWEB_TRUST_PROXY=1`). `1` forces it on, `0` off |
| `PROXYWEB_ENFORCE_CSP` | off | Set to `1` to enforce the Content Security Policy (it is sent report-only by default) |

- **Sessions** are signed cookies. Changing any `auth` setting (passwords, users, Okta) signs everyone out on their next request.
- **Production servers:** set `servers.<name>.environment` to `production`, `staging`, `test` or `development` (Settings → server → Environment). Without it, a name containing `prod` counts as production. Production servers get the red header border (`global.prod_warning`). LOAD/SAVE commands on them run only after the server name is typed into the confirmation dialog (`global.prod_confirm_load_save`, default on).
- **Credentials and read-only users:** ProxySQL passwords and credential variables are masked for read-only users, who also cannot query the tables that hold them (`mysql_users`, `pgsql_users`, `global_variables`, `@@` variables, `SELECT CONFIG`). Set `global.readonly_hide_credentials: false` to turn this off.
- **Query history:** statements that set a password or credential are stored with their values replaced by `<redacted>`.
- **TLS to ProxySQL:** a DSN may carry `ssl_ca`, `ssl_cert`, `ssl_key`, `ssl_cipher`, `ssl_verify_cert`, `ssl_verify_identity`, `ssl_disabled` and `tls_versions` (raw YAML editor). They apply to reads, SQL changes and dumps.
- **SQL editor:** statements other than a single SELECT are shown, formatted, in a review dialog before they run.
- **Settings:** the structured editor never receives stored passwords, the signing key or the Okta client secret. A blank field keeps the stored value. Re-enter a DSN password when changing its host, port or user. Each save keeps a dated snapshot in `config/backups/` (the last ten) plus `config.yml.bak`; *Restore a backup* loads one into the raw editor for review.
- **Concurrent edits:** a settings save or row edit based on data another user has changed since it was loaded is rejected with HTTP 409 instead of overwriting it. Reload and re-apply.
- **Scripted clients:** every POST, including `/login` and `/logout`, needs the session's CSRF token (`_csrf_token` field or `X-CSRF-Token` header; the login page carries it in `<meta name="csrf-token">`). Logout is POST-only. API callers may send `If-Match: <revision>` with config writes and `matchOriginal: true` (with every original column value in `pkValues`) with row updates and deletes to opt in to the conflict check.

### Okta SSO (OIDC)

ProxyWeb can authenticate users against Okta using the OIDC Authorization Code flow. Roles are mapped from Okta group membership: members of any configured *admin group* get full access, members of any *read-only group* get browse-only access, and everyone else is denied. Password login stays available unless you explicitly disable it, and Okta sign-in itself can be switched off at any time via `enabled: false` (or the "Enable Okta Sign-In" checkbox in the settings UI).

#### 1. Create the app integration in Okta

1. In the Okta admin console go to **Applications → Applications → Create App Integration**.
2. Choose **OIDC – OpenID Connect** and application type **Web Application**.
3. Set **Sign-in redirect URI** to:
   ```
   https://<your-proxyweb-host>/login/okta/callback
   ```
   (Use `http://localhost:5000/login/okta/callback` for local testing.)
4. Under **Assignments**, limit access to the groups that should be able to sign in (e.g. `proxyweb-admins` and `proxyweb-readonly`).
5. Save and note the **Client ID** and **Client secret** from the app's **General** tab.

#### 2. Add a groups claim

ProxyWeb reads the user's groups from the `groups` claim of the ID token (with a fallback to the userinfo endpoint). How you expose it depends on which authorization server you use:

**Option A — custom authorization server** (issuer like `https://<org>.okta.com/oauth2/default`; requires the API Access Management feature):

1. Go to **Security → API → Authorization Servers**, pick your server (e.g. `default`).
2. On the **Claims** tab, **Add Claim**:
   - Name: `groups`
   - Include in token type: **ID Token**, **Always**
   - Value type: **Groups**
   - Filter: e.g. **Starts with** `proxyweb-` (or **Matches regex** `.*` to include all groups)
   - Include in: **Any scope**
3. Because custom authorization servers reject scopes they don't define, either add a `groups` scope on the **Scopes** tab, or set `scopes: "openid profile email"` in the ProxyWeb config (the claim is still included when it's bound to "Any scope").

**Option B — org authorization server** (issuer `https://<org>.okta.com`, no API Access Management needed):

1. Open your app integration → **Sign On** tab → **OpenID Connect ID Token** → **Edit**.
2. Set **Groups claim type** to *Filter* and **Groups claim filter** to `groups` with e.g. **Starts with** `proxyweb-`.
3. The built-in `groups` scope is requested by ProxyWeb's default `scopes` setting — nothing else to do.

#### 3. Configure ProxyWeb

Either via **Settings → Authentication → Okta SSO (OIDC)** in the UI, or directly in `config/config.yml`:

```yaml
auth:
  admin_user: admin
  admin_password: admin42
  okta:
    enabled: true
    issuer: https://your-org.okta.com/oauth2/default   # or https://your-org.okta.com
    client_id: 0oa1a2b3c4d5e6f7g8h9
    client_secret: "<client secret>"
    admin_group: proxyweb-admins
    readonly_group: proxyweb-readonly
    scopes: openid profile email groups
    disable_local_login: false
```

Both group settings accept multiple groups — membership in **any** of them grants the role (admin wins if a user matches both). Use a comma-separated string or a YAML list:

```yaml
    admin_group: "proxyweb-admins, dba-team"
    readonly_group:
      - proxyweb-readonly
      - support-team
```

All values can be supplied via environment variables instead of the file (recommended for the secret — put it in `.env`):

| Variable                              | Overrides                       |
|---------------------------------------|---------------------------------|
| `PROXYWEB_OKTA_ENABLED`               | `auth.okta.enabled`             |
| `PROXYWEB_OKTA_ISSUER`                | `auth.okta.issuer`              |
| `PROXYWEB_OKTA_CLIENT_ID`             | `auth.okta.client_id`           |
| `PROXYWEB_OKTA_CLIENT_SECRET`         | `auth.okta.client_secret`       |
| `PROXYWEB_OKTA_ADMIN_GROUP`           | `auth.okta.admin_group`         |
| `PROXYWEB_OKTA_READONLY_GROUP`        | `auth.okta.readonly_group`      |
| `PROXYWEB_OKTA_SCOPES`                | `auth.okta.scopes`              |
| `PROXYWEB_OKTA_DISABLE_LOCAL_LOGIN`   | `auth.okta.disable_local_login` |

#### Notes

- `disable_local_login: true` removes the password form and rejects password logins server-side, but **only while Okta is enabled** — if Okta is turned off the flag is ignored, so you can never lock yourself out.
- Users who authenticate at Okta but belong to none of the configured groups are denied with "not authorized".
- Behind a TLS-terminating reverse proxy, make sure the proxy sends `X-Forwarded-Proto: https`, `X-Forwarded-Host` and `X-Forwarded-For` and set `PROXYWEB_TRUST_PROXY=1`, which enables Werkzeug's `ProxyFix` for one proxy hop (the login limit then counts the real client IP). The redirect URI then uses `https://` and matches the URI registered in Okta. Without it, SSO login fails, because ProxyWeb refuses to send an `http://` redirect URI. Only set it when a proxy is actually in front, since clients could otherwise spoof those headers.
- The OIDC issuer and its endpoints **must use HTTPS** — ProxyWeb relies on TLS server validation in place of verifying the ID token signature, and rejects plain-`http` OIDC URLs. For local/dev only (e.g. the hermetic test stack's mock IdP) you can set `PROXYWEB_OKTA_ALLOW_HTTP=1` to allow `http` endpoints. **Never set this in production.**
- The discovery document's `issuer` must match the configured `issuer`; a mismatch fails the flow closed.

## Test Environment

The `test/` directory contains a full Docker Compose stack for integration testing, including MySQL and PostgreSQL backends with replication. The Python test suite runs inside a dedicated `test-runner` container on the Compose network, so Docker is the only host prerequisite.

### Services

| Service | Role | Exposed ports |
|---|---|---|
| `proxysql2` | ProxySQL for MySQL backends (read/write split) | 6032 (admin), 6033 (MySQL) |
| `proxysql3` | ProxySQL for PostgreSQL backends | 6034 (admin), 6090 (PostgreSQL) |
| `mysql2` / `mysql3` | MySQL writer/reader pair with replication | - |
| `postgres` | PostgreSQL publisher (logical replication) | - |
| `postgres2` | PostgreSQL subscriber | - |
| `mock-okta` | Mock Okta OIDC provider for SSO tests | - |
| `proxyweb` | App under test | 5000 |
| `test-runner` | Runs the Python suite on the Compose network (profile: `tests`) | - |

### Running tests

```bash
cd test
bash run_tests.sh          # build stack, run all tests, tear down
bash run_tests.sh --keep   # same but leave the stack running
```

To bring up the **whole stack** (ProxyWeb + both ProxySQL instances + MySQL/PostgreSQL backends) for manual exploration **without** running the suite, start it directly with Compose — the `test-runner` container stays out of the way behind its `tests` profile:

```bash
cd test
docker compose up -d --build --wait    # start everything; ProxyWeb on http://localhost:5000
docker compose down -v --remove-orphans # stop and clean up when done
```

Either way (`run_tests.sh --keep` or `docker compose up`), you can interact with all services:

```bash
# Browse ProxyWeb
open http://localhost:5000    # admin / admin42

# MySQL via ProxySQL
mysql -h 127.0.0.1 -P 6033 -u proxyuser2 -pproxypass2 testdb2

# PostgreSQL via ProxySQL 3 (password: pgpass)
PGPASSWORD=pgpass psql -h 127.0.0.1 -p 6090 -U pguser testdb_pg

# ProxySQL admin (MySQL instance)
mysql -h 127.0.0.1 -P 6032 -u radmin -pradmin

# ProxySQL admin (PostgreSQL instance)
mysql -h 127.0.0.1 -P 6034 -u radmin -pradmin
```

### PostgreSQL replication

The test stack sets up logical replication between `postgres` (publisher) and `postgres2` (subscriber) on the `items_pg` table. Inserts, updates, and deletes on the publisher replicate automatically to the subscriber. The test suite verifies this end-to-end.

### Tear down

```bash
cd test
docker compose down -v --remove-orphans
```

## Credits

- René Cannaò and the SysOwn team for [ProxySQL](https://proxysql.com/)
- Tripolszky 'Tripy' Zsolt

---

<sub>ProxyWeb — open source since 2020.</sub>
