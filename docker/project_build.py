"""The project's build scripts (config/deploy/build/common/*.sh and build/<ENV>/*.sh, or an earlier setup's single
config/deploy/build.sh: front-end assets; project_scripts) outside a deploy, so a shop repository need not
track what it builds: ENV=local's shop tree and ENV=test's copy get it with the deploy's script and cache semantics.

make deploy runs them in every release copy (project_deploy). Here the same scripts run in a one-off container of the
environment's PHP image (docker run, no Compose project) as this machine's account, in /var/www/html (the code), with
HOME=/tmp, SETUP_BUILD_CACHE=/setup-build-cache and npm's cache under it, as in the release build; a build whose sources
are unchanged unpacks its output from the cache (the script's own logic, see doc/lt/13-php-ir-build-irankiai.md).

- ENV=local: make setup and make app-prepare run it when APP_BUILD is auto (the default) and the project has the
  script; make app-build runs it whatever APP_BUILD says. On Docker's bridge network, with the deploy's own cache
  (.generated/build-cache: one machine's builds serve both). Files the shop repository tracks that the build changed are
  reported. The script decides about node_modules exactly as in a deploy (a release copy is sent as it is, so a
  script removes it).
- ENV=test: make test-prepare (APP_BUILD auto) and make app-build ENV=test build .generated/test/app with ENV=test's own
  cache, .generated/test/build-cache, which gets copies of the deploy cache's build archives (trusted to less trusted,
  never back): whatever ENV=test's code writes never reaches a cache a deploy unpacks.
- A test session (TEST_SESSION=on): the copy is a caller's code from a branch, which runs only in confined containers
  without a network. Two steps:
    1. fetch: for every folder the build scripts name that holds a package.json and a package-lock.json, setup copies those two
       files (no .npmrc) into .generated/test/build-fetch, refuses a lock file with any package not from the npm
       registry, and runs npm ci --ignore-scripts there (no package or project code runs) on the bridge network into
       .generated/test/build-npm, which no container of the caller's code ever mounts writable (a lock file fetched
       before with the same image, recorded there, is not fetched again);
    2. build: the build scripts in a container with --network none, the session's confinement (no capabilities,
       no-new-privileges, a read-only root, php-fpm's memory and CPUs, its pids limit, label and cgroup) and npm offline
       on that npm cache mounted read-only.
  ENV=local of a session builds nothing (its code is the trusted tree's, the session's is in ENV=test).
"""

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess

HOOK = 'config/deploy/build scripts'
REGISTRY = 'https://registry.npmjs.org/'
CACHE_MOUNT = '/setup-build-cache'
NPM_MOUNT = '/setup-build-npm'
FETCH_MOUNT = '/setup-build-fetch'
SCRIPT = '/opt/setup/build/build.sh'
TMPFS = '/tmp:size=512m,mode=1777'
MANIFEST_LIMIT = 1024 * 1024
LOCK_LIMIT = 64 * 1024 * 1024
FOLDER_LIMIT = 50
# A word of the script that may name a folder (shell quoting and operators apart) and the folder names taken from it.
WORD = re.compile(r'[^\s\'"`;|&()<>=]+')
FOLDER = re.compile(r'[A-Za-z0-9_][A-Za-z0-9._-]*(/[A-Za-z0-9._-]+)*')
VERSION = re.compile(r'\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.+-]*)?')


def hook(project, say=lambda message: None):
    """The build scripts ENV=local or ENV=test runs (project_scripts: build.sh, build/common/, build/<ENV>/), or [];
    say gets the note about a legacy build.sh (run_hook prints it once)."""
    from project_scripts import phase_scripts
    return phase_scripts(project.directory, 'build', project.environment, say=say)


def automatic(project):
    """APP_BUILD: auto (default; make setup, app-prepare and test-prepare run the build scripts when there are any) or off."""
    value = str(project.settings.get('APP_BUILD') or 'auto')
    if value not in ('auto', 'off'):
        raise ValueError(f'APP_BUILD must be auto or off, not {value!r}')
    return value == 'auto'


