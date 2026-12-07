"""The static-analysis services write reports and caches into the project's data directory: they run as the host user."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SERVICES = {
    'docker/docker/php-phpstan/docker-compose.yml': ('php-phpstan', 'php-phpstan-ps'),
    'docker/docker/php-psalm/docker-compose.yml': ('php-psalm',),
}


def service_block(text: str, name: str) -> str:
    match = re.search(rf'^  {re.escape(name)}:\n((?:    .*\n|\s*\n)*)', text, re.M)
    if not match:
        raise AssertionError(f'service {name} not found')
    return match.group(1)


class QaServiceUserTest(unittest.TestCase):
    def test_every_static_analysis_service_runs_as_the_host_user(self):
        for path, names in SERVICES.items():
            text = (ROOT / path).read_text()
            for name in names:
                with self.subTest(service=name):
                    self.assertIn('    user: "${HOST_UID}:${HOST_GID}"\n', service_block(text, name),
                                  f'{name} writes into the project data directory as root')


if __name__ == '__main__':
    unittest.main()
