"""Versioned URLs, long caching and gzip for everything under ``static/``.

Only static files are compressed: a page holds the session's CSRF token next to
request-controlled text, and compressing the two together can leak the token
(BREACH)."""
import functools
import gzip
import hashlib
import os

from flask import request, url_for

COMPRESSIBLE = ('.css', '.js', '.svg')


@functools.lru_cache(maxsize=256)
def _digest(path, mtime_ns, size):
    with open(path, 'rb') as f:
        return hashlib.sha256(f.read()).hexdigest()[:12]


@functools.lru_cache(maxsize=64)
def _gzipped(path, mtime_ns, size):
    with open(path, 'rb') as f:
        return gzip.compress(f.read(), 6, mtime=0)


def _signature(app, filename):
    path = os.path.join(app.static_folder, filename)
    stat = os.stat(path)
    return path, stat.st_mtime_ns, stat.st_size


def install(app):
    @app.template_global()
    def asset(filename):
        """URL of a static file that changes whenever its content does."""
        return url_for('static', filename=filename, v=_digest(*_signature(app, filename)))

    @app.after_request
    def static_headers(response):
        if request.endpoint != 'static' or response.status_code not in (200, 304):
            return response
        filename = request.view_args['filename']
        try:
            signature = _signature(app, filename)
            # Only the current version may be cached for good: during an upgrade
            # an old worker can be asked for the new URL.
            if request.args.get('v') == _digest(*signature):
                response.headers['Cache-Control'] = 'public, max-age=31536000, immutable'
            if not filename.endswith(COMPRESSIBLE):
                return response
            response.vary.add('Accept-Encoding')
            if (response.status_code == 200 and request.method == 'GET' and 'Range' not in request.headers
                    and request.accept_encodings['gzip'] > 0):
                body = _gzipped(*signature)
                if hasattr(response.response, 'close'):
                    response.response.close()  # the open file being replaced
                response.direct_passthrough = False
                response.set_data(body)
                response.headers['Content-Encoding'] = 'gzip'
                response.headers.pop('Accept-Ranges', None)
                tag, _ = response.get_etag()
                if tag:
                    response.set_etag(tag, weak=True)
        except OSError:
            pass  # replaced or removed meanwhile: serve the plain response
        return response
