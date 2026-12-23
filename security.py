"""Authentication and request policy shared by all entry points."""
import fcntl
import hmac
import secrets
import json
import logging
import os
import time

from flask import abort, g, request, session
from flask.sessions import SecureCookieSessionInterface

import mdb

# Shipped placeholder; misc/entry.sh and `make install` replace it with a
# random key. A dev run from a checkout keeps it, so it is only warned about.
PLACEHOLDER_SECRET_KEY = '12345678901234567890'


def positive_int(name, default):
    value = int(os.getenv("PROXYWEB_" + name, default))
    if value <= 0:
        raise ValueError(f"PROXYWEB_{name} must be positive")
    return value


def signing_key(cfg, warn=True):
    """Return flask.SECRET_KEY as str (YAML parses an all-digit key as int)."""
    key = (cfg.get("flask") or {}).get("SECRET_KEY")
    if key is None or str(key).strip() == "":
        raise mdb.ConfigValidationError("flask.SECRET_KEY must not be empty.")
    key = str(key)
    if warn and (key == PLACEHOLDER_SECRET_KEY or len(key) < 32):
        logging.warning("flask.SECRET_KEY is the shipped placeholder or shorter than 32 "
                        "characters; set PROXYWEB_SECRET_KEY to a random value in production.")
    return key


def auth_version(cfg):
    # A cookie contains only a keyed fingerprint, never credentials.
    from flask import current_app
    auth = dict(cfg["auth"])
    auth["okta"] = mdb.get_okta_config(cfg)
    payload = json.dumps(auth, sort_keys=True, default=str).encode()
    return hmac.digest(str(current_app.secret_key).encode(), payload, "sha256").hex()


def sign_in(cfg, role, identity=None):
    session.clear()
    session.permanent = True
    session.update(logged_in=True, role=role, issued=time.time(), version=auth_version(cfg))
    if identity:
        session["sso_user"] = identity
    else:
        session["local_user"] = cfg["auth"].get(f"{role}_user") or role


def audit_identity():
    return (session.get("sso_user") or session.get("local_user")
            or session.get("role") or g.get("actor", "anonymous"))


def session_valid(cfg):
    return (session.get("role") in ("admin", "readonly")
            and session.get("version") == auth_version(cfg)
            and time.time() - session.get("issued", 0) < positive_int("SESSION_MAX_SECONDS", 28800))


def _state_dir():
    return mdb.state_dir()


def _read_attempts(path):
    """Return {ip: [expires, count]}; a missing or damaged file counts as empty
    so a bad state file can never block every login."""
    try:
        with open(path) as f:
            data = json.load(f)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        logging.warning("Ignoring unreadable login attempt file %s: %s", path, e)
        return {}
    if not isinstance(data, dict):
        return {}
    return {ip: entry for ip, entry in data.items()
            if isinstance(entry, list) and len(entry) == 2
            and all(isinstance(v, int) for v in entry)}


def _attempts_file():
    directory = _state_dir()
    return (os.path.join(directory, "login_attempts.json"),
            os.path.join(directory, "login_attempts.lock"))


