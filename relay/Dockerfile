# syntax=docker/dockerfile:1
# =========================================================================
# The flag relay's image (relay/, #2212).
#
# Build context is the REPOSITORY ROOT, so the relay and the Python SDK whose
# evaluator it answers with come from the same tree:
#
#   docker build -f relay/Dockerfile -t controlvar-relay:local .
#
# BuildKit reads relay/Dockerfile.dockerignore, the file beside this one, in
# place of the repository's .dockerignore: an allow-list of exactly what the
# COPY lines below take (backend/tests/unit/infrastructure/test_relay_image.py
# holds the two equal).
#
# Runtime contract:
#   USER        10001:10001, never root; it can write only its data directory
#   ENV         RELAY_LISTEN=0.0.0.0:8081
#               RELAY_DATA_DIR=/var/lib/controlvar-relay (0700, that user's)
#   ENTRYPOINT  python -m controlvar_relay, with no server flags of its own
#   HEALTHCHECK GET /health/live on RELAY_LISTEN's port
#   Settings    CONTROLVAR_API_URL and CONTROLVAR_SERVER_KEY at run time; the
#               image holds no key
# =========================================================================

ARG PYTHON_VERSION=3.11

# -------------------------------------------------------------------------
# Stage 1: builder -- the relay's hashed closure in a venv.
#
# relay/requirements.lock is relay/requirements.txt resolved with the API
# image's lock (backend/requirements/runtime.lock) as a constraint
# (`make lock-relay`), so every package here is one the API image ships, at
# the same version. --require-hashes refuses any artefact whose hash the lock
# does not record, and any dependency the lock does not pin.
# -------------------------------------------------------------------------
FROM python:${PYTHON_VERSION}-slim AS builder

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1

RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

COPY relay/requirements.lock /tmp/requirements.lock
RUN pip install --require-hashes -r /tmp/requirements.lock

# -------------------------------------------------------------------------
# Stage 2: runtime -- the image.
# -------------------------------------------------------------------------
FROM python:${PYTHON_VERSION}-slim AS runtime

ARG BUILD_DATE
ARG GIT_COMMIT
# The release tag, without its leading "v", as release.yml passes it. A plain
# `docker build` labels the image "0.0.0+unknown", a version no release
# carries (scripts/check_image_labels.py refuses it).
ARG VERSION=0.0.0+unknown

# Apache-2.0 AND MIT: the relay (relay/) is Apache-2.0 and the Python SDK it
# carries (sdk/python/controlvar, with its LICENSE) is MIT, as REUSE.toml
# and sdk/python/pyproject.toml say.
LABEL org.opencontainers.image.title="Controlvar flag relay" \
      org.opencontainers.image.description="Answers Controlvar SDK flag checks from the server's ruleset, also while the server is down, and forwards the other SDK requests" \
      org.opencontainers.image.licenses="Apache-2.0 AND MIT" \
      org.opencontainers.image.created="${BUILD_DATE}" \
      org.opencontainers.image.revision="${GIT_COMMIT}" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.source="https://github.com/Controlvar/controlvar" \
      org.opencontainers.image.url="https://github.com/Controlvar/controlvar"

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONSAFEPATH=1 \
    PYTHONPATH=/app \
    PATH="/opt/venv/bin:$PATH" \
    RELAY_LISTEN=0.0.0.0:8081 \
    RELAY_DATA_DIR=/var/lib/controlvar-relay

# Debian's updates, taken at build time, as backend/Dockerfile does and for its
# reason: the slim base lags Debian's security releases. OS_PACKAGES_REFRESHED
# is the UTC date every workflow build passes, so a cached copy of this layer
# is reused only by builds of the same day.
#
# Then the relay's user, a fixed uid and gid so a volume or a pod's
# securityContext can name them, and its data directory: 0700 and that
# user's, the only kind the relay accepts (RELAY_DATA_DIR). Then the base
# image's own packaging tools, which nothing here runs.
ARG OS_PACKAGES_REFRESHED=unset
RUN printf 'OS packages refreshed: %s\n' "${OS_PACKAGES_REFRESHED}" \
    && apt-get update && apt-get upgrade -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 relay \
    && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin relay \
    && install -d -o 10001 -g 10001 -m 0700 /var/lib/controlvar-relay \
    && rm -rf /usr/local/lib/python*/site-packages/setuptools \
              /usr/local/lib/python*/site-packages/setuptools-* \
              /usr/local/lib/python*/site-packages/pkg_resources \
              /usr/local/lib/python*/site-packages/wheel \
              /usr/local/lib/python*/site-packages/wheel-* \
              /usr/local/lib/python*/site-packages/pip \
              /usr/local/lib/python*/site-packages/pip-* \
              /usr/local/lib/python*/site-packages/_distutils_hack \
              /usr/local/lib/python*/site-packages/distutils-precedence.pth \
              /usr/local/bin/pip /usr/local/bin/pip3 /usr/local/bin/pip3.* \
              /usr/local/bin/wheel

