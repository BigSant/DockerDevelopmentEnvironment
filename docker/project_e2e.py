"""Playwright beyond the bare make e2e: the specs' own npm dependencies (make e2e-install), a caller's selection
(grep, grep_invert, files), a JSON report, Playwright storage states, and runs against a real address (url=) outside
ENV=test.

The specs (tests/playwright/, which may be a git submodule) and the configuration (config/playwright/) stay read-only
in every run. make e2e-install alone writes the specs' npm dependencies, from package.json, package-lock.json and
.npmrc only (npm ci --ignore-scripts, in the Playwright image), into .generated/e2e/ of the project, outside the specs,
and only when one of those files changed since the last install; every run mounts that node_modules read-only as
/e2e/tests/node_modules, over whatever tests/playwright/node_modules holds. The image's @playwright/test is the one
every run uses (it matches the browsers in the image), so the project's own copy is removed after the install: a
spec's import of @playwright/test resolves to /e2e/node_modules, the other packages to /e2e/tests/node_modules.

Every Playwright container (ENV=test and url=) runs as the account that started it, with PLAYWRIGHT_MEMORY,
PLAYWRIGHT_CPUS and at most 1024 processes, no capabilities and no-new-privileges: the specs are code from a branch.

setup's own e2e runner (a project without config/playwright/ of its own) runs the shared test framework
(app/tests/test-framework, read-only as /e2e/framework) and nothing else: a run of it is refused before Docker when the
framework's runner contract (runner/contract.json) is missing. Every run of it stages the project's manifest
(tests/project.json) read-only at /e2e/manifest, which run-e2e.sh copies next to the tests in its work copy
(test-framework-v2); a developer's ENV=test run also resolves the shared suites on the host first (`tf resolve`,
data/playwright/resolved.json, TF_RESOLVED in the container: test-framework-v3). A developer's run (make autotest-e2e) gets the unified run report (`tf report`) in
data/playwright/report; with report=add it is added to the report already there (a re-run of the failed cases), whose
earlier results the framework keeps (its runner contract's report.rerun).

In a Server OPS test session (session-autotest-v1) make e2e takes the same: projects= (Playwright projects), report=add|new
(the unified report in data/playwright/report), shard=i/N (Playwright's --shard: one shard per run, report=new for the
first and report=add for the others keep one unified report), and, once make autotest-prepare has run in the session, the shared suites
resolved on the host by the trusted framework's `tf resolve` with its facts and the fresh accounts it wrote, read-only at
/e2e/prepared (project_autotest). framework_content=<dir> (any ENV=test run of setup's runner): the framework's spec
directories of another commit (modules/, core/, theme/, mocks/, archetypes/; regular files only) over the trusted framework's, in a
copy (.generated/e2e/framework-view) whose runner, kit and tf stay the trusted ones.
"""

import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import time

TESTS = 'tests/playwright'
INSTALL_MARKER = '.setup-e2e-install'
# What an install is made of: the files copied from tests/playwright into the install directory.
INSTALL_FILES = ('package.json', 'package-lock.json', '.npmrc')
PIDS_LIMIT = '1024'
TMPFS = '/tmp:size=256m,mode=1777'
# The packages the image brings: two copies of @playwright/test in one run fail ("Requiring @playwright/test second time").
IMAGE_PACKAGES = ('@playwright/test', 'playwright', 'playwright-core')
# A spec file filter (Playwright takes it as a pattern on the file path), optionally :LINE.
SPEC_FILTER = re.compile(r'[A-Za-z0-9_][A-Za-z0-9_.@/-]{0,199}(?::[0-9]{1,6})?')
# A grep or grep_invert: Server OPS's rerun_not_run passes the escaped titles of every test a stopped run left (hundreds;
# its NOT_RUN_PATTERN_LIMIT is 60000), so 1000 refused large reruns. One argument stays far below Linux's 128 KiB.
PATTERN_LIMIT = 60000
STORAGE_ROLE = re.compile(r'[a-z][a-z0-9_-]{0,31}')
CONTAINER_NAME = re.compile(r'[a-z0-9][a-z0-9_.-]{0,99}')
EXTERNAL_URL = re.compile(r'https?://[A-Za-z0-9.-]+(?::[0-9]{1,5})?(?:/[A-Za-z0-9._~%/-]*)?')
AUTH_DIRECTORY = '/e2e/auth'
REPORT_FILE = '/e2e/data/report.json'
FRAMEWORK_MOUNT = '/e2e/framework'
MANIFEST_MOUNT = '/e2e/manifest'
MANIFEST_FILE = 'project.json'
RESOLVED_FILE = 'resolved.json'
# make autotest-e2e's one-time grant for a developer's run: <tests>/.autotest-run/<run id> (autotest-e2e writes and removes it).
GRANT_DIRECTORY = '.autotest-run'
REPORT_MODES = ('add', 'new')
# Playwright project names a run selects (projects=): the kit's (candidate, project, project-alone, core, ...).
PLAYWRIGHT_PROJECT = re.compile(r'[a-z][a-z0-9_-]{0,39}')
PROJECTS_LIMIT = 12
# shard=i/N: this run is Playwright's shard i of N (--shard=i/N); the shards of one suite go into one unified report with
# report=new for the first and report=add for the others.
SHARD = re.compile(r'([1-9][0-9]{0,2})/([1-9][0-9]{0,2})')
SHARDS_LIMIT = 64
# framework_content=: the framework's spec directories a run may take from another commit (data only).
FRAMEWORK_CONTENT = ('modules', 'core', 'theme', 'mocks', 'archetypes')
FRAMEWORK_CONTENT_FILES, FRAMEWORK_CONTENT_BYTES = 20000, 256 * 1024 * 1024
FRAMEWORK_VIEW = '.generated/e2e/framework-view'
# Playwright's own HTML report when the unified run report (data/playwright/report) is kept: elsewhere, because the HTML
# reporter empties its directory first.
HTML_REPORT = '/e2e/data/html-report'
# The shop's own rate-limit counters: a module that counts requests per client address keeps them as files in
# var/cache/<env>/ratelimit/ of the shop. In ENV=test every Playwright worker shares one address, and the kit (read-only)
# cannot reset them, so repeated runs within a window would exhaust them. Run in php-fpm (as its user, the project
# account) before every ENV=test run, and by make autotest-prepare (the same command): only directories named exactly
# `ratelimit` one level below var/cache, never a link (find does not follow var/cache or anything below it); nothing
# there, nothing done. Prints what it removed.
CLEAR_RATE_LIMITS = ('d=/var/www/html/var/cache; [ -d "$d" ] && [ ! -L "$d" ] || exit 0; '
                     'find "$d" -mindepth 2 -maxdepth 2 -type d -name ratelimit -prune -print -exec rm -rf {} +')
