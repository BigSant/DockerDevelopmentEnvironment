#!/bin/sh

# Copy phpstan.neon to mounted volume if it doesn't exist yet
if [ ! -f /tmp/phpstan/config/phpstan.neon ]; then
    cp /opt/phpstan/phpstan.neon /tmp/phpstan/config/phpstan.neon
    echo "[init] Generated phpstan.neon in /tmp/phpstan/config/"
fi

CONFIG=/tmp/phpstan/config/phpstan.neon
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

exec phpstan analyse --configuration="$CONFIG" "$@"
