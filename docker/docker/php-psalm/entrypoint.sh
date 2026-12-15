#!/bin/sh
# Psalm with the project's config/psalm/psalm.xml, run from the shop root (paths in psalm.xml are relative to it).
set -e
CONFIG=/tmp/psalm/config
CACHE=/tmp/psalm/cache

mkdir -p "$CACHE/prestashop"
# The Makefile selects baseline.xml independently for both Psalm and the reason check.
if ! grep -q " $CONFIG " /proc/self/mountinfo; then
    echo "[warn] The environment repository has no config/psalm/: the default psalm.xml runs and nothing is kept." \
         "Create the directory to own the configuration and the baseline."
    CONFIG=/opt/psalm
elif [ ! -w "$CONFIG" ] || ! grep -q " $CONFIG rw[, ]" /proc/self/mountinfo; then
    if [ ! -f "$CONFIG/psalm.xml" ]; then
        CONFIG=/opt/psalm
    fi
else
    for file in psalm.xml baseline.xml; do
        if [ ! -f "$CONFIG/$file" ]; then
            cp "/opt/psalm/$file" "$CONFIG/$file"
            echo "[init] Generated $file in $CONFIG/ (config/psalm/ of the environment repository)"
        fi
    done
fi
# PrestaShop's runtime aliases (class Tools extends ToolsCore {}), without the classes the shop overrides. Read as
# code (extraFiles), not as a stub: a stub class whose parent is the project's override is never analysed.
php /opt/psalm/prestashop-aliases.php /var/www/html > "$CACHE/prestashop/aliases.php"

cd /var/www/html
# The project's PHP_VERSION is what the code must run on; Psalm itself runs on its own PHP.
exec php /usr/local/bin/psalm.phar --config="$CONFIG/psalm.xml" ${PSALM_PHP_VERSION_TARGET:+--php-version="$PSALM_PHP_VERSION_TARGET"} "$@"