NO_FRAMEWORK = ('this project has no tests/test-framework (git submodule update --init tests/test-framework); setup runs '
                'e2e only through the shared test framework')


def tests_directory(project):
    """tests/playwright, or a test session's specs directory (TEST_SESSION=on)."""
    given = project.process_env.get('PROJECT_E2E_TESTS_DIRECTORY')
    return Path(given) if given else Path(project.process_env['PROJECT_APP_DIRECTORY']) / TESTS


def framework_directory(project):
    """The shared test framework setup's e2e runner runs (project.py sets it), None for a project's own runner."""
    given = project.process_env.get('PROJECT_E2E_FRAMEWORK_DIRECTORY')
    return Path(given) if given and getattr(project, 'e2e_runner', None) == 'setup' else None


def require_framework(project):
    """setup's e2e runner runs only through the shared test framework: its runner contract must be there."""
    framework = framework_directory(project)
    if framework is not None:
        from project import TEST_FRAMEWORK_CONTRACT
        if not (framework / TEST_FRAMEWORK_CONTRACT).is_file():
            raise ValueError(NO_FRAMEWORK)
    return framework


def stage_manifest(project, framework):
    """test-framework-v2: the project's manifest - tests/project.json as project_manifest reads it, the file that chose
    ENV=test's shared stub sets and seeds - staged as .generated/e2e/manifest/project.json (replaced atomically; removed
    when the project has none), the directory every run of setup's runner mounts read-only at /e2e/manifest. run-e2e.sh
    copies it to <work>/project.json, where the framework's kit reads it (<SHOP_CONFIG_DIR>/../project.json: the
    declared seeds' isolation sentinels, effectiveVersions). An invalid manifest stops the run here, as it stops the
    stack's start. None for a project's own runner (framework None): nothing is staged or mounted."""
    if framework is None:
        return None
    import project_manifest
    project_manifest.load(project)
    content = regular_file(Path(project.directory) / project_manifest.MANIFEST, project_manifest.MANIFEST)
    directory = real_directory(Path(project.process_env['PROJECT_E2E_MANIFEST_DIRECTORY']), '.generated/e2e/manifest')
    target = directory / MANIFEST_FILE
    if content is None:
        target.unlink(missing_ok=True)
        return directory
    descriptor, name = tempfile.mkstemp(prefix=f'.{MANIFEST_FILE}.', dir=directory)
    try:
        with os.fdopen(descriptor, 'wb') as handle:
            handle.write(content)
        os.chmod(name, 0o644)
        os.replace(name, target)
    finally:
        Path(name).unlink(missing_ok=True)
    return directory


def developer_run(arguments):
    """A developer's run of setup's runner: sh /e2e/config/run-e2e.sh --run-id ID ... (make autotest-e2e)."""
    return '--run-id' in arguments and any(item.endswith('/run-e2e.sh') for item in arguments)


def resolve_shared_suites(project, framework, arguments, state=None):
    """test-framework-v3: the shared suites the framework runs for this project, as its `tf resolve` decides them from
    the facts make autotest-prepare measured (data/playwright/facts.json) and the project's manifest and specs - on the
    host, before the container (the container has no python3). Written to data/playwright/resolved.json (0600, replaced
    atomically), which run-e2e.sh copies to <work>/resolved.json and names in TF_RESOLVED; the kit runs exactly the
    selected shared cases and marks blocked ones in the report. A developer's run (make autotest-e2e, the
    same runs that get the facts), and a session's run once make autotest-prepare has run in it (state: its
    .generated/test/autotest, where the facts are and the output goes; tf reads the session's project view); a url= run
    has none. framework: the trusted framework, or the run's framework view (framework_content=). A failing tf resolve
    stops the run before Docker."""
    if framework is None:
        return None
    if developer_run(arguments):
        data = Path(project.process_env['PROJECT_DATA_DIRECTORY']) / 'playwright'
        data.mkdir(parents=True, exist_ok=True)
        tf_project = project.directory
    elif state is not None:
        from project_autotest import tf_project as session_view
        data, tf_project = state, session_view(project)
    else:
        return None
    target = data / RESOLVED_FILE
    descriptor, name = tempfile.mkstemp(prefix=f'.{RESOLVED_FILE}.', dir=data)
    os.close(descriptor)
    try:
        command = [sys.executable, '-B', str(framework / 'runner' / 'tf'), 'resolve', '--project', str(tf_project),
                   '--facts', str(data / 'facts.json'), '--out', name]
        result = subprocess.run(command, capture_output=True, text=True, timeout=600)
        if result.returncode:
            detail = (result.stdout + result.stderr).strip().splitlines()
            raise ValueError(f'tf resolve failed (exit {result.returncode}): {detail[-1] if detail else "no output"}')
        os.chmod(name, 0o600)
        os.replace(name, target)
        resolution = json.loads(target.read_text())
        if resolution.get('schema') != 1 or not isinstance(resolution.get('cases'), list):
            raise ValueError('tf resolve returned an invalid resolution')
    finally:
        Path(name).unlink(missing_ok=True)
    lines = result.stdout.strip().splitlines()
    if lines:
        print(lines[0].replace(name, str(target)), flush=True)
    return target


def config_directory(project):
    given = project.process_env.get('PROJECT_E2E_CONFIG_DIRECTORY')
    return Path(given) if given else Path(project.process_env['PROJECT_CONFIG_DIRECTORY']) / 'playwright'


def playwright_data(project, data=None):
    """The host directory mounted as /e2e/data: data= (an absolute directory) or the environment's data/playwright."""
    if data:
        path = Path(data)
        if not path.is_absolute() or '..' in path.parts:
            raise ValueError('data= must be an absolute directory without ..')
    else:
        path = Path(project.process_env['PROJECT_DATA_DIRECTORY']) / 'playwright'
    path.mkdir(parents=True, exist_ok=True)
    return path


