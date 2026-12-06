"""make test kind=<kind> [area=] [module=] [asana=] [changed=<base>] [suite=] [case=] [report=add]: one entry point for every
check kind of the shared test framework (its spec, section 6 "Kinds and commands"; its docs/08-check-kinds.md).

setup supplies the containers and the wiring; the framework (app/tests/test-framework) decides what is checked: its
`runner/tf check <kind>` scripts and rules, its report adapters. Every kind's result lands in the unified run report
(`tf report`, the same directory as make autotest-e2e's, data/playwright/report of ENV=test): a new report per run,
or with report=add the kind's next pass in the report already there, so one report holds e2e, PHPUnit, PHPStan and
the checks of the same change. The report never changes a kind's exit status; make test fails when the kind fails.

Selection arguments mean the same for every kind that takes them; a kind that cannot honour one refuses it (so a
selection never silently widens to the whole shop):
  area=A     the tests tagged @area:A (e2e), PHPUnit #[Group('area:A')]
  module=M   the module's tests, or modules/M/ of the shop code (static kinds), or the module's integrity checks
  asana=GID  the tests linked to that Asana task (e2e)
  changed=B  what changed since Git revision B: the tests covering it (e2e), the changed files (static kinds)
  suite=S    a framework suite (PHPUnit: the suite name - shop, project or a module; integrity: module.M)
  case=C     one case: its code (e2e), a PHPUnit --filter, a check id (integrity)
"""
from __future__ import annotations

import json
import os
import re
import secrets
import shlex
import subprocess
import sys
from pathlib import Path

KINDS = ('e2e', 'unit-ts', 'phpunit', 'phpstan', 'psalm-taint', 'deps-audit', 'exposed-files', 'leaks', 'smarty',
         'php-compat', 'migrations', 'integrity')
SELECTORS = ('area', 'module', 'asana', 'changed', 'suite', 'case')
# Which selection arguments each kind honours (docs/08-check-kinds.md of the framework has the same table).
APPLIES = {
    'e2e': {'area', 'module', 'asana', 'changed', 'case'},
    'unit-ts': {'module', 'case'},
    'phpunit': {'area', 'module', 'suite', 'case'},
    'phpstan': {'module', 'changed'},
    'psalm-taint': {'module', 'changed'},
    'deps-audit': {'module'},
    'exposed-files': {'changed'},
    'leaks': {'module', 'changed'},
    'smarty': {'module', 'changed'},
    'php-compat': {'module', 'changed'},
    'migrations': set(),
    'integrity': {'module', 'suite', 'case'},
}
# Kinds that act on ENV=test (its shop, copy or database); the others read the code and need no running stack.
ON_TEST = {'e2e', 'phpunit', 'smarty', 'integrity', 'migrations'}
FRAMEWORK = 'tests/test-framework'
REPORT = 'playwright/report'
LEAKS_DENY = 'TF_LEAKS_DENY'
MODULE = re.compile(r'^[A-Za-z0-9_-]+$')
REVISION = re.compile(r'^[A-Za-z0-9._/@^~-]+$')
CASE = re.compile(r'^[A-Za-z0-9._#:@-]+$')
AREA = re.compile(r'^[a-z0-9-]+(\.[a-z0-9-]+){0,2}$')


def check_selection(kind, selection):
    """The selection arguments given for KIND, validated; a ValueError for one the kind does not take."""
    if kind not in KINDS:
        raise ValueError(f'kind= takes one of {", ".join(KINDS)}, not {kind!r}')
    given = {k: v for k, v in selection.items() if v not in (None, '')}
    for name in given:
        if name not in SELECTORS:
            raise ValueError(f'unknown selection argument {name}=')
        if name not in APPLIES[kind]:
            takes = ', '.join(sorted(APPLIES[kind])) or 'none'
            raise ValueError(f'kind={kind} does not take {name}= (it takes: {takes})')
    patterns = {'module': MODULE, 'changed': REVISION, 'case': CASE, 'suite': CASE, 'area': AREA, 'asana': re.compile(r'^\d{6,20}$')}
    for name, value in given.items():
        if not patterns[name].fullmatch(value):
            raise ValueError(f'{name}={value[:60]!r} is not a valid value')
    return given


