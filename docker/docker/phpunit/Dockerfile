# syntax=docker/dockerfile:1.7
# setup's PHPUnit when neither a module nor the shop brings one (project_testing.setup_phpunit): one pinned PHPUnit phar
# per image, fetched when the image is built and checked against its SHA-256 (PHPUNIT_SHA256), never at run time.
# The image holds only the file; make phpunit copies it into the ENV=test copy (.setup-tools/) and runs it in php-fpm.
FROM scratch
ARG PHPUNIT_VERSION
ARG PHPUNIT_SHA256
ADD --checksum=sha256:${PHPUNIT_SHA256} https://phar.phpunit.de/phpunit-${PHPUNIT_VERSION}.phar /phpunit.phar