def install_directory(project):
    """.generated/e2e of the project: the install's package files and node_modules, outside the specs."""
    return Path(project.process_env['PROJECT_E2E_MODULES_DIRECTORY']).parent


def regular_file(path, label):
    """The bytes of a regular file that is not a symlink (None when it does not exist)."""
    try:
        details = os.lstat(path)
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(details.st_mode):
        raise ValueError(f'{label} must be a regular file, not a symlink or anything else')
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    with os.fdopen(descriptor, 'rb') as handle:
        return handle.read()


def real_directory(path, label):
    """path as a directory that is not a symlink, made when it is missing."""
    if path.is_symlink() or (path.exists() and not path.is_dir()):
        raise ValueError(f'{label} must be a directory, not a symlink')
    path.mkdir(parents=True, exist_ok=True)
    return path


def install_digest(files, version):
    """The cache key of an install: every install file (its name and bytes, or its absence) and PLAYWRIGHT_VERSION."""
    digest = hashlib.sha256()
    for name in INSTALL_FILES:
        content = files.get(name)
        digest.update(name.encode() + b'\0' + (b'-' if content is None else b'+' + hashlib.sha256(content).digest()))
    digest.update(b'\0' + str(version).encode())
    return digest.hexdigest()


def install(project, container=None):
    """make e2e-install: npm ci of tests/playwright's package.json and package-lock.json (and .npmrc), copied into
    .generated/e2e, skipped while those files (and PLAYWRIGHT_VERSION) are what the last install used. Returns True
    when it installed."""
    if project.environment != 'local':
        raise ValueError('Run make e2e-install from ENV=local: it installs into .generated/e2e, which every '
                         'environment\'s Playwright mounts read-only')
    directory = tests_directory(project)
    files = {name: regular_file(directory / name, f'{TESTS}/{name}') for name in INSTALL_FILES}
    if files['package.json'] is None:
        # No manifest: no dependencies, not the modules an earlier commit installed.
        target = install_directory(project)
        if target.is_dir() and not target.is_symlink():
            shutil.rmtree(target / 'node_modules', ignore_errors=True)
            for name in (INSTALL_MARKER, *INSTALL_FILES):
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(target / name)
            real_directory(target / 'node_modules', '.generated/e2e/node_modules')
        print(f'{TESTS} has no package.json: nothing to install')
        return False
    if files['package-lock.json'] is None:
        raise ValueError(f'{TESTS}/package-lock.json is missing: make e2e-install installs from the lock file only (npm ci)')
    target = real_directory(install_directory(project), '.generated/e2e')
    modules = target / 'node_modules'
    if modules.is_symlink():
        raise ValueError('.generated/e2e/node_modules must not be a symlink')
    digest = install_digest(files, project.settings.get('PLAYWRIGHT_VERSION') or project.process_env.get('PLAYWRIGHT_VERSION', ''))
    marker = target / INSTALL_MARKER
    if (regular_file(marker, f'.generated/e2e/{INSTALL_MARKER}') or b'').decode(errors='replace').strip() == digest \
            and modules.is_dir():
        print(f'.generated/e2e/node_modules is up to date with {TESTS}/package-lock.json')
        return False
    with contextlib.suppress(FileNotFoundError):
        os.unlink(marker)
    shutil.rmtree(modules, ignore_errors=True)
    for name, content in files.items():
        with contextlib.suppress(FileNotFoundError):
            os.unlink(target / name)
        if content is not None:
            descriptor = os.open(target / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o644)
            with os.fdopen(descriptor, 'wb') as handle:
                handle.write(content)
    cache = real_directory(target / '.npm-cache', '.generated/e2e/.npm-cache')
    mount_points(project)
    print(f'==> npm ci of {TESTS} into .generated/e2e (install files {digest[:12]})', flush=True)
    # A one-off container of the image (no Compose project, so no network or orphan is left), bounded and unprivileged;
    # the bridge network reaches the npm registry.
    memory = limit(project, 'PLAYWRIGHT_MEMORY')
    if container and not CONTAINER_NAME.fullmatch(container):
        raise ValueError('container: a container name (lower-case letters, digits, . _ -)')
    # With container= (a session's or a run's id) the container is named and labelled after its owner, so whoever stops
    # the owner finds it.
    owner = ['--name', container, '--label', f'setup.owner={container}'] if container else []
    command = ['docker', 'run', '--rm', '--network', 'bridge', '--user', f'{os.getuid()}:{os.getgid()}',
               *confinement(memory, limit(project, 'PLAYWRIGHT_CPUS')), *owner,
               '--label', 'setup.managed=1', '--label', 'setup.service=playwright-install',
               '--volume', f'{target}:/e2e/install', '--workdir', '/e2e/install',
               '--env', 'HOME=/tmp', '--env', 'npm_config_cache=/e2e/install/.npm-cache',
               '--env', 'npm_config_update_notifier=false', '--entrypoint', 'npm', playwright_image(project),
               'ci', '--no-audit', '--no-fund', '--ignore-scripts']
    environment = project.child_env()
    environment.pop('DOCKER_CONTEXT', None)
    subprocess.run(command, env=environment, check=True)
    shutil.rmtree(cache, ignore_errors=True)
    for package in IMAGE_PACKAGES:
        shutil.rmtree(modules / package, ignore_errors=True)
    real_directory(modules, '.generated/e2e/node_modules')
    descriptor = os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o644)
    with os.fdopen(descriptor, 'w') as handle:
        handle.write(digest + '\n')
    print(f'Installed .generated/e2e/node_modules (the image\'s @playwright/test is used)')
    return True


def limit(project, key):
    """PLAYWRIGHT_MEMORY / PLAYWRIGHT_CPUS as the policy resolved them (explicit, else from the run's workers)."""
    return project.settings[key]


def confinement(memory, cpus):
    """docker run options of every Playwright container: limits, no capabilities, a read-only root with a sized /tmp."""
    return ['--memory', memory, '--memory-swap', memory, '--cpus', cpus, '--pids-limit', PIDS_LIMIT,
            '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges:true', '--read-only', '--tmpfs', TMPFS]


