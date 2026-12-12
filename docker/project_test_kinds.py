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
  changed=B  what changed since Git revision B: the tests covering it (e2e), the changed files (static kinds); duplicates
             needs it (the base revision its new clones are counted against)
  suite=S    a framework suite (PHPUnit: the suite name - shop, project or a module; integrity: module.M)
  case=C     one case: its code (e2e), a PHPUnit --filter, a check id (integrity)

In a Server OPS test session (TEST_SESSION=on, session-autotest-v1) every kind but e2e (the session's make e2e) runs, and
nothing of the caller's runs on this machine or with a way out:
  - the host-side checks (leaks, exposed-files, smarty's template list, deps-audit's lock files) read the session's shop
    code (TEST_APP_SOURCE: the regular files setup-server wrote, which no container writes), never ENV=test's copy;
    leaks gets a throwaway Git index of it (it checks what Git tracks) and never the private deny list (TF_LEAKS_DENY);
  - the tools that load the shop's code (phpstan, psalm, php-lint) run in the session's confined ENV=test (internal
    network or none, its limits and labels) on ENV=test's copy, with config/<tool>/ read-only and their reports in
    .generated/test; deps-audit's composer/npm container gets the session's confinement and composer --no-plugins;
  - exposed-files has no HEAD half (TEST_HOST_ROUTE=off publishes nothing); changed= is refused (the session's code has
    no Git history); the copy is never refreshed from a working tree (sync=0: test-prepare made it);
  - what a container wrote is read only after symlinks and special files are removed from it (project_autotest).
"""
from __future__ import annotations

import json
import os
import re
import secrets
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

KINDS = ('e2e', 'unit-ts', 'phpunit', 'phpstan', 'psalm-taint', 'deps-audit', 'exposed-files', 'leaks', 'smarty',
         'php-compat', 'secrets', 'duplicates', 'migrations', 'integrity')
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
    'secrets': set(),
    'duplicates': {'changed'},
    'migrations': set(),
    'integrity': {'module', 'suite', 'case'},
}
# Selection arguments a kind cannot run without: duplicates counts the clones a change adds, so it never scores the whole project.
REQUIRED = {'duplicates': {'changed': 'a base revision to count the new clones against, for example changed=origin/master'}}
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
    for name, meaning in REQUIRED.get(kind, {}).items():
        if name not in given:
            raise ValueError(f'kind={kind} needs {name}= ({meaning}): it never scores the whole project')
    patterns = {'module': MODULE, 'changed': REVISION, 'case': CASE, 'suite': CASE, 'area': AREA, 'asana': re.compile(r'^\d{6,20}$')}
    for name, value in given.items():
        if not patterns[name].fullmatch(value):
            raise ValueError(f'{name}={value[:60]!r} is not a valid value')
    return given


def in_session(project):
    from project_autotest import session
    return session(project)


def shop_code(project):
    """The shop code the host-side checks read: the working tree's (PROJECT_WEB_DIRECTORY), or a session's own
    (TEST_APP_SOURCE), which no container writes."""
    found = in_session(project)
    return str(found['app']) if found else project.process_env['PROJECT_WEB_DIRECTORY']


def framework(project):
    """app/tests/test-framework (a session's trusted copy of it) with its tf script, or a ValueError naming what is
    missing."""
    found = in_session(project)
    directory = found['framework'] if found else Path(project.process_env['PROJECT_APP_DIRECTORY']) / FRAMEWORK
    tf = directory / 'runner' / 'tf'
    if not tf.is_file():
        raise ValueError(f'make test needs the shared test framework: {directory} has no runner/tf '
                         '(git submodule update --init tests/test-framework)')
    if not (directory / 'checks').is_dir():
        raise ValueError(f'{directory} has no checks/: update tests/test-framework (phase 8 or later)')
    return directory


def report_commits(project, framework_root, overlay=False):
    """Record only revisions known to represent the inputs. A missing stamp disables mutation proof."""
    if in_session(project):
        supplied = os.environ.get('TF_REPORT_COMMITS', '')
        if not supplied:
            return []
        values = supplied.split(',')
        if (any(not re.fullmatch(r'(shop|env|setup|framework|specs)=[0-9a-f]{40}', item) for item in values)
                or len({v.split('=')[0] for v in values}) != len(values)):
            raise ValueError('invalid session report revisions')
    else:
        if overlay:
            return []
        env = project.process_env
        app = Path(env['PROJECT_APP_DIRECTORY'])
        if not (app / '.git').exists() and not (app.parent / '.git').exists():
            return []
        roots = {'env': app, 'shop': Path(env.get('PROJECT_WEB_DIRECTORY') or app / 'public'),
                 'framework': Path(framework_root), 'setup': Path(__file__).resolve().parents[1]}
        from project_testing import clean_revision
        values = []
        for name, root in roots.items():
            if name == 'shop' and root.parts[-3:] == ('.generated', 'test', 'app'):
                stamp = root.parent / 'shop-commit'
                try:
                    sha = stamp.read_text().strip() if stamp.is_file() and not stamp.is_symlink() else None
                except (OSError, ValueError):
                    sha = None
            else:
                sha = clean_revision(root, environment=name == 'env')
            if sha and re.fullmatch(r'[0-9a-f]{40}', sha):
                values.append(f'{name}={sha}')
    return [arg for value in sorted(values) for arg in ('--commit', value)]


def check_report_commits(directory, commits):
    """Do not append results to a different revision or mix stamped and unstamped inputs."""
    try:
        report = json.loads((directory / 'report.json').read_text())
        recorded = report.get('run', {}).get('commits', {})
    except (OSError, ValueError, AttributeError) as error:
        raise ValueError('report=add: cannot read the previous report revisions') from error
    current = dict(item.split('=', 1) for item in commits[1::2])
    if recorded != current:
        raise ValueError('report=add: input revisions changed or are unavailable, start a new report')


def report_verdict(directory, kind, adding, result):
    """Allow a red combined report only when the current append has its own passing verdict."""
    if result.stdout.strip():
        print(result.stdout.strip().splitlines()[-1], flush=True)
    if result.returncode == 0:
        return result.stdout.strip().startswith('tf report: pass ')
    if not adding or result.returncode != 1 or not result.stdout.startswith('tf report: fail '):
        return False
    try:
        data = json.loads((directory / 'report.json').read_text())
        current = data['kinds'][kind]
        attempt = current['attempt']
        return (data['gate']['verdict'] == 'fail' and current['exitCode'] == 0 and current.get('ended')
                and attempt.get('complete') is True and attempt.get('passed') is True
                and attempt.get('number') == (len(current.get('passes', [])) or 1))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False


class KindReport:
    """The unified run report around one kind: init (or, with add, the kind's next pass), the kind's native result
    through its adapter, the end and the close. A report failure must not look like a successful run."""

    def __init__(self, tf, directory, kind, project_name, add=False, baseline=None, commits=()):
        self.commits = commits
        self.baseline = baseline
        self.tf, self.directory, self.kind, self.project_name, self.add = tf, Path(directory), kind, project_name, add

    def call(self, *arguments, verdict=False):
        command = [sys.executable, '-B', str(self.tf), 'report', arguments[0], '--dir', str(self.directory), *arguments[1:]]
        try:
            result = subprocess.run(command, capture_output=True, text=True, timeout=600)
        except (OSError, subprocess.SubprocessError) as error:
            print(f'tf report {arguments[0]}: {error}', flush=True)
            return False
        if verdict:
            return report_verdict(self.directory, self.kind, self.add, result)
        if result.returncode:
            detail = (result.stderr or result.stdout).strip().splitlines()
            print(f'tf report {arguments[0]} failed: {detail[-1] if detail else result.returncode}',
                  flush=True)
        return result.returncode == 0

    def require(self, *arguments):
        if not self.call(*arguments):
            raise ValueError(f'tf report {arguments[0]} failed before the run')

    def begin(self):
        if self.add:
            if not (self.directory / 'report.json').is_file():
                raise ValueError(f'report=add: no report to add to ({self.directory}/report.json is missing) - run make test '
                                 'or make autotest-e2e without report=add first')
            check_report_commits(self.directory, self.commits)
            self.require('add', '--kind', self.kind, '--begin')
            return
        self.directory.parent.mkdir(parents=True, exist_ok=True)
        self.require('init', '--run', secrets.token_hex(8), '--project', self.project_name, '--target', 'test',
                  '--kinds', self.kind, '--force', *self.commits)
        self.require('add', '--kind', self.kind, '--begin')

    def end(self, code, results):
        """results: [(format, file, suite or None)] of the kind's native outputs that exist."""
        sources = [(fmt, path, suite) for fmt, path, suite in results if Path(path).is_file() or Path(path).is_dir()]
        imported = bool(sources) and len(sources) == len(results)
        if not imported:
            print(f'{self.kind}: missing result file for this attempt', flush=True)
        ended = False
        for n, (fmt, path, suite) in enumerate(sources):
            args = ['add', '--kind', self.kind, '--format', fmt, str(path)]
            if suite:
                args += ['--suite', suite]
            if self.baseline and fmt in ('phpstan', 'psalm'):
                args += ['--baseline', str(self.baseline)]
            last = n == len(sources) - 1
            if last:
                args += ['--end', '--exit-code', str(code if imported else code or 2)]
            ok = self.call(*args)
            imported &= ok
            ended = last and ok
        if not ended:
            self.call('add', '--kind', self.kind, '--end', '--exit-code', str(code or 2))
        recorded = imported
        closed = self.call('close', verdict=True)
        print(f'Run report: {self.directory / "index.html"}', flush=True)
        if not code and not (recorded and ended and closed):
            raise ValueError(f'tf report failed to record {self.kind}')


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
    # In writable environments the tool seeds its configuration (scope, baseline, psalm.xml) into config/<tool>/: create
    # it as the developer's directory, not root's. In ENV=test config/<tool>/ is read-only (SETUP_QA_CONFIG_ACCESS=ro),
    # so creating an empty directory would mount it :ro and prevent the tool from seeding its container-local defaults.
    if project.environment != 'test':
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


def gate_client(project):
    return ['docker', 'exec', '-i', container_name(project, 'database'), 'sh', '-c',
            'exec "$(command -v mariadb || command -v mysql)" "$@"', 'sh', '--batch',
            '--default-character-set=utf8mb4', '--user=autotest_gate', '--database=' + project.settings['DATABASE_NAME']]


def container_name(project, service):
    services = project.active_model()['services']
    if service not in services:
        raise ValueError(f'ENV={project.environment} has no {service} service')
    return services[service].get('container_name') or f'{project.settings["PROJECT_NAME"]}-{project.environment}-{service}'


# ---------------------------------------------------------------- kinds

GIT_SAFE = ['-c', 'core.hooksPath=/dev/null', '-c', 'core.fsmonitor=false', '-c', 'core.autocrlf=false',
            '-c', 'core.symlinks=false']


def session_git_tree(project, work):
    """A session's shop code as a Git work tree (leaks checks what Git tracks; setup-server's copy has no .git):
    .generated/test/kinds/leaks/shop, every regular file of TEST_APP_SOURCE hard-linked (copied across file systems)
    and added to a fresh index. Git runs with no hooks, no user or system configuration and no filters."""
    source = in_session(project)['app']
    tree = work / 'shop'
    if tree.exists() or tree.is_symlink():
        shutil.rmtree(tree) if tree.is_dir() and not tree.is_symlink() else tree.unlink()
    tree.mkdir(mode=0o700)
    for current, directories, names in os.walk(source, followlinks=False):
        relative = Path(current).relative_to(source)
        directories[:] = [name for name in directories if name != '.git' and not (Path(current) / name).is_symlink()]
        (tree / relative).mkdir(mode=0o700, exist_ok=True)
        for name in names:
            path = Path(current) / name
            if not stat.S_ISREG(os.lstat(path).st_mode):
                continue
            try:
                os.link(path, tree / relative / name, follow_symlinks=False)
            except OSError:
                shutil.copyfile(path, tree / relative / name, follow_symlinks=False)
    environment = {'PATH': os.environ.get('PATH', '/usr/bin:/bin'), 'HOME': str(work), 'GIT_CONFIG_NOSYSTEM': '1',
                   'GIT_CONFIG_GLOBAL': '/dev/null', 'GIT_TERMINAL_PROMPT': '0'}
    for arguments in (['init', '-q'], ['add', '-A', '--', '.']):
        subprocess.run(['git', *GIT_SAFE, '-C', str(tree), *arguments], env=environment, check=True,
                       capture_output=True)
    return tree


def kind_leaks(project, given, work, tf):
    out = work / 'cases.json'
    shop = session_git_tree(project, work) if in_session(project) else project.process_env['PROJECT_WEB_DIRECTORY']
    arguments = ['--shop', str(shop), '--env-repo', project.process_env['PROJECT_APP_DIRECTORY'],
                 *allow_file(project, 'leaks-allow.txt'), *selected(given, 'module', 'changed')]
    for name in {project.settings.get('PROJECT_NAME'), project.settings.get('E2E_SHOP')} - {None, ''}:
        arguments += ['--self', name]
    deny = os.environ.get(LEAKS_DENY)
    # The private cross-client list: mounted at run time, never committed - and never in a session, whose report the
    # caller reads (its findings would name other clients).
    if deny and not in_session(project):
        arguments += ['--deny-file', deny]
    return tf_check(tf, 'leaks', arguments, out), [('cases', out, None)]


# secrets and duplicates read the Git history of the repositories, which a test session's code (no .git) does not have.
DOCKER_DEFAULTS = Path(__file__).with_name('config')
GITLEAKS_IMAGE = 'ghcr.io/gitleaks/gitleaks:v{}'


def pin(project, name):
    """A tool version pinned in docker/.env (GITLEAKS_VERSION, JSCPD_VERSION)."""
    value = (getattr(project, 'settings', None) or {}).get(name)
    if not value:
        from project_env_files import read_dotenv
        value = read_dotenv(Path(__file__).with_name('.env')).get(name)
    if not value:
        raise ValueError(f'{name} is not pinned in docker/.env')
    return str(value).split()[0]


def host_tool(name):
    """The host binary of a tool (setup's pinned .tools/, hook_tools.py; else PATH) and its version."""
    from hook_tools import TOOLS_DIR
    binary = shutil.which(str(TOOLS_DIR / name)) or shutil.which(name)
    if not binary:
        return None, None
    done = subprocess.run([binary, '--version'] if name == 'jscpd' else [binary, 'version'], capture_output=True, text=True)
    found = re.search(r'\d+\.\d+\.\d+', done.stdout + done.stderr)
    return binary, found.group(0) if found else None


def repository_root(path, what):
    done = subprocess.run(['git', '-C', str(path), 'rev-parse', '--show-toplevel'], capture_output=True, text=True)
    if done.returncode:
        raise ValueError(f'{what} {path} is not a Git work tree: kind=secrets scans its history')
    return done.stdout.strip()


def refuse_in_session(project, kind):
    if in_session(project):
        raise ValueError(f'kind={kind} needs the shop\'s Git history, which a test session\'s code does not have')


def kind_secrets(project, given, work, tf):
    """gitleaks over the whole Git history of the shop and the environment repository (nightly or by hand: minutes).
    The pinned host binary when there is one, else the pinned image (no network, the repositories read-only); always
    --redact (tf check secrets), its redacted reports in .generated/gitleaks/. Config: the project's
    config/gitleaks/gitleaks.toml, else setup's default. Baseline: config/gitleaks/shop.gitleaksignore and
    app.gitleaksignore of the environment repository, never a file in the shop (its tree goes to LIVE)."""
    refuse_in_session(project, 'secrets')
    version = pin(project, 'GITLEAKS_VERSION')
    app, web = project.process_env['PROJECT_APP_DIRECTORY'], project.process_env['PROJECT_WEB_DIRECTORY']
    roots = sorted({repository_root(app, 'the environment repository'), repository_root(web, 'the shop')})
    baselines = Path(project.process_env.get('PROJECT_CONFIG_DIRECTORY', '')) / 'gitleaks'
    own = baselines / 'gitleaks.toml'
    config = own if own.is_file() else DOCKER_DEFAULTS / 'gitleaks/gitleaks.toml'
    report = Path(project.process_env.get('PROJECT_DOCKER_DIRECTORY') or app) / '.generated/gitleaks'
    report.mkdir(parents=True, exist_ok=True)
    binary, found = host_tool('gitleaks')
    if binary and found == version:
        command = binary
    else:
        # The baseline directory only when it exists: docker run -v would create a missing one as root.
        shown = [*roots, str(config.parent)] + ([str(baselines)] if baselines.is_dir() else [])
        mounts = [f'{path}:{path}:ro' for path in dict.fromkeys(shown)] + [f'{report}:{report}']
        command = ' '.join(shlex.quote(part) for part in [
            'docker', 'run', '--rm', '--network', 'none', '--user', f'{os.getuid()}:{os.getgid()}', '-e', 'HOME=/tmp',
            '-e', 'GIT_CONFIG_COUNT=1', '-e', 'GIT_CONFIG_KEY_0=safe.directory', '-e', 'GIT_CONFIG_VALUE_0=*',
            *[a for mount in mounts for a in ('-v', mount)], GITLEAKS_IMAGE.format(version)])
        print(f'==> gitleaks {version}: {"host binary is " + found if binary else "no host binary"}; the image runs it', flush=True)
    out = work / 'cases.json'
    arguments = ['--shop', web, '--env-repo', app, '--config', str(config), '--baseline-dir', str(baselines),
                 '--gitleaks-command', command, '--report-dir', str(report)]
    return tf_check(tf, 'secrets', arguments, out), [('cases', out, None)]


def kind_duplicates(project, given, work, tf):
    """jscpd against the base revision (changed=): the clones a change adds to the shop's own code (config/jscpd/scope.txt,
    else the framework's default). The pinned host binary only (.tools/jscpd, make git-hooks). Reports in .generated/jscpd/."""
    refuse_in_session(project, 'duplicates')
    version = pin(project, 'JSCPD_VERSION')
    binary, found = host_tool('jscpd')
    if found != version:
        raise ValueError(f'kind=duplicates needs jscpd {version} ({"found " + found if found else "not installed"}): '
                         f'make git-hooks fetches it into .tools/')
    scope = Path(project.process_env.get('PROJECT_CONFIG_DIRECTORY', '')) / 'jscpd/scope.txt'
    report = Path(project.process_env.get('PROJECT_DOCKER_DIRECTORY') or project.process_env['PROJECT_APP_DIRECTORY']) / '.generated/jscpd'
    report.mkdir(parents=True, exist_ok=True)
    out = work / 'cases.json'
    arguments = ['--shop', project.process_env['PROJECT_WEB_DIRECTORY'], '--jscpd-command', binary, '--report-dir', str(report),
                 *(['--scope', str(scope)] if scope.is_file() else []), *selected(given, 'changed')]
    return tf_check(tf, 'duplicates', arguments, out), [('cases', out, None)]


def kind_exposed_files(project, given, work, tf):
    """The static half on the code the ENV=test shop serves (its copy) when ENV=test is prepared, else on the
    working tree; the HEAD half against the ENV=test shop."""
    out = work / 'cases.json'
    shop = shop_code(project)
    head = []
    if in_session(project):
        pass  # the session's own code; nothing is published (TEST_HOST_ROUTE=off): no HEAD half
    elif (Path(project.process_env['PROJECT_APP_DIRECTORY']) / 'env/test.env').is_file():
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
    arguments = ['--shop', shop_code(project), '--php-command', php,
                 *allow_file(project, 'smarty-allow.txt'), *selected(given, 'module', 'changed')]
    return tf_check(tf, 'smarty', arguments, out), [('cases', out, None)]


def kind_integrity(project, given, work, tf):
    out = work / 'cases.json'
    arguments = ['--project', project.process_env['PROJECT_APP_DIRECTORY'], *selected(given, 'module')]
    if in_session(project):
        # The session's own database container (its stack has its own name), read as the SELECT-only account.
        test = test_environment(project)
        prefix = test.settings.get('PS_DATABASE_PREFIX') or 'ps_'
        if not re.fullmatch(r'[A-Za-z0-9_]+', prefix):
            raise ValueError('invalid test database prefix')
        arguments += ['--db-command', shlex.join(gate_client(test)), '--prefix', prefix]
    if given.get('suite'):
        if not given['suite'].startswith('module.'):
            raise ValueError('kind=integrity suite= takes module.<module> (the suite of its checks)')
        arguments += ['--module', given['suite'][7:]]
    if given.get('case'):
        arguments += ['--case', given['case']]
    return tf_check(tf, 'integrity', arguments, out), [('cases', out, None)]


# A session's deps-audit container: on the bridge network (the advisory databases are on the internet) with the session's
# confinement; composer never loads a plugin of the shop's vendor/ (--no-plugins), npm audits the lock file only.
NO_PLUGINS = 'if [ "$1" = composer ]; then exec "$@" --no-plugins; fi; exec "$@"'


def session_confinement(project, memory='1g'):
    """docker run options of a one-off container of a session's kind: what its ENV=test services get."""
    options = ['--cap-drop', 'ALL', '--security-opt', 'no-new-privileges:true', '--read-only',
               '--tmpfs', '/tmp:size=512m,mode=1777', '--memory', memory, '--memory-swap', memory, '--cpus', '1',
               '--pids-limit', '512']
    owner = str(project.settings.get('TEST_SESSION_ID') or '')
    parent = str(project.settings.get('TEST_CGROUP_PARENT') or '')
    return options + (['--label', f'setup.session={owner}'] if owner else []) + \
        (['--cgroup-parent', parent] if parent else [])


def kind_deps_audit(project, given, work, tf):
    out = work / 'cases.json'
    web = shop_code(project)
    image = project.model()['services']['php-fpm']['image']
    found = subprocess.run(['docker', 'image', 'inspect', image], capture_output=True, env=project.child_env())
    if found.returncode:
        raise ValueError(f'kind=deps-audit runs composer and npm in the php-fpm image {image}, which is not built: make build')
    # The shop read-only on Docker's default network (the advisory databases are on the internet), as this account.
    if in_session(project):
        confined = ' '.join(shlex.quote(option) for option in session_confinement(project))
        run = (f'docker run --rm -i --network bridge --user {os.getuid()}:{os.getgid()} {confined} -e HOME=/tmp '
               f'-e COMPOSER_HOME=/tmp/composer -e npm_config_cache=/tmp/npm -e npm_config_update_notifier=false '
               f'-v {shlex.quote(web)}:/var/www/html:ro --label setup.managed=1 --label setup.service=deps-audit '
               f'--entrypoint sh {shlex.quote(image)} -c {shlex.quote(NO_PLUGINS)} sh')
    else:
        run = (f'docker run --rm -i --network bridge --user {os.getuid()}:{os.getgid()} -e HOME=/tmp -e COMPOSER_HOME=/tmp/composer '
               f'-e npm_config_cache=/tmp/npm -e npm_config_update_notifier=false -v {shlex.quote(web)}:/var/www/html:ro '
               f"--entrypoint '' {shlex.quote(image)}")
    arguments = ['--shop', web, '--run-command', run, *allow_file(project, 'audit-allow.txt'), *selected(given, 'module')]
    return tf_check(tf, 'deps-audit', arguments, out), [('cases', out, None)]


def tool_project(project, service):
    """The project a QA tool runs in: the working tree's ENV=local, or a session's confined ENV=test (its copy of the
    shop, read-only), with the tool's service for this run."""
    return with_tool(test_environment(project) if in_session(project) else project, service)


def qa_output(project, tool):
    """A QA tool's report directory (.generated/<tool>, ENV=test's .generated/test/qa/<tool>), its links removed in a
    session before the host reads it."""
    directory = Path(project.process_env['PROJECT_QA_DIRECTORY']) / tool
    if in_session(project):
        from project_autotest import safe_output
        safe_output(project, directory)
    return directory


def kind_php_compat(project, given, work, tf):
    from project_upgrade import php_lint
    project = tool_project(project, 'php-lint')
    paths = changed_paths(project, given, '.php')
    if paths == []:
        return 0, [('cases', write_cases(work, 'php-compat', [na_case('php-compat', 'syntax', 'n/a: no PHP file selected')]), None)]
    code = 0
    try:
        php_lint(project, None, ' '.join(shlex.quote(p) for p in paths) if paths else None)
    except subprocess.CalledProcessError as error:
        code = error.returncode or 1
    version = str(project.settings.get('PHP_VERSION') or '')
    report = qa_output(project, 'php-lint') / f'php-lint-{version}.json'
    baseline = Path(project.process_env['PROJECT_CONFIG_DIRECTORY']) / 'php-lint/baseline.json'
    out = work / 'cases.json'
    converted = tf_check(tf, 'php-compat', ['--report', str(report), '--baseline', str(baseline),
                                            *(['--partial'] if paths else [])], out)
    return (code or converted), [('cases', out, None)]


def changed_paths(project, given, suffix):
    """module= / changed=: the shop paths to check (None = the kind's whole scope, [] = nothing selected)."""
    web = Path(project.process_env['PROJECT_WEB_DIRECTORY'])
    if given.get('changed') and in_session(project):
        raise ValueError('changed= needs the shop\'s Git history, which a test session\'s code does not have: use module=')
    if given.get('module') and given.get('changed'):
        raise ValueError('give module= or changed= for a file selection, not both')
    if given.get('module'):
        if not (web / 'modules' / given['module']).is_dir():
            raise ValueError(f'module={given["module"]}: no modules/{given["module"]}/ in the shop')
        return [f'modules/{given["module"]}']
    if given.get('changed'):
        done = subprocess.run(['git', '-C', str(web), 'diff', '--name-only', '--diff-filter=d', '--end-of-options', given['changed'], '--'],
                              capture_output=True, text=True)
        if done.returncode:
            raise ValueError(f'changed={given["changed"]}: {done.stderr.strip()[-200:]}')
        return [p for p in done.stdout.splitlines() if p.endswith(suffix)]
    return None


def kind_phpstan(project, given, work, tf):
    project = tool_project(project, 'php-phpstan')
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
    if in_session(project):
        from project_autotest import safe_output
        safe_output(project, data)
    if code and target.is_file():
        try:
            json.loads(target.read_text() or 'x')
        except ValueError:
            print(target.read_text()[-2000:])
    return code, [('phpstan', target, None)]


def kind_psalm(project, given, work, tf):
    from project_commands import run_qa
    project = tool_project(project, 'php-psalm')
    qa_dir = Path(project.process_env['PROJECT_QA_DIRECTORY']) / 'psalm'
    report = qa_dir / 'taint-report.json'
    run_log = qa_dir / 'taint-run.log'
    report.unlink(missing_ok=True)
    run_log.unlink(missing_ok=True)
    status = qa_dir / 'taint-exit'
    status.unlink(missing_ok=True)
    code = 0
    try:
        run_qa(project, 'psalm')
    except subprocess.CalledProcessError as error:
        code = error.returncode or 1
    qa_output(project, 'psalm')
    if not report.is_file():
        print('kind=psalm-taint: Psalm produced no taint-report.json (process crashed or did not finish)',
              file=sys.stderr, flush=True)
        return (code or 1), [('psalm', report, None)]
    raw = report.read_text().strip()
    try:
        issues = json.loads(raw) if raw else None
    except ValueError:
        issues = None
    if not isinstance(issues, list):
        print('kind=psalm-taint: taint-report.json is empty or not a JSON list (Psalm did not finish cleanly)',
              file=sys.stderr, flush=True)
        return (code or 1), [('psalm', report, None)]
    if run_log.is_file() and 'No files analyzed' in run_log.read_text(errors='replace'):
        print('kind=psalm-taint: Psalm analyzed 0 files (check projectFiles in config/psalm/psalm.xml)',
              file=sys.stderr, flush=True)
        return (code or 1), [('psalm', report, None)]
    paths = changed_paths(project, given, '.php')
    if paths is None:
        return code, [('psalm', report, None)]
    if code and not issues:
        print(f'kind=psalm-taint: Psalm failed (exit {code}) with no reported issues; not treating selection as clean',
              file=sys.stderr, flush=True)
        return code, [('psalm', report, None)]
    # Make returns 2 for any failed recipe. Narrow a failed run only for a proven Psalm findings exit.
    if code and (code != 2 or not status.is_file() or status.read_text().strip() != '2'
                 or not any(isinstance(i, dict) and i.get('severity') == 'error' for i in issues)):
        return code, [('psalm', report, None)]
    # Psalm always analyses the whole projectFiles (a flow crosses files); the selection narrows what is reported.
    kept = []
    for issue in issues:
        file = str(issue.get('file_path') or issue.get('file_name') or '').split('/var/www/html/')[-1]
        if not file or any(file == path or file.startswith(path + '/') for path in paths):
            kept.append(issue)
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
    junit = Path(tempfile.mkdtemp(prefix='junit-', dir=work))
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
    if suites and {path.stem for _, path, _ in results} != set(suites):
        raise ValueError('PHPUnit did not write a fresh JUnit report for each selected suite')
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
    inbox = report / 'inbox'
    if inbox.exists():
        shutil.rmtree(inbox)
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
              *(session_confinement(project, '2g') if in_session(project) else []),
              '--label', 'setup.managed=1', '--label', 'setup.service=playwright-unit',
              '--env', 'HOME=/tmp', '--env', 'NODE_PATH=/e2e/tests/node_modules:/e2e/node_modules',
              '--env', 'TF_REPORT_DIR=/e2e/data/report', '--env', 'TF_REPORT_LIVE=0', '--env', 'TF_REPORT_KIND=unit-ts',
              '--volume', f'{directory}:{FRAMEWORK_MOUNT}:ro', '--volume', f'{modules}:/e2e/tests/node_modules:ro',
              '--volume', f'{work}:/e2e/data', '--workdir', FRAMEWORK_MOUNT, '--entrypoint', command[0], image, *command[1:]]
    print('==> unit-ts: ' + ' '.join(command), flush=True)
    code = subprocess.run(docker, env=project.child_env()).returncode
    if in_session(project):
        from project_autotest import sanitize
        sanitize(work)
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


def legacy_case_locations(directory, app, case):
    """Older v3 pins have tf resolve, including source lines, but no tf tags select --case."""
    with tempfile.TemporaryDirectory() as work:
        result = Path(work) / 'resolved.json'
        command = [sys.executable, '-B', str(directory / 'runner/tf'), 'resolve', '--project', app, '--out', str(result)]
        done = subprocess.run(command, capture_output=True, text=True)
        if done.returncode or not result.is_file():
            raise ValueError('tf resolve failed for case= on an older pin, update tests/test-framework')
        cases = json.loads(result.read_text())['cases']
    matches = [c for c in cases if case in (c['id'], c['id'].split('#', 1)[-1])]
    if not matches:
        raise ValueError('case= selects no test')
    locations = set()
    for c in matches:
        if c.get('projectFile'):
            path = 'specs/' + c['projectFile']
        elif c.get('file', '').startswith('tf:'):
            path = 'test-framework/' + c['file'][3:]
        else:
            raise ValueError('cannot locate case= on this pin, update tests/test-framework')
        locations.add(f"{path}:{c['line']}")
    if len({c['id'] for c in matches}) != 1 or (len(locations) > 1 and matches[0].get('projectFile')):
        raise ValueError('ambiguous case, use a qualified id or location')
    return locations


def kind_e2e(project, given, report=None, workers=None):
    """make autotest-e2e with the selection as Playwright arguments; its report is the run report already."""
    directory = framework(project)
    arguments = []
    app = project.process_env['PROJECT_APP_DIRECTORY']
    picks = [f'--{k}={given[k]}' for k in ('area', 'module', 'asana', 'changed') if given.get(k)]
    legacy = None
    if given.get('case'):
        from project import TEST_FRAMEWORK_CONTRACT
        try:
            supported = json.loads((directory / TEST_FRAMEWORK_CONTRACT).read_text())['tags']['case']
        except (OSError, ValueError, TypeError, KeyError):
            supported = False
        if supported:
            picks.append('--case=' + given['case'])
        else:
            legacy = legacy_case_locations(directory, app, given['case'])
    locations = sorted(legacy or ())
    if picks:
        command = [sys.executable, '-B', str(directory / 'runner/tf'), 'tags', '--project', app, 'select', '--json', *picks]
        if given.get('changed'):
            command += ['--shop', project.process_env['PROJECT_WEB_DIRECTORY']]
        done = subprocess.run(command, capture_output=True, text=True)
        if done.returncode or not done.stdout.strip():
            raise ValueError(f'tf tags select: {(done.stderr or done.stdout).strip()[-300:] or "selects no test"}')
        locations = json.loads(done.stdout).get('locations')
        if not isinstance(locations, list) or not locations:
            raise ValueError('tf tags select: no matching test locations')
        if legacy:
            locations = [loc for loc in locations if loc in legacy]
            if not locations:
                raise ValueError('case= and the other filters select no common test')
    if locations:
        for location in locations:
            if not isinstance(location, str) or not re.fullmatch(r'(?:test-framework|specs)/[\w./-]+\.spec\.ts:[1-9]\d*', location):
                raise ValueError('tf tags select: invalid test location')
            path, line = location.rsplit(':', 1)
            arguments.append('/' + re.escape(path) + ':' + line)
    setup = Path(__file__).resolve().parent
    environment = {**os.environ, 'AUTOTEST_PROJECT_ROOT': project.process_env['PROJECT_DOCKER_DIRECTORY'],
                   'SETUP_DIRECTORY': str(setup.parent), 'AUTOTEST_REPORT': report or '', 'AUTOTEST_RUN_WORKERS': workers or ''}
    command = ['bash', str(setup / 'autotest' / 'autotest-e2e'), *arguments]
    return subprocess.run(command, env=environment).returncode


RUNNERS = {'unit-ts': kind_unit_ts, 'phpunit': kind_phpunit, 'phpstan': kind_phpstan, 'psalm-taint': kind_psalm,
           'deps-audit': kind_deps_audit, 'exposed-files': kind_exposed_files, 'leaks': kind_leaks, 'smarty': kind_smarty,
           'php-compat': kind_php_compat, 'secrets': kind_secrets, 'duplicates': kind_duplicates,
           'migrations': kind_migrations, 'integrity': kind_integrity}


def run_test_kind(project, kind, selection=None, report=None, report_dir=None, sync=True, workers=None):
    """make test kind=KIND [selection] [report=add] [report_dir=DIR] [sync=0]; a ValueError when the kind fails."""
    given = check_selection(kind, selection or {})
    if report not in (None, '', 'add'):
        raise ValueError(f'report= takes add, not {report[:40]!r}')
    if project.environment != 'local':
        raise ValueError('make test runs from ENV=local (kinds that need ENV=test use it themselves)')
    directory = framework(project)
    if in_session(project):
        if kind == 'e2e':
            raise ValueError('kind=e2e in a test session is the session\'s make e2e (projects=, report=add): make autotest-e2e '
                             'writes a grant into the specs directory, which a session reads only')
        if report_dir:
            raise ValueError('report_dir= is not taken in a test session: its runs share data/playwright/report of ENV=test')
        if kind in ('secrets', 'duplicates'):
            refuse_in_session(project, kind)
        sync = False  # ENV=test's copy is what make test-prepare made of the session's code (release layer, build)
    if kind == 'e2e':
        if report_dir:
            raise ValueError('kind=e2e writes the report make autotest-e2e writes: leave out report_dir=')
        code = kind_e2e(project, given, report, workers)
        if code:
            raise ValueError(f'make test kind=e2e failed (exit {code})')
        return 0
    tf = directory / 'runner' / 'tf'
    from project_e2e import project_run_lock
    with project_run_lock(project):
        report_path = report_directory(project, report_dir)
        if in_session(project):
            # The report directory is the session's Playwright data: no link a test left there is followed (project_autotest).
            from project_autotest import safe_output
            safe_output(test_environment(project), report_path)
        baseline = None
        config = project.process_env.get('PROJECT_CONFIG_DIRECTORY')
        if config and kind in ('phpstan', 'psalm-taint') and not (given.get('module') or given.get('changed')):
            path = Path(config) / ('psalm/baseline.xml' if kind == 'psalm-taint' else 'phpstan/baseline.neon')
            if path.is_file() and not path.is_symlink():
                baseline = path
        rep = KindReport(tf, report_path, kind, project.settings['PROJECT_NAME'], add=report == 'add', baseline=baseline,
                         commits=report_commits(project, directory))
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
