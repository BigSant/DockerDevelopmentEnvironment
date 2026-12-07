"""Shell scripts run on whatever awk the host has: Debian 12 and Ubuntu 22.04 ship mawk 1.3.4 20200120, which has no
regex intervals ({n}, {n,m}); a pattern with one silently matches nothing there (a Server OPS host's make
autotest-prepare: "docker compose config --hash returned no service hash", 2026-12-07)."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
AWK_PROGRAM = re.compile(r"""\bawk\b[^'\n]*'([^']*)'""")
INTERVAL = re.compile(r'/[^/\n]*\{[0-9]+(,[0-9]*)?\}[^/\n]*/')


def shell_files():
    for path in sorted((ROOT / 'docker').rglob('*')):
        if not path.is_file() or path.suffix in ('.py', '.php', '.json', '.yml', '.yaml', '.md', '.ts', '.js'):
            continue
        try:
            text = path.read_text(encoding='utf-8')
        except (UnicodeDecodeError, OSError):
            continue
        if path.suffix == '.sh' or text.startswith('#!') and ('bash' in text[:60] or 'sh' in text[:60]):
            yield path, text


class AwkPortability(unittest.TestCase):
    def test_no_awk_program_uses_a_regex_interval(self):
        found = []
        for path, text in shell_files():
            for m in AWK_PROGRAM.finditer(text):
                if INTERVAL.search(m.group(1)):
                    found.append(f'{path.relative_to(ROOT)}:{text.count(chr(10), 0, m.start()) + 1}: {m.group(1)[:80]}')
        self.assertEqual(found, [], 'awk regex intervals ({n}) match nothing on mawk 1.3.4 20200120: use length() and a '
                                    'character class instead')

    def test_the_rule_sees_an_interval(self):
        text = "x=$(awk 'NF == 2 && $2 ~ /^[0-9a-f]{64}$/ { print }' <<<\"$o\")"
        self.assertTrue(INTERVAL.search(AWK_PROGRAM.search(text).group(1)))


if __name__ == '__main__':
    unittest.main()
