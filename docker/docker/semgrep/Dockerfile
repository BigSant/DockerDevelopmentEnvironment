# Semgrep (official image, pinned) with setup's PrestaShop rules and the runner that adds the project's scope, rules
# and baseline (setup-semgrep). Runs offline: no metrics, no version check, no registry rules.
ARG SEMGREP_VERSION=""

FROM semgrep/semgrep:${SEMGREP_VERSION} AS base

COPY /docker/semgrep/rules/ /opt/semgrep/rules/
COPY /config/semgrep/scope.txt /config/semgrep/baseline.yml /opt/semgrep/
COPY /docker/semgrep/setup-semgrep /usr/local/bin/setup-semgrep
RUN chmod 0755 /usr/local/bin/setup-semgrep && chmod -R a+rX /opt/semgrep

# semgrep insists on the code at /src when it runs in Docker; HOME for its settings file as a non-root user.
WORKDIR /src
ENV HOME=/tmp SEMGREP_SEND_METRICS=off SEMGREP_ENABLE_VERSION_CHECK=0

FROM base AS env-local
FROM base AS env-prod
FROM base AS env-stage
