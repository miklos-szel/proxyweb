"""Private configuration snapshots, generation checks and recovery."""
from datetime import datetime, timezone
import fcntl
import hmac
import re
from pathlib import Path
import yaml

import mdb
import security


class Conflict(Exception):
    pass


def revision(content, key):
    """Keyed fingerprint of the config text; the browser sends it back on
    save so a concurrent change is detected (HTTP 409)."""
    return hmac.digest(str(key).encode(), content.encode(), 'sha256').hex()


def snapshots(path):
    directory = Path(path).parent / 'backups'
    return sorted(directory.glob('config-*.yml'), reverse=True)


def save(path, content, key, expected=None):
    mdb.validate_config(content)
    cfg = mdb._apply_env_overrides(yaml.safe_load(content), verbose=False)
    security.signing_key(cfg, warn=False)  # an empty key would stop the next start
    for name, server in cfg['servers'].items():
        if not isinstance(server, dict) or server.get('environment', 'auto') not in (
                'auto', 'development', 'staging', 'production', 'test'):
            raise mdb.ConfigValidationError(f'Invalid server or environment for {name}')
    directory = Path(path).parent / 'backups'
    directory.mkdir(mode=0o700, exist_ok=True)
    with (directory / '.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        current = Path(path).read_text()
        if expected is not None and revision(current, key) != expected:
            raise Conflict
        stamp = datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S-%f')
        mdb.atomic_write(str(directory / f'config-{stamp}.yml'), current)
        mdb.atomic_write(str(path) + '.bak', current)
        mdb.atomic_write(str(path), content)
        mdb.invalidate_config_cache(path)
        for old in snapshots(path)[10:]:
            old.unlink(missing_ok=True)
    return revision(content, key)


def dsn_list(cfg, name):
    """The DSN entries of server ``name``. An empty ``servers:``, server or
    ``dsn:`` block parses as None, which must not crash the settings editor
    (it is how a broken file gets fixed)."""
    server = (cfg.get('servers') or {}).get(name)
    dsns = server.get('dsn') if isinstance(server, dict) else None
    return dsns if isinstance(dsns, list) else []


def masked(cfg):
    """The caller supplies a private copy of file-only settings."""
    for name in ('admin_password', 'readonly_password'):
        cfg['auth'][name] = ''
    if cfg['auth'].get('okta'):
        cfg['auth']['okta']['client_secret'] = ''
    cfg['flask']['SECRET_KEY'] = ''
    for name in cfg.get('servers') or {}:
        for dsn in dsn_list(cfg, name):
            if isinstance(dsn, dict):
                dsn['passwd'] = ''
    return cfg


def preserve_secrets(form, cfg):
    form.setdefault('auth_readonly_user', cfg['auth'].get('readonly_user', 'readonly'))
    for section, key in [('auth', 'admin_password'), ('auth', 'readonly_password'), ('flask', 'SECRET_KEY')]:
        field = f'{section}_{key}'
        if not form.get(field):
            form[field] = cfg[section].get(key, '')
    for field in [f for f in form if f.endswith('_tls')]:
        del form[field]  # set below from the stored file only
    # JSON object keys may arrive in a different order than in the YAML file.
    for field, name in list(form.items()):
        match = re.fullmatch(r'server_(\d+)_name', field)
        if not match:
            continue
        i = match.group(1)
        source = form.get(f'server_{i}_source', name)
        for j, dsn in enumerate(dsn_list(cfg, source)):
            prefix = f'server_{i}_dsn_{j}_'
            if not isinstance(dsn, dict) or prefix + 'host' not in form:
                continue
            # The editor has no TLS fields: without this a save dropped them
            # and later connections were silently unprotected.
            form[prefix + 'tls'] = mdb.tls_options(dsn)
            if form.get(prefix + 'passwd'):
                continue
            if all(str(dsn.get(k, '')) == form.get(prefix + k, '') for k in ('host', 'port', 'user')):
                form[prefix + 'passwd'] = dsn.get('passwd', '')
            elif dsn.get('passwd'):
                raise mdb.ConfigValidationError('Re-enter the password for the changed host, port or user.')