def session_of(*projects):
    """The test session's directories (TEST_SESSION=on) of whichever project knows them, else None."""
    return next((project.session for project in projects if getattr(project, 'session', None)), None)


def shared_cache(project):
    from project_deploy import build_cache
    return build_cache(project)


def test_cache(project):
    return Path(project.directory) / '.generated/test/build-cache'


def test_npm_cache(project):
    return Path(project.directory) / '.generated/test/build-npm'


def private_directory(path):
    """path as a directory of this account (not a link), made 0700 when missing, so Docker never makes it as root."""
    if path.is_symlink() or (path.exists() and not path.is_dir()):
        raise ValueError(f'{path} must be a directory, not a symlink')
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


# --- ENV=local ----------------------------------------------------------------------------------------------------------

def prepare_build(project):
    """The build step of make setup / make app-prepare (ENV=local): the build scripts when APP_BUILD is auto. Nothing, and no
    output, for a project without the script."""
    if project.environment != 'local' or not hook(project):
        return False
    if not automatic(project):
        print(f'APP_BUILD=off: {HOOK} not run (make app-build runs it).')
        return False
    if session_of(project):
        print(f'TEST_SESSION=on: {HOOK} builds the session\'s code in ENV=test\'s copy only (make test-prepare).')
        return False
    return build_local(project)


def build_local(project):
    """The build scripts in app/public, with the deploy's cache; tracked files it changed are reported."""
    code = Path(project.web_directory)
    if not code.is_dir():
        raise ValueError(f'The application checkout {code} is missing')
    before = tracked_changes(code)
    print(f'==> build scripts in {code}', flush=True)
    run_hook(project, code, private_directory(shared_cache(project)), network='bridge')
    after = tracked_changes(code)
    if before is not None and after is not None and after - before:
        changed = sorted({entry[3:] for entry in after - before})
        print(f'Warning: {HOOK} changed {len(changed)} file(s) the shop repository tracks: '
              + ', '.join(changed[:10]) + (' …' if len(changed) > 10 else '')
              + '. Untrack the build output (doc/lt/06-aplikacija.md, group 2) or set APP_BUILD=off.')
    return True


def tracked_changes(code):
    """git status of the tracked files of the shop repository ('XY path' entries), or None without one."""
    if not (code / '.git').exists():
        return None
    result = subprocess.run(['git', '-C', str(code), 'status', '--porcelain', '-z', '--untracked-files=no'],
                            capture_output=True)
    if result.returncode:
        return None
    return {entry.decode(errors='replace') for entry in result.stdout.split(b'\0') if len(entry) > 3}


# --- ENV=test -----------------------------------------------------------------------------------------------------------

def build_test_copy(test, session=None, explicit=False):
    """The build scripts in ENV=test's copy (make test-prepare; make app-build ENV=test with explicit). session: the test
    session's directories when the local project knows them."""
    if not hook(test):
        if explicit:
            print(f'No {HOOK}: nothing to build.')
        return False
    if not explicit and not automatic(test):
        print(f'APP_BUILD=off: {HOOK} not run in the test copy (make app-build ENV=test runs it).')
        return False
    code = Path(test.web_directory)
    if not code.is_dir() or code.is_symlink():
        raise ValueError('ENV=test has no copy of the application yet; run make test-prepare')
    cache = private_directory(test_cache(test))
    seed_builds(shared_cache(test), cache)
    if session or session_of(test):
        npm = private_directory(test_npm_cache(test))
        fetch_packages(test, code, npm)
        print(f'==> {HOOK} in the test copy (confined, no network, npm offline)', flush=True)
        run_hook(test, code, cache, network='none', npm_cache=npm, confined=True)
    else:
        print(f'==> {HOOK} in the test copy', flush=True)
        run_hook(test, code, cache, network='bridge')
    return True


