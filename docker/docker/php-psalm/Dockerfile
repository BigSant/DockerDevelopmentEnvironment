# Psalm runs on its own PHP (PSALM_PHP_VERSION); it analyses the code for the project's PHP_VERSION
# (--php-version, see entrypoint.sh), so one image serves every project.
ARG PSALM_PHP_VERSION=""

FROM php:${PSALM_PHP_VERSION}-cli-alpine AS base

ARG PSALM_VERSION
ARG PSALM_SHA256

# pcntl: Psalm's --threads. make, jq: the task Makefile and its reports.
RUN apk add --no-cache make jq \
    && docker-php-ext-install -j"$(nproc)" pcntl \
    && echo 'memory_limit=-1' > /usr/local/etc/php/conf.d/psalm.ini

RUN curl -fsSLo /usr/local/bin/psalm.phar \
        "https://github.com/vimeo/psalm/releases/download/${PSALM_VERSION}/psalm.phar" \
    && echo "${PSALM_SHA256}  /usr/local/bin/psalm.phar" | sha256sum -c - \
    && php /usr/local/bin/psalm.phar --version

# Defaults outside the mount path: the entrypoint seeds them into the project's config/psalm/ on first run.
RUN mkdir -p /opt/psalm/stubs /tmp/psalm/config /tmp/psalm/cache && chmod 1777 /tmp/psalm /tmp/psalm/config /tmp/psalm/cache
COPY /config/psalm/psalm.xml /config/psalm/baseline.xml /opt/psalm/
COPY /docker/php-psalm/stubs/prestashop.phpstub /opt/psalm/stubs/prestashop.phpstub
COPY /docker/php-psalm/prestashop-aliases.php /docker/php-psalm/baseline-reasons.php /opt/psalm/

COPY /docker/php-psalm/entrypoint.sh /usr/local/bin/entrypoint.sh
RUN chmod +x /usr/local/bin/entrypoint.sh

COPY /docker/php-psalm/Makefile /psalm/Makefile
WORKDIR /psalm
# Psalm's cache (XDG_CACHE_HOME/psalm) beside the reports, kept between runs.
ENV XDG_CACHE_HOME=/tmp/psalm/cache

FROM base AS env-local
FROM base AS env-prod
FROM base AS env-stage
