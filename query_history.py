"""Bounded, locked per-server SQL history (``<state dir>/history/<server>.json``,
the state dir being ``PROXYWEB_STATE_DIR`` or ``data/``)."""
from datetime import datetime
import fcntl
import json
import logging
import os
import re

from mdb import atomic_write, state_dir

# Tests point this at a temporary directory; None means <state dir>/history.
HISTORY_DIR = None


def _history_dir(create=False):
    """The history directory; with ``create`` it exists and is private (0700).
    It follows PROXYWEB_STATE_DIR, so a relocated (or read-only-install) state
    directory holds the history too."""
    directory = HISTORY_DIR or os.path.join(state_dir(create), 'history')
    if create:
        os.makedirs(directory, mode=0o700, exist_ok=True)
    return directory


def _valid_history_server(server):
    """
    Determine whether a server name is safe to use as a filesystem path component.

    Logs a warning if the provided name is empty or contains path separators or traversal sequences.

    Returns:
        True if the server name is non-empty and does not contain '/', '\\', or '..', False otherwise.
    """
    if not server or '/' in server or '\\' in server or '..' in server:
        logging.warning(f"Invalid server name for history: {server}")
        return False
    return True


# Oldest entries are dropped beyond this; every append rewrites the file.
HISTORY_MAX_ENTRIES = 1000
# Statements can be megabytes long, so the file size is bounded too. The newest
# entry is always kept.
HISTORY_MAX_BYTES = 1_048_576

# Parsed files by path, valid while the file's signature is unchanged: every
# page shows the last ten entries.
_cache = {}


def _bounded(history):
    """The newest entries that fit both limits."""
    kept, size = [], 0
    for entry in reversed(history[-HISTORY_MAX_ENTRIES:]):
        size += len(json.dumps(entry, indent=2))
        if kept and size > HISTORY_MAX_BYTES:
            break
        kept.append(entry)
    return kept[::-1]


def _load_cached(path):
    try:
        stat = os.stat(path)
    except OSError:
        return _read_history_file(path)
    signature = (stat.st_ino, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size)
    cached = _cache.get(path)
    if not cached or cached[0] != signature:
        try:
            cached = (signature, _read_history_file(path, strict=True))
        except (OSError, ValueError):
            return _read_history_file(path)  # logs why; a failure is not cached
        _cache[path] = cached
    return list(cached[1])


def _history_path(server):
    return os.path.join(_history_dir(), f'{server}.json')


def _read_history_file(path, strict=False):
    """Return the history list stored at ``path`` ([] if the file is missing).

    An unreadable or malformed file yields [] with a warning — fine for
    display — unless ``strict``, where it raises (OSError/ValueError): an
    append must not rewrite the file from [] and wipe the existing history.
    """
    try:
        with open(path, 'r') as f:
            history = json.load(f)
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as e:
        if strict:
            raise
        logging.warning("Unreadable history file %s, ignoring it: %s", path, e)
        return []
    if not isinstance(history, list):
        if strict:
            raise ValueError(f"History file {path} is not a JSON list")
        logging.warning("History file %s is not a list, ignoring it", path)
        return []
    return history


# Not valid SQL on purpose: re-running a redacted entry must fail instead of
# storing the placeholder as somebody's password.
REDACTED = '<redacted>'
_CREDENTIAL_NAME = re.compile(r'passw|credential|secret', re.I)
_INSERT = re.compile(r'\b(?:INSERT|REPLACE)\b', re.I)
_USERS_TABLE = re.compile(r'_users\b', re.I)
# Comments, strings and quoted identifiers are read together, so a quote inside
# one cannot shift where another starts. No alternative can backtrack.
_TOKEN = re.compile(r"""
    (?P<comment> --[^\n]* | \#[^\n]* | /\*.*?(?:\*/|\Z) )
  | (?P<string>  '(?:[^']|'')*(?:'|\Z) | "(?:[^"]|"")*(?:"|\Z) )
  | (?P<name>    `[^`]*(?:`|\Z) | \[[^\]]*(?:\]|\Z) )
  | (?P<space>   \s+ )
  | (?P<number>  \d[\w.]* )
  | (?P<word>    \w+ )
  | (?P<other>   . )""", re.S | re.X)


