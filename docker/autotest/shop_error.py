#!/usr/bin/env python3
"""What the shop said when make autotest-prepare's warm-up was not answered with 2xx/3xx: the message of the answer's
body and the error lines the shop's log got during the warm-up, trimmed and without secrets.

    <log lines> | SHOP_ERROR_SECRETS="<one value per line>" python3 shop_error.py BODY_FILE

BODY_FILE: what curl received (the answer's body). stdin: "<log file>: <line>" lines, the PrestaShop
ERROR/CRITICAL/ALERT/EMERGENCY lines php-fpm read from the shop's var/logs during the warm-up (autotest-prepare). The
values of SHOP_ERROR_SECRETS (the database and account passwords the run knows) and anything that looks like a
credential (password=, token:, a URL's user:password@) are printed as [redacted]. Always exits 0: a report, never a
second failure.
"""

import html
import os
import re
import sys

BODY_BYTES = 2 * 1024 * 1024
BODY_CHARS = 800
LINE_CHARS = 500
LOG_LINES = 15
CREDENTIAL = re.compile(r'(?i)\b(pass(?:word|wd)?|pwd|secret|token|api[_-]?key|authorization|cookie)'
                        r'(["\']?\s*(?:=>|[:=])\s*["\']?)[^\s"\'&,;<>)]+')
USERINFO = re.compile(r'(?i)\b([a-z][a-z0-9+.-]*://)[^/\s:@]+:[^/\s@]+@')
# Where a page that is not a Symfony error page names what went wrong (PHP's display_errors, an uncaught exception).
MARKER = re.compile(r'(Fatal error|Parse error|Uncaught|\[PrestaShop(?:Database)?Exception\]|request\.CRITICAL:|[A-Za-z\\]*Exception\b|Warning:|Notice:)')
# Fatal/critical errors that can appear even inside an HTTP 200 response body (after headers were sent, or display_errors).
FATAL_BODY = re.compile(
    r'(?:PHP\s+)?(?:Fatal|Parse)\s+error\s*:'
    r'|\bUncaught\s+(?:PHP\s+)?(?:Error|Exception|Throwable|[A-Za-z0-9_\\]+Exception)\b'
    r'|\[PrestaShop(?:Database)?Exception\]'
    r'|\brequest\.CRITICAL\s*:'
)


def redact(text, secrets):
    for secret in secrets:
        text = text.replace(secret, '[redacted]')
    text = CREDENTIAL.sub(r'\1\2[redacted]', text)
    return USERINFO.sub(r'\1[redacted]@', text)


def trim(text, limit):
    return text if len(text) <= limit else text[:limit - 3] + '...'


def plain_body(raw):
    """HTML body without script/style/tags, normalized to single spaces."""
    text = re.sub(r'(?is)<(script|style)\b.*?</\1\s*>', ' ', raw)
    return ' '.join(html.unescape(re.sub(r'(?s)<[^>]*>', ' ', text)).split())


def has_fatal_body(raw):
    """True when a response body holds a Symfony exception page or a PHP/PrestaShop fatal/critical error."""
    if re.search(r'(?is)<h1[^>]*exception-message[^>]*>', raw):
        return True
    return bool(FATAL_BODY.search(plain_body(raw)))


def body_message(raw):
    """The exception's message of a Symfony error page, else the text from PHP's own error marker, else the page's
    text; one line, without markup."""
    text = re.sub(r'(?is)<(script|style)\b.*?</\1\s*>', ' ', raw)
    found = re.search(r'(?is)<h1[^>]*exception-message[^>]*>(.*?)</h1>', text)
    text = found.group(1) if found else text
    text = ' '.join(html.unescape(re.sub(r'(?s)<[^>]*>', ' ', text)).split())
    if not found:
        marker = MARKER.search(text)
        if marker:
            text = text[marker.start():]
    return text


def read_body(path):
    try:
        with open(path, 'rb') as handle:
            raw = handle.read(BODY_BYTES).decode('utf-8', errors='replace')
    except OSError:
        return ''
    # curl's -w adds the HTTP code as the last line: not part of the body.
    return raw.rsplit('\n', 1)[0] if '\n' in raw else ''


def main(argv):
    if len(argv) >= 3 and argv[1] == '--check-body':
        return 1 if has_fatal_body(read_body(argv[2])) else 0
    secrets = [value for value in os.environ.get('SHOP_ERROR_SECRETS', '').split('\n') if len(value) >= 4]
    raw = read_body(argv[1]) if len(argv) >= 2 else ''
    message = redact(body_message(raw), secrets)
    print(f"autotest-prepare: the shop's answer: {trim(message, BODY_CHARS) if message else '(an empty body)'}")
    lines = [line.rstrip('\r') for line in sys.stdin.read().splitlines() if line.strip()][-LOG_LINES:]
    if lines:
        print("autotest-prepare: the shop's error log during the warm-up (var/logs, last lines):")
        for line in lines:
            print('  ' + trim(redact(line, secrets), LINE_CHARS))
    else:
        print("autotest-prepare: the shop's var/logs got no ERROR or CRITICAL line during the warm-up")
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