def mount_points(project):
    """The directories every run mounts, made (as this account) when missing, so Docker never makes one as root: the
    data directory, the install's node_modules (empty before the first make e2e-install) and its mount point in
    tests/playwright."""
    modules = Path(project.process_env['PROJECT_E2E_MODULES_DIRECTORY'])
    playwright_data(project)  # the service's /e2e/data
    real_directory(modules.parent, '.generated/e2e')
    real_directory(modules, '.generated/e2e/node_modules')
    tests = tests_directory(project)
    if tests.is_dir() and not tests.is_symlink():
        real_directory(tests / 'node_modules', f'{TESTS}/node_modules')
    return modules


def selection(grep=None, grep_invert=None, files=None):
    """Playwright arguments of a caller's selection: --grep, --grep-invert, then the spec file filters."""
    arguments = []
    for option, pattern in (('--grep', grep), ('--grep-invert', grep_invert)):
        if pattern:
            if len(pattern) > PATTERN_LIMIT or any(ord(character) < 32 for character in pattern):
                raise ValueError(f'{option[2:].replace("-", "_")}: at most {PATTERN_LIMIT} characters, no control characters')
            arguments.append(f'{option}={pattern}')  # one argument: a pattern such as -x is never an option
    for name in (files or '').split():
        if not SPEC_FILTER.fullmatch(name) or '..' in PurePosixPath(name.split(':')[0]).parts:
            raise ValueError(f'files: {name!r} is not a spec path inside {TESTS} (letters, digits, . _ @ / -, optional :LINE)')
        arguments.append(name)
    return arguments


def storage_states(text):
    """{role: host path} of storage_states="ROLE=/absolute/file.json ..." (Playwright storage state files)."""
    states = {}
    for item in (text or '').split():
        role, _, path = item.partition('=')
        if not STORAGE_ROLE.fullmatch(role) or not path.startswith('/') or '..' in PurePosixPath(path).parts \
                or not path.endswith('.json'):
            raise ValueError(f'storage_states: {item!r} is not ROLE=/absolute/path.json')
        if role in states:
            raise ValueError(f'storage_states: the role {role} is given twice')
        states[role] = path
    return states


def state_options(states):
    """docker (compose) run options mounting each storage state read-only as /e2e/auth/<role>.json, with
    E2E_STORAGE_STATE_<ROLE> and E2E_STORAGE_STATES (JSON) naming them for the specs."""
    options, names = [], {}
    for role, path in sorted(states.items()):
        inside = f'{AUTH_DIRECTORY}/{role}.json'
        names[role] = inside
        options += ['--volume', f'{path}:{inside}:ro',
                    '--env', f'E2E_STORAGE_STATE_{role.upper().replace("-", "_")}={inside}']
    if names:
        options += ['--env', 'E2E_STORAGE_STATES=' + json.dumps(names, separators=(',', ':'))]
    return options


RUN_MEMORY = re.compile(r'[1-9][0-9]{1,5}m')  # 10m–999999m
RUN_ENV_KEY = re.compile(r'AUTOTEST_[A-Z0-9_]{1,40}')
RUN_ENV_VALUE = re.compile(r'[A-Za-z0-9._:/,*@+{}-]{0,2000}')


def run_memory(memory):
    """A run's own Playwright memory limit (make e2e memory=): NNNm."""
    if memory is None:
        return None
    if not RUN_MEMORY.fullmatch(memory):
        raise ValueError('memory: a limit in MB such as 3072m')
    return memory


def sized(project, overrides):
    """The project as the policy resolves it with the run's own values (memory=, its workers), or itself without any."""
    if not overrides:
        return project
    from project import Project
    return Project(project.directory, project.environment, project.root, run_overrides=overrides)


def run_workers(text):
    """{'AUTOTEST_WORKERS': N} when run_env names the run's workers, else {} (the project's default applies)."""
    for item in (text or '').split():
        key, _, value = item.partition('=')
        if key == 'AUTOTEST_WORKERS' and value:
            return {'AUTOTEST_WORKERS': value}
    return {}


def run_env_options(text):
    """--env options of env="AUTOTEST_NAME=VALUE ...": the run's own settings for the specs (workers, an egress proxy),
    AUTOTEST_ names only, plain values; nothing else of the container's environment can be set."""
    options = []
    for item in (text or '').split():
        key, _, value = item.partition('=')
        if not RUN_ENV_KEY.fullmatch(key) or not RUN_ENV_VALUE.fullmatch(value):
            raise ValueError(f'env: {item[:80]!r} is not AUTOTEST_NAME=VALUE (letters, digits, . _ : / , * @ + {{ }} -)')
        options += ['--env', f'{key}={value}']
    return options


def report_options(json_report, unified=False):
    """With json_report: Playwright's JSON report as data/playwright/report.json, next to the HTML report
    (data/playwright/report/; html-report/ when the unified run report keeps report/), and the list on the console.
    Without it the project's own reporters."""
    if not json_report:
        return [], []
    html = HTML_REPORT if unified else '/e2e/data/report'
    return (['--env', f'PLAYWRIGHT_JSON_OUTPUT_FILE={REPORT_FILE}', '--env', f'PLAYWRIGHT_HTML_OUTPUT_DIR={html}',
             '--env', 'PLAYWRIGHT_HTML_OPEN=never'], ['--reporter=list,html,json'])


def project_options(projects):
    """--project=NAME of each Playwright project projects= names (space-separated, each once)."""
    names = (projects or '').split()
    if len(names) > PROJECTS_LIMIT:
        raise ValueError(f'projects: at most {PROJECTS_LIMIT} Playwright projects')
    for name in names:
        if not PLAYWRIGHT_PROJECT.fullmatch(name):
            raise ValueError(f'projects: {name[:60]!r} is not a Playwright project name (a-z, 0-9, _ -)')
    if len(set(names)) != len(names):
        raise ValueError('projects: a Playwright project is named twice')
    return [f'--project={name}' for name in names]


def shard_options(shard):
    """--shard=i/N of shard=i/N: 1 <= i <= N <= SHARDS_LIMIT; nothing given, no option."""
    if not shard:
        return []
    match = SHARD.fullmatch(shard)
    if not match or int(match[1]) > int(match[2]) or int(match[2]) > SHARDS_LIMIT:
        raise ValueError(f'shard: {shard[:40]!r} is not i/N with 1 <= i <= N <= {SHARDS_LIMIT} (e.g. 2/4)')
    return [f'--shard={match[1]}/{match[2]}']


