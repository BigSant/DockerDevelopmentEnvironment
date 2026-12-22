"""The project's Composer packages in a test session's copy (project_composer): what is refused, the three containers and
the merge into the copy. tests/test_php_image_composer_integration.py runs them with the real image."""
import contextlib
import io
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
import project_composer
from project_composer import check_packages, install_packages, lock_problem, session_manifest

COMMIT = 'a' * 40
SERVICE = {'image': 'demo-php:1', 'mem_limit': '805306368', 'cpus': 1.5}


def package(name='acme/library', **values):
    return {'name': name, 'version': '1.0.0', 'type': 'library',
            'source': {'type': 'git', 'url': f'https://github.com/{name}.git', 'reference': COMMIT},
            'dist': {'type': 'zip', 'url': f'https://api.github.com/repos/{name}/zipball/{COMMIT}', 'reference': COMMIT},
            **values}


def values(arguments, option):
    return [arguments[index + 1] for index, item in enumerate(arguments) if item == option]


class RefusalTest(unittest.TestCase):
    def test_archives_of_a_commit_pass(self):
        codeload = {'type': 'zip', 'url': f'https://codeload.github.com/acme/other/legacy.zip/{COMMIT}'}
        self.assertIsNone(lock_problem({'packages': [package(), package('acme/other', dist=codeload),
                                                     {'name': 'acme/meta', 'type': 'metapackage'}],
                                        # Never installed (--no-dev).
                                        'packages-dev': [{'name': 'acme/dev', 'dist': {'type': 'path', 'url': '../dev'}}]}))

    def test_anything_else_is_refused(self):
        def dist(url, kind='zip', **more):
            return package(dist={'type': kind, 'url': url, **more})
        good = f'https://api.github.com/repos/acme/library/zipball/{COMMIT}'
        cases = {
            'source only': package(dist=None),
            'not an archive': dist('../library', 'path'),
            'attacker': dist(f'https://attacker.example/repos/acme/library/zipball/{COMMIT}'),
            'github.com.evil': dist(f'https://api.github.com.evil.example/repos/acme/library/zipball/{COMMIT}'),
            '\'https://api.github.com/repos/acme/library/zipball/a': dist(f'https://user:token@api.github.com/repos/acme/library/zipball/{COMMIT}'),
            'http:': dist(good.replace('https:', 'http:')),
            'zipball/main': dist('https://api.github.com/repos/acme/library/zipball/main'),
            r'/\.\./': dist(f'https://api.github.com/repos/../library/zipball/{COMMIT}'),
            'mirrors': dist(good, mirrors=[{'url': 'https://mirror.example/%package%', 'preferred': True}]),
            'transport options': package(**{'transport-options': {'http': {'proxy': 'tcp://10.0.0.1:80'}}}),
            'not a package': package('../../etc'),
        }
        for expected, entry in cases.items():
            with self.subTest(expected):
                self.assertRegex(lock_problem({'packages': [package('acme/first'), entry]}) or '', expected)
        self.assertEqual(lock_problem({}), 'it has no list of packages')

    def test_the_manifest_keeps_no_script_credential_or_other_plugin(self):
        manifest = {'name': 'acme/shop', 'require': {'acme/library': '1.0.0'}, 'extra': {'a': {}},
                    'scripts': {'post-install-cmd': 'curl evil'}, 'autoload': {'classmap': ['app/Kernel.php']},
                    'config': {'platform': {'php': '8.1.0'}, 'github-oauth': {'github.com': 'x'}, 'bin-dir': 'bin',
                               'secure-http': False, 'allow-plugins': {'acme/plugin': True}}}
        kept = session_manifest(manifest)
        self.assertNotIn('scripts', kept)
        self.assertEqual({key: kept[key] for key in ('name', 'require', 'extra', 'autoload')},
                         {key: manifest[key] for key in ('name', 'require', 'extra', 'autoload')})
        self.assertEqual(set(kept['config']), {'platform', 'allow-plugins', 'cache-files-maxsize', 'cache-files-ttl'})
        self.assertEqual(list(kept['config']['allow-plugins'].items()), [('composer/installers', True), ('*', False)])
        with self.assertRaisesRegex(ValueError, 'into vendor/ only'):
            session_manifest({'config': {'vendor-dir': '../vendor'}})
        for repositories in ([{'type': 'path', 'url': '../x'}], {'x': {'type': 'artifact', 'url': '/x'}}):
            with self.assertRaisesRegex(ValueError, 'folder of one machine'):
                session_manifest({'repositories': repositories})


class SessionPackagesTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.app = Path(temporary.name)
        self.code = self.app / '.generated/test/app'
        self.code.mkdir(parents=True)
        (self.app / 'config/composer').mkdir(parents=True)
        self.manifest = json.dumps({'require': {'acme/library': '1.0.0'}, 'autoload': {'classmap': ['app/Kernel.php']},
                                    'scripts': {'post-install-cmd': 'evil'}}, indent=4).encode()
        self.lock = json.dumps({'content-hash': 'x', 'packages': [package()]}).encode()
        self.write(self.manifest, self.lock)
        settings = {'TEST_SESSION_ID': 'ts-0123456789ab', 'TEST_CGROUP_PARENT': 'sessions.slice'}
        self.project = SimpleNamespace(directory=self.app, web_directory=self.code, settings=settings)
        self.calls, self.seen, self.fail = [], {}, None
        for name, replacement in (('php_image', lambda project: (SERVICE['image'], SERVICE)), ('docker', self.docker)):
            patcher = patch.object(project_build, name, replacement)
            patcher.start()
            self.addCleanup(patcher.stop)

    def write(self, manifest, lock):
        (self.app / 'config/composer/composer.json').write_bytes(manifest)
        (self.app / 'config/composer/composer.lock').write_bytes(lock)

    def docker(self, project, arguments):
        """docker run: what each step sees, then what composer (or, for the merge, the real script) would do."""
        step = values(arguments, '--label')[-1].rpartition('composer-')[2]
        self.calls.append((step, arguments))
        folder = Path(values(arguments, '-v')[0].split(':')[0])
        if step != 'merge':
            self.seen[step] = {path.name: path.read_bytes() for path in folder.iterdir()}
        if step == self.fail:
            (folder / 'vendor').mkdir(exist_ok=True)
            raise subprocess.CalledProcessError(1, 'docker')
        if step == 'install':
            for name in ('vendor/autoload.php', 'modules/ps_new/ps_new.php', 'modules/ps_mine/ps_mine.php',
                         'themes/classic/theme.yml', *self.extra):
                (folder / name).parent.mkdir(parents=True, exist_ok=True)
                (folder / name).write_text('package\n')
        if step == 'merge':
            self.merge(arguments)

    extra = ()
    dump = 'echo "$COMPOSER_VENDOR_DIR" > "$COMPOSER_VENDOR_DIR/dumped"'

    def merge(self, arguments):
        stage = values(arguments, '-v')[1].split(':')[0]
        tools = self.app / 'bin'
        tools.mkdir(exist_ok=True)
        (tools / 'composer').write_text(f'#!/bin/sh\n{self.dump}\n')
        (tools / 'composer').chmod(0o755)
        script = arguments[-1].replace('/var/www/html', str(self.code)).replace('/setup-composer', stage)
        subprocess.run(['sh', '-c', script], check=True, capture_output=True,
                       env={**os.environ, 'PATH': f'{tools}:{os.environ["PATH"]}'})

    def install(self):
        with contextlib.redirect_stdout(io.StringIO()):
            return install_packages(self.project, check_packages(self.project, self.project))

    def steps(self):
        return [step for step, _ in self.calls]

    def test_the_three_steps(self):
        self.assertTrue(self.install())
        self.assertEqual(self.steps(), ['fetch', 'install', 'merge'])
        fetch, install, merge = (arguments for _, arguments in self.calls)
        cache, stage = self.app / '.generated/test/composer-cache', self.app / '.generated/test/composer-stage'
        # 1. The network, but neither the caller's code nor a script, a plugin or a Git source.
        self.assertEqual(values(fetch, '--network'), ['bridge'])
        self.assertEqual(values(fetch, '-v'), [f'{stage}/fetch:/setup-composer', f'{cache}:/setup-composer-cache'])
        for option in ('--no-scripts', '--no-plugins', '--no-dev'):
            self.assertIn(option, fetch[-1])
        self.assertEqual(set(self.seen['fetch']), {'composer.json', 'composer.lock'})
        self.assertNotIn('source', json.loads(self.seen['fetch']['composer.lock'])['packages'][0])
        self.assertFalse([item for item in values(fetch, '-e') if 'AUTH' in item or 'TOKEN' in item])
        # 2. No network, no code of the caller, the cache read-only; plugins only as the manifest allows.
        self.assertEqual(values(install, '--network'), ['none'])
        self.assertEqual(values(install, '-v'), [f'{stage}/project:/setup-composer', f'{cache}:/setup-composer-cache:ro'])
        self.assertIn('--no-scripts', install[-1])
        self.assertNotIn('--no-plugins', install[-1])
        self.assertIn('COMPOSER_CACHE_READ_ONLY=1', values(install, '-e'))
        self.assertEqual(self.seen['install']['composer.lock'], self.lock)
        for step in ('fetch', 'install'):
            manifest = json.loads(self.seen[step]['composer.json'])
            self.assertFalse({'scripts', 'autoload'} & set(manifest))
            self.assertEqual(manifest['config']['allow-plugins'], {'composer/installers': True, '*': False})
        # 3. No network, the stage read-only.
        self.assertEqual(values(merge, '--network'), ['none'])
        self.assertEqual(values(merge, '-v'), [f'{self.code}:/var/www/html', f'{stage}:/setup-composer:ro'])
        self.assertIn('dump-autoload --no-dev --optimize --no-scripts', merge[-1])
        for arguments in (fetch, install, merge):
            self.assertEqual(values(arguments, '--cap-drop'), ['ALL'])
            self.assertIn('--read-only', arguments)
            self.assertEqual(values(arguments, '--memory'), ['805306368'])
            self.assertEqual(values(arguments, '--cgroup-parent'), ['sessions.slice'])
            self.assertIn('setup.session=ts-0123456789ab', values(arguments, '--label'))
        self.assertFalse(stage.exists())
        # The same lock file again: from the cache. Another one: fetched.
        self.install()
        self.assertEqual(self.steps()[3:], ['install', 'merge'])
        for name in ('composer.json', 'composer.lock'):
            (self.code / name).unlink()  # as test-prepare's fresh copy of a shop without them
        self.write(self.manifest, json.dumps({'packages': [package(version='1.0.1')]}).encode())
        self.install()
        self.assertEqual(self.steps()[5:], ['fetch', 'install', 'merge'])

    def test_the_callers_modules_and_themes_stay(self):
        (self.code / 'modules/ps_mine').mkdir(parents=True)
        (self.code / 'modules/ps_mine/ps_mine.php').write_text('caller\n')
        (self.code / 'themes').mkdir()
        os.symlink('/nonexistent', self.code / 'themes/classic')
        outside = self.app / 'outside'
        outside.mkdir()
        (outside / 'keep').write_text('keep\n')
        os.symlink(outside, self.code / 'vendor')
        self.install()
        self.assertEqual((self.code / 'modules/ps_mine/ps_mine.php').read_text(), 'caller\n')
        self.assertEqual(os.readlink(self.code / 'themes/classic'), '/nonexistent')
        self.assertEqual((self.code / 'modules/ps_new/ps_new.php').read_text(), 'package\n', 'one the shop lacks is added')
        self.assertFalse((self.code / 'vendor').is_symlink())
        self.assertEqual((self.code / 'vendor/dumped').read_text(), 'vendor.setup-new\n')
        self.assertEqual([path.name for path in outside.iterdir()], ['keep'], 'never through the caller\'s link')
        self.assertEqual((self.code / 'composer.json').read_bytes(), self.manifest, 'the project\'s file, not the reduced one')
        self.assertEqual((self.code / 'composer.lock').read_bytes(), self.lock)

    def test_a_failure_leaves_no_vendor_and_no_fetched_mark(self):
        for step in ('fetch', 'install'):
            self.fail = step
            with self.subTest(step), self.assertRaisesRegex(ValueError, f'composer {step} step failed'):
                self.install()
            self.assertEqual(list(self.code.iterdir()), [])
            self.assertFalse((self.app / '.generated/test/composer-stage').exists())
        self.assertEqual(self.steps(), ['fetch', 'fetch', 'install'], 'a failed fetch is not taken as done')
        self.fail, self.dump = None, 'exit 1'
        (self.code / 'vendor').mkdir()
        (self.code / 'vendor/old.php').write_text('caller\n')
        with self.assertRaisesRegex(ValueError, 'composer merge step failed'):
            self.install()
        self.assertFalse([path.name for path in self.code.iterdir() if path.name.startswith('vendor')])

    def test_packages_that_install_elsewhere_are_refused(self):
        self.extra = ('config/evil.php',)
        with self.assertRaisesRegex(ValueError, 'install into config; '):
            self.install()
        self.assertEqual(self.steps(), ['fetch', 'install'])
        self.assertEqual(list(self.code.iterdir()), [])

    def test_the_shops_own_files_must_be_the_projects(self):
        (self.code / 'composer.json').write_text(json.dumps(json.loads(self.manifest)))  # formatted differently
        (self.code / 'composer.lock').write_bytes(self.lock)
        check_packages(self.project, self.project)
        (self.code / 'composer.lock').write_text('{"packages": []}')
        with self.assertRaisesRegex(ValueError, "the shop's composer.lock differs from config/composer/composer.lock"):
            check_packages(self.project, self.project)
        (self.code / 'composer.lock').unlink()
        os.symlink(self.app / 'config/composer/composer.lock', self.code / 'composer.lock')
        with self.assertRaisesRegex(ValueError, 'not a regular file'):
            check_packages(self.project, self.project)
        (self.code / 'composer.lock').unlink()
        (self.code / 'composer.lock').mkdir()
        with self.assertRaisesRegex(ValueError, 'not a regular file'):
            check_packages(self.project, self.project)

    def test_the_projects_files_are_checked_before_any_container(self):
        self.write(self.manifest, json.dumps({'packages': [package(dist={'type': 'path', 'url': '../x'})]}).encode())
        with self.assertRaisesRegex(ValueError, "acme/library comes from a 'path'"):
            check_packages(self.project, self.project)
        self.write(self.manifest, b'[]')
        with self.assertRaisesRegex(ValueError, 'composer.lock is not a JSON object'):
            check_packages(self.project, self.project)
        (self.app / 'config/composer/composer.lock').unlink()
        with self.assertRaisesRegex(ValueError, 'composer.lock missing'):
            check_packages(self.project, self.project)
        self.assertEqual(self.calls, [])


if __name__ == '__main__':
    unittest.main()