def framework(project):
    """app/tests/test-framework with its tf script, or a ValueError naming what is missing."""
    directory = Path(project.process_env['PROJECT_APP_DIRECTORY']) / FRAMEWORK
    tf = directory / 'runner' / 'tf'
    if not tf.is_file():
        raise ValueError(f'make test needs the shared test framework: {directory} has no runner/tf '
                         '(git submodule update --init tests/test-framework)')
    if not (directory / 'checks').is_dir():
        raise ValueError(f'{directory} has no checks/: update tests/test-framework (phase 8 or later)')
    return directory


class KindReport:
    """The unified run report around one kind: init (or, with add, the kind's next pass), the kind's native result
    through its adapter, the end and the close. A report failure is printed and never changes the kind's result."""

    def __init__(self, tf, directory, kind, project_name, add=False):
        self.tf, self.directory, self.kind, self.project_name, self.add = tf, Path(directory), kind, project_name, add

    def call(self, *arguments, verdict=False):
        command = [sys.executable, str(self.tf), 'report', arguments[0], '--dir', str(self.directory), *arguments[1:]]
        try:
            result = subprocess.run(command, capture_output=True, text=True, timeout=600)
        except (OSError, subprocess.SubprocessError) as error:
            print(f'tf report {arguments[0]}: {error} (the result is unchanged)', flush=True)
            return False
        if verdict and result.returncode in (0, 1) and result.stdout.strip():
            print(result.stdout.strip().splitlines()[-1], flush=True)
            return True
        if result.returncode:
            detail = (result.stderr or result.stdout).strip().splitlines()
            print(f'tf report {arguments[0]} failed: {detail[-1] if detail else result.returncode} (the result is unchanged)',
                  flush=True)
        return result.returncode == 0

    def begin(self):
        if self.add:
            if not (self.directory / 'report.json').is_file():
                raise ValueError(f'report=add: no report to add to ({self.directory}/report.json is missing) - run make test '
                                 'or make autotest-e2e without report=add first')
            self.call('add', '--kind', self.kind, '--begin')
            return
        self.directory.parent.mkdir(parents=True, exist_ok=True)
        self.call('init', '--run', secrets.token_hex(8), '--project', self.project_name, '--target', 'test',
                  '--kinds', self.kind, '--force')
        self.call('add', '--kind', self.kind, '--begin')

    def end(self, code, results):
        """results: [(format, file, suite or None)] of the kind's native outputs that exist."""
        added = False
        for fmt, path, suite in results:
            if Path(path).is_file() or Path(path).is_dir():
                self.call('add', '--kind', self.kind, '--format', fmt, str(path), *(['--suite', suite] if suite else []))
                added = True
        if not added:
            print(f'{self.kind}: no result file to add to the report', flush=True)
        self.call('add', '--kind', self.kind, '--end', '--exit-code', str(code))
        if not self.call('close', verdict=True):
            print(f'Run report: {self.directory / "index.html"}', flush=True)
        else:
            print(f'Run report: {self.directory / "index.html"}', flush=True)


def report_directory(project, given=None):
    if given:
        path = Path(given)
        if not path.is_absolute():
            raise ValueError('report_dir= takes an absolute directory')
        return path
    return Path(project.process_env['PROJECT_APP_DIRECTORY']) / '.generated/test/data' / REPORT


def work_directory(project, kind):
    path = Path(project.process_env['PROJECT_APP_DIRECTORY']) / '.generated/test/kinds' / kind
    path.mkdir(parents=True, exist_ok=True)
    for old in path.glob('*'):
        if old.is_file():
            old.unlink()
    return path


