FROM python:3.14-slim-bookworm
LABEL maintainer="contact@miklos-szel.com"
WORKDIR /app
# Debian's default-mysql-client (MariaDB client tools) is multi-arch; the code
# only uses mysql/mysqldump options both clients support.
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN apt-get update && apt-get install -y --no-install-recommends default-mysql-client \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --system --uid 10001 --user-group --home-dir /app --shell /usr/sbin/nologin proxyweb \
    && install -d -o proxyweb -g proxyweb -m 0700 /app/data /app/config
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY --chmod=644 *.py CHANGELOG.md LICENSE ./
COPY static/ static/
COPY templates/ templates/
RUN chmod -R a+rX templates static
COPY --chmod=755 misc/entry.sh ./
COPY --chown=proxyweb:proxyweb --chmod=600 config/config.yml config/
USER proxyweb
# Port written by entry.sh into the state directory (it may come from a
# mounted .env); a missing or empty file falls back to the environment.
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s CMD python -c "import os, urllib.request; read = lambda d: open(d + '/proxyweb.port').read().strip() if os.path.exists(d + '/proxyweb.port') else ''; port = read(os.getenv('PROXYWEB_STATE_DIR', '/app/data')) or read('/app/data') or os.getenv('WEBSERVER_PORT', '5000'); urllib.request.urlopen('http://127.0.0.1:' + port + '/login', timeout=3)"
ENTRYPOINT ["./entry.sh"]
