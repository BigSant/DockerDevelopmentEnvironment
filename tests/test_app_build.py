"""The project's build step (config/deploy/build.sh) in ENV=local and ENV=test: when it runs, with which cache, and a
test session's two confined steps (registry-only fetch, then an offline build without a network)."""
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'docker')]
from create_project import scaffold
from project import Project
import project_build
from project_build import (app_build, build_test_copy, lock_problem, package_folders, prepare_build, read_inside,
                           seed_builds)

SERVICE = {'image': 'demo-php-fpm', 'mem_limit': '805306368', 'cpus': 1.5}
SCRIPT = '#!/bin/sh\nset -eu\nbuild() { :; }\nbuild themes/shop/_dev themes/shop/assets/css\nbuild ./modules/mine/views/_dev/ x\n'


def lock(packages):
    return json.dumps({'name': 'x', 'lockfileVersion': 3, 'packages': {'': {'name': 'x'}, **packages}}).encode()


def registry(name, version='1.0.0'):
    return {'version': version, 'resolved': f'https://registry.npmjs.org/{name}/-/{name}-{version}.tgz',
            'integrity': 'sha512-x'}


class Docker:
    """docker run replaced: records each command; effect(arguments) stands in for the container's work."""

    def __init__(self, effect=None):
        self.calls, self.effect = [], effect

    def __call__(self, project, arguments):
        self.calls.append(arguments)
        if self.effect:
            self.effect(arguments)

    @staticmethod
    def values(arguments, flag):
        return [arguments[index + 1] for index, item in enumerate(arguments[:-1]) if item == flag]


