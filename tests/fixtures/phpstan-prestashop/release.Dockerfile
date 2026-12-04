# A stand-in for prestashop/prestashop:<version> in tests/test_php_lint.py: its /var/www/html is the "target release".
FROM scratch
COPY release/ /var/www/html/
