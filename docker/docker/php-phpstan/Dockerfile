ARG PHP_PHPSTAN_VERSION=""
# make phpstan ps=<version> (php-phpstan-ps service): the image whose /var/www/html holds that PrestaShop release,
# prestashop/prestashop:<version> for 1.7 and later; the default (this base, an empty /var/www/html) takes the zip.
ARG PS_RELEASE_IMAGE=ghcr.io/phpstan/phpstan:${PHP_PHPSTAN_VERSION}

FROM ghcr.io/phpstan/phpstan:${PHP_PHPSTAN_VERSION} AS base

# Default phpstan.neon template, stored outside the mount path. The entrypoint seeds it
# into the project config dir on first run; the project then owns and may override it.
RUN mkdir -p /opt/phpstan /tmp/phpstan/cache/
COPY /config/phpstan/phpstan.neon /opt/phpstan/phpstan.neon

RUN apk add --no-cache git bash make jq

COPY /docker/php-phpstan/entrypoint.sh /usr/local/bin/entrypoint.sh
COPY /docker/php-phpstan/prestashop-constants.php /opt/phpstan/prestashop-constants.php
RUN chmod +x /usr/local/bin/entrypoint.sh

COPY /docker/php-phpstan/generate-report.sh /usr/local/bin/generate-report.sh
RUN chmod +x /usr/local/bin/generate-report.sh

COPY /docker/php-phpstan/Makefile /phpstan/Makefile
WORKDIR /phpstan

FROM base AS env-local
FROM base AS env-prod
FROM base AS env-stage

# make phpstan ps=<version>: the base with a PrestaShop release as /var/www/html, the shop's own modules/, override/
# and themes/ mounted over it at run time. var/ and cache/ stay writable here (a bootstrapped core autoloader writes
# its class index), unlike the shop's read-only mount.
FROM ${PS_RELEASE_IMAGE} AS prestashop-release
FROM base AS prestashop
ARG PS_TARGET_VERSION=''
COPY --from=prestashop-release /var/www/html /var/www/html
RUN set -eu; cd /var/www/html; \
    if [ ! -f index.php ]; then \
        url="https://github.com/PrestaShop/PrestaShop/releases/download/${PS_TARGET_VERSION}/prestashop_${PS_TARGET_VERSION}.zip"; \
        mkdir -p /tmp/ps; curl -fsSL "$url" -o /tmp/ps/release.zip; \
        echo "PrestaShop ${PS_TARGET_VERSION} release sha256: $(sha256sum /tmp/ps/release.zip | cut -d' ' -f1)"; \
        cd /tmp/ps && unzip -q release.zip; \
        if [ -f prestashop.zip ]; then unzip -q prestashop.zip -d /var/www/html; \
        elif [ -d prestashop ]; then cp -a prestashop/. /var/www/html/; \
        else echo 'Unknown PrestaShop release layout' >&2; exit 1; fi; \
        cd / && rm -rf /tmp/ps; \
    fi; \
    test -d /var/www/html/classes; \
    mkdir -p /var/www/html/modules /var/www/html/override /var/www/html/themes; \
    echo "${PS_TARGET_VERSION}" > /opt/phpstan/prestashop-version
