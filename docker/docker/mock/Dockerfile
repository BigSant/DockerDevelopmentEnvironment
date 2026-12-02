# ENV=test's outside-service simulator (project_mock): WireMock by version (docker/.env) and digest, so a test session
# that builds without the internet finds exactly the image it was checked with. A new version needs its digest here.
ARG WIREMOCK_VERSION=""
ARG WIREMOCK_DIGEST=sha256:0d4ecb3e4dc8213fd7a4d37d6a78f6e6b553a6d2e15bd51b0999781282ac61b3
FROM wiremock/wiremock:${WIREMOCK_VERSION}@${WIREMOCK_DIGEST} AS base

FROM base AS env-local
FROM base AS env-prod
FROM base AS env-stage
