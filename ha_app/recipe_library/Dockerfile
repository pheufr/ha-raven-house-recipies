# Home Assistant base image with Python on Alpine, published for aarch64 and amd64.
# Supervisor no longer supplies BUILD_FROM, so the base image is named and pinned here.
FROM ghcr.io/home-assistant/base-python:3.13-alpine3.23-2026.12.0

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# `app/` is produced by scripts/package_ha_app.py: the application wheel and its hash-locked dependencies.
# Dependencies go in their own layer so that an update to the app alone does not reinstall them.
COPY app/requirements.txt /tmp/app/requirements.txt
RUN pip install --require-hashes --only-binary=:all: -r /tmp/app/requirements.txt

COPY app/*.whl /tmp/app/
RUN pip install --no-deps /tmp/app/*.whl && rm -rf /tmp/app

COPY run.sh /run.sh
RUN chmod a+x /run.sh

ARG BUILD_VERSION=dev
LABEL \
    io.hass.version="${BUILD_VERSION}" \
    io.hass.type="app" \
    io.hass.arch="aarch64|amd64"

# /health answers on loopback only for this check; everything else is reachable solely through Ingress.
HEALTHCHECK --interval=60s --timeout=5s --start-period=20s --retries=3 \
    CMD python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8099/health', timeout=4)"

CMD ["/run.sh"]