def redact_sql(sql):
    """``sql`` without credentials. A statement that mentions a password or
    credential, or inserts into a users table, loses every literal, every value
    after ``=`` and its comments: which one is the secret depends on column
    order and names, so none is kept."""
    if not (_CREDENTIAL_NAME.search(sql) or (_INSERT.search(sql) and _USERS_TABLE.search(sql))):
        return sql
    out = []
    state = None  # 'expect' after "=", 'value' inside the unquoted value following it
    for match in _TOKEN.finditer(sql):
        kind, text = match.lastgroup, match.group()
        if kind == 'comment':
            kind, text = 'space', ' '
        if state == 'value':
            if kind != 'space' and text not in (',', ';', ')'):
                continue
            state = None
        if kind == 'space' or text == '=':
            state = 'expect' if text == '=' else state
        elif state == 'expect':
            state, text = 'value', REDACTED
        elif kind in ('string', 'number'):
            text = REDACTED
        out.append(text)
    return ''.join(out)


def append_query_history(server, sql, user='admin'):
    """
    Append a SQL query entry to the per-server JSON history file.

    If `server` is invalid (fails validation), the function is a no-op. The
    read-modify-write runs under an exclusive ``flock`` on ``<server>.lock`` so
    concurrent gunicorn threads/workers cannot lose each other's entries, and
    the file is replaced via atomic_write (a shared ``.tmp`` name used to let
    two writers clobber each other's temp file). Only the newest
    HISTORY_MAX_ENTRIES entries are kept. Credentials are redacted; the entry is
    marked so, which is what lets read-only users see it.

    Raises OSError/ValueError when the existing file cannot be read or is not a
    JSON list, rather than overwriting it (a missing file starts a new history).

    Parameters:
        server (str): Server name used to select the history file (safe name required).
        sql (str): The SQL statement to record.
        user (str): Username associated with the query entry; defaults to 'admin'.
    """
    if not _valid_history_server(server):
        return
    directory = _history_dir(create=True)
    path = _history_path(server)
    entry = {"sql": redact_sql(sql), "timestamp": datetime.now().isoformat(), "user": user, "redacted": True}
    # Closing the lock file releases the flock.
    with open(os.path.join(directory, f'{server}.lock'), 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        history = _read_history_file(path, strict=True)
        history.append(entry)
        atomic_write(path, json.dumps(_bounded(history), indent=2))


def load_query_history(server, limit=None, redacted_only=False):
    """
    Load stored query history for a server.

    Returns the server's history entries in chronological order (oldest first, most recent last). If `limit` is provided, returns only the last `limit` entries. Returns an empty list when the server name is invalid, no history exists, or the file is unreadable or not a JSON list.

    Parameters:
        server (str): Server identifier (validated for safe file-path use).
        limit (int | None): If set, return only the most recent `limit` entries.
        redacted_only (bool): Skip entries recorded before credentials were redacted.

    Returns:
        list: A list of history entry dictionaries (each typically contains keys such as `sql`, `ts`/`timestamp`, and `user`).
    """
    if not _valid_history_server(server):
        return []
    history = _load_cached(_history_path(server))
    if redacted_only:
        history = [e for e in history if e.get('redacted')]
    if limit:
        return history[-limit:]
    return history


def clear_query_history(server):
    """
    Remove the stored per-server query history file.

    Validates the provided server name; if valid and a history file exists for that server, deletes the file. If the server name is invalid or no history file exists, no action is taken.

    Parameters:
        server (str): Server identifier used to locate the history file (filename is "<server>.json" in the history directory).
    """
    if not _valid_history_server(server):
        return
    directory = _history_dir()
    if not os.path.isdir(directory):
        return
    path = _history_path(server)
    # Same lock as append_query_history, or an append that had already read
    # the file would write the old history back after the clear.
    with open(os.path.join(directory, f'{server}.lock'), 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if os.path.exists(path):
            os.remove(path)