class BuildTest(unittest.TestCase):
    def setUp(self):
        scratch = ROOT / '.test-work'
        scratch.mkdir(exist_ok=True)
        temporary = tempfile.TemporaryDirectory(dir=scratch)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        with contextlib.redirect_stdout(io.StringIO()):
            self.app = scaffold('build-demo', temporary.name)
        self.web = self.app / 'public'
        self.web.mkdir(exist_ok=True)
        image = patch.object(project_build, 'php_image', lambda project: (SERVICE['image'], SERVICE))
        image.start()
        self.addCleanup(image.stop)

    def common(self, text):
        with (self.app / 'env/common.env').open('a') as env:
            env.write(text)

    def hook(self, text=SCRIPT):
        (self.app / 'config/deploy').mkdir(parents=True, exist_ok=True)
        (self.app / 'config/deploy/build.sh').write_text(text)

    def run_quiet(self, function, *arguments, **keywords):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            result = function(*arguments, **keywords)
        return result, output.getvalue()

    def test_without_the_script_or_with_app_build_off_nothing_runs(self):
        docker = Docker()
        with patch.object(project_build, 'docker', docker):
            self.assertEqual(self.run_quiet(prepare_build, Project(self.app)), (False, ''), 'no script: no output')
            self.hook()
            self.common('APP_BUILD=off\n')
            result, output = self.run_quiet(prepare_build, Project(self.app))
            self.assertFalse(result)
            self.assertIn('APP_BUILD=off', output)
            self.assertEqual(docker.calls, [])
            self.common('APP_BUILD=yes\n')
            with self.assertRaisesRegex(ValueError, 'APP_BUILD must be auto or off'):
                prepare_build(Project(self.app))
            # make app-build runs it whatever APP_BUILD says.
            self.common('APP_BUILD=off\n')
            self.run_quiet(app_build, Project(self.app))
        self.assertEqual(len(docker.calls), 1)

    def test_local_build_runs_the_deploy_script_with_the_deploy_cache(self):
        self.hook()
        docker = Docker()
        with patch.object(project_build, 'docker', docker):
            result, output = self.run_quiet(prepare_build, Project(self.app))
        self.assertTrue(result)
        self.assertIn('==> config/deploy/build.sh', output)
        [arguments] = docker.calls
        self.assertEqual(arguments[:4], ['run', '--rm', '--network', 'bridge'])
        self.assertEqual(arguments[-2:], [SERVICE['image'], project_build.SCRIPT])
        volumes = Docker.values(arguments, '-v')
        cache = self.app / '.generated/build-cache'
        self.assertIn(f'{self.web}:/var/www/html', volumes)
        self.assertIn(f'{cache}:/setup-build-cache', volumes, 'the cache make deploy keeps between releases')
        self.assertIn(f'{self.app / "config/deploy/build.sh"}:{project_build.SCRIPT}:ro', volumes)
        environment = Docker.values(arguments, '-e')
        self.assertIn('SETUP_BUILD_CACHE=/setup-build-cache', environment)
        self.assertIn('NPM_CONFIG_CACHE=/setup-build-cache/npm', environment)
        self.assertIn('HOME=/tmp', environment)
        self.assertEqual(Docker.values(arguments, '--user'), [f'{os.getuid()}:{os.getgid()}'])
        self.assertTrue(cache.is_dir(), 'made by setup, so Docker never makes it as root')
        self.assertNotIn('--cap-drop', arguments, 'a developer\'s own tree: the deploy\'s plain container')

    def test_the_build_directory_scripts_run_one_by_one_with_sh_e_for_this_environment(self):
        for name in ('build/common/010-theme.sh', 'build/common/020-modules.sh', 'build/local/030-dev.sh',
                     'build/stage/010-stage.sh'):
            (self.app / 'config/deploy' / name).parent.mkdir(parents=True, exist_ok=True)
            (self.app / 'config/deploy' / name).write_text('true\n')
        docker = Docker()
        with patch.object(project_build, 'docker', docker):
            result, output = self.run_quiet(prepare_build, Project(self.app))
        self.assertTrue(result)
        mounted = [[volume.split(':')[0] for volume in Docker.values(arguments, '-v') if volume.endswith(':ro')][0]
                   for arguments in docker.calls]
        self.assertEqual([Path(path).relative_to(self.app / 'config/deploy').as_posix() for path in mounted],
                         ['build/common/010-theme.sh', 'build/common/020-modules.sh', 'build/local/030-dev.sh'])
        self.assertTrue(all(arguments[-2:] == ['-e', project_build.SCRIPT] for arguments in docker.calls))
        self.assertIn('DEPLOY_ENV=local', Docker.values(docker.calls[0], '-e'))
        self.assertIn('==> build/local/030-dev.sh', output)

        def fail(arguments):
            if any(volume.startswith(str(self.app / 'config/deploy/build/common/020')) for volume in Docker.values(arguments, '-v')):
                raise subprocess.CalledProcessError(4, arguments)

        docker = Docker(fail)
        with patch.object(project_build, 'docker', docker), \
                self.assertRaisesRegex(ValueError, r'build/common/020-modules.sh failed \(exit 4\); the build stopped'):
            self.run_quiet(prepare_build, Project(self.app))
        self.assertEqual(len(docker.calls), 2)

    def test_app_prepare_runs_the_build_after_the_profile_step_for_every_profile(self):
        from project_application import prepare_application
        self.hook()
        docker = Docker()
        with patch.object(project_build, 'docker', docker), patch.object(Project, 'run') as compose:
            _, output = self.run_quiet(prepare_application, Project(self.app))
        self.assertEqual(len(docker.calls), 1, output)
        self.assertEqual(compose.call_count, 0)

    def test_tracked_files_the_build_changes_are_reported(self):
        self.hook()
        (self.web / 'themes/shop/assets/css').mkdir(parents=True)
        (self.web / 'themes/shop/assets/css/theme.css').write_text('old\n')
        (self.web / 'index.php').write_text('<?php\n')
        subprocess.run(['git', 'init', '-q', str(self.web)], check=True)
        subprocess.run(['git', '-C', str(self.web), 'add', '.'], check=True)
        subprocess.run(['git', '-C', str(self.web), '-c', 'user.name=t', '-c', 'user.email=t@example.com', 'commit', '-qm', 'shop'],
                       check=True)
        (self.web / 'index.php').write_text('<?php // a change of the developer\n')
        docker = Docker(lambda arguments: (self.web / 'themes/shop/assets/css/theme.css').write_text('built\n'))
        with patch.object(project_build, 'docker', docker):
            _, output = self.run_quiet(prepare_build, Project(self.app))
        self.assertIn('changed 1 file(s) the shop repository tracks: themes/shop/assets/css/theme.css', output)
        self.assertNotIn('index.php', output, 'what was changed before the build is the developer\'s')

    def test_test_copy_builds_with_its_own_cache_seeded_from_the_deploy_cache(self):
        self.hook()
        copy = self.app / '.generated/test/app'
        copy.mkdir(parents=True)
        shared = self.app / '.generated/build-cache/builds'
        shared.mkdir(parents=True)
        (shared / 'shop-1234.tar').write_bytes(b'archive')
        os.utime(shared / 'shop-1234.tar', (1_000_000_000, 1_000_000_000))
        (shared / 'notes.txt').write_text('not an archive\n')
        os.symlink('/etc/passwd', shared / 'link.tar')
        own = self.app / '.generated/test/build-cache/builds'
        own.mkdir(parents=True)
        (own / 'shop-5678.tar').write_bytes(b'test')
        os.symlink('/nonexistent/planted', own / 'old-0000.tar')
        (shared / 'old-0000.tar').write_bytes(b'trusted')
        (self.app / 'env/test.env').write_text('DOMAIN=demo.test.local\nDATABASE_NAME=demo_test\nDATABASE_PASSWORD=p\n'
                                               'DATABASE_ROOT_PASSWORD=r\nLOCALHOST_PORT=32011\nLOCALHOST_PORT_SSL=32012\n'
                                               'APP_SOURCE_DIRECTORY=\nDATA_DIRECTORY=\n')
        docker = Docker()
        with patch.object(project_build, 'docker', docker):
            self.run_quiet(build_test_copy, Project(self.app, 'test'))
        self.assertEqual((own / 'shop-1234.tar').read_bytes(), b'archive')
        self.assertEqual(os.stat(own / 'shop-1234.tar').st_mtime, 1_000_000_000, 'the script keeps the newest')
        self.assertEqual((own / 'shop-5678.tar').read_bytes(), b'test')
        self.assertFalse((own / 'notes.txt').exists() or (own / 'link.tar').exists())
        self.assertTrue((own / 'old-0000.tar').is_symlink(), 'never written through a link ENV=test left')
        self.assertFalse(os.path.exists('/nonexistent/planted'))
        [arguments] = docker.calls
        volumes = Docker.values(arguments, '-v')
        self.assertIn(f'{copy}:/var/www/html', volumes)
        self.assertIn(f'{own.parent}:/setup-build-cache', volumes, 'never the cache a deploy unpacks')
        self.assertEqual(Docker.values(arguments, '--network'), ['bridge'])

    def test_seeding_goes_only_from_the_deploy_cache_to_the_test_cache(self):
        shared, own = self.root / 'shared', self.root / 'own'
        (shared / 'builds').mkdir(parents=True)
        (shared / 'builds/a-1.tar').write_bytes(b'a')
        own.mkdir()
        self.assertEqual(seed_builds(shared, own), 1)
        (own / 'builds/b-1.tar').write_bytes(b'b')
        self.assertEqual(seed_builds(shared, own), 0)
        self.assertFalse((shared / 'builds/b-1.tar').exists())
        shutil.rmtree(own / 'builds')
        os.symlink(self.root, own / 'builds')
        with self.assertRaisesRegex(ValueError, 'not a symlink'):
            seed_builds(shared, own)

    def test_app_build_is_for_local_and_test_only(self):
        self.hook()
        (self.app / 'env/stage.env').write_text('')
        project = Project(self.app)
        project.environment = 'stage'
        with self.assertRaisesRegex(ValueError, 'make deploy builds ENV=stage'):
            app_build(project)