def content_files(content):
    """{relative path: size} of a framework_content directory: only FRAMEWORK_CONTENT directories at its top, only
    directories and regular files below (a symlink, device or anything else refuses the directory), bounded."""
    path = Path(content or '')
    if not path.is_absolute() or '..' in path.parts or path.is_symlink() or not path.is_dir():
        raise ValueError('framework_content: an existing absolute directory without .. (not a symlink)')
    files, total = {}, 0
    for entry in sorted(os.listdir(path)):
        if entry not in FRAMEWORK_CONTENT or not stat.S_ISDIR(os.lstat(path / entry).st_mode):
            raise ValueError(f'framework_content: {entry!r} is not one of the framework\'s spec directories '
                             f'({", ".join(f"{name}/" for name in FRAMEWORK_CONTENT)})')
    for current, directories, names in os.walk(path, followlinks=False):
        for name in [*directories, *names]:
            mode = os.lstat(Path(current) / name).st_mode
            relative = (Path(current) / name).relative_to(path).as_posix()
            if stat.S_ISREG(mode):
                files[relative] = os.lstat(Path(current) / name).st_size
                total += files[relative]
            elif not stat.S_ISDIR(mode):
                raise ValueError(f'framework_content: {relative} is not a regular file or directory (data only)')
        if len(files) > FRAMEWORK_CONTENT_FILES or total > FRAMEWORK_CONTENT_BYTES:
            raise ValueError(f'framework_content: more than {FRAMEWORK_CONTENT_FILES} files or '
                             f'{FRAMEWORK_CONTENT_BYTES // 1024 // 1024} MB')
    return files


def copy_regular(source, target):
    """source (opened without following a link) into a new file target."""
    descriptor = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    with os.fdopen(descriptor, 'rb') as reader:
        mode = 0o755 if os.fstat(reader.fileno()).st_mode & 0o111 else 0o644
        out = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, mode)
        with os.fdopen(out, 'wb') as writer:
            shutil.copyfileobj(reader, writer)


def framework_view(project, framework, content):
    """framework_content=: .generated/e2e/framework-view, the trusted framework (its regular files, without
    node_modules and .git) with each spec directory the content holds replaced by the content's. The run mounts it
    read-only at /e2e/framework and runs its runner/tf (a copy of the trusted one) for tf resolve and tf report: the
    runner, the kit and tf are the trusted commit's, the specs another commit's (falsify runs)."""
    files = content_files(content)
    replaced = {name for name in FRAMEWORK_CONTENT if (Path(content) / name).is_dir()}
    view = Path(project.directory) / FRAMEWORK_VIEW
    real_directory(view.parent, '.generated/e2e')
    fresh = view.parent / f'.framework-view.{secrets.token_hex(4)}'
    fresh.mkdir(mode=0o755)
    try:
        for current, directories, names in os.walk(framework, followlinks=False):
            relative = Path(current).relative_to(framework)
            if relative == Path('.'):
                directories[:] = [name for name in directories if name not in replaced]
            directories[:] = [name for name in directories if name not in ('node_modules', '.git', '__pycache__')
                              and not (Path(current) / name).is_symlink()]
            (fresh / relative).mkdir(mode=0o755, exist_ok=True)
            for name in names:
                if name.endswith(('.pyc', '.pyo')):
                    continue
                if stat.S_ISREG(os.lstat(Path(current) / name).st_mode):
                    copy_regular(Path(current) / name, fresh / relative / name)
        for relative in sorted(files):
            (fresh / relative).parent.mkdir(mode=0o755, parents=True, exist_ok=True)
            copy_regular(Path(content) / relative, fresh / relative)
        for name in replaced:
            (fresh / name).mkdir(mode=0o755, exist_ok=True)  # an empty spec directory of the content stays empty
        if view.is_symlink() or view.is_file():
            view.unlink()
        elif view.exists():
            shutil.rmtree(view)
        os.rename(fresh, view)
    finally:
        if fresh.exists():
            shutil.rmtree(fresh, ignore_errors=True)
    print(f'==> framework spec directories {", ".join(sorted(replaced))} from {content} ({len(files)} files) over the '
          'trusted framework', flush=True)
    return view


def command_arguments(project, command):
    arguments = shlex.split(command or project.settings['PLAYWRIGHT_COMMAND'])
    if not arguments or not arguments[0]:
        raise ValueError('QA command cannot be empty')
    return arguments


def checkout_state(test):
    """Active shipping offers per shop and checkout settings of a prepared test copy, as a set of rows.

    The settings are switches (and a minimum amount) PrestaShop reads through (bool)/(float): 0, an empty value and NULL
    all mean off, and which of them a form writes back differs. They compare as one value."""
    from project_test_kinds import gate_client
    prefix = test.settings.get('PS_DATABASE_PREFIX') or 'ps_'
    if not re.fullmatch(r'[A-Za-z0-9_]+', prefix):
        raise ValueError('invalid test database prefix')
    query = f"""START TRANSACTION READ ONLY;
SELECT DISTINCT cs.id_shop, c.id_reference
FROM {prefix}carrier c JOIN {prefix}carrier_shop cs USING (id_carrier)
WHERE c.active = 1 AND c.deleted = 0 ORDER BY cs.id_shop, c.id_reference;
SELECT id_shop_group, id_shop, name, value FROM {prefix}configuration
WHERE name IN ('PS_SHOP_ENABLE', 'PS_ORDER_MINIMUM', 'PS_GUEST_CHECKOUT_ENABLED', 'PS_CATALOG_MODE')
ORDER BY id_shop_group, id_shop, name, value;
COMMIT;
"""
    command = gate_client(test)
    try:
        result = subprocess.run(command, input=query.encode(), capture_output=True, timeout=20, check=True)
    except (OSError, subprocess.SubprocessError):
        raise ValueError('could not read checkout state from the prepared test database') from None
    rows = set()
    for line in result.stdout.decode('utf-8', 'replace').splitlines():
        row = tuple(line.split('\t'))
        if len(row) == 4 and row[3] in ('0', '', 'NULL'):
            row = (*row[:3], 'off')
        rows.add(row)
    return frozenset(rows)