def seed_builds(shared, own):
    """Copy the deploy cache's build archives (builds/*.tar, regular files) that ENV=test's cache lacks, with their
    times (a script keeps the newest). Never the other way, and never through a link ENV=test's code left there."""
    source = shared / 'builds'
    if source.is_symlink() or not source.is_dir():
        return 0
    target = own / 'builds'
    if target.is_symlink():
        raise ValueError(f'{target} must be a directory, not a symlink')
    target.mkdir(mode=0o700, exist_ok=True)
    directory = os.open(target, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    copied = 0
    try:
        for entry in os.scandir(source):
            if not entry.name.endswith('.tar') or not entry.is_file(follow_symlinks=False):
                continue
            try:
                descriptor = os.open(entry.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                                     0o600, dir_fd=directory)
            except FileExistsError:
                continue
            with open(entry.path, 'rb') as reader, os.fdopen(descriptor, 'wb') as writer:
                shutil.copyfileobj(reader, writer)
                writer.flush()
                details = os.fstat(reader.fileno())
                os.utime(writer.fileno(), ns=(details.st_atime_ns, details.st_mtime_ns))
            copied += 1
    finally:
        os.close(directory)
    return copied


# --- a test session's packages ------------------------------------------------------------------------------------------

def read_inside(root, relative, limit):
    """The bytes of root/relative when every part below root is a real directory and the last a regular file (no link
    anywhere, nothing that blocks), else None; more than limit bytes is refused."""
    parts = relative.split('/')
    descriptor = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        for part in parts[:-1]:
            try:
                inner = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=descriptor)
            except OSError:
                return None
            os.close(descriptor)
            descriptor = inner
        try:
            file = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=descriptor)
        except OSError:
            return None
        with os.fdopen(file, 'rb') as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                return None
            data = handle.read(limit + 1)
    finally:
        os.close(descriptor)
    if len(data) > limit:
        raise ValueError(f'{relative} is larger than {limit // (1024 * 1024)} MiB')
    return data


def package_folders(code, script):
    """The folders the build scripts name (words of the script, relative to the shop root) that hold a package-lock.json."""
    found = []
    for word in WORD.findall(script):
        folder = word.removeprefix('./').rstrip('/')
        if folder in found or not FOLDER.fullmatch(folder) or '..' in folder.split('/'):
            continue
        if read_inside(code, f'{folder}/package-lock.json', LOCK_LIMIT) is not None:
            found.append(folder)
    if len(found) > FOLDER_LIMIT:
        raise ValueError(f'{HOOK} names {len(found)} folders with a package-lock.json; a test session fetches at most '
                         f'{FOLDER_LIMIT}')
    return found


def lock_problem(data):
    """Why npm ci of this package-lock.json could fetch anything but packages of the npm registry, or None."""
    try:
        lock = json.loads(data)
    except ValueError:
        return 'it is not JSON'
    if not isinstance(lock, dict):
        return 'it is not a lock file'
    packages = lock.get('packages')
    if isinstance(packages, dict):
        entries = [(name, entry) for name, entry in packages.items() if name]
    else:
        entries = []
        pending = [lock.get('dependencies') or {}]
        while pending:
            level = pending.pop()
            if not isinstance(level, dict):
                return 'its dependencies are not a list of packages'
            for name, entry in level.items():
                entries.append((name, entry))
                if isinstance(entry, dict) and entry.get('dependencies'):
                    pending.append(entry['dependencies'])
    for name, entry in entries:
        if not isinstance(entry, dict):
            return f'{name} is not a package entry'
        if isinstance(packages, dict) and 'node_modules/' not in name:
            return f'{name} is a folder of the project (a workspace)'
        if entry.get('link'):
            return f'{name} links to a folder'
        if entry.get('inBundle') or entry.get('bundled'):
            continue  # inside a registry package's own tarball
        resolved = entry.get('resolved')
        if resolved is None:
            if not VERSION.fullmatch(str(entry.get('version', ''))):
                return f'{name} has the version {entry.get("version")!r}, not one of the registry'
        elif not isinstance(resolved, str) or not resolved.startswith(REGISTRY):
            return f'{name} comes from {resolved!r}'
    return None