class LockFileTest(unittest.TestCase):
    def test_registry_packages_pass(self):
        self.assertIsNone(lock_problem(lock({'node_modules/a': registry('a'),
                                             'node_modules/a/node_modules/b': {'version': '2.0.0'},
                                             'node_modules/c/node_modules/d': {'version': '1.0.0', 'inBundle': True}})))
        legacy = {'lockfileVersion': 1, 'dependencies': {'a': {**registry('a'), 'dependencies': {'b': registry('b')}}}}
        self.assertIsNone(lock_problem(json.dumps(legacy).encode()))

    def test_anything_beside_the_registry_is_refused(self):
        cases = {
            'comes from': {'node_modules/a': {'version': '1.0.0', 'resolved': 'git+ssh://git@example.com/a.git#abc'}},
            'evil': {'node_modules/a': {'version': '1.0.0', 'resolved': 'https://registry.npmjs.org.evil.example/a.tgz'}},
            'http': {'node_modules/a': {'version': '1.0.0', 'resolved': 'http://10.0.0.1/a.tgz'}},
            'links to a folder': {'node_modules/a': {'resolved': 'packages/a', 'link': True}},
            'workspace': {'packages/a': {'version': '1.0.0'}},
            'not one of the registry': {'node_modules/a': {'version': 'file:../a'}},
        }
        for expected, packages in cases.items():
            with self.subTest(expected):
                self.assertIsNotNone(lock_problem(lock(packages)))
        nested = {'lockfileVersion': 1, 'dependencies': {'a': {**registry('a'), 'dependencies': {
            'b': {'version': 'https://example.com/b.tgz'}}}}}
        self.assertIn('not one of the registry', lock_problem(json.dumps(nested).encode()))
        self.assertEqual(lock_problem(b'{'), 'it is not JSON')
        self.assertEqual(lock_problem(b'[]'), 'it is not a lock file')


class FoldersTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.code = Path(temporary.name)
        for folder in ('themes/shop/_dev', 'modules/mine/views/_dev', 'modules/other/_dev'):
            (self.code / folder).mkdir(parents=True)
            (self.code / folder / 'package-lock.json').write_text('{}')
            (self.code / folder / 'package.json').write_text('{}')

    def test_the_folders_the_script_names_with_a_lock_file(self):
        self.assertEqual(package_folders(self.code, SCRIPT), ['themes/shop/_dev', 'modules/mine/views/_dev'])
        self.assertEqual(package_folders(self.code, 'cd ../themes/shop/_dev; cd /themes/shop/_dev\n'), [])

    def test_links_and_special_files_are_never_followed(self):
        outside = self.code / 'outside'
        outside.mkdir()
        (outside / 'package-lock.json').write_text('{}')
        os.symlink(outside, self.code / 'themes/linked')
        self.assertEqual(package_folders(self.code, 'build themes/linked\n'), [])
        os.symlink(outside / 'package-lock.json', self.code / 'modules/other/_dev/package.json.link')
        self.assertIsNone(read_inside(self.code, 'modules/other/_dev/package.json.link', 10))
        os.mkfifo(self.code / 'modules/other/_dev/fifo')
        self.assertIsNone(read_inside(self.code, 'modules/other/_dev/fifo', 10), 'never blocks on a FIFO')
        (self.code / 'big').write_bytes(b'x' * 11)
        with self.assertRaisesRegex(ValueError, 'larger than'):
            read_inside(self.code, 'big', 10)


