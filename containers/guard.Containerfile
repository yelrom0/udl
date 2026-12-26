# The image for udl's own checks in a guard container (62.6): the same base digests as the
# top-level Containerfile, with uv, pnpm, node and the build tools `make check` needs.
FROM ghcr.io/astral-sh/uv:0.13.17@sha256:8378047194bd6f361220fb1a9af9cebb3f348ae967f2c7d5997d47fc3dd64fe9 AS uv
FROM ghcr.io/pnpm/pnpm:12.15.0@sha256:d6148daf3ad2af8fa4ecd1aa06db73da32b2e37f63088987eea2fb375ee7f320 AS pnpm
FROM node:26-slim@sha256:a74d637856659a6f5bb7e8e815a0c9c0be1901711ae0d0279c1e8a53e8d0c27e AS node
FROM python:3.14-slim@sha256:f184ac0582d6fbb935f7398493e0e2dc0a378afb0ee0ce9fe9cf42529e419f76 AS guard

ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update \
    && apt-get install -y --no-install-recommends git make build-essential ca-certificates \
       libstdc++6 curl wget libnotify-bin openssh-client openssh-server procps \
    && rm -rf /var/lib/apt/lists/*

RUN useradd -u 1000 -m -s /bin/sh udl \
    && ln -s /usr/local/bin/python3 /usr/bin/python3

COPY --from=uv /uv /usr/local/bin/uv
COPY --from=pnpm /opt/pnpm /opt/pnpm
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s /opt/pnpm/pnpm /usr/local/bin/pnpm

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_INSTALL_DIR=/opt/uv-python \
    XDG_CACHE_HOME=/cache \
    UV_CACHE_DIR=/cache/uv \
    PIP_CACHE_DIR=/cache/pip \
    npm_config_store_dir=/cache/pnpm

RUN uv python install 3.14.9
ENV UV_PYTHON_DOWNLOADS=never

WORKDIR /work
