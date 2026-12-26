# Base images are pinned by digest: a rebuild of an old commit uses the same bases.
FROM ghcr.io/astral-sh/uv:0.13.17@sha256:8378047194bd6f361220fb1a9af9cebb3f348ae967f2c7d5997d47fc3dd64fe9 AS uv
FROM ghcr.io/pnpm/pnpm:12.15.0@sha256:d6148daf3ad2af8fa4ecd1aa06db73da32b2e37f63088987eea2fb375ee7f320 AS pnpm

# The web UI is package data: build the shell and the built-in UI plugins first.
FROM node:26-slim@sha256:a74d637856659a6f5bb7e8e815a0c9c0be1901711ae0d0279c1e8a53e8d0c27e AS web
WORKDIR /src
COPY --from=pnpm /opt/pnpm /opt/pnpm
RUN ln -s /opt/pnpm/pnpm /usr/local/bin/pnpm
COPY web ./web
RUN mkdir -p src/udl/interfaces/web src/udl/plugins/apps/orch \
    && pnpm -C web install --frozen-lockfile \
    && pnpm -C web build

# Install udl and its runtime dependencies (the postgres extra, no dev tools, no browser) into
# /app/.venv. Dependencies are installed first, so a source-only rebuild is quick; the web
# build is put in place before the final install so it is included in the package.
FROM python:3.14-slim@sha256:f184ac0582d6fbb935f7398493e0e2dc0a378afb0ee0ce9fe9cf42529e419f76 AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv
WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --locked --no-dev --no-install-project --extra postgres
COPY src ./src
COPY --from=web /src/src/udl/interfaces/web/dist ./src/udl/interfaces/web/dist
COPY --from=web /src/src/udl/plugins/apps/orch/ui ./src/udl/plugins/apps/orch/ui
RUN uv sync --locked --no-dev --no-editable --extra postgres \
    && chmod -R a-w /app

FROM python:3.14-slim@sha256:f184ac0582d6fbb935f7398493e0e2dc0a378afb0ee0ce9fe9cf42529e419f76 AS runtime
ARG UDL_REVISION=unknown
LABEL org.opencontainers.image.source="https://github.com/yelrom0/udl" \
      org.opencontainers.image.revision="${UDL_REVISION}"
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/app/.venv/bin:$PATH" \
    HOME=/data \
    XDG_CONFIG_HOME=/data \
    XDG_DATA_HOME=/data
# The SSH client and git (no SSH server): from Debian's snapshot at a fixed date, by exact
# version, checked by the archive's own keyring. python:3.14-slim already has CA certificates,
# and git brings git-remote-https for HTTPS. No package list or cache stays in the image.
RUN echo "deb [signed-by=/usr/share/keyrings/debian-archive-keyring.gpg] https://snapshot.debian.org/archive/debian/20261201T000000Z/ trixie main" > /etc/apt/sources.list \
    && rm -f /etc/apt/sources.list.d/* \
    && apt-get update -o Acquire::Languages=none \
    && apt-get install --no-install-recommends -y openssh-client=1:10.0p1-7+deb13u4 git=1:2.47.3-0+deb13u1 \
    && rm -rf /var/lib/apt/lists/* /var/cache/apt/archives/*.deb /var/cache/apt/archives/partial/* \
    && ssh -V \
    && git --version
# A fixed uid/gid: restored files keep their owner, so the number must never change.
RUN groupadd --gid 10001 udl \
    && useradd --uid 10001 --gid 10001 --home-dir /data --no-create-home --shell /usr/sbin/nologin udl \
    && mkdir -p /data/udl /data/.ssh \
    && chown 10001:10001 /data /data/udl /data/.ssh \
    && chmod 0750 /data/udl \
    && chmod 0700 /data/.ssh
WORKDIR /app
COPY --from=build /app/.venv /app/.venv
USER 10001:10001
EXPOSE 8765
VOLUME ["/data"]
HEALTHCHECK --interval=10s --timeout=5s --start-period=10s --retries=6 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/readyz', timeout=2)"]
ENTRYPOINT ["udl"]
CMD ["serve", "--host", "0.0.0.0"]
