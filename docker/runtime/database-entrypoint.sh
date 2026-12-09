#!/bin/sh
# Render CORE derived settings and project MySQL/MariaDB drop-ins before the server reads them.
set -eu
sh /usr/local/bin/render-templates.sh \
    /etc/mysql/setup.d /etc/mysql/setup.r \
    /etc/mysql/project.d /etc/mysql/project.r \
    /etc/mysql/project.d.env /etc/mysql/project.r.env
# ENV=test only: disposable test database; never weaken crash-safety on local/stage/prod.
if [ "${SETUP_ENV:-}" = test ]; then
    cat > /etc/mysql/setup.r/zz-test.cnf <<'EOF'
[mysqld]
innodb_doublewrite = OFF
innodb_flush_log_at_trx_commit = 0
tmp_table_size = 128M
max_heap_table_size = 128M
EOF
else
    rm -f /etc/mysql/setup.r/zz-test.cnf
fi
exec docker-entrypoint.sh "$@"