def checkout_changes(before, after):
    """What differs, by name and shop only: the values stay out of the log."""
    names = set()
    for row in before ^ after:
        if len(row) == 4:
            group, shop, name = row[:3]
            names.add(f'{name} (' + (f'shop {shop}' if shop not in ('NULL', '0') else
                                     f'shop group {group}' if group not in ('NULL', '0') else 'all shops') + ')')
        elif len(row) == 2:
            names.add(f'carrier reference {row[1]} (shop {row[0]})')
    return ', '.join(sorted(names)) or 'unknown'


@contextlib.contextmanager
def checkout_guard(test, state):
    from project_prestashop import is_prestashop
    if state is None or not is_prestashop(test):
        yield
        return
    before = checkout_state(test)
    try:
        yield
    finally:
        try:
            after = checkout_state(test)
        except ValueError as error:
            raise ValueError('TEST STATE NOT RESTORED: checkout state could not be verified') from error
        if after != before:
            raise ValueError('TEST STATE NOT RESTORED: active carriers or checkout settings changed: '
                             + checkout_changes(before, after))


@contextlib.contextmanager
def project_run_lock(project):
    """Cover host staging through import, including runs that have yet to start a container."""
    fd = os.open(project.process_env['PROJECT_APP_DIRECTORY'], os.O_RDONLY | os.O_DIRECTORY)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError('another test run holds this project, refusing to touch its results') from None
        yield
    finally:
        os.close(fd)


def run(project, command=None, grep=None, grep_invert=None, files=None, json_report=False, url=None, states=None,
        data=None, name=None, memory=None, run_env=None, report=None, projects=None, framework_content=None, shard=None,
        cpus=None):
    """make e2e [cmd=] [grep=] [grep_invert=] [files=] [json=1] [storage_states=] [name=] [report=add|new] [projects=]
    [framework_content=] [shard=i/N] in ENV=test, or with url= against that address. Nothing given: exactly the old
    make e2e."""
    if report not in (None, '', *REPORT_MODES):
        raise ValueError(f'report: {report[:40]!r} is not one of {", ".join(REPORT_MODES)}')
    if report and url:
        raise ValueError('report= goes with an ENV=test run (make autotest-e2e report=add, a session\'s run), not with url=')
    if framework_content and url:
        raise ValueError('framework_content= goes with an ENV=test run, not with url=')
    extra = selection(grep, grep_invert, files) + project_options(projects) + shard_options(shard)
    env_options, reporter = report_options(json_report, unified=bool(report))
    memory = run_memory(memory)
    env_options += run_env_options(run_env)
    # The run's own values the container is sized by: its memory= and its workers (run_env AUTOTEST_WORKERS); the
    # policy derives PLAYWRIGHT_MEMORY / PLAYWRIGHT_CPUS from the workers unless they are set.
    overrides = {**({'PLAYWRIGHT_MEMORY': memory} if memory else {}), **run_workers(run_env)}
    if cpus is not None:
        if not re.fullmatch('[1-9][0-9]?', str(cpus)) or int(cpus) > 64:
            raise ValueError('cpus: expected a whole number from 1 to 64')
        overrides['PLAYWRIGHT_CPUS'] = str(cpus)
    mounts = state_options(storage_states(states) if isinstance(states, str) else (states or {}))
    if name and not CONTAINER_NAME.fullmatch(name):
        raise ValueError('name: a container name (lower-case letters, digits, . _ -)')
    if url:
        return run_external(sized(project, overrides), url, command, extra + reporter, env_options + mounts, data, name)
    if data:
        raise ValueError('data= goes with url=: ENV=test keeps its results in its own data directory')
    from project_testing import test_project
    arguments = command_arguments(project, command)  # The setting of the environment make was run in.
    # The run's memory limit and workers render into its model (and a session's confinement) like the settings.
    test = test_project(project, overrides) if overrides else test_project(project)
    with project_run_lock(test):
        framework = require_framework(test)
        if framework_content:
            if framework is None:
                raise ValueError('framework_content= goes with setup\'s e2e runner (the shared test framework)')
            framework = framework_view(test, framework, framework_content)
            test.process_env['PROJECT_E2E_FRAMEWORK_DIRECTORY'] = str(framework)
        stage_manifest(test, framework)
        mount_points(test)
        from project_autotest import PREPARED_MOUNT, check_attestation, prepared, safe_output, session
        results = Path(test.process_env['PROJECT_DATA_DIRECTORY']) / 'playwright'
        # A session: the data directory the last run's specs wrote holds no link the host would follow (project_autotest).
        safe_output(test, results)
        # A session prepared by make autotest-prepare: the containers it proved, its accounts and facts, read-only.
        state = prepared(test)
        if state is not None:
            check_attestation(test, state)
            env_options += ['--volume', f'{state}:{PREPARED_MOUNT}:ro']
        if session(test) and state is None:
            prefix = test.settings.get('PS_DATABASE_PREFIX') or 'ps_'
            if not re.fullmatch(r'[A-Za-z0-9_]+', prefix):
                raise ValueError('invalid test database prefix')
            if prefix != 'ps_':
                env_options += ['--env', f'AUTOTEST_DB_PREFIX={prefix}']
        if report and session(test) and not developer_run(arguments):
            env_options += ['--env', 'AUTOTEST_SESSION_REPORT=1']  # run-e2e.sh: the reporter's inbox in report/
        report = run_report(test, arguments, mode=report or None)
        if report:
            from project_test_kinds import report_commits
            report.commits = report_commits(test, framework, bool(framework_content))
            if shard:
                report.configure_shard(shard, extra[:-1])
        resolve_shared_suites(test, framework, arguments, state)
        # Playwright joins the running ENV=test containers in the same Docker engine: say so when they may not fit it.
        from project_health import check_engine_memory
        check_engine_memory(test, playwright=True)
        clear_rate_limits(test)
        options = ['--entrypoint', arguments.pop(0), *(['--name', name] if name else []), *env_options, *mounts]
        # The shared Playwright service otherwise starts `tail -f /dev/null`.
        code = 1
        if report:
            report.begin()
        try:
            refresh_run_grant(test, arguments)
            with checkout_guard(test, state):
                test.run(['run', '--rm', *options, 'playwright', *arguments, *extra, *reporter], profiles='playwright')
            code = 0
        except subprocess.CalledProcessError as error:
            code = error.returncode
            raise
        except ValueError as error:
            if 'TEST STATE NOT RESTORED' in str(error):
                # Emit the marker even if the report import also fails.
                print(error, flush=True)
                code = 125
            raise
        finally:
            try:
                safe_output(test, results)
            except ValueError as error:
                print(f'{error}: the run report and the simulator\'s requests are left as they are', flush=True)
            else:
                if report:
                    report.end(code)
                # The outside-service simulator's unmatched requests (project_mock), whatever the run's exit.
                from project_mock import report as mock_report
                mock_report(test, results)