def tf_check(tf, kind, arguments, out):
    """runner/tf check KIND ARGUMENTS --out OUT: its exit code (0 passed, 1 failed, 2 could not run)."""
    command = [sys.executable, str(tf), 'check', kind, *arguments, '--out', str(out)]
    print(f'==> tf check {kind}', flush=True)
    return subprocess.run(command).returncode


def allow_file(project, name):
    path = Path(project.process_env['PROJECT_CONFIG_DIRECTORY']) / 'security' / name
    return ['--allow', str(path)] if path.is_file() else []


def selected(given, *names):
    out = []
    for name in names:
        if given.get(name):
            out += [f'--{name}', given[name]]
    return out


def with_tool(project, service):
    """The project with a QA tool's container (php-phpstan, php-psalm, php-lint) enabled for this run when SERVICES
    leaves it out: make test kind= supplies the kind's container (a tool profile, run --rm, never started by up)."""
    # The tool seeds its configuration (scope, baseline, psalm.xml) into config/<tool>/: the developer's directory, not
    # one Docker creates for root on the first mount.
    folder = {'php-lint': 'php-lint', 'php-phpstan': 'phpstan', 'php-psalm': 'psalm'}[service]
    (Path(project.process_env['PROJECT_CONFIG_DIRECTORY']) / folder).mkdir(parents=True, exist_ok=True)
    if service in project.settings.get('SERVICES', '').split():
        return project
    from project import Project
    services = ' '.join([*project.settings.get('SERVICES', '').split(), service])
    print(f'==> {service} enabled for this run (SERVICES in env/common.env does not list it)', flush=True)
    return Project(project.directory, project.environment, project.root, run_overrides={'SERVICES': services})


def test_environment(project):
    from project_testing import test_project
    return test_project(project)


def container_name(project, service):
    services = project.active_model()['services']
    if service not in services:
        raise ValueError(f'ENV={project.environment} has no {service} service')
    return services[service].get('container_name') or f'{project.settings["PROJECT_NAME"]}-{project.environment}-{service}'


# ---------------------------------------------------------------- kinds

def kind_leaks(project, given, work, tf):
    out = work / 'cases.json'
    arguments = ['--shop', project.process_env['PROJECT_WEB_DIRECTORY'], '--env-repo', project.process_env['PROJECT_APP_DIRECTORY'],
                 *allow_file(project, 'leaks-allow.txt'), *selected(given, 'module', 'changed')]
    for name in {project.settings.get('PROJECT_NAME'), project.settings.get('E2E_SHOP')} - {None, ''}:
        arguments += ['--self', name]
    deny = os.environ.get(LEAKS_DENY)
    if deny:
        arguments += ['--deny-file', deny]  # the private cross-client list: mounted at run time, never committed
    return tf_check(tf, 'leaks', arguments, out), [('cases', out, None)]


def kind_exposed_files(project, given, work, tf):
    """The static half on the code the ENV=test shop serves (its copy) when ENV=test is prepared, else on the
    working tree; the HEAD half against the ENV=test shop."""
    out = work / 'cases.json'
    shop = project.process_env['PROJECT_WEB_DIRECTORY']
    head = []
    if (Path(project.process_env['PROJECT_APP_DIRECTORY']) / 'env/test.env').is_file():
        test = test_environment(project)
        if not given.get('changed'):
            shop = str(test.web_directory)
        port = test.settings.get('LOCALHOST_PORT_SSL')
        scheme = 'https' if port else 'http'
        port = port or test.settings.get('LOCALHOST_PORT', '80')
        head = ['--base-url', f'{scheme}://{test.settings["DOMAIN"]}:{port}', '--connect', '127.0.0.1']
    arguments = ['--shop', shop, *head, *allow_file(project, 'exposed-allow.txt'), *selected(given, 'changed')]
    return tf_check(tf, 'exposed-files', arguments, out), [('cases', out, None)]


