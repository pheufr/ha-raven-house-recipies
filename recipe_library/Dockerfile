# Recipe Library app image.
#
# Built from the repository root, so it needs nothing prepared beforehand:
#
#     docker build -f recipe_library/Dockerfile -t recipe-library .
#
# Releases are built this way by GitHub Actions for aarch64 and amd64 and published to GHCR.
# Home Assistant installs that published image (see `image` in config.yaml); it does not build this file.
# The base image is named and pinned here because Supervisor no longer supplies BUILD_FROM.

FROM ghcr.io/home-assistant/base-python:3.13-alpine3.23-2026.12.0 AS build

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /src
COPY requirements-build.txt ./
RUN pip install --require-hashes --only-binary=:all: -r requirements-build.txt

COPY pyproject.toml README.md ./
COPY src ./src
COPY schema ./schema
RUN pip wheel --no-deps --no-build-isolation --wheel-dir /wheels .


FROM ghcr.io/home-assistant/base-python:3.13-alpine3.23-2026.12.0 AS runtime

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# Dependencies go in their own layer so that a new app version does not download them again.
COPY requirements.txt /tmp/requirements.txt
RUN pip install --require-hashes --only-binary=:all: -r /tmp/requirements.txt \
    && rm /tmp/requirements.txt

COPY --from=build /wheels/ /tmp/wheels/
RUN pip install --no-deps /tmp/wheels/*.whl && rm -rf /tmp/wheels

# Where run.sh is, relative to the build context. scripts/package_ha_app.py sets this to "." for a
# development build made from a self-contained folder.
ARG APP_DIR=recipe_library
COPY ${APP_DIR}/run.sh /run.sh
RUN chmod a+x /run.sh

ARG BUILD_VERSION=dev
ARG BUILD_REVISION=unknown
LABEL \
    io.hass.version="${BUILD_VERSION}" \
    io.hass.type="app" \
    io.hass.name="Recipe Library" \
    io.hass.description="Shared household recipe library" \
    io.hass.url="https://github.com/pheufr/ha-raven-house-recipies" \
    org.opencontainers.image.title="Recipe Library" \
    org.opencontainers.image.description="Shared household recipe library for Home Assistant" \
    org.opencontainers.image.source="https://github.com/pheufr/ha-raven-house-recipies" \
    org.opencontainers.image.version="${BUILD_VERSION}" \
    org.opencontainers.image.revision="${BUILD_REVISION}"

# /health answers on loopback only for this check; everything else is reachable solely through Ingress.
HEALTHCHECK --interval=60s --timeout=5s --start-period=20s --retries=3 \
    CMD python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8099/health', timeout=4)"

CMD ["/run.sh"]


# Home Assistant labels each image with the architecture it was built for, under its own name for it.
# BuildKit sets TARGETARCH to the platform being built, which selects the matching stage.
FROM runtime AS runtime-amd64
LABEL io.hass.arch="amd64"

FROM runtime AS runtime-arm64
LABEL io.hass.arch="aarch64"

FROM runtime-${TARGETARCH}
