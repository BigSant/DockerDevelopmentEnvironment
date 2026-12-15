#!/bin/sh

set -e
config=/tmp/php-cs-fixer/config/.php-cs-fixer.php
if [ ! -f "$config" ]; then
    # BusyBox test -w can succeed on a read-only bind mount.
    if [ -w /tmp/php-cs-fixer/config ] && grep -q ' /tmp/php-cs-fixer/config rw[, ]' /proc/self/mountinfo; then
        cp /opt/php-cs-fixer/.php-cs-fixer.php "$config"
        echo "[init] Generated .php-cs-fixer.php in /tmp/php-cs-fixer/config/" >&2
    else
        config=/opt/php-cs-fixer/.php-cs-fixer.php
    fi
fi

exec php-cs-fixer --config="$config" "$@"