# The venv, root's: the relay's user can read it and change nothing in it.
# Its packaging tools go too, and then that is proved: `rm -rf` on a path that
# does not exist exits 0, so each line above and here fails open without it.
COPY --from=builder /opt/venv /opt/venv
RUN rm -rf /opt/venv/lib/python*/site-packages/pip \
           /opt/venv/lib/python*/site-packages/pip-* \
           /opt/venv/lib/python*/site-packages/setuptools \
           /opt/venv/lib/python*/site-packages/setuptools-* \
           /opt/venv/lib/python*/site-packages/pkg_resources \
           /opt/venv/lib/python*/site-packages/wheel \
           /opt/venv/lib/python*/site-packages/wheel-* \
           /opt/venv/lib/python*/site-packages/_distutils_hack \
           /opt/venv/lib/python*/site-packages/distutils-precedence.pth \
           /opt/venv/bin/pip /opt/venv/bin/pip3 /opt/venv/bin/pip3.* \
    && set -eu \
    && for name in pip setuptools wheel pkg_resources _distutils_hack; do \
        found="$(find /opt/venv /usr/local/lib -maxdepth 4 -name "$name" -print -quit 2>/dev/null || true)"; \
        if [ -n "$found" ]; then \
            echo "the packaging toolchain survived removal: $found" >&2; \
            exit 1; \
        fi; \
    done \
    && if command -v pip >/dev/null 2>&1; then \
        echo "pip is still on PATH: $(command -v pip)" >&2; \
        exit 1; \
    fi

# The relay, and the Python SDK it imports `controlvar.evaluator` from, copied
# as source rather than installed: the SDK uses the standard library only, and
# a build from sdk/python would need a newer setuptools from PyPI than this
# base has. Root's, like the venv. The SDK's MIT licence goes with its code.
COPY relay/controlvar_relay /app/controlvar_relay
COPY sdk/python/controlvar /app/controlvar
COPY sdk/python/LICENSE /app/controlvar/LICENSE

# What must not be in the image: byte code, tests, requirements files and
# build files. The ignore file keeps them out of the context; this is what
# makes a reordered ignore file loud.
RUN set -eu; \
    for pattern in '*.pyc' '__pycache__' 'tests' 'test_*' 'requirements*' 'Dockerfile*' '.env*'; do \
        found="$(find /app -name "$pattern" -print -quit)"; \
        if [ -n "$found" ]; then \
            echo "the image ships $found, which it must not" >&2; \
            exit 1; \
        fi; \
    done; \
    test -f /app/controlvar_relay/__main__.py; \
    test -f /app/controlvar/evaluator.py

WORKDIR /app
USER 10001:10001
EXPOSE 8081

# /health/live only: it answers while the process serves. Readiness
# (/health/ready) turns 503 when the relay holds no usable ruleset, and a
# health check that read it would take the relay out of service during the
# server outage it exists for. The port is RELAY_LISTEN's, so a changed
# setting moves the check with it; no proxy, and no key.
HEALTHCHECK --interval=15s --timeout=5s --start-period=15s --retries=3 \
    CMD ["python", "-c", "import os, urllib.request; host, _, port = ((os.environ.get('RELAY_LISTEN') or '').strip() or '127.0.0.1:8081').rpartition(':'); host = host.strip('[]'); host = {'': '127.0.0.1', '0.0.0.0': '127.0.0.1', '::': '::1'}.get(host, host); host = '[%s]' % host if ':' in host else host; urllib.request.build_opener(urllib.request.ProxyHandler({})).open('http://%s:%s/health/live' % (host, port), timeout=4)"]

ENTRYPOINT ["python", "-m", "controlvar_relay"]