def kind_smarty(project, given, work, tf):
    """The ENV=test copy's php-fpm compiles the templates with the shop's Smarty; the copy is refreshed from the working
    tree first (as make phpunit does; sync=0 leaves it), so the templates selected in the working tree (module=,
    changed= by Git there) are the ones that compile."""
    test = test_environment(project)
    if given.get('sync', True):
        from project_bootstrap import initialize_test
        initialize_test(project, refresh=True)
    out = work / 'cases.json'
    php = f'docker exec -i {container_name(test, "php-fpm")} php'
    arguments = ['--shop', project.process_env['PROJECT_WEB_DIRECTORY'], '--php-command', php,
                 *allow_file(project, 'smarty-allow.txt'), *selected(given, 'module', 'changed')]
    return tf_check(tf, 'smarty', arguments, out), [('cases', out, None)]


def kind_integrity(project, given, work, tf):
    out = work / 'cases.json'
    arguments = ['--project', project.process_env['PROJECT_APP_DIRECTORY'], *selected(given, 'module')]
    if given.get('suite'):
        if not given['suite'].startswith('module.'):
            raise ValueError('kind=integrity suite= takes module.<module> (the suite of its checks)')
        arguments += ['--module', given['suite'][7:]]
    if given.get('case'):
        arguments += ['--case', given['case']]
    return tf_check(tf, 'integrity', arguments, out), [('cases', out, None)]


def kind_deps_audit(project, given, work, tf):
    out = work / 'cases.json'
    web = project.process_env['PROJECT_WEB_DIRECTORY']
    image = project.model()['services']['php-fpm']['image']
    found = subprocess.run(['docker', 'image', 'inspect', image], capture_output=True, env=project.child_env())
    if found.returncode:
        raise ValueError(f'kind=deps-audit runs composer and npm in the php-fpm image {image}, which is not built: make build')
    # The shop read-only on Docker's default network (the advisory databases are on the internet), as this account.
    run = (f'docker run --rm -i --network bridge --user {os.getuid()}:{os.getgid()} -e HOME=/tmp -e COMPOSER_HOME=/tmp/composer '
           f'-e npm_config_cache=/tmp/npm -e npm_config_update_notifier=false -v {shlex.quote(web)}:/var/www/html:ro '
           f"--entrypoint '' {shlex.quote(image)}")
    arguments = ['--shop', web, '--run-command', run, *allow_file(project, 'audit-allow.txt'), *selected(given, 'module')]
    return tf_check(tf, 'deps-audit', arguments, out), [('cases', out, None)]


def kind_php_compat(project, given, work, tf):
    from project_upgrade import php_lint
    project = with_tool(project, 'php-lint')
    paths = changed_paths(project, given, '.php')
    if paths == []:
        return 0, [('cases', write_cases(work, 'php-compat', [na_case('php-compat', 'syntax', 'n/a: no PHP file selected')]), None)]
    code = 0
    try:
        php_lint(project, None, ' '.join(shlex.quote(p) for p in paths) if paths else None)
    except subprocess.CalledProcessError as error:
        code = error.returncode or 1
    version = str(project.settings.get('PHP_VERSION') or '')
    report = Path(project.process_env['PROJECT_DOCKER_DIRECTORY']) / '.generated/php-lint' / f'php-lint-{version}.json'
    baseline = Path(project.process_env['PROJECT_CONFIG_DIRECTORY']) / 'php-lint/baseline.json'
    out = work / 'cases.json'
    converted = tf_check(tf, 'php-compat', ['--report', str(report), '--baseline', str(baseline),
                                            *(['--partial'] if paths else [])], out)
    return (code or converted), [('cases', out, None)]


