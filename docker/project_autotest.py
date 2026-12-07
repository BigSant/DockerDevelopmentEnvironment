"""setup's e2e runner in a Server OPS test session (session-autotest-v1): what make autotest-prepare leaves for the runs
of the session, and the host-side rules every later step (make e2e, make test kind=) keeps.

A session (TEST_SESSION=on) runs the caller's specs and shop code in confined containers only; this machine's side is
the trusted commit's setup and test framework. Three rules follow from it here:

1. What make autotest-prepare proves and measures (the stack attestation, the fresh accounts, the facts) stays in a
   directory no container mounts writable: .generated/test/autotest/ (0700, STATE). make e2e mounts it read-only at
   /e2e/prepared, and writes the run's `tf resolve` output there too. A developer's run keeps them in its data
   directory, as before.
2. The framework's host commands (`tf facts`, `tf resolve`) read the session's inputs through a view of the project
   (.generated/test/autotest/project/): env/ and tests/project.json of the trusted tree, tests/playwright of the
   session's specs, public of the session's shop code (TEST_APP_SOURCE, the regular files setup-server wrote) - never
   ENV=test's copy, which the shop's code can change while it runs.
3. A directory a container writes (the Playwright data directory, a kind's output) is cleaned of symlinks and special
   files (sanitize) before this machine reads or writes in it, and only while no Playwright container of the stack
   runs, so nothing a test planted makes the host read or write outside it.
"""

import os
from pathlib import Path
import stat
import subprocess

STATE = '.generated/test/autotest'
PREPARED_MOUNT = '/e2e/prepared'
# The files make autotest-prepare leaves in STATE; a session's make e2e uses them only when all are there.
PREPARED_FILES = ('autotest.env', 'facts.json', 'stack.attest')
CONTAINERS_CHANGED = ('the ENV=test containers changed since make autotest-prepare (recreated, moved or another '
                      'configuration) - run it again')


def session(project):
    """A test session's data directories ({tests, config, app, framework}), else None."""
    found = getattr(project, 'session', None)
    return found if isinstance(found, dict) else None


def host_route(project):
    return str(project.settings.get('TEST_HOST_ROUTE') or 'on')


def real_directory(path, mode=0o700):
    """path as a real directory (not a symlink), made when missing."""
    path = Path(path)
    if path.is_symlink() or (path.exists() and not path.is_dir()):
        raise ValueError(f'{path} must be a directory, not a symlink')
    path.mkdir(mode=mode, parents=True, exist_ok=True)
    return path


def state_directory(test):
    """Where make autotest-prepare leaves its results: a session's STATE (host-only), else the data directory the
    developer's Playwright container mounts (data/playwright)."""
    if session(test):
        return real_directory(test.directory / STATE)
    return Path(test.process_env['PROJECT_DATA_DIRECTORY']) / 'playwright'


def link(path, target):
    """path as a symlink to target (replaced when it is anything else)."""
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.exists():
        raise ValueError(f'{path} is in the way of the session\'s project view')
    path.symlink_to(target)


def tf_project(test):
    """The --project the framework's host commands read: the project directory, or a session's view of it (rule 2)."""
    found = session(test)
    if not found:
        return test.directory
    view = real_directory(test.directory / STATE / 'project')
    tests = real_directory(view / 'tests')
    manifest = test.directory / 'tests/project.json'
    if manifest.is_file() and not manifest.is_symlink():
        link(tests / 'project.json', manifest)
    elif (tests / 'project.json').is_symlink():
        (tests / 'project.json').unlink()
    link(tests / 'playwright', found['tests'])
    link(view / 'env', test.directory / 'env')
    link(view / 'public', found['app'])
    return view


def context_lines(test):
    """make autotest-context ENV=test: what make autotest-prepare needs from setup's reading of the project, one
    KEY=VALUE a line (paths without line breaks). It stops first when an image of the current fingerprint is missing."""
    if test.environment != 'test':
        raise ValueError('make autotest-context is ENV=test\'s')
    from project_images import require_images
    require_images(test)
    values = {
        'session': 'on' if session(test) else 'off',
        'host_route': host_route(test),
        'project': test.settings['PROJECT_NAME'],
        'framework': test.process_env['PROJECT_E2E_FRAMEWORK_DIRECTORY'],
        'tests': test.process_env['PROJECT_E2E_TESTS_DIRECTORY'],
        'state': str(state_directory(test)),
        'tf_project': str(tf_project(test)),
    }
    for key, value in values.items():
        if any(character in str(value) for character in '\n\r'):
            raise ValueError(f'{key} contains a line break')
    return [f'{key}={value}' for key, value in values.items()]


