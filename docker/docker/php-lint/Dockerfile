# make php-lint's first half (php-lint service): php -l with the PHP the code must run on, the project's PHP_VERSION
# or make php-lint php=<x.y> (PHP_LINT_VERSION). Only the official CLI image and setup's small loop: one image per
# PHP version, shared by every project. PHPCompatibility and the report are compat.Dockerfile's php-lint-compat.
ARG PHP_LINT_VERSION=""

FROM php:${PHP_LINT_VERSION}-cli-alpine AS base

COPY /docker/php-lint/setup-php-syntax /usr/local/bin/setup-php-syntax
RUN chmod 0755 /usr/local/bin/setup-php-syntax

WORKDIR /var/www/html

FROM base AS env-local
FROM base AS env-prod
FROM base AS env-stage