def changed_paths(project, given, suffix):
    """module= / changed=: the shop paths to check (None = the kind's whole scope, [] = nothing selected)."""
    web = Path(project.process_env['PROJECT_WEB_DIRECTORY'])
    if given.get('module'):
        if not (web / 'modules' / given['module']).is_dir():
            raise ValueError(f'module={given["module"]}: no modules/{given["module"]}/ in the shop')
        return [f'modules/{given["module"]}']
    if given.get('changed'):
        done = subprocess.run(['git', '-C', str(web), 'diff', '--name-only', '--diff-filter=d', given['changed'], '--'],
                              capture_output=True, text=True)
        if done.returncode:
            raise ValueError(f'changed={given["changed"]}: {done.stderr.strip()[-200:]}')
        return [p for p in done.stdout.splitlines() if p.endswith(suffix)]
    return None


def kind_phpstan(project, given, work, tf):
    project = with_tool(project, 'php-phpstan')
    paths = changed_paths(project, given, '.php')
    data = Path(project.process_env['PROJECT_DATA_DIRECTORY']) / 'phpstan'
    data.mkdir(parents=True, exist_ok=True)
    target = data / 'tf-phpstan.json'
    target.unlink(missing_ok=True)
    if paths == []:
        return 0, [('cases', write_cases(work, 'phpstan', [na_case('phpstan', 'analyse', 'n/a: no PHP file selected')]), None)]
    selection = ' '.join(shlex.quote(f'/var/www/html/{p}') for p in paths or [])
    script = f'cd /var/www/html && /usr/local/bin/entrypoint.sh --error-format=json --no-progress {selection} > /tmp/phpstan/cache/tf-phpstan.json'
    code = 0
    try:
        project.run(['run', '--rm', '--no-deps', '--entrypoint', 'sh', 'php-phpstan', '-c', script], profiles='phpstan')
    except subprocess.CalledProcessError as error:
        code = error.returncode or 1
    if code and target.is_file():
        try:
            json.loads(target.read_text() or 'x')
        except ValueError:
            print(target.read_text()[-2000:])
    return code, [('phpstan', target, None)]


def kind_psalm(project, given, work, tf):
    from project_commands import run_qa
    project = with_tool(project, 'php-psalm')
    report = Path(project.process_env['PROJECT_DOCKER_DIRECTORY']) / '.generated/psalm/taint-report.json'
    report.unlink(missing_ok=True)
    code = 0
    try:
        run_qa(project, 'psalm')
    except subprocess.CalledProcessError as error:
        code = error.returncode or 1
    paths = changed_paths(project, given, '.php')
    if paths is None or not report.is_file():
        return code, [('psalm', report, None)]
    # Psalm always analyses the whole projectFiles (a flow crosses files); the selection narrows what is reported.
    issues = json.loads(report.read_text() or '[]')
    kept = [i for i in issues if any(str(i.get('file_path') or i.get('file_name') or '').split('/var/www/html/')[-1]
                                     .startswith(p) for p in paths)]
    selected_report = work / 'taint-report.selected.json'
    selected_report.write_text(json.dumps(kept))
    return (1 if any(i.get('severity') == 'error' for i in kept) else 0), [('psalm', selected_report, None)]


def kind_phpunit(project, given, work, tf):
    from project_testing import run_phpunit
    module = given.get('module') or given.get('suite')
    if given.get('suite') and given.get('module') and given['suite'] != given['module']:
        raise ValueError('kind=phpunit: suite= and module= name the same PHPUnit suite; give one')
    if module and module.startswith('module.'):
        module = module[7:]
    junit = work / 'junit'
    group = f'area:{given["area"]}' if given.get('area') else None
    code = 0
    try:
        suites = run_phpunit(project, module, given.get('case'), sync=given.get('sync', True), junit=junit, group=group)
    except ValueError as error:
        if not str(error).startswith('PHPUnit failed'):
            raise
        print(error, flush=True)
        code, suites = 1, None
    results = [('junit', path, f'phpunit.{path.stem}') for path in sorted(junit.glob('*.xml'))] if junit.is_dir() else []
    if suites == []:
        results = [('cases', write_cases(work, 'phpunit', [na_case('phpunit', 'suites', 'n/a: no PHPUnit suite found')]), None)]
    return code, results