def refresh_run_grant(test, arguments):
    """A developer's run: make autotest-e2e's one-time grant for it (<tests>/.autotest-run/<run id>, written before
    make e2e) gets its creation time again right before the container starts. run-e2e.sh accepts a grant only up to
    120 s old, and tf resolve and the checks above take longer than that on a loaded machine. Only a grant that is
    there, a regular file (not a link, in a directory that is not one) of exactly its three lines naming this run, is
    rewritten, its run and attestation unchanged; nothing is created (a missing grant stays run-e2e.sh's refusal).
    Whoever could rewrite it could write one: the tests directory is the host's, the container sees it read-only."""
    if not developer_run(arguments):
        return
    index = arguments.index('--run-id')
    run_id = arguments[index + 1] if index + 1 < len(arguments) else ''
    if not re.fullmatch(r'[0-9a-f]{16,64}', run_id):
        return
    directory = tests_directory(test) / GRANT_DIRECTORY
    grant = directory / run_id
    try:
        if directory.is_symlink() or grant.is_symlink() or not grant.is_file():
            return
        lines = grant.read_text().split('\n')
    except (OSError, UnicodeDecodeError):
        return
    if (len(lines) != 4 or lines[3] != '' or lines[0] != f'run {run_id}' or not re.fullmatch(r'created [0-9]+', lines[1])
            or not re.fullmatch(r'attestation [0-9a-f]{64}', lines[2])):
        return
    temporary = directory / f'{run_id}.tmp'  # the name autotest-e2e's trap removes as well
    temporary.unlink(missing_ok=True)
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
    with os.fdopen(descriptor, 'w') as handle:
        handle.write(f'{lines[0]}\ncreated {int(time.time())}\n{lines[2]}\n')
    os.replace(temporary, grant)


def clear_rate_limits(test):
    """ENV=test, PrestaShop profile: the shop's var/cache/*/ratelimit/ directories go before the run (CLEAR_RATE_LIMITS
    in php-fpm). A failure is reported and the run goes on: the counters are a convenience, not a safety check."""
    from project_prestashop import is_prestashop
    if test.environment != 'test' or not is_prestashop(test):
        return
    try:
        removed = test.capture(['exec', '-T', 'php-fpm', 'sh', '-c', CLEAR_RATE_LIMITS]).split()
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        print(f'The shop\'s rate-limit counters (var/cache/*/ratelimit) could not be cleared ({error}); the run goes on',
              flush=True)
        return
    if removed:
        print(f'==> cleared the shop\'s rate-limit counters: {", ".join(removed)}', flush=True)


class RunReport:
    """The unified run report of a developer's run (make autotest-e2e) with the shared test framework: `tf report` of
    the framework (a python3 script) on the host - init before the container run, the reporter's inbox (the container
    has no python3) and the end after it, then close. A failed report import cannot produce a successful run.

    add (make autotest-e2e report=add): no init - the run is the kind's next pass in the report already there (`add
    --kind e2e --begin`), and the framework keeps each re-run case's earlier result in its history. One report path:
    the inbox, the end and the close are the same as a new report's."""

    def __init__(self, tf, directory, run_id, project_name, add=False):
        self.tf, self.directory, self.run_id, self.project_name, self.add = tf, directory, run_id, project_name, add
        self.commits = []
        self.shard_args = []

    def configure_shard(self, shard, selection):
        from project import TEST_FRAMEWORK_CONTRACT
        try:
            contract = json.loads((self.tf.parents[1] / TEST_FRAMEWORK_CONTRACT).read_text())
            supported = contract['report']['shards']
        except (OSError, ValueError, TypeError, KeyError):
            supported = False
        if not supported:
            raise ValueError('update tests/test-framework for shard accounting in the unified report')
        fingerprint = json.dumps([self.project_name, selection, self.commits], sort_keys=True).encode()
        self.shard_args = ['--shard', shard, '--selection', hashlib.sha256(fingerprint).hexdigest()]

    def call(self, *arguments, verdict=False):
        """tf report ARGUMENTS; verdict: its exit code is the report's result (close), not an error of its own."""
        command = [sys.executable, '-B', str(self.tf), 'report', arguments[0], '--dir', str(self.directory), *arguments[1:]]
        try:
            result = subprocess.run(command, capture_output=True, text=True, timeout=600)
        except (OSError, subprocess.SubprocessError) as error:
            print(f'tf report {arguments[0]}: {error}', flush=True)
            return False
        if verdict:
            from project_test_kinds import report_verdict
            return report_verdict(self.directory, 'e2e', self.add or bool(self.shard_args), result)
        if result.returncode:
            detail = (result.stderr or result.stdout).strip().splitlines()
            print(f'tf report {arguments[0]} failed: {detail[-1] if detail else result.returncode}', flush=True)
        return result.returncode == 0

    def require(self, *arguments):
        if not self.call(*arguments):
            raise ValueError(f'tf report {arguments[0]} failed before the run')

    def begin(self):
        if self.add:
            from project_test_kinds import check_report_commits
            check_report_commits(self.directory, self.commits)
            # Do not let a killed developer run supply results for the new plan. Keep the inbox for diagnosis.
            inbox = self.directory / 'inbox/e2e'
            if inbox.parent.is_symlink() or inbox.is_symlink():
                raise ValueError('refusing a linked E2E inbox')
            if inbox.is_dir() and any(inbox.iterdir()):
                inbox.rename(inbox.with_name('interrupted-' + secrets.token_hex(8)))
            self.require('add', '--kind', 'e2e', '--begin')
            return
        self.directory.parent.mkdir(parents=True, exist_ok=True)
        self.require('init', '--run', self.run_id, '--project', self.project_name, '--target', 'test', '--kinds', 'e2e',
                  '--force', *self.commits)

    def end(self, code):
        print('run-e2e: phase=import', flush=True)
        inbox = self.directory / 'inbox/e2e'
        source = ['--format', 'playwright-inbox', str(inbox)] if inbox.is_dir() else []
        imported = self.call('add', '--kind', 'e2e', *source, '--end', '--exit-code', str(code), *self.shard_args)
        closed = self.call('close', verdict=True)
        if not code and not (imported and closed):
            raise ValueError('tf report failed to record the E2E run')


