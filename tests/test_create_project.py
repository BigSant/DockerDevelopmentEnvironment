"""New-project onboarding: isolation, retries and the real generated Compose model."""
import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
REMOTE_LIMITS = ('PHP_MEMORY=1g\nPHP_CPUS=1\nDATABASE_MEMORY=2g\nDATABASE_CPUS=1\n'
                 'WEBSERVER_MEMORY=256m\nWEBSERVER_CPUS=1\nPROXY_MEMORY=128m\nPROXY_CPUS=0.5\n')
sys.path.insert(0, str(ROOT))
from create_project import scaffold, start, main, normalize_name
from project import Project
from project_environment import initialize_directories, initialize_env
from project_bootstrap import bootstrap


class CreateProjectTest(unittest.TestCase):
    def setUp(self):
        scratch = ROOT / '.test-work'
        scratch.mkdir(exist_ok=True)
        temporary = tempfile.TemporaryDirectory(dir=scratch)
        self.addCleanup(temporary.cleanup)
        self.parent = Path(temporary.name)

    def create(self, name='new-shop'):
        with contextlib.redirect_stdout(io.StringIO()):
            return scaffold(name, self.parent)

    def test_phpstorm_name_is_ready_before_first_open_without_docker(self):
        with patch('create_project.subprocess.run', side_effect=AssertionError('Must not invoke Docker or bootstrap')), \
                patch('project_bootstrap.available_ports', side_effect=AssertionError('Ports belong to bootstrap')):
            app = self.create('nova')
        self.assertEqual((app / '.idea/.name').read_text(), 'nova\n')
        self.assertEqual({p.name for p in (app / '.idea').iterdir()}, {'.name'})

    def test_new_project_has_working_core_config_and_private_credentials(self):
        app = self.create()
        self.assertEqual({p.relative_to(app).as_posix() for p in app.rglob('*') if p.is_file()}, {
            'Makefile', '.gitignore', 'env/common.env', 'bitbucket-pipelines.yml',
            'env/local.env', 'public/index.php', '.generated/create-project.json', '.idea/.name',
        })
        self.assertEqual({p.name for p in app.iterdir() if p.is_dir()}, {'env', 'public', '.generated', '.idea'})
        project = Project(app)
        active = json.loads(project.capture(['config', '--format', 'json']))['services']
        self.assertEqual(set(active), {'nginx-proxy', 'webserver', 'php-fpm', 'database'})
        # The build-only images ENV=local builds and never starts: the PHP chain and ENV=test's simulator (mock).
        self.assertEqual(set(project.model()['services']), set(active) | {'php-fpm-base', 'php-fpm-core', 'mock'})
        self.assertEqual(Path(active['php-fpm']['build']['dockerfile']), ROOT / 'docker/docker/php-fpm/project/Dockerfile')
        self.assertEqual(project.settings['EXTRA_COMPOSE_FILES'], '')
        self.assertEqual((app / 'env/common.env').read_text(), '# Project\nPROJECT_NAME=new-shop\nCI_PROVIDER=bitbucket\n')
        self.assertEqual({line.split('=', 1)[0] for line in (app / 'env/local.env').read_text().splitlines() if line and not line.startswith('#')},
                         {'DOMAIN', 'DATABASE_USER', 'DATABASE_NAME', 'DATABASE_PASSWORD', 'DATABASE_ROOT_PASSWORD'})
        self.assertEqual([line for line in (app / 'env/local.env').read_text().splitlines() if line.startswith('#')],
                         ['# Address', '# Database'])
        self.assertEqual(project.settings['LOCALHOST_PORT'], '0')
        self.assertEqual(project.profiles, '')
        self.assertRegex(active['database']['image'], r'-s[0-9a-f]{12}$')
        self.assertNotIn('REDIS_VERSION', (app / 'env/common.env').read_text())
        self.assertEqual(project.settings['PROFILE'], '')
        self.assertEqual(project.settings['CACHE_MODE'], 'off')
        self.assertEqual(project.settings['MAIL_MODE'], 'off')
        self.assertEqual(project.web_directory, app / 'public')
        self.assertEqual(project.data_directory, app.parent / 'data')
        self.assertEqual(project.settings['DOMAIN'], 'new-shop.local')
        self.assertIn('Project new-shop is running.', (app / 'public/index.php').read_text())
        self.assertRegex(active['database']['environment']['MYSQL_PASSWORD'], r'^[0-9a-f]{48}$')
        self.assertEqual((app / 'env/local.env').stat().st_mode & 0o777, 0o600)
        result = subprocess.run(['make', '-s', '-C', str(app), f'SETUP_DIRECTORY={ROOT}', 'check'],
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        with contextlib.redirect_stdout(io.StringIO()):
            initialize_directories(project)
        self.assertFalse((app / 'config').exists())

    def test_private_env_can_be_restored_from_a_user_supplied_template(self):
        app = self.create()
        (app / 'env/local.env').unlink()
        (app / 'env/local.env.example').write_text(
            'DOMAIN=new-shop.local\nDATABASE_USER=example\nDATABASE_NAME=example\nDATABASE_ROOT_PASSWORD=root-test-only\nDATABASE_PASSWORD=example\n')
        with contextlib.redirect_stdout(io.StringIO()):
            initialize_env(app, 'local')
        project = Project(app)
        self.assertEqual(project.settings['DOMAIN'], 'new-shop.local')
        self.assertEqual((app / 'env/local.env').stat().st_mode & 0o777, 0o600)

    def test_project_yaml_adds_service_without_profile_env(self):
        app = self.create()
        (app / 'compose').mkdir(exist_ok=True)
        (app / 'compose/local.yaml').write_text('services:\n  worker:\n    image: alpine:3.20\n    command: ["sleep", "infinity"]\n')
        project = Project(app)
        active = json.loads(project.capture(['config', '--format', 'json']))['services']
        self.assertIn('worker', active)
        self.assertEqual(project.profiles, '')
        for environment in ('stage', 'prod', 'test'):
            (app / f'env/{environment}.env').write_text(
                REMOTE_LIMITS + f'DOMAIN=new-shop.{environment}.local\nDATABASE_NAME=example\nDATABASE_USER=example\nDATABASE_ROOT_PASSWORD=root-test-only\nDATABASE_PASSWORD=example\n')
            other = Project(app, environment)
            self.assertEqual(other.settings['PROFILE'], '')
            self.assertEqual(other.profiles, '')
            active = json.loads(other.capture(['config', '--format', 'json']))['services']
            # ENV=test always has the outside-service simulator (MOCKS=off leaves it out).
            self.assertEqual(set(active), {'nginx-proxy', 'webserver', 'php-fpm', 'database', *(['mock'] if environment == 'test' else [])})

    def test_bootstrap_assigns_distinct_ports_and_preserves_credentials(self):
        first, second = Project(self.create('one')), Project(self.create('two'))
        one_password = first.model()['services']['database']['environment']['MYSQL_PASSWORD']
        two_password = second.model()['services']['database']['environment']['MYSQL_PASSWORD']
        self.assertNotEqual(one_password, two_password)
        with patch('project_bootstrap.prepare_host') as host, patch('project_bootstrap.initialize_ide'), \
                contextlib.redirect_stdout(io.StringIO()):
            first = bootstrap(first)
            second = bootstrap(second)
            self.assertEqual(host.call_count, 2)
            before = first.env_files[-1].read_bytes()
            bootstrap(first)
            self.assertEqual(first.env_files[-1].read_bytes(), before)
        one = {first.settings[k] for k in ('LOCALHOST_PORT', 'LOCALHOST_PORT_SSL')}
        two = {second.settings[k] for k in ('LOCALHOST_PORT', 'LOCALHOST_PORT_SSL')}
        self.assertFalse(one & two)

    def test_retry_preserves_every_existing_file(self):
        app = self.create()
        (app / '.idea/.name').write_text('My custom display name\n')
        (app / 'public/index.php').write_text('<?php echo "My application";')
        with (app / 'env/local.env').open('a') as handle:
            handle.write('CACHE_MODE=on\n')
        # Explicit extensions belong to the user; a retry must not remove them.
        (app / 'compose').mkdir(exist_ok=True)
        (app / 'compose/redis.yaml').write_text('services: {}\n')
        before = {p.relative_to(app): p.read_bytes() for p in app.rglob('*') if p.is_file()}
        self.assertEqual(self.create(), app)
        after = {p.relative_to(app): p.read_bytes() for p in app.rglob('*') if p.is_file()}
        self.assertEqual(before, after)

    def test_retry_repairs_missing_name_without_rewriting_ide_workspace(self):
        app = self.create('nova')
        (app / '.idea/.name').unlink()
        workspace = app / '.idea/workspace.xml'
        workspace.write_bytes(b'<project version="4"><component name="Personal" /></project>')
        before = workspace.read_bytes()
        self.create('nova')
        self.assertEqual((app / '.idea/.name').read_text(), 'nova\n')
        self.assertEqual(workspace.read_bytes(), before)

    def test_project_name_symlink_is_rejected_without_changing_target(self):
        app = self.create()
        path = app / '.idea/.name'
        path.unlink()
        outside = self.parent / 'name'
        outside.write_text('keep')
        path.symlink_to(outside)
        with self.assertRaisesRegex(ValueError, 'symlink'):
            self.create()
        self.assertEqual(outside.read_text(), 'keep')

    def test_existing_directory_and_symlink_are_preserved(self):
        root = self.parent / 'new-shop'
        root.mkdir()
        sentinel = root / 'user-file'
        sentinel.write_text('keep')
        with self.assertRaisesRegex(ValueError, 'Directory already exists'):
            self.create()
        self.assertEqual(list(root.iterdir()), [sentinel])
        (self.parent / 'linked').symlink_to(root, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, 'symlink'):
            self.create('linked')
        self.assertEqual(sentinel.read_text(), 'keep')

    def test_invalid_names_do_not_create_files(self):
        for name in ('../escape', 'with space', 'with__gap', '-leading', 'trailing-', 'a' * 33, 'two--dashes'):
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.create(name)
        self.assertEqual(list(self.parent.iterdir()), [])

    def test_original_display_name_and_normalized_identity_survive_ide_init(self):
        from project_ide import ide_plan
        for entered, normalized in [('Nova', 'nova'), ('NovaMCP', 'nova-mcp'),
                                    ('GardenAkeneo', 'garden-akeneo')]:
            with self.subTest(entered=entered):
                app = self.create(entered)
                self.assertEqual(app.parent.name, normalized)
                project = Project(app)
                self.assertEqual(project.settings['PROJECT_NAME'], normalized)
                self.assertEqual((app / 'env/common.env').read_text(), f'# Project\nPROJECT_NAME={normalized}\nCI_PROVIDER=bitbucket\n')
                self.assertEqual(project.settings['DATABASE_NAME'], normalized.replace('-', '_'))
                self.assertEqual(project.settings['DOMAIN'], normalized.replace('_', '-') + '.local')
                self.assertEqual((app / '.idea/.name').read_text(), entered + '\n')
                model = project.model()
                self.assertEqual(model['name'], normalized + '-local')
                self.assertEqual(model['services']['database']['environment']['MYSQL_USER'], normalized.replace('-', '_'))
                self.assertTrue(all(service.get('container_name', normalized).startswith(normalized)
                                    for key, service in model['services'].items() if key != 'php-fpm-base'))
                _, outputs, _ = ide_plan(project, 'Docker')
                self.assertEqual(outputs['.idea/.name'], (entered + '\n').encode())
                # Both spellings address the same project, preserving the original display name.
                before = (app / 'env/local.env').read_bytes()
                (app / '.idea/.name').unlink()
                self.assertEqual(self.create(normalized), app)
                self.assertEqual(self.create(normalized.replace('-', '_')), app)
                self.assertEqual((app / '.idea/.name').read_text(), entered + '\n')
                self.assertEqual((app / 'env/local.env').read_bytes(), before)
                with contextlib.redirect_stdout(io.StringIO()): initialize_env(app, 'local')
                self.assertEqual(Project(app).settings['DOMAIN'], normalized.replace('_', '-') + '.local')
                self.assertEqual((app / 'env/local.env').read_bytes(), before)

    def test_ide_name_is_optional_and_custom_name_is_preserved(self):
        from project_ide import ide_plan
        app = self.create('NovaMCP')
        (app / '.idea/.name').write_text('Custom IDE name\n')
        _, outputs, _ = ide_plan(Project(app), 'Docker')
        self.assertEqual(outputs['.idea/.name'], b'Custom IDE name\n')
        (app / '.idea/.name').unlink()
        _, outputs, _ = ide_plan(Project(app), 'Docker')
        self.assertEqual(outputs['.idea/.name'], b'nova-mcp\n')
        with (app / 'env/common.env').open('a') as env:
            env.write('PROJECT_DISPLAY_NAME=Explicit name\n')
        _, outputs, _ = ide_plan(Project(app), 'Docker')
        self.assertEqual(outputs['.idea/.name'], b'Explicit name\n')

    def test_acronyms_and_explicit_separators(self):
        for value, expected in [('XMLParser', 'xml-parser'), ('MCP', 'mcp'), ('Shop2API', 'shop2-api'),
                                ('nova_mcp', 'nova-mcp'), ('old-shop', 'old-shop')]:
            with self.subTest(value=value): self.assertEqual(normalize_name(value), expected)

    def test_domain_alias_collision_is_rejected_before_creating_files(self):
        # Projects created with the previous underscore naming retain their files.
        app = self.parent / 'nova_mcp/app'
        (app / 'env').mkdir(parents=True)
        (app / 'env/local.env').write_text('DOMAIN=nova-mcp.local\n')
        private = (app / 'env/local.env').read_bytes()
        with self.assertRaisesRegex(ValueError, 'Domain .* is already used'):
            self.create('NovaMCP')
        self.assertFalse((self.parent / 'nova-mcp').exists())
        self.assertEqual((app / 'env/local.env').read_bytes(), private)

    def test_failed_start_preserves_scaffold_and_retry_is_possible(self):
        app = self.create()
        private = (app / 'env/local.env').read_bytes()
        with patch('create_project.subprocess.run', side_effect=subprocess.CalledProcessError(1, ['make'])), \
                contextlib.redirect_stdout(io.StringIO()), self.assertRaises(subprocess.CalledProcessError):
            start(app)
        self.assertEqual(self.create(), app)
        self.assertEqual((app / 'env/local.env').read_bytes(), private)

    def test_public_command_help_and_invalid_name(self):
        help_result = subprocess.run([str(ROOT / 'create-project'), '--help'], cwd=self.parent,
                                     capture_output=True, text=True, timeout=10)
        self.assertEqual(help_result.returncode, 0, help_result.stderr)
        self.assertIn('name', help_result.stdout)
        result = subprocess.run([str(ROOT / 'create-project'), '../invalid', '--no-start'],
                                capture_output=True, text=True, timeout=10)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Name', result.stderr)

    def test_default_creation_does_not_require_docker_or_start_services(self):
        app = self.parent / 'demo/app'
        with patch('create_project.scaffold', return_value=app), \
                patch('create_project.prerequisites') as prerequisites, \
                patch('create_project.start') as start_project, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main(['demo']), 0)
            prerequisites.assert_not_called()
            start_project.assert_not_called()
            self.assertEqual(main(['demo', '--start']), 0)
            prerequisites.assert_called_once_with()
            start_project.assert_called_once_with(app)


