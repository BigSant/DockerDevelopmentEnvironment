#!/bin/sh

CONFIG=/tmp/phpstan/config/phpstan.neon
# Copy phpstan.neon to mounted volume if it doesn't exist yet (unless mounted read-only)
if [ ! -f "$CONFIG" ]; then
    if [ -w /tmp/phpstan/config ] && grep -q ' /tmp/phpstan/config rw[, ]' /proc/self/mountinfo; then
        cp /opt/phpstan/phpstan.neon "$CONFIG" || exit 1
        # stderr: stdout is the JSON report of make test kind=phpstan
        echo "[init] Generated phpstan.neon in /tmp/phpstan/config/" >&2
    else
        CONFIG=/opt/phpstan/phpstan.neon
        echo "[info] Using the default phpstan.neon" >&2
    fi
fi
# make phpstan ps=<version>: the project's configuration as it is, with its own cache directory and without failing on
# a baseline entry the other release no longer produces.
if [ -n "${PHPSTAN_PS_VERSION:-}" ]; then
    mkdir -p "$PHPSTAN_REPORT_DIR/tmp"
    cat > "$PHPSTAN_REPORT_DIR/phpstan.neon" <<NEON
includes:
    - $CONFIG
parameters:
    tmpDir: $PHPSTAN_REPORT_DIR/tmp
    reportUnmatchedIgnoredErrors: false
NEON
    CONFIG="$PHPSTAN_REPORT_DIR/phpstan.neon"
fi

# The shop's run-time constants (_DB_PREFIX_, _MYSQL_ENGINE_, the theme and URI ones) as dynamic constants, for
# every project's configuration as it is (prestashop-constants.php).
CONSTANTS=/tmp/phpstan-prestashop
if php /opt/phpstan/prestashop-constants.php /var/www/html "$CONSTANTS" > /dev/null; then
    cat > "$CONSTANTS/phpstan.neon" <<NEON
includes:
    - $CONFIG
    - $CONSTANTS/constants.neon
NEON
    CONFIG="$CONSTANTS/phpstan.neon"
fi

exec phpstan analyse --configuration="$CONFIG" "$@"