def kind_unit_ts(project, given, work, tf):
    """The framework's offline unit tests (kit/unit, modules/<m>/unit) and the project's (tests/playwright/unit) in the
    Playwright image: no shop, no network (--network none; the browser tests use loopback only)."""
    from project_e2e import mount_points, playwright_image, tests_directory, FRAMEWORK_MOUNT
    directory = framework(project)
    image = playwright_image(project)
    modules = mount_points(project)
    report = work / 'report'
    report.mkdir(exist_ok=True)
    targets = ['kit/unit']
    if given.get('module'):
        if not (directory / 'modules' / given['module'] / 'unit').is_dir():
            raise ValueError(f'module={given["module"]}: the framework has no modules/{given["module"]}/unit')
        targets = [f'modules/{given["module"]}/unit']
    command = ['npx', 'playwright', 'test', f'--config={FRAMEWORK_MOUNT}/kit/playwright.unit.config.ts',
               '--output=/e2e/data/unit-output', f'--reporter=list,{FRAMEWORK_MOUNT}/tools/report/playwright-reporter.ts']
    if given.get('module'):
        command += [f'{FRAMEWORK_MOUNT}/{targets[0]}']
    if given.get('case'):
        command += ['--grep', re.escape(given['case'].split('#')[-1])]
    docker = ['docker', 'run', '--rm', '--network', 'none', '--user', f'{os.getuid()}:{os.getgid()}',
              '--label', 'setup.managed=1', '--label', 'setup.service=playwright-unit',
              '--env', 'HOME=/tmp', '--env', 'NODE_PATH=/e2e/tests/node_modules:/e2e/node_modules',
              '--env', 'TF_REPORT_DIR=/e2e/data/report', '--env', 'TF_REPORT_LIVE=0', '--env', 'TF_REPORT_KIND=unit-ts',
              '--volume', f'{directory}:{FRAMEWORK_MOUNT}:ro', '--volume', f'{modules}:/e2e/tests/node_modules:ro',
              '--volume', f'{work}:/e2e/data', '--workdir', FRAMEWORK_MOUNT, '--entrypoint', command[0], image, *command[1:]]
    print('==> unit-ts: ' + ' '.join(command), flush=True)
    code = subprocess.run(docker, env=project.child_env()).returncode
    return code, [('playwright-inbox', report / 'inbox' / 'unit-ts', None)]


def kind_migrations(project, given, work, tf):
    """setup's guarded migrations on ENV=test: the pending ones applied, rolled back and applied again, so both
    halves of each are proven before a deploy runs them."""
    from database_migrations_guarded import migrate, migrations_enabled, pending_migrations, rollback
    test = test_environment(project)
    if not migrations_enabled(test):
        return 0, [('cases', write_cases(work, 'migrations', [na_case('migrations', 'cycle',
                                                                       'n/a: the project has no guarded migrations')]), None)]
    pending, _ = pending_migrations(test)
    names = [identity for identity, *_ in pending]
    case = {'id': 'migrations#cycle', 'title': 'Every pending migration applies, rolls back and applies again',
            'outcome': 'passed', 'gates': True, 'suite': 'migrations', 'annotations': [
                {'type': 'migrations', 'description': ', '.join(names) or 'none pending'}]}
    step = 'migrate'
    try:
        migrate(test)
        if names:
            step = 'rollback'
            rollback(test, names=names)
            step = 'migrate again'
            migrate(test)
    except (ValueError, subprocess.CalledProcessError) as error:
        case.update(outcome='failed', error={'message': f'{step}: {error}'[:2000], 'stack': '', 'location': ''})
    return (1 if case['outcome'] == 'failed' else 0), [('cases', write_cases(work, 'migrations', [case]), None)]


def na_case(kind, name, reason):
    return {'id': f'{kind}#{name}', 'title': f'{kind}: {name}', 'outcome': 'n/a', 'reason': reason, 'gates': True,
            'suite': kind}


