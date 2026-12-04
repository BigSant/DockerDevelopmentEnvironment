# sqlmap (release tarball pinned by version and sha256) for make security-sqlmap: ENV=test only, see
# docker/project_security.py for the gate and setup-sqlmap for the runner's own checks.
ARG SQLMAP_PYTHON_VERSION=""

FROM python:${SQLMAP_PYTHON_VERSION}-alpine AS base

ARG SQLMAP_VERSION
ARG SQLMAP_SHA256

RUN wget -q -O /tmp/sqlmap.tar.gz "https://github.com/sqlmapproject/sqlmap/archive/refs/tags/${SQLMAP_VERSION}.tar.gz" \
    && echo "${SQLMAP_SHA256}  /tmp/sqlmap.tar.gz" | sha256sum -c - \
    && mkdir /opt/sqlmap && tar -xzf /tmp/sqlmap.tar.gz -C /opt/sqlmap --strip-components=1 \
    && rm /tmp/sqlmap.tar.gz && python3 /opt/sqlmap/sqlmap.py --version

COPY /docker/sqlmap/setup-sqlmap /usr/local/bin/setup-sqlmap
RUN chmod 0755 /usr/local/bin/setup-sqlmap
ENV HOME=/tmp
WORKDIR /tmp

FROM base AS env-local
FROM base AS env-prod
FROM base AS env-stage