class SessionBuildTest(unittest.TestCase):
    """A test session: the caller's shop code (from a branch) is built in ENV=test's copy in two confined steps."""

    def setUp(self):
        scratch = ROOT / '.test-work'
        scratch.mkdir(exist_ok=True)
        temporary = tempfile.TemporaryDirectory(dir=scratch)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        with contextlib.redirect_stdout(io.StringIO()):
            self.app = scaffold('build-session', temporary.name)
        content = self.root / 'content'
        for name in ('tests', 'config', 'public', 'framework'):
            (content / name).mkdir(parents=True)
        self.shop = content / 'public'
        (self.shop / 'index.php').write_text('<?php\n')
        self.package('themes/shop/_dev', lock({'node_modules/a': registry('a')}))
        self.package('modules/mine/views/_dev', lock({'node_modules/b': registry('b')}))
        (self.shop / 'themes/shop/_dev/.npmrc').write_text('registry=http://10.0.0.1/\n')
        session = (f'TEST_SESSION=on\nE2E_TESTS_DIRECTORY={content}/tests\nE2E_CONFIG_DIRECTORY={content}/config\n'
                   f'E2E_FRAMEWORK_DIRECTORY={content}/framework\n'
                   f'TEST_APP_SOURCE={self.shop}\nTEST_SESSION_ID=ts-0123456789ab\nTEST_CGROUP_PARENT=sessions.slice\n')
        (self.app / 'env/local.env').write_text('DOMAIN=shop.localhost\nDATABASE_NAME=shop\nDATABASE_USER=local\n'
                                                'DATABASE_ROOT_PASSWORD=r\nDATABASE_PASSWORD=p\nLOCALHOST_PORT=32001\n'
                                                'LOCALHOST_PORT_SSL=32002\n' + session)
        (self.app / 'env/test.env').write_text('TEST_TLS=self-signed\nTEST_HOST_ROUTE=off\n' + session)
        (self.app / 'config/deploy').mkdir(parents=True)
        (self.app / 'config/deploy/build.sh').write_text(SCRIPT)
        image = patch.object(project_build, 'php_image', lambda project: (SERVICE['image'], SERVICE))
        image.start()
        self.addCleanup(image.stop)

    def package(self, folder, lock_file):
        (self.shop / folder).mkdir(parents=True)
        (self.shop / folder / 'package.json').write_text('{"name": "x", "scripts": {"preinstall": "curl evil"}}')
        (self.shop / folder / 'package-lock.json').write_bytes(lock_file)

    def prepare(self, docker):
        """make test-prepare with Docker replaced: the order of its steps."""
        from project_testing import prepare_tests
        steps = []
        def run(project, arguments, *rest, **keywords):
            steps.append((project.environment, arguments))
        def record(project, arguments):
            steps.append(('docker', arguments))
            docker(project, arguments)
        with patch.object(Project, 'run', run), patch('project_bootstrap.prepare_host'), \
                patch.object(project_build, 'docker', record), \
                patch('database_load.plan_load'), patch('database_load.run_load', lambda *a: steps.append(('load', None))), \
                patch('project_health.start_project', lambda *a: steps.append(('start', None))), \
                patch('project_images.require_images', lambda project: None), \
                contextlib.redirect_stdout(io.StringIO()):
            prepare_tests(Project(self.app))
        return steps

    def test_packages_come_first_without_code_then_the_build_runs_without_a_network(self):
        fetched = {}
        def effect(arguments):
            if 'setup.service=app-build-fetch' in arguments:
                fetched.clear()
                scratch = Path(Docker.values(arguments, '-v')[0].split(':')[0])
                fetched.update({path.relative_to(scratch).as_posix(): path.read_bytes()
                                for path in scratch.rglob('*') if path.is_file()})
        docker = Docker(effect)
        steps = self.prepare(docker)
        self.assertEqual(len(docker.calls), 2, docker.calls)
        fetch, build = docker.calls
        # 1. the fetch: the bridge network, npm without scripts and with the registry pinned, only copies of the two
        # files of each folder the script names (no .npmrc, no code), into an npm cache of its own.
        self.assertEqual(Docker.values(fetch, '--network'), ['bridge'])
        self.assertIn('npm_config_ignore_scripts=true', Docker.values(fetch, '-e'))
        self.assertIn('npm_config_registry=https://registry.npmjs.org/', Docker.values(fetch, '-e'))
        self.assertIn('--ignore-scripts', fetch[-1])
        self.assertEqual(sorted(fetched), ['0/package-lock.json', '0/package.json', '1/package-lock.json', '1/package.json'])
        self.assertEqual(fetched['0/package-lock.json'], (self.shop / 'themes/shop/_dev/package-lock.json').read_bytes())
        npm = self.app / '.generated/test/build-npm'
        fetch_volumes = Docker.values(fetch, '-v')
        self.assertEqual(len(fetch_volumes), 2)
        self.assertIn(f'{npm}:/setup-build-npm', fetch_volumes)
        self.assertFalse(any(volume.endswith(':/var/www/html') for volume in fetch_volumes), 'no code of the caller')
        self.assertFalse((self.app / '.generated/test/build-fetch').exists(), 'the copies are removed')
        # 2. the build: no network, confined like the session's php-fpm, npm offline on that cache read-only.
        copy = self.app / '.generated/test/app'
        self.assertEqual(Docker.values(build, '--network'), ['none'])
        volumes = Docker.values(build, '-v')
        self.assertIn(f'{copy}:/var/www/html', volumes)
        self.assertIn(f'{npm}:/setup-build-npm:ro', volumes)
        self.assertIn(f'{self.app / ".generated/test/build-cache"}:/setup-build-cache', volumes)
        environment = Docker.values(build, '-e')
        self.assertIn('npm_config_offline=true', environment)
        self.assertIn('NPM_CONFIG_CACHE=/setup-build-npm', environment)
        for options in (fetch, build):
            self.assertEqual(Docker.values(options, '--cap-drop'), ['ALL'])
            self.assertIn('no-new-privileges:true', Docker.values(options, '--security-opt'))
            self.assertIn('--read-only', options)
            self.assertEqual(Docker.values(options, '--memory'), ['805306368'])
            self.assertEqual(Docker.values(options, '--memory-swap'), ['805306368'])
            self.assertEqual(Docker.values(options, '--cpus'), ['1.5'])
            self.assertEqual(Docker.values(options, '--pids-limit'), ['512'])
            self.assertEqual(Docker.values(options, '--cgroup-parent'), ['sessions.slice'])
            self.assertIn('setup.session=ts-0123456789ab', Docker.values(options, '--label'))
        order = [step[0] for step in steps]
        self.assertLess(max(index for index, name in enumerate(order) if name == 'docker'), order.index('start'),
                        'built before ENV=test starts')
        # Again with the same lock files: npm's cache holds their packages already, only the build runs.
        self.prepare(docker)
        self.assertEqual(len(docker.calls), 3)
        self.assertEqual(Docker.values(docker.calls[2], '--network'), ['none'])
        (self.shop / 'themes/shop/_dev/package-lock.json').write_bytes(lock({'node_modules/a': registry('a', '1.0.1')}))
        self.prepare(docker)
        self.assertEqual([Docker.values(call, '--network') for call in docker.calls[3:]], [['bridge'], ['none']])
        self.assertEqual(sorted(fetched), ['0/package-lock.json', '0/package.json'], 'only the changed folder')

    def test_a_lock_file_with_a_package_from_elsewhere_stops_before_any_container(self):
        (self.shop / 'modules/mine/views/_dev/package-lock.json').write_bytes(
            lock({'node_modules/b': {'version': '1.0.0', 'resolved': 'https://attacker.example/b.tgz'}}))
        docker = Docker()
        with self.assertRaisesRegex(ValueError, 'modules/mine/views/_dev/package-lock.json: node_modules/b comes from'):
            self.prepare(docker)
        self.assertEqual(docker.calls, [])
        self.assertFalse((self.app / '.generated/test/build-fetch').exists())

    def test_the_session_local_tree_builds_nothing(self):
        docker = Docker()
        with patch.object(project_build, 'docker', docker), contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertFalse(prepare_build(Project(self.app)))
        self.assertIn('ENV=test\'s copy only', output.getvalue())
        with self.assertRaisesRegex(ValueError, 'TEST_SESSION=on'):
            app_build(Project(self.app))
        self.assertEqual(docker.calls, [])


if __name__ == '__main__':
    unittest.main()