def regular(path):
    """True when path is a regular file (a symlink is not)."""
    try:
        return stat.S_ISREG(os.lstat(path).st_mode)
    except FileNotFoundError:
        return False


def prepared(test):
    """The session's STATE when make autotest-prepare has run in it (every PREPARED_FILES a regular file), else None."""
    if not session(test):
        return None
    directory = test.directory / STATE
    if directory.is_symlink() or not directory.is_dir():
        return None
    return directory if all(regular(directory / name) for name in PREPARED_FILES) else None


def read_regular(path, limit=1024 * 1024):
    """The text of a regular file, opened without following a symlink."""
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    with os.fdopen(descriptor, 'rb') as handle:
        return handle.read(limit).decode(errors='replace')


def current_attestation(test):
    """The stack attestation now, as make autotest-prepare's stack_check prints it (docker/autotest/autotest-attest)."""
    test.render()
    setup = Path(__file__).resolve().parent
    # The Docker endpoint is chosen and verified by the script (docker_endpoint), as make autotest-prepare's was.
    environment = {**os.environ, 'AUTOTEST_PROJECT_ROOT': str(test.directory), 'SETUP_DIRECTORY': str(setup.parent),
                   'AUTOTEST_PROJECT_NAME': test.settings['PROJECT_NAME'], 'AUTOTEST_RENDERED': '1'}
    done = subprocess.run(['bash', str(setup / 'autotest' / 'autotest-attest')], capture_output=True, text=True,
                          env=environment, timeout=300)
    if done.returncode:
        detail = (done.stderr or done.stdout).strip().splitlines()
        raise ValueError(f'refusing: {CONTAINERS_CHANGED} ({detail[-1] if detail else "the stack check failed"})')
    return done.stdout


def check_attestation(test, state):
    """A session's run after make autotest-prepare: the containers are the ones it proved (setup-server runs it again
    and retries on this message)."""
    if current_attestation(test).strip() != read_regular(state / 'stack.attest').strip():
        raise ValueError(f'refusing: {CONTAINERS_CHANGED}')


def running_playwright(test):
    """Ids of running Playwright containers of the ENV=test stack (a run in progress, or one left behind)."""
    done = subprocess.run(['docker', 'ps', '-q', '--filter', f'label=com.docker.compose.project={test.name}',
                           '--filter', 'label=com.docker.compose.service=playwright'],
                          capture_output=True, text=True, env=test.child_env())
    if done.returncode:
        raise ValueError('docker ps failed: cannot tell whether a Playwright container still runs')
    return done.stdout.split()


def sanitize(path):
    """Remove every symlink and special file below path (never followed), so the host can read and write in a directory
    a container wrote (rule 3). path itself must be a real directory or missing. Returns what was removed."""
    path = Path(path)
    if path.is_symlink() or (path.exists() and not path.is_dir()):
        raise ValueError(f'{path} must be a directory, not a symlink')
    removed = []
    if not path.exists():
        return removed
    for current, directories, files in os.walk(path, followlinks=False):
        for name in [*directories, *files]:
            entry = Path(current) / name
            mode = os.lstat(entry).st_mode
            if stat.S_ISDIR(mode) or stat.S_ISREG(mode):
                continue
            entry.unlink()
            removed.append(str(entry.relative_to(path)))
        directories[:] = [name for name in directories if (Path(current) / name).is_dir()
                          and not (Path(current) / name).is_symlink()]
    if removed:
        print(f'Removed {len(removed)} symlink(s) or special file(s) a container left in {path}: '
              + ', '.join(removed[:5]) + (' ...' if len(removed) > 5 else ''), flush=True)
    return removed


def safe_output(test, *paths):
    """Before the host reads or writes in directories a session's container wrote: no Playwright container of the stack
    runs, and each directory holds nothing but directories and regular files. Outside a session: nothing to do."""
    if not session(test):
        return
    if running_playwright(test):
        raise ValueError('a Playwright container of this session still runs: wait for it (or stop it) before the next run')
    base = Path(test.directory)
    for path in paths:
        current = Path(path)
        while current != base and base in current.parents:
            if current.is_symlink():
                raise ValueError(f'{current} is a symlink: refusing to read or write through it')
            current = current.parent
        sanitize(path)
