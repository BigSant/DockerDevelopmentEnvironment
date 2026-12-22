"""A test session's Composer packages (project_composer) with a newly built PHP 8.x local image: the real Composer fills
its cache from GitHub, then installs from that cache read-only and without a network. Needs the network.

SETUP_PHP_TEST_IMAGE=<image> python3 -m unittest discover -s tests -p test_php_image_composer_integration.py -v
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'docker')]
import project_build
from project_composer import cache_directory, check_packages, install_packages

IMAGE = os.environ.get('SETUP_PHP_TEST_IMAGE')


def package(name, repository, version, commit, **more):
    return {'name': name, 'version': version,
            'dist': {'type': 'zip', 'url': f'https://api.github.com/repos/{repository}/zipball/{commit}',
                     'reference': commit, 'shasum': ''}, **more}


PACKAGES = [
    package('composer/installers', 'composer/installers', 'v2.2.0', 'c29dc4b93137acb82734f672c37e029dfbd95b35',
            type='composer-plugin', require={'composer-plugin-api': '^1.0 || ^2.0', 'php': '^7.2 || ^8.0'},
            autoload={'psr-4': {'Composer\\Installers\\': 'src/Composer/Installers'}},
            extra={'class': 'Composer\\Installers\\Plugin'}),
    package('prestashop/ps_banner', 'PrestaShop/ps_banner', 'v3.0.0', '002e9ca94d96b7b8afb9607cf43764b4fe074501',
            type='prestashop-module', require={'php': '>=7.1'}, autoload={'classmap': ['ps_banner.php']}),
    package('psr/log', 'php-fig/log', '3.0.2', 'f16e1d5863e37f8d8c2a01719f5b34baa2b714d3',
            type='library', require={'php': '>=8.0.0'}, autoload={'psr-4': {'Psr\\Log\\': 'src'}}),
]


@unittest.skipUnless(IMAGE, 'Set SETUP_PHP_TEST_IMAGE to a local PHP 8.x image')
class ComposerSessionTest(unittest.TestCase):
    def setUp(self):
        scratch = ROOT / '.test-work'
        scratch.mkdir(exist_ok=True)
        temporary = tempfile.TemporaryDirectory(dir=scratch)
        self.addCleanup(temporary.cleanup)
        app = Path(temporary.name)
        self.code = app / '.generated/test/app'
        (self.code / 'app').mkdir(parents=True)
        (self.code / 'app/Kernel.php').write_text('<?php class ShopKernel {}\n')
        (app / 'config/composer').mkdir(parents=True)
        (app / 'config/composer/composer.json').write_text(json.dumps({
            'name': 'acme/shop', 'require': {item['name']: item['version'] for item in PACKAGES},
            'autoload': {'classmap': ['app/Kernel.php']},
            'scripts': {'post-install-cmd': 'touch /var/www/html/script-ran', 'post-autoload-dump': 'exit 3'}}))
        (app / 'config/composer/composer.lock').write_text(json.dumps({
            'content-hash': '0' * 32, 'packages': PACKAGES, 'packages-dev': [], 'aliases': [], 'minimum-stability': 'stable',
            'stability-flags': {}, 'prefer-stable': False, 'prefer-lowest': False, 'platform': {}, 'platform-dev': {}}))
        self.project = SimpleNamespace(directory=app, web_directory=self.code, settings={}, child_env=lambda: dict(os.environ))
        image = patch.object(project_build, 'php_image', lambda project: (IMAGE, {'mem_limit': '805306368'}))
        image.start()
        self.addCleanup(image.stop)

    def install(self):
        install_packages(self.project, check_packages(self.project, self.project))

    def test_offline_from_a_read_only_cache(self):
        self.install()
        self.assertFalse((self.code / 'script-ran').exists())
        self.assertTrue((self.code / 'modules/ps_banner/ps_banner.php').is_file(), 'composer/installers placed the module')
        self.assertFalse((self.code / 'vendor/prestashop').exists())
        self.assertFalse((self.code / 'vendor.setup-new').exists())
        found = subprocess.check_output([
            'docker', 'run', '--rm', '--network', 'none', '-v', f'{self.code}:/var/www/html:ro', '--entrypoint', 'php', IMAGE, '-r',
            'require "/var/www/html/vendor/autoload.php"; $map = require "/var/www/html/vendor/composer/autoload_classmap.php";'
            'echo json_encode([class_exists("ShopKernel"), interface_exists("Psr\\Log\\LoggerInterface"), $map["Ps_Banner"] ?? null]);'],
            text=True)
        self.assertEqual(json.loads(found), [True, True, '/var/www/html/modules/ps_banner/ps_banner.php'])

    def test_without_the_cached_archives_it_fails_and_leaves_no_vendor(self):
        self.install()
        subprocess.run(['rm', '-r', str(self.code / 'vendor'), str(cache_directory(self.project) / 'files')], check=True)
        with self.assertRaisesRegex(ValueError, 'composer install step failed'):
            self.install()
        self.assertFalse((self.code / 'vendor').exists())


if __name__ == '__main__':
    unittest.main()