def login_allowed():
    """Abort with 429 while this source address is over the failed-sign-in
    limit (fixed window, shared by every worker through a flock-guarded JSON
    file in the state directory). Read-only: a blocked request costs no write,
    so a flood of blocked attempts cannot turn into disk I/O."""
    limit = positive_int("LOGIN_ATTEMPTS", 10)
    now = int(time.time())
    path, lock_path = _attempts_file()
    ip = request.remote_addr or "unknown"
    # Closing the lock file releases the flock.
    with open(lock_path, "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_SH)
        expires, count = _read_attempts(path).get(ip, [0, 0])
    if expires > now and count >= limit:
        abort(429, description="Too many sign-in attempts. Try again shortly.",
              retry_after=expires - now)


def login_failed():
    """Count one rejected password attempt for this source address. Successful
    sign-ins are not counted, so users behind one shared address cannot lock
    each other out; a success does not reset the count either, or whoever
    holds one valid account could guess the other's password indefinitely."""
    window = positive_int("LOGIN_WINDOW", 60)
    now = int(time.time())
    path, lock_path = _attempts_file()
    ip = request.remote_addr or "unknown"
    with open(lock_path, "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        attempts = {k: v for k, v in _read_attempts(path).items() if v[0] > now}
        expires, count = attempts.get(ip, [now + window, 0])
        attempts[ip] = [expires, count + 1]
        mdb.atomic_write(path, json.dumps(attempts))


def can_write(server):
    return session.get("role") == "admin" and not mdb.get_read_only(server)


def hide_credentials(cfg):
    """Whether the current user must not see ProxySQL credentials: every role
    but admin, unless ``global.readonly_hide_credentials`` is turned off."""
    return (session.get("role") != "admin"
            and bool((cfg.get("global") or {}).get("readonly_hide_credentials", True)))


class _SessionInterface(SecureCookieSessionInterface):
    """Marks the session cookie Secure on HTTPS requests (``request.is_secure``
    is true behind a TLS proxy only with PROXYWEB_TRUST_PROXY=1).
    PROXYWEB_SECURE_COOKIE forces it on (1) or off (0)."""

    def get_cookie_secure(self, app):
        setting = os.getenv("PROXYWEB_SECURE_COOKIE")
        return setting == "1" if setting in ("0", "1") else request.is_secure


def install(app, cfg, dev_server=False):
    key = signing_key(cfg)
    if key == PLACEHOLDER_SECRET_KEY:
        # The placeholder is public: anyone could forge an admin session.
        # entry.sh and `make install` replace it; a single-process dev server
        # (or an explicit opt-in) gets a random key per process instead.
        if not (dev_server or os.getenv("PROXYWEB_ALLOW_INSECURE_SECRET") == "1"):
            raise mdb.ConfigValidationError(
                "flask.SECRET_KEY is the shipped placeholder. Set PROXYWEB_SECRET_KEY "
                "(or flask.SECRET_KEY) to a random value of at least 32 characters.")
        key = secrets.token_hex(32)
        logging.warning("flask.SECRET_KEY is the shipped placeholder; using a random key for "
                        "this process, so sessions end when it restarts.")
    app.config.update(SECRET_KEY=key,
                      SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
                      PERMANENT_SESSION_LIFETIME=positive_int("SESSION_IDLE_SECONDS", 1800),
                      MAX_CONTENT_LENGTH=positive_int("REQUEST_BYTES", 2_097_152))
    app.session_interface = _SessionInterface()
    app.after_request(headers_and_audit)


def headers_and_audit(response):
    headers = response.headers
    headers["X-Content-Type-Options"] = "nosniff"
    headers["X-Frame-Options"] = "DENY"
    headers["Referrer-Policy"] = "no-referrer"
    headers["Content-Security-Policy"] = "frame-ancestors 'none'; base-uri 'self'; object-src 'none'"
    policy = "Content-Security-Policy"
    if os.getenv("PROXYWEB_ENFORCE_CSP") != "1":
        policy += "-Report-Only"
    headers[policy] = ("default-src 'self'; img-src 'self' data:; script-src 'self' 'unsafe-inline'; "
                       "style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; object-src 'none'; "
                       "base-uri 'self'; form-action 'self'")
    if request.endpoint != "static":
        headers["Cache-Control"] = "no-store"
    if request.method == "POST" or request.endpoint in ("okta_callback", "dump_database", "settings_export"):
        data = response.get_json(silent=True) if response.is_json else None
        success = (response.status_code < 400 and not g.get("failed")
                   and (not isinstance(data, dict) or data.get("success", True)))
        if request.endpoint in ("login", "okta_callback"):
            success = success and response.location == "/"
        logging.info("audit %s", json.dumps({
            "identity": audit_identity(),
            "action": request.endpoint, "status": response.status_code,
            "server": g.get("target") or (request.view_args or {}).get("server"),
            "success": bool(success),
        }))
    return response