def fetch_packages(test, code, npm):
    """Step 1 of a session's build: the npm packages of the folders the build scripts name, from the registry only, into
    npm's cache, by npm ci --ignore-scripts on copies of package.json and package-lock.json. Nothing of the caller's
    code runs here; the folders' .npmrc is not copied, the registry is pinned."""
    script = '\n'.join(item.path.read_bytes().decode(errors='replace') for item in hook(test))
    folders = package_folders(code, script)
    if not folders:
        print(f'==> no folder {HOOK} names holds a package-lock.json: no npm packages to fetch', flush=True)
        return []
    image, service = php_image(test)
    fetched = private_directory(npm / '.setup-fetched')
    scratch = Path(test.directory) / '.generated/test/build-fetch'
    from project_deploy import remove_tree
    if os.path.lexists(scratch):
        remove_tree(scratch.parent, scratch.name)
    private_directory(scratch)
    try:
        pending = {}
        for folder in folders:
            manifest = read_inside(code, f'{folder}/package.json', MANIFEST_LIMIT)
            lock = read_inside(code, f'{folder}/package-lock.json', LOCK_LIMIT)
            if manifest is None or lock is None:
                raise ValueError(f'{folder}: package.json and package-lock.json must both be regular files')
            problem = lock_problem(lock)
            if problem:
                raise ValueError(f'{folder}/package-lock.json: {problem}. A test session fetches packages from '
                                 f'{REGISTRY} only (its build has no network)')
            # The npm cache already holds what these two files need (only this step writes it).
            digest = hashlib.sha256(b'\0'.join((image.encode(), manifest, lock))).hexdigest()
            if (fetched / digest).is_file() or digest in pending.values():
                continue
            target = scratch / str(len(pending))
            target.mkdir(mode=0o700)
            (target / 'package.json').write_bytes(manifest)
            (target / 'package-lock.json').write_bytes(lock)
            pending[folder] = digest
        if not pending:
            print(f'==> the npm packages of {", ".join(folders)} are fetched already', flush=True)
            return folders
        print(f'==> npm packages of {", ".join(pending)} from {REGISTRY} (npm ci --ignore-scripts)', flush=True)
        loop = (f'set -e; for folder in {" ".join(str(number) for number in range(len(pending)))}; do '
                f'cd "{FETCH_MOUNT}/$folder"; npm ci --ignore-scripts --no-audit --no-fund --registry={REGISTRY}; done')
        docker(test, ['run', '--rm', '--network', 'bridge', '--user', f'{os.getuid()}:{os.getgid()}',
                      *confinement(test, service), '--label', 'setup.managed=1', '--label', 'setup.service=app-build-fetch',
                      '-v', f'{scratch}:{FETCH_MOUNT}', '-v', f'{npm}:{NPM_MOUNT}',
                      '-e', 'HOME=/tmp', '-e', f'NPM_CONFIG_CACHE={NPM_MOUNT}', '-e', 'npm_config_ignore_scripts=true',
                      '-e', f'npm_config_registry={REGISTRY}', '-e', 'npm_config_update_notifier=false',
                      '-e', 'npm_config_logs_dir=/tmp/npm-logs',
                      '--workdir', FETCH_MOUNT, '--entrypoint', 'sh', image, '-c', loop])
        for digest in pending.values():
            (fetched / digest).write_text('')
    finally:
        if os.path.lexists(scratch):
            remove_tree(scratch.parent, scratch.name)
    return folders


# --- the container ------------------------------------------------------------------------------------------------------

def php_image(project):
    """(image, service) of the environment's php-fpm, which must be built."""
    service = project.model()['services']['php-fpm']
    image = service['image']
    if subprocess.run(['docker', 'image', 'inspect', image], capture_output=True).returncode:
        suffix = '' if project.environment == 'local' else f' ENV={project.environment}'
        raise ValueError(f'The PHP image {image} is missing; run make build{suffix} first')
    return image, service


