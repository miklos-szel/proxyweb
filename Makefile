basedir = /usr/local/proxyweb

# Build configuration — override on the command line as needed:
#   PLATFORM  target architecture (default: linux/amd64)
#             e.g. make proxyweb-build PLATFORM=linux/arm64
#   TAG       Docker image tag (default: latest)
#             e.g. make proxyweb-build TAG=1.2.3
PLATFORM ?= linux/amd64
TAG ?= latest

proxyweb-build:
	docker build --platform $(PLATFORM) -t proxyweb/proxyweb:$(TAG) .

proxyweb-build-nocache:
	docker build --platform $(PLATFORM) --no-cache -t proxyweb/proxyweb:$(TAG) .

proxyweb-run-local: proxyweb-build
	docker run -h proxyweb --name proxyweb --network="host" -d proxyweb/proxyweb:$(TAG)

proxyweb-run: proxyweb-build
	docker run -h proxyweb --name proxyweb -p 5000:5000 -d proxyweb/proxyweb:$(TAG)

proxyweb-run-mappedconf:
	docker run --mount type=bind,source="`pwd`/config",target="/app/config" -h proxyweb --name proxyweb --network="host" -d proxyweb/proxyweb:$(TAG)

proxyweb-run-mapped: proxyweb-build
	docker run --mount type=bind,source="`pwd`/",target="/app/" -h proxyweb --name proxyweb -p 5000:5000  -d proxyweb/proxyweb:$(TAG)

proxyweb-login: proxyweb-run
	docker exec -it proxyweb bash

proxyweb-pull:
	docker pull proxyweb/proxyweb:$(TAG)

proxyweb-push:
	docker push proxyweb/proxyweb:$(TAG)

proxyweb-destroy:
	docker stop proxyweb && docker rm proxyweb

proxyweb-sync:
	./sync_to_container.sh

.PHONY: install uninstall proxyweb-start proxyweb-stop test-unit

install:
	@test "$$(id -u)" -eq 0 || { echo "Error: 'make install' must be run as root (e.g. sudo make install)" >&2; exit 1; }
	id -u proxyweb >/dev/null 2>&1 || useradd -r -U -s /usr/sbin/nologin -d $(basedir) -M proxyweb
	DEBIAN_FRONTEND=noninteractive apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y python3-venv default-mysql-client
	mkdir -p $(basedir)/config $(basedir)/data/history
	install -m 644 app.py config_store.py security.py query_history.py static_files.py mdb.py oidc.py wsgi.py requirements.txt CHANGELOG.md $(basedir)/
	rm -rf $(basedir)/templates $(basedir)/static
	cp -r templates static $(basedir)/
	chmod -R a+rX $(basedir)/templates $(basedir)/static
	if [ ! -f $(basedir)/config/config.yml ]; then \
		cp config/config.yml $(basedir)/config/config.yml; \
	fi
	if grep -Eq "^[[:space:]]+SECRET_KEY: [\"']?12345678901234567890[\"']?([[:space:]]+#.*)?[[:space:]]*$$" $(basedir)/config/config.yml; then \
		secret_key=$$(python3 -c 'import secrets; print(secrets.token_hex(16))'); \
		sed -i -E "s|^([[:space:]]+SECRET_KEY:) [\"']?12345678901234567890[\"']?([[:space:]]+#.*)?[[:space:]]*$$|\1 $${secret_key}|" $(basedir)/config/config.yml; \
	fi
	if [ -f .env ] && [ ! -e $(basedir)/.env ]; then install -m 600 .env $(basedir)/.env; fi
	chown -R proxyweb:$$(id -gn proxyweb) $(basedir)/config $(basedir)/data
	chmod 600 $(basedir)/config/config.yml
	python3 -m venv $(basedir)
	$(basedir)/bin/pip3 install --upgrade -r $(basedir)/requirements.txt
	cp misc/proxyweb.service /etc/systemd/system/proxyweb.service
	systemctl daemon-reload
	systemctl enable proxyweb
	systemctl restart proxyweb
	systemctl --no-pager status proxyweb

uninstall:
	@test "$$(id -u)" -eq 0 || { echo "Error: 'make uninstall' must be run as root (e.g. sudo make uninstall)" >&2; exit 1; }
	-systemctl stop proxyweb
	-systemctl disable proxyweb
	-rm -f /etc/systemd/system/proxyweb.service
	-systemctl daemon-reload
	-userdel proxyweb
	-rm -rf $(basedir)

proxyweb-start:
	systemctl start proxyweb

proxyweb-stop:
	systemctl stop proxyweb

test-unit:
	python3 -m unittest discover -s test/unit -v