def write_cases(work, kind, cases):
    out = work / 'cases.json'
    out.write_text(json.dumps({'cases': cases, 'findings': []}, indent=1) + '\n')
    return out


def kind_e2e(project, given, report=None, workers=None):
    """make autotest-e2e with the selection as Playwright arguments; its report is the run report already."""
    directory = framework(project)
    arguments = []
    picks = [f'--{k}={given[k]}' for k in ('area', 'module', 'asana', 'changed') if given.get(k)]
    if picks:
        app = project.process_env['PROJECT_APP_DIRECTORY']
        command = [sys.executable, str(directory / 'runner/tf'), 'tags', '--project', app, 'select', *picks]
        if given.get('changed'):
            command += ['--shop', project.process_env['PROJECT_WEB_DIRECTORY']]
        done = subprocess.run(command, capture_output=True, text=True)
        if done.returncode or not done.stdout.strip():
            raise ValueError(f'tf tags select: {(done.stderr or done.stdout).strip()[-300:] or "selects no test"}')
        lines = done.stdout.strip().splitlines()
        arguments += ['--grep', lines[0]] + lines[1:]
    if given.get('case'):
        code = given['case'].split('#')[-1]
        arguments += ['--grep', rf'(^|\s|\]){re.escape(code)}(\s|$)']
    setup = Path(__file__).resolve().parent
    environment = {**os.environ, 'AUTOTEST_PROJECT_ROOT': project.process_env['PROJECT_DOCKER_DIRECTORY'],
                   'SETUP_DIRECTORY': str(setup.parent), 'AUTOTEST_REPORT': report or '', 'AUTOTEST_RUN_WORKERS': workers or ''}
    command = ['bash', str(setup / 'autotest' / 'autotest-e2e'), ' '.join(shlex.quote(a) for a in arguments)] if arguments \
        else ['bash', str(setup / 'autotest' / 'autotest-e2e')]
    return subprocess.run(command, env=environment).returncode


RUNNERS = {'unit-ts': kind_unit_ts, 'phpunit': kind_phpunit, 'phpstan': kind_phpstan, 'psalm-taint': kind_psalm,
           'deps-audit': kind_deps_audit, 'exposed-files': kind_exposed_files, 'leaks': kind_leaks, 'smarty': kind_smarty,
           'php-compat': kind_php_compat, 'migrations': kind_migrations, 'integrity': kind_integrity}


def run_test_kind(project, kind, selection=None, report=None, report_dir=None, sync=True, workers=None):
    """make test kind=KIND [selection] [report=add] [report_dir=DIR] [sync=0]; a ValueError when the kind fails."""
    given = check_selection(kind, selection or {})
    if report not in (None, '', 'add'):
        raise ValueError(f'report= takes add, not {report[:40]!r}')
    if project.environment != 'local':
        raise ValueError('make test runs from ENV=local (kinds that need ENV=test use it themselves)')
    directory = framework(project)
    if kind == 'e2e':
        if report_dir:
            raise ValueError('kind=e2e writes the report make autotest-e2e writes: leave out report_dir=')
        code = kind_e2e(project, given, report, workers)
        if code:
            raise ValueError(f'make test kind=e2e failed (exit {code})')
        return 0
    tf = directory / 'runner' / 'tf'
    rep = KindReport(tf, report_directory(project, report_dir), kind, project.settings['PROJECT_NAME'], add=report == 'add')
    rep.begin()
    work = work_directory(project, kind)
    if kind in ('phpunit', 'smarty'):
        given = {**given, 'sync': sync}
    code, results = 2, []
    try:
        code, results = RUNNERS[kind](project, given, work, tf)
    finally:
        rep.end(code, results)
    if code:
        raise ValueError(f'make test kind={kind} failed (exit {code}); the run report has the findings')
    print(f'make test kind={kind}: passed')
    return 0