def run_report(test, arguments, mode=None):
    """A RunReport for a developer's run of setup's runner (sh /e2e/config/run-e2e.sh --run-id ID ...) when the project
    has the shared test framework with its `tf` script, and for a session's run that asks for it (mode add or new: the
    caller keeps one report per session), else None. add (report=add) is refused here, before Docker, for any other
    run, without a report to add to, and with a framework whose runner contract does not say it keeps the earlier
    results of a re-run (report.rerun): adding to it would overwrite them."""
    from project_autotest import session
    directory = Path(test.process_env['PROJECT_DATA_DIRECTORY']) / 'playwright/report'
    framework = framework_directory(test)
    usable = framework is not None and (framework / 'runner/tf').is_file()
    found = None
    if developer_run(arguments):
        index = arguments.index('--run-id')
        run_id = arguments[index + 1] if index + 1 < len(arguments) else ''
        if usable and re.fullmatch(r'[0-9a-f]{16,64}', run_id):
            found = (framework, run_id)
    elif mode and session(test) and usable:
        found = (framework, secrets.token_hex(16))
    if mode != 'add':
        if mode == 'new' and found is None:
            raise ValueError('report=new starts the unified run report of make autotest-e2e or of a test session\'s run, '
                             'in a project with the shared test framework')
        return found and RunReport(found[0] / 'runner/tf', directory, found[1], test.settings['PROJECT_NAME'])
    if found is None:
        raise ValueError('report=add adds a run of setup\'s runner to its unified report: run make autotest-e2e '
                         'report=add (or make e2e report=add in a test session) in a project with the shared test framework')
    if not (directory / 'report.json').is_file():
        raise ValueError(f'report=add: no report to add to ({directory}/report.json is missing) - run make autotest-e2e '
                         'without report=add first')
    from project import TEST_FRAMEWORK_CONTRACT
    try:
        contract = json.loads((found[0] / TEST_FRAMEWORK_CONTRACT).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        contract = {}
    if not isinstance(contract, dict) or not isinstance(contract.get('report'), dict) or not contract['report'].get('rerun'):
        raise ValueError('report=add: this test framework does not keep the earlier results of a re-run (its runner '
                         'contract has no report.rerun) - update tests/test-framework, or run without report=add')
    return RunReport(found[0] / 'runner/tf', directory, found[1], test.settings['PROJECT_NAME'], add=True)


def playwright_image(project):
    """The Playwright image of this project and environment, built when it is missing."""
    image = project.model()['services']['playwright']['image']
    found = subprocess.run(['docker', 'image', 'inspect', '--format', '{{.Id}}', image], capture_output=True,
                           env=project.child_env())
    if found.returncode:
        project.run(['build', 'playwright'], profiles='playwright')
    return image


def run_external(project, url, command, extra, options, data, name):
    """Playwright against a real address (a STAGE or LIVE site): the same image, mounts and command as make e2e, with
    BASE_URL set to url, on Docker's default bridge network (nothing of a project's network), as this account."""
    if project.environment == 'test':
        raise ValueError('url= runs against a real address; ENV=test has its own (make e2e without url=)')
    if not EXTERNAL_URL.fullmatch(url or ''):
        raise ValueError('url: http(s)://HOST[:PORT][/PATH]')
    arguments = command_arguments(project, command)
    framework = require_framework(project)
    for directory in (tests_directory(project), config_directory(project)):
        if not directory.is_dir():
            raise ValueError(f'{directory} is missing: url= runs the project\'s own specs and configuration')
    output = playwright_data(project, data)
    image = playwright_image(project)
    modules = mount_points(project)
    manifest = stage_manifest(project, framework)
    docker = ['docker', 'run', '--rm', '--network', 'bridge', '--user', f'{os.getuid()}:{os.getgid()}',
              *confinement(limit(project, 'PLAYWRIGHT_MEMORY'), limit(project, 'PLAYWRIGHT_CPUS')),
              '--label', 'setup.managed=1', '--label', 'setup.service=playwright-external',
              '--label', f'setup.project={project.settings["PROJECT_NAME"]}',
              *(['--name', name, '--label', f'setup.owner={name}'] if name else []),
              '--env', 'HOME=/tmp', '--env', 'npm_config_update_notifier=false', '--env', f'BASE_URL={url.rstrip("/")}',
              '--env', 'PLAYWRIGHT_TEST_DIR=/e2e/tests',
              '--env', 'PLAYWRIGHT_DATA_DIR=/e2e/data', '--env', 'E2E_EXTERNAL=1',
              '--env', f'E2E_SHOP={project.settings.get("E2E_SHOP") or project.settings["PROJECT_NAME"]}',
              '--env', f'E2E_STAGE_HOSTS={project.settings.get("E2E_STAGE_HOSTS") or ""}',
              '--volume', f'{config_directory(project)}:/e2e/config:ro', '--volume', f'{tests_directory(project)}:/e2e/tests:ro',
              '--volume', f'{modules}:/e2e/tests/node_modules:ro',
              *(['--volume', f'{framework}:{FRAMEWORK_MOUNT}:ro', '--volume', f'{manifest}:{MANIFEST_MOUNT}:ro']
                if framework else []),
              '--volume', f'{output}:/e2e/data', *options, '--workdir', '/e2e', '--entrypoint', arguments.pop(0),
              image, *arguments, *extra]
    environment = project.child_env()
    environment.pop('DOCKER_CONTEXT', None)  # Playwright runs here, whatever the environment's target is.
    print(f'==> Playwright against {url} (results in {output})', flush=True)
    subprocess.run(docker, env=environment, check=True)