class WizardTest(unittest.TestCase):
    """The interactive wizard and its parameters: defaults, compatible choices, summary, cancel."""

    def setUp(self):
        scratch = ROOT / '.test-work'
        scratch.mkdir(exist_ok=True)
        temporary = tempfile.TemporaryDirectory(dir=scratch)
        self.addCleanup(temporary.cleanup)
        self.parent = Path(temporary.name)

    def run_main(self, argv, answers=(), interactive=True):
        replies = iter(answers)
        asked = []

        def ask(prompt):
            asked.append(prompt)
            return next(replies)

        created = []
        def scaffold(name, parent, options=None, ci='bitbucket'):
            created.append((name, options))
            self.ci = ci
            return self.parent

        with patch('create_project.scaffold', scaffold), \
                contextlib.redirect_stdout(io.StringIO()) as output, contextlib.redirect_stderr(io.StringIO()) as errors:
            code = main(argv, ask=ask, interactive=interactive)
        return code, created, asked, output.getvalue() + errors.getvalue()

    def test_enter_everywhere_gives_a_prestashop_9_project(self):
        code, created, asked, output = self.run_main([], ['Nova'] + [''] * 8)
        self.assertEqual(code, 0)
        name, options = created[0]
        self.assertEqual(name, 'Nova')
        self.assertEqual(options, {'profile': 'prestashop', 'ps_version': '9.2.1', 'php_version': '8.5', 'database': 'mysql',
                                   'database_version': '8.4', 'services': 'pma mailpit'})
        self.assertEqual(self.ci, 'bitbucket')
        self.assertTrue(asked[-2].startswith('CI (deploy pipeline) (bitbucket/github) [bitbucket]'))
        self.assertIn('CI          Bitbucket Pipelines (bitbucket-pipelines.yml)', output)
        self.assertIn('Domain      nova.local', output)
        self.assertIn('Time zone   Europe/Vilnius', output)
        self.assertTrue(asked[-1].startswith('Create these files?'))

    def test_only_compatible_php_versions_are_offered(self):
        code, created, asked, output = self.run_main(['Oldshop', '--ps-version', '1.6.1.24'], ['', '8.4', '7.1', '', '', '', '', ''])
        self.assertIn('Choose one of: 5.6, 7.0, 7.1', output)
        self.assertEqual(created[0][1]['php_version'], '7.1')
        self.assertEqual(created[0][1]['database_version'], '5.7')

    def test_all_parameters_ask_nothing_and_bad_pairs_are_refused(self):
        argv = ['Shop', '--profile', 'prestashop', '--ps-version', '8.1.7', '--php-version', '8.1', '--database', 'mariadb',
                '--database-version', '10.11', '--services', 'pma', '--yes']
        code, created, asked, _ = self.run_main(argv, interactive=True)
        self.assertEqual((code, asked), (0, []))
        self.assertEqual(created[0][1]['database'], 'mariadb')
        code, created, _, output = self.run_main(['Shop', '--ps-version', '9.0.2', '--php-version', '7.4', '--yes'], interactive=False)
        self.assertEqual((code, created), (1, []))
        self.assertIn('PHP 7.4 is not compatible here; choose one of: 8.1, 8.2, 8.3, 8.4', output)
        code, created, _, output = self.run_main(['Shop', '--services', 'pma rabbit', '--yes'], interactive=False)
        self.assertIn('Unknown services: rabbit', output)

    def test_ci_is_asked_or_given_and_alone_keeps_the_minimal_project(self):
        code, created, asked, output = self.run_main(['Demo', '--ci', 'github'], interactive=False)
        self.assertEqual((code, created, asked, self.ci), (0, [('Demo', None)], [], 'github'))
        self.assertIn('CI: GitHub Actions, ', output)
        self.assertIn('Settings -> Environments: staging and production', output)
        self.assertIn('deploy-variables ENV=prod names=1', output)
        argv = ['Shop', '--profile', 'generic', '--php-version', '8.4', '--database', 'mysql',
                '--database-version', '8.4', '--services', '']
        code, created, asked, output = self.run_main(argv, ['github', ''])
        self.assertEqual((code, self.ci, len(asked)), (0, 'github', 2))
        self.assertIn('CI          GitHub Actions (.github/workflows/deploy.yml)', output)
        code, created, asked, output = self.run_main(argv + ['--ci', 'bitbucket', '--yes'])
        self.assertEqual((code, self.ci, asked), (0, 'bitbucket', []))
        self.assertIn('Repository settings -> Deployments: Staging and Production', output)
        with self.assertRaises(SystemExit):
            self.run_main(['Demo', '--ci', 'gitlab'], interactive=False)

    def test_the_chosen_pipeline_is_written_with_ci_provider(self):
        from project_ci import ci_provider
        from project_env_files import file_settings
        for ci, path, other in (('bitbucket', 'bitbucket-pipelines.yml', '.github'),
                                ('github', '.github/workflows/deploy.yml', 'bitbucket-pipelines.yml')):
            with self.subTest(ci=ci), contextlib.redirect_stdout(io.StringIO()):
                app = scaffold(f'ci-{ci}', self.parent, ci=ci)
                source = 'github-deploy.yml' if ci == 'github' else 'bitbucket-pipelines.yml'
                self.assertEqual((app / path).read_bytes(), (ROOT / 'templates/pipelines' / source).read_bytes())
                self.assertFalse((app / other).exists())
                self.assertEqual(ci_provider(app, file_settings(app, 'prod')[0]), ci)
                result = subprocess.run(['make', '-s', '-C', str(app), f'SETUP_DIRECTORY={ROOT}', 'deploy-variables', 'names=1'],
                                        capture_output=True, text=True, timeout=30)
                self.assertEqual(result.returncode, 0, result.stderr)
                kind = 'secret' if ci == 'github' else 'secured'
                self.assertIn(f'DATABASE_PASSWORD {kind} required (setup)', result.stdout)

    def test_cancel_writes_nothing(self):
        code, created, _, output = self.run_main([], ['Nova'] + [''] * 7 + ['n'])
        self.assertEqual((code, created), (1, []))
        self.assertIn('nothing was created', output)

    def test_a_project_including_setup_core_files_gets_a_migration_hint(self):
        with contextlib.redirect_stdout(io.StringIO()):
            app = scaffold('legacy-include', self.parent)
        (app / 'compose').mkdir()
        (app / 'compose/base.yaml').write_text('include:\n  - ${ROOT_DIRECTORY}/docker/mysql/docker-compose.yml\n')
        with self.assertRaisesRegex(ValueError, "includes setup's core services; the runner loads them now"):
            Project(app)
        (app / 'env/common.env').write_text((app / 'env/common.env').read_text() + 'DATABASE_ENGINE=postgres\n')
        (app / 'compose/base.yaml').unlink()
        with self.assertRaisesRegex(ValueError, 'DATABASE_ENGINE must be mysql or mariadb'):
            Project(app)

    def test_a_prestashop_9_2_project_is_created_with_its_requirements(self):
        """PrestaShop 9.2.x (9.2.0 2026-09-30, 9.2.1 2026-11-09): PHP 8.1–8.5 (devdocs "9.1~9.2", the installer's
        install_version.php); the newest PHP image setup has, 8.5, is the default, as PrestaShop recommends."""
        from create_project import complete_options
        import compatibility
        self.assertEqual(compatibility.release_line('9.2.1'), '9.2')
        self.assertEqual(compatibility.check('9.2.1', '8.5', 'mysql', '8.4'), ([], []))
        self.assertTrue(compatibility.check('9.2.0', '8.0', 'mysql', '8.4')[0], 'PHP 8.0 is refused')
        options = complete_options({'profile': 'prestashop', 'ps_version': '9.2.1'})
        self.assertEqual((options['php_version'], options['database'], options['database_version']), ('8.5', 'mysql', '8.4'))
        code, created, _, output = self.run_main(['Gameroom', '--ps-version', '9.2.1', '--database', 'mariadb', '--yes'],
                                                 interactive=False)
        self.assertEqual(code, 0, output)
        self.assertEqual((created[0][1]['php_version'], created[0][1]['database_version']), ('8.5', '11.4'))
        self.assertNotIn('not in the setup compatibility table', output)
        with contextlib.redirect_stdout(io.StringIO()):
            app = scaffold('gameroom-new', self.parent, options)
        common = (app / 'env/common.env').read_text()
        for line in ('PS_VERSION=9.2.1', 'PHP_VERSION=8.5', 'MYSQL_VERSION=8.4'):
            self.assertIn(line, common)
        Project(app)  # the runner reads the new project's settings

    def test_answers_reach_the_project_files(self):
        from create_project import complete_options
        options = complete_options({'profile': 'prestashop', 'ps_version': '9.0.2', 'database': 'mariadb', 'services': 'pma'})
        with contextlib.redirect_stdout(io.StringIO()):
            app = scaffold('wizard-shop', self.parent, options)
        common = (app / 'env/common.env').read_text()
        for line in ('PROFILE=prestashop', 'PS_VERSION=9.0.2', 'PHP_VERSION=8.4', 'MARIADB_VERSION=11.4', 'SERVICES=pma'):
            self.assertIn(line, common)
        self.assertIn('DATABASE_ENGINE=mariadb', common)
        self.assertFalse((app / 'compose').exists(), 'the runner loads the core services; no setup paths in the project')
        self.assertFalse((app / 'public').exists(), 'the shop is cloned into app/public by the developer')
        project = Project(app)
        services = json.loads(project.capture(['config', '--format', 'json']))['services']
        self.assertTrue(services['database']['image'].startswith('mariadb-'))
        self.assertIn('pma', services)
