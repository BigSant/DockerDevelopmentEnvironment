# make php-lint's second half (php-lint-compat service): PHP_CodeSniffer with the PHPCompatibility standard, and the
# runner that walks config/php-lint/scope.txt, reads both halves' results and applies the baseline (setup-php-lint).
# It runs on its own PHP (PHP_LINT_TOOL_PHP_VERSION); the code is checked for the target version (testVersion), so
# one image serves every project. The first half, php -l, needs the target PHP itself (Dockerfile beside this one).
ARG PHP_LINT_TOOL_PHP_VERSION=""

FROM php:${PHP_LINT_TOOL_PHP_VERSION}-cli-alpine AS base

ARG PHPCS_VERSION
ARG PHPCS_SHA256
ARG PHPCOMPATIBILITY_VERSION
ARG PHPCOMPATIBILITY_SHA256
ARG PHPCSUTILS_VERSION
ARG PHPCSUTILS_SHA256
# Named in the report.
ENV PHPCOMPATIBILITY_VERSION=${PHPCOMPATIBILITY_VERSION}

# pcntl: phpcs --parallel.
RUN docker-php-ext-install -j"$(nproc)" pcntl \
    && echo 'memory_limit=-1' > /usr/local/etc/php/conf.d/php-lint.ini

# Every download pinned by version and sha256; the standards are the release source trees phpcs reads directly.
RUN set -eu; mkdir -p /opt/php-lint/standards; cd /tmp; \
    curl -fsSLo /usr/local/bin/phpcs.phar \
        "https://github.com/PHPCSStandards/PHP_CodeSniffer/releases/download/${PHPCS_VERSION}/phpcs.phar"; \
    echo "${PHPCS_SHA256}  /usr/local/bin/phpcs.phar" | sha256sum -c -; \
    curl -fsSLo compat.tar.gz \
        "https://github.com/PHPCompatibility/PHPCompatibility/archive/refs/tags/${PHPCOMPATIBILITY_VERSION}.tar.gz"; \
    echo "${PHPCOMPATIBILITY_SHA256}  compat.tar.gz" | sha256sum -c -; \
    curl -fsSLo utils.tar.gz "https://github.com/PHPCSStandards/PHPCSUtils/archive/refs/tags/${PHPCSUTILS_VERSION}.tar.gz"; \
    echo "${PHPCSUTILS_SHA256}  utils.tar.gz" | sha256sum -c -; \
    tar -xzf compat.tar.gz -C /opt/php-lint/standards; tar -xzf utils.tar.gz -C /opt/php-lint/standards; \
    mv /opt/php-lint/standards/PHPCompatibility-* /opt/php-lint/standards/PHPCompatibility; \
    mv /opt/php-lint/standards/PHPCSUtils-* /opt/php-lint/standards/PHPCSUtils; \
    rm -rf compat.tar.gz utils.tar.gz /opt/php-lint/standards/*/Tests /opt/php-lint/standards/*/*/Tests; \
    php /usr/local/bin/phpcs.phar --config-set installed_paths \
        /opt/php-lint/standards/PHPCompatibility,/opt/php-lint/standards/PHPCSUtils; \
    php /usr/local/bin/phpcs.phar -i | grep -q PHPCompatibility; \
    chmod -R a+rX /opt/php-lint /usr/local/bin/phpcs.phar

# Defaults outside the mount path: the runner seeds them into the project's config/php-lint/ on first run.
COPY /config/php-lint/scope.txt /config/php-lint/baseline.json /opt/php-lint/
COPY /docker/php-lint/setup-php-lint /usr/local/bin/setup-php-lint
RUN chmod 0755 /usr/local/bin/setup-php-lint

WORKDIR /var/www/html

FROM base AS env-local
FROM base AS env-prod
FROM base AS env-stage