def confinement(project, service):
    """docker run options of a test session's build containers: what session_overlay gives php-fpm (no capabilities,
    no-new-privileges, its memory without swap, CPUs, pids limit, label and cgroup), and a read-only root."""
    from project_isolation import SESSION_DEFAULT_CPUS, SESSION_DEFAULT_MEMORY, SESSION_PIDS, memory_bytes
    memory = str(memory_bytes(service.get('mem_limit')) or SESSION_DEFAULT_MEMORY)
    options = ['--memory', memory, '--memory-swap', memory, '--cpus', str(service.get('cpus') or SESSION_DEFAULT_CPUS),
               '--pids-limit', str(SESSION_PIDS), '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges:true',
               '--read-only', '--tmpfs', TMPFS]
    owner = str(project.settings.get('TEST_SESSION_ID') or '')
    parent = str(project.settings.get('TEST_CGROUP_PARENT') or '')
    if owner:
        options += ['--label', f'setup.session={owner}']
    if parent:
        options += ['--cgroup-parent', parent]
    return options


def run_hook(project, code, cache, network, npm_cache=None, confined=False):
    """The build scripts, one by one, each in a one-off container of the environment's PHP image on code
    (/var/www/html), as in the release build: this machine's account, HOME=/tmp, SETUP_BUILD_CACHE, npm's cache under it
    (or npm_cache read-only and offline), DEPLOY_ENV. sh -e (an earlier setup's build.sh: plain sh); the first failing
    script stops the build."""
    image, service = php_image(project)
    for script in hook(project, say=print):
        mounts = ['-v', f'{code}:/var/www/html', '-v', f'{cache}:{CACHE_MOUNT}', '-v', f'{script.path}:{SCRIPT}:ro']
        environment = ['-e', 'HOME=/tmp', '-e', 'COMPOSER_HOME=/tmp/composer', '-e', f'SETUP_BUILD_CACHE={CACHE_MOUNT}',
                       '-e', 'npm_config_update_notifier=false',
                       *([] if script.legacy else ['-e', f'DEPLOY_ENV={project.environment}', '-e', 'DEPLOY_COMMIT='])]
        if npm_cache:
            mounts += ['-v', f'{npm_cache}:{NPM_MOUNT}:ro']
            environment += ['-e', f'NPM_CONFIG_CACHE={NPM_MOUNT}', '-e', 'npm_config_offline=true',
                            '-e', 'npm_config_logs_dir=/tmp/npm-logs']
        else:
            environment += ['-e', f'NPM_CONFIG_CACHE={CACHE_MOUNT}/npm']
        print(f'==> {script.name}', flush=True)
        try:
            docker(project, ['run', '--rm', '--network', network, '--user', f'{os.getuid()}:{os.getgid()}',
                             *(confinement(project, service) if confined else []),
                             '--label', 'setup.managed=1', '--label', 'setup.service=app-build', *mounts, *environment,
                             '--workdir', '/var/www/html', '--entrypoint', 'sh', image,
                             *([] if script.legacy else ['-e']), SCRIPT])
        except subprocess.CalledProcessError as error:
            raise ValueError(f'{script.name} failed (exit {error.returncode}); the build stopped') from None


def docker(project, arguments):
    """One docker command on this machine's daemon (never a deploy context)."""
    environment = project.child_env()
    environment.pop('DOCKER_CONTEXT', None)
    subprocess.run(['docker', *arguments], env=environment, check=True)


# --- make app-build -----------------------------------------------------------------------------------------------------

def app_build(project):
    """make app-build [ENV=test]: the build scripts now, whatever APP_BUILD says."""
    if project.environment not in ('local', 'test'):
        raise ValueError(f'make deploy builds ENV={project.environment}\'s release copy; make app-build is for ENV=local '
                         'and ENV=test')
    if project.environment == 'test':
        return build_test_copy(project, explicit=True)
    if not hook(project):
        print(f'No {HOOK}: nothing to build.')
        return False
    if session_of(project):
        raise ValueError('TEST_SESSION=on: the session\'s code is built only in ENV=test\'s copy (make app-build ENV=test)')
    return build_local(project)
