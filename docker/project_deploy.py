"""Code deploy: build a release of the application on this machine and carry it to the target with rsync.

make deploy ENV=stage|prod|<extra> [ref=TAG] [backup=1] [rollback=1 [to=COMMIT]] [vars="NAME[=value] ..."]
  1. release: git archive of the code ref, composer install --no-dev (and PS_RELEASE_PATHS for
     PrestaShop) in the release PHP image, the project's build scripts (project_scripts: config/deploy/build/common/,
     build/<ENV>/, or an earlier setup's build.sh: assets);
  2. with backup=1, a DB backup of the target to this machine, following the table registry (off by default);
  3. rsync of the code without --delete: files that exist only on the target (protected paths,
     vendors installed there, PrestaShop modules not in the code) stay; a file is removed only when
     the previously deployed release had it and this one does not (release manifests);
  4. the project's after-rsync scripts in the PHP container (config/deploy/after-rsync/common/, after-rsync/<ENV>/, or
     an earlier setup's after-rsync.sh; the first failure stops the deploy), pending setup migrations, translation
     migrations, a schema report, the pending script migrations (script_migrations: scripts/migrations/, each once
     per environment), then the project's after-deploy scripts (config/deploy/after-deploy/...).
What the code itself needs on a deploy (the application cache, OPcache through a php-fpm reload, CSS/JS versions,
indexes) is the project's: its scripts decide it, setup only runs them. They get DEPLOY_ENV and DEPLOY_COMMIT (build scripts: only
these); after the copy also DEPLOY_PREVIOUS_COMMIT, DEPLOY_PREVIOUS_FAILED, DEPLOY_ROLLBACK, DEPLOY_PS_VERSION,
DEPLOY_PREVIOUS_PS_VERSION, DEPLOY_CHANGED_FILES (a file listing the code paths changed since the previous deploy, set
only when Git can tell), the after-deploy scripts DEPLOY_MIGRATIONS, DEPLOY_TRANSLATIONS and DEPLOY_SCRIPT_MIGRATIONS,
and every project
variable vars= names (the pipeline variables the project's own pipeline file declares; project_scripts.variables).
Every step that knows an application follows PROFILE: an empty (generic) profile reads and protects
nothing of PrestaShop, so .htaccess, robots.txt and modules/ are code like any other tracked file.
rollback=1 deploys the previous release again (to=COMMIT: that completed deploy's release, built again when it is no
longer kept); the database comes back from the backup by hand, or make script-rollback / db-rollback deployed=COMMIT
undo the script and setup migrations the later deploys applied (make pipeline-rollback does all; the scripts then get
those names in DEPLOY_SCRIPT_MIGRATIONS and DEPLOY_MIGRATIONS).
DEPLOY_MODE=files (a target without Docker; project_target.files_only): steps 1 and 3, the manifests, the history and
rollback as above; nothing that needs a container or the database: no backup (refused), no environment files, no
migrations, schema report or script migrations. The after-rsync and after-deploy scripts (and an earlier setup's
config/deploy/after-rsync-files.sh) run on the target itself (sh -e in the code tree, over ssh).
attempt=ID (make pipeline-deploy's DEPLOY_ATTEMPT) records the attempt in the history entry and, for a deploy (not a
rollback), each stage as an event of its attempt file (project_attempts): backup, code, hook, migrations,
script-migrations, after-deploy.
The history is written under the environment's lock (project_attempts.environment_lock), and right after the copy:
until the deploy completes, its entry says `"failed": "incomplete"`, then the stage that failed (`after-rsync`,
`migrations`, `script-migrations/<file>`, `after-deploy/common/010-x.sh`, ...), so the history always names the code the target holds.
"""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import stat
import subprocess
import sys
import time

from project_prestashop import is_prestashop
from project_target import NO_DATABASE, deploy_target, files_only
import project_scripts

# PrestaShop paths written by the shop itself; a PrestaShop deploy never overwrites or deletes them.
# Module and theme-module translations and the mail subjects (mails/<iso>/lang.php) are content the back office
# writes on the server, and so are translation exports. Paths the shop repository tracks (the mail templates in
# mails/, config/xml/) are code like any other file.
PRESTASHOP_WRITABLE = ('/var/', '/img/', '/upload/', '/download/', '/cache/', '/config/themes/',
                       '/app/config/parameters.php', '/config/settings.inc.php',
                       '/app/Resources/translations/', '/themes/*/cache/', '/themes/*/assets/cache/', '/modules/*/cache/',
                       '/modules/*/var/', '/modules/*/translations/', '/themes/*/modules/*/translations/',
                       '/mails/*/lang.php', '/themes/*/mails/*/lang.php',
                       '/translations/*-*/', '/translations/export/', '/.htaccess', '/robots.txt', '/sitemap*.xml')
# The PrestaShop content files backups always copy: the translations the back office and translation modules write on
# the server, which the shop repository does not hold; BACKUP_FILE_PATHS adds a project's own.
PRESTASHOP_BACKUP_FILES = ('/modules/*/translations/', '/themes/*/modules/*/translations/', '/mails/*/lang.php',
                           '/themes/*/mails/*/lang.php', '/translations/*-*/')
TOOL_PATHS = ('/.setup-tools/', '/.git/', '/.claude/', '/.idea/')
PROTECTED_PATH = re.compile(r'/?[A-Za-z0-9._*-]+(/[A-Za-z0-9._*-]+)*/?')
AFTER_RSYNC_HOOK = 'config/deploy/after-rsync.sh'
# DEPLOY_MODE=files: the project's hook on the target itself (no php-fpm container there), in the code tree.
AFTER_RSYNC_FILES_HOOK = 'config/deploy/after-rsync-files.sh'
KEEP_RELEASES = 3
# RELEASE_BUILD_NETWORK: the release build's Docker network. host (the default, as before) gives the project's build
# steps the build machine's network; bridge keeps them off it with outside access (Composer, npm), none with no network
# at all (when vendor/ and the assets need no download).
RELEASE_BUILD_NETWORKS = ('host', 'bridge', 'none')


def code_tree_patterns(project, setting):
    """A setting's code tree paths (DEPLOY_PROTECTED_PATHS, BACKUP_FILE_PATHS) as rsync patterns anchored at the code
    root: a directory ends with /, * matches within one name, nothing leads out of the tree."""
    patterns = []
    for entry in (project.settings.get(setting) or '').split():
        parts = entry.strip('/').split('/')
        if not PROTECTED_PATH.fullmatch(entry) or any(part in ('.', '..') for part in parts) or not parts[0].strip('*'):
            raise ValueError(f'{setting} entry is not a plain path inside the code tree: {entry!r} '
                             '(e.g. var/data/ for a directory, config/local.php for a file)')
        patterns.append('/' + entry.lstrip('/'))
    return patterns


def protected_paths(project):
    """Paths of the code tree a deploy never overwrites or deletes: the profile's, the tools', the project's."""
    return [*(PRESTASHOP_WRITABLE if is_prestashop(project) else ()), *TOOL_PATHS,
            *code_tree_patterns(project, 'DEPLOY_PROTECTED_PATHS')]


def backup_file_patterns(project):
    """The code tree paths files backups copy: the profile's, then BACKUP_FILE_PATHS (rsync patterns, as code_tree_patterns)."""
    patterns = [*(PRESTASHOP_BACKUP_FILES if is_prestashop(project) else ()), *code_tree_patterns(project, 'BACKUP_FILE_PATHS')]
    return list(dict.fromkeys(patterns))


def deploy_directory(project):
    from project_release import release_directory
    return release_directory(project)


def history(project):
    path = deploy_directory(project) / 'deployments.json'
    return json.loads(path.read_text()) if path.is_file() else []


def rollback_entry(entries):
    """The release rollback=1 returns to: the latest other completed deploy before the last one."""
    completed = [entry for entry in entries[:-1] if not entry.get('failed') and entry['commit'] != entries[-1]['commit']]
    return completed[-1] if completed else None


def record(project, entry):
    write_history(project, history(project) + [entry])


def shop_checkout(project):
    """The shop's git checkout: the code directory itself, or the local one beside a server env."""
    return project.web_directory if (project.web_directory / '.git').exists() else project.root / 'app/public'


def shop_commit(project, ref):
    shop = shop_checkout(project)
    result = subprocess.run(['git', '-C', str(shop), 'rev-parse', '--verify', '--end-of-options', ref + '^{commit}'],
                            capture_output=True, text=True)
    if result.returncode:
        raise ValueError(f'The shop repository has no commit {ref!r}; deploy a tag or commit of {shop}')
    return shop, result.stdout.strip()


def php_image(project):
    image = project.model()['services']['php-fpm']['image']
    if subprocess.run(['docker', 'image', 'inspect', image], capture_output=True).returncode:
        raise ValueError(f'The release image {image} is missing; run make release ENV={project.environment} first')
    return image


def build_cache(project):
    """The folder a project's build step keeps between releases (npm's cache, the builds it stores)."""
    return Path(project.directory) / '.generated/build-cache'


def release_build_network(project):
    """RELEASE_BUILD_NETWORK, checked: host unless the project chooses bridge or none; with release isolation bridge
    unless the project chooses none (host is refused: release_sandbox.check)."""
    from release_sandbox import isolation
    network = project.settings.get('RELEASE_BUILD_NETWORK') or ('bridge' if isolation(project) else 'host')
    if network not in RELEASE_BUILD_NETWORKS:
        raise ValueError(f"RELEASE_BUILD_NETWORK must be host, bridge or none, not {network!r}")
    return network


def in_release_image(project, release, command, cache=None):
    """Run a command in the release PHP image on the release copy, as this machine's user: the copy is this machine's
    (the target's files belong to the account the deploy writes them as). cache: a folder mounted as
    /setup-build-cache (SETUP_BUILD_CACHE), npm's cache in it. The project's code runs here (Composer scripts,
    config/deploy/build.sh): RELEASE_BUILD_NETWORK decides whether it has the build machine's network."""
    from release_sandbox import isolation, pinned
    network = release_build_network(project)
    image = php_image(project)
    isolated = isolation(project)
    if isolated:
        # The mounts are the directories setup checked (no link below the project directory), and the container
        # refuses to run the build unless it got exactly those inodes mounted (swapped meanwhile: exit 70).
        release, expect_release = pinned(project.directory, Path(os.path.abspath(release)).relative_to(
            os.path.abspath(project.directory)))
        checks = [('/var/www/html', expect_release)]
    mounts = ['-v', f'{release}:/var/www/html']
    # The user has no home directory in the image: npm/Composer caches go to /tmp, or to the kept cache folder.
    npm = '/tmp/setup-npm-cache'
    if cache:
        Path(cache).mkdir(mode=0o700, parents=True, exist_ok=True)
        if isolated:
            cache, expect_cache = pinned(project.directory, Path(os.path.abspath(cache)).relative_to(
                os.path.abspath(project.directory)))
            checks.append(('/setup-build-cache', expect_cache))
        mounts += ['-v', f'{cache}:/setup-build-cache', '-e', 'SETUP_BUILD_CACHE=/setup-build-cache']
        npm = '/setup-build-cache/npm'
    if isolated:
        guard = ''.join(f'[ "$(stat -c %d:%i {path})" = "{inode}" ] || {{ echo "setup: {path} is not the directory '
                        f'setup checked" >&2; exit 70; }}; ' for path, inode in checks)
        command = guard + command
    subprocess.run(['docker', 'run', '--rm', '--network', network, '--user', f'{os.getuid()}:{os.getgid()}',
                    '-e', 'HOME=/tmp', '-e', f'NPM_CONFIG_CACHE={npm}', '-e', 'COMPOSER_HOME=/tmp/composer', *mounts,
                    '-w', '/var/www/html', '--entrypoint', 'sh', image, '-c', command], check=True)


def write_release_file(release, name, data):
    """Create or replace one file directly in the release copy. The project's build steps (Composer scripts and
    plugins, config/deploy/build.sh) run in it and may leave a link, a special file or a hard link of that name:
    the data goes into a new file created exclusively (O_EXCL|O_NOFOLLOW) relative to the release, opened without
    following links, and is renamed over the entry, which replaces whatever was there without ever opening it."""
    import secrets
    if '/' in name or name in ('', '.', '..'):
        raise ValueError(f'Not a file name of the release copy: {name!r}')
    directory = os.open(release, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    temporary = f'.setup-write-{secrets.token_hex(8)}'
    try:
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o644,
                     dir_fd=directory)
        try:
            with os.fdopen(fd, 'wb') as handle:
                handle.write(data)
            os.rename(temporary, name, src_dir_fd=directory, dst_dir_fd=directory)
        except OSError:
            try:
                os.unlink(temporary, dir_fd=directory)
            except FileNotFoundError:
                pass
            raise ValueError(f'The release build left a directory or something setup cannot replace at {name} in '
                             f'{release}; nothing was written there') from None
    finally:
        os.close(directory)


def release_built(release):
    """Whether the release copy is complete: its .setup-release is a plain file (a planted link is not)."""
    try:
        return stat.S_ISREG(os.stat(release / '.setup-release', follow_symlinks=False).st_mode)
    except OSError:
        return False


def build_code(project, ref):
    """The release directory for one shop commit, built once and reused (rollback, redeploy): the build scripts get
    DEPLOY_ENV and DEPLOY_COMMIT only, what they build must follow the code alone."""
    shop, commit = shop_commit(project, ref)
    release = deploy_directory(project) / 'code' / commit[:12]
    if release_built(release):
        print(f'Release {commit[:12]} already built: {release}')
        return release, commit
    if os.path.lexists(release):
        remove_tree(release.parent, release.name)
    release.mkdir(parents=True)
    # With release isolation the export, setup's writes into the copy and its manifest happen in the sandbox.
    from release_sandbox import Sandbox, isolation
    sandbox = Sandbox(project, release) if isolation(project) else None
    write = sandbox.write if sandbox else lambda name, data: write_release_file(release, name, data)
    print(f'==> exporting {ref} ({commit[:12]}) from {shop}', flush=True)
    archive = subprocess.Popen(['git', '-C', str(shop), 'archive', '--format=tar', commit], stdout=subprocess.PIPE)
    if sandbox:
        sandbox.extract(archive.stdout)
    else:
        subprocess.run(['tar', '-x', '-C', str(release)], stdin=archive.stdout, check=True)
    archive.stdout.close()
    if archive.wait():
        raise ValueError(f'git archive of {commit[:12]} failed')
    composer = project.directory / 'config/composer'
    if (composer / 'composer.json').is_file():
        for name in ('composer.json', 'composer.lock'):
            if (composer / name).is_file():
                write(name, (composer / name).read_bytes())
    if (release / 'composer.json').is_file():
        print('==> composer install --no-dev', flush=True)
        in_release_image(project, release, 'composer install --no-dev --optimize-autoloader --no-interaction --no-progress')
    from project_application import plan_application
    plan = plan_application(project)  # None: the profile copies nothing into the code
    for command in plan[0] if plan else []:
        in_release_image(project, release, command)
    values = project_scripts.environment_values(project.environment, commit)
    for script in project_scripts.phase_scripts(project.directory, 'build', project.environment):
        print(f'==> {script.name}', flush=True)
        try:
            _run_hook(project, release, script.path, write, None if script.legacy else values, legacy=script.legacy)
        except subprocess.CalledProcessError as error:
            raise ValueError(f'{script.name} failed (exit {error.returncode}); nothing was copied to the target') from None
    write_manifest(project, release, commit, sandbox.manifest() if sandbox else None)
    write('.setup-release', (json.dumps({'ref': ref, 'commit': commit}) + '\n').encode())
    prune_releases(project, keep=release)
    return release, commit


def manifest_path(project, commit):
    """A release's file list as JSON: a file name may hold any character but /, newlines included."""
    return deploy_directory(project) / 'manifests' / f'{commit[:12]}.json'


def read_manifest(project, commit):
    """The release's file names (JSON), or None. A release an older setup built has only a newline list
    (manifests/<sha12>.txt), in which a file name with a newline reads as other names: it is never trusted. The list is
    made again from the release copy when it is still kept, else there is none (and nothing is removed against it)."""
    path = manifest_path(project, commit)
    if path.is_file():
        return json.loads(path.read_text())
    release = deploy_directory(project) / 'code' / commit[:12]
    if path.with_suffix('.txt').is_file() and release_built(release):
        return write_manifest(project, release, commit)
    return None


def write_manifest(project, release, commit, files=None):
    """Every file the release ships; the next deploy removes what it drops from this list only. Links (to files or
    directories) are entries and never followed. files: the list the release sandbox made (checked), else walked here."""
    if files is None:
        files = []
        for directory, folders, names in os.walk(release):
            base = Path(directory)
            for name in names + [folder for folder in folders if (base / folder).is_symlink()]:
                if not name.startswith('.setup-'):
                    files.append((base / name).relative_to(release).as_posix())
    files = sorted(files)
    target = manifest_path(project, commit)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(files) + '\n')
    return files


def safe_names(names):
    """The code tree names a removal may touch: relative, no ., .. or empty part, no control character."""
    def safe(name):
        parts = name.split('/')
        return bool(name) and not name.startswith('/') and not any(part in ('', '.', '..') for part in parts) and \
            not any(ord(character) < 32 or ord(character) == 127 for character in name)
    return [name for name in names if safe(name)]


def is_protected(patterns, name):
    """Whether a code tree path (relative) is one of the protected paths or inside one."""
    from fnmatch import fnmatch
    return any(fnmatch('/' + name, pattern.rstrip('/')) or fnmatch('/' + name, pattern + '*') for pattern in patterns)


def removal_sources(entries):
    """(the commits whose files the target may still hold, the names left pending): the newest deploys back to the
    first whose removals were done. A deploy whose removals failed or were cut short is `"removals": "pending"`, and
    `pending_removals` names what a done removal step had to leave, so the next deploy tries them again."""
    commits, pending = [], []
    for entry in reversed(entries):
        commits.append(entry['commit'])
        pending += entry.get('pending_removals') or []
        if entry.get('removals') != 'pending':
            break
    return commits, pending


def removed_files(project, entries, current):
    """Files the deploys still on the target shipped (removal_sources) that the new release does not, and the names
    left pending; never protected paths."""
    commits, pending = removal_sources(entries)
    before = set(pending)
    known = False
    for commit in commits:
        names = read_manifest(project, commit)
        if names is None:
            if manifest_path(project, commit).with_suffix('.txt').is_file():
                print(f'Warning: the release {commit[:12]} has only an older newline file list and is no longer kept: '
                      'this deploy removes nothing it shipped (those files may stay on the target).')
            continue
        known = True
        before.update(names)
    if not known and not pending:
        return []
    after = set(read_manifest(project, current) or [])
    patterns = protected_paths(project)
    names = sorted(name for name in set(before) - after - {''} if not is_protected(patterns, name))
    allowed = safe_names(names)
    refused = [name for name in names if name not in allowed]
    if refused:
        shown = ', '.join(repr(name) for name in refused[:5]) + (f' (+{len(refused) - 5} more)' if len(refused) > 5 else '')
        print(f'Warning: not removing {len(refused)} files whose names leave the code tree or hold control characters: '
              f'{shown}')
    return allowed


def protected_release_files(project, release):
    """(directory, overwrite) of the release copy's PrestaShop release files inside protected paths, which the code rsync
    leaves out: a PS_RELEASE_PATHS entry there (img/admin) is the release's and follows it, a protected directory gets
    only the files the target lacks (cache/.htaccess, the index.php guards), never one the target has."""
    if not is_prestashop(project) or project.settings.get('PS_RELEASE') != 'on':
        return []
    from project_application import seeded_directories
    patterns = protected_paths(project)
    seeded = [(directory, False) for directory in seeded_directories() if release_directory_present(release, directory)]
    paths = (project.settings.get('PS_RELEASE_PATHS') or '').split()
    followed = [(path, True) for path in paths
                if path != 'admin' and is_protected(patterns, path) and release_directory_present(release, path)]
    return seeded + followed


def release_directory_present(release, directory):
    """Whether the release copy has this directory, resolved (os.path.realpath): a link inside the release
    (cache -> var/cache) is followed; one leading out of it is refused, because rsync (a source ending in /) would copy
    that directory of this machine to the target. The release is setup's own copy and nothing changes it meanwhile."""
    root = os.path.realpath(release)
    path = os.path.realpath(os.path.join(release, directory.strip('/')))
    if path != root and not path.startswith(root + os.sep):
        raise ValueError(f'The release build left a link at {directory} leading out of the release in {release}; '
                         'nothing is copied to the target')
    if not os.path.lexists(path):
        return False
    if not os.path.isdir(path):
        raise ValueError(f'The release build left a file at {directory} in {release}, where a directory belongs')
    return True


def push_protected_release_files(project, release, target, path):
    """Send the release files the code rsync leaves out of the protected paths; parents first, the target keeps the rest."""
    for directory, overwrite in protected_release_files(project, release):
        print(f'==> release files in {directory}/ ' + ('(the release\'s own)' if overwrite else '(only those the target lacks)'),
              flush=True)
        target.push(f'{release}/{directory}/', f'{path}/{directory}/', '-a', '--human-readable',
                    *(['--checksum'] if overwrite else ['--ignore-existing']))


def _run_hook(project, release, hook, write=None, values=None, legacy=True):
    """A project build script (assets, translations) inside the release image, on the release copy: sh -e (an earlier
    setup's build.sh: plain sh, as it ran), with values exported."""
    script = release / '.setup-build.sh'
    (write or (lambda name, data: write_release_file(release, name, data)))(script.name, hook.read_bytes())
    exports = ''.join(f'{key}={shlex.quote(value)} ' for key, value in (values or {}).items())
    try:
        in_release_image(project, release, f'{exports}sh {"" if legacy else "-e "}/var/www/html/.setup-build.sh',
                         cache=build_cache(project))
    finally:
        # Relative to a held descriptor of the release copy (setup's own directory, never through a link).
        directory = os.open(release, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            os.unlink(script.name, dir_fd=directory)
        except FileNotFoundError:
            pass
        finally:
            os.close(directory)


def remove_tree(parent, name):
    """parent/name removed relative to a held descriptor of parent (setup's own directory, opened without following a
    link): neither parent nor anything in name is followed elsewhere."""
    directory = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        if shutil.rmtree.avoids_symlink_attacks and sys.version_info >= (3, 11):
            shutil.rmtree(name, dir_fd=directory)
        else:
            shutil.rmtree(Path(parent) / name)
    finally:
        os.close(directory)


def prune_releases(project, keep):
    code = deploy_directory(project) / 'code'
    directory = os.open(code, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        names = [entry.name for entry in os.scandir(directory) if entry.is_dir(follow_symlinks=False)]
        mtimes = {name: os.stat(name, dir_fd=directory, follow_symlinks=False).st_mtime for name in names}
    finally:
        os.close(directory)
    releases = [code / name for name in sorted(names, key=mtimes.get, reverse=True)]
    # Failed deploys must not crowd out what a rollback needs: the newest completed releases (the rollback target among
    # them) and the code the target holds now stay, whatever failed since.
    entries = history(project)
    used = {keep.name}
    distinct = []  # the newest completed releases, each once: redeploys of one release count once
    for entry in reversed(entries):
        if not entry.get('failed') and entry['commit'][:12] not in distinct:
            distinct.append(entry['commit'][:12])
        if len(distinct) == KEEP_RELEASES:
            break
    used.update(distinct)
    if entries:
        used.add(entries[-1]['commit'][:12])
    for path in releases[KEEP_RELEASES:]:
        if path.name not in used:
            remove_tree(code, path.name)


def code_path(project, deploy_path):
    """The shop code's directory on the Deploy target: a files target's DEPLOY_PATH itself (its code root: nothing else
    of setup's is put there); a Docker target's project root holds it where this build root does (app/<env>/public)."""
    if files_only(project.settings):
        return deploy_path
    return f'{deploy_path}/{project.web_directory.relative_to(project.root).as_posix()}'


def code_rsync_options(protected):
    """protected: rsync patterns anchored at the code root (protected_paths plus target-only modules)."""
    excludes = [*protected, '/.setup-release']
    # --checksum: archive mtimes are commit times, so size + mtime cannot tell two releases apart.
    # No --delete: the target holds files the code does not track (module vendors, built assets).
    return ['-a', '--checksum', '--human-readable', '--stats', *(f'--exclude={pattern}' for pattern in excludes)]


def after_rsync(project):
    """An earlier setup's single hook in the PHP container on the target, once the new code is there (e.g. Doctrine
    migrations); project_scripts' after-rsync/ scripts run after it (run_scripts)."""
    hook = project.directory / AFTER_RSYNC_HOOK
    if not hook.is_file():
        return False
    print(f'==> {AFTER_RSYNC_HOOK} in php-fpm', flush=True)
    try:
        # The script is committed project code, not a secret; sh -e stops at its first failing command.
        project.run(['exec', '-T', 'php-fpm', 'sh', '-e', '-c', hook.read_text()])
    except subprocess.CalledProcessError as error:
        raise ValueError(f'{AFTER_RSYNC_HOOK} failed (exit {error.returncode}); the deploy stopped: the new code is on '
                         'the target (recorded as failed), but migrations and the after-deploy scripts did not run. '
                         'Fix it and deploy again, or deploy rollback=1') from None
    return True


def script_values(project, entries, commit, rollback=False, variables=None):
    """(DEPLOY_* and project values, the changed code paths or None) of the deploy, read once for every script after
    the copy (project_scripts.script_environment says what each name holds)."""
    previous = entries[-1] if entries else None
    changed = changed_code(project, previous['commit'], commit) if previous else None
    values = project_scripts.script_environment(
        project.environment, commit, previous, rollback,
        project.settings.get('PS_VERSION') if is_prestashop(project) else None, variables)
    return values, changed


def run_scripts(project, scripts, values, changed, stage, after, target=None, path=None):
    """Deploy scripts in order, each with sh -e from the code root: in the php-fpm container, or (target, path:
    DEPLOY_MODE=files) on the target itself. stage[0] names the running script, which a failure is recorded with;
    after says what did not run then. An earlier setup's after-rsync.sh / after-rsync-files.sh runs as it always ran."""
    for script in scripts:
        if script.legacy and target is None:
            stage[0] = 'after-rsync'
            after_rsync(project)
            continue
        stage[0] = 'after-rsync' if script.legacy else script.label
        name = AFTER_RSYNC_FILES_HOOK if script.legacy else script.label
        where = f'on {target.label or "this machine "}{path}' if target is not None else 'in php-fpm'
        print(f'==> {name} {where}', flush=True)
        try:
            if script.legacy:
                target.script(path, script.text())
            elif target is not None:
                target.script(path, project_scripts.wrapper(script, values, changed))
            else:
                project.run(['exec', '-T', 'php-fpm', 'sh', '-s'],
                            input=project_scripts.wrapper(script, values, changed).encode())
        except subprocess.CalledProcessError as error:
            raise ValueError(f'{name} failed (exit {error.returncode}); the deploy stopped: the new code is on the target '
                             f'(recorded as failed), but {after} did not run. Fix it and deploy again, or deploy '
                             'rollback=1') from None
    return bool(scripts)


def changed_code(project, previous, commit):
    """{code tree path: A, D or M} of what the shop commits between two deployed ones change (a rename is a D and an
    A); None when Git cannot compare them."""
    result = subprocess.run(['git', '-C', str(shop_checkout(project)), 'diff', '--name-status', '--no-renames',
                             '--relative', '-z', previous, commit], capture_output=True)
    if result.returncode:
        return None
    fields = result.stdout.decode(errors='replace').split('\0')
    return {fields[index + 1]: fields[index][0] for index in range(0, len(fields) - 1, 2) if fields[index]}


def clear_cache(project):
    """The application cache cleared in php-fpm (make translations-migrate on a server). A deploy never clears it: that
    is the project's after-deploy script."""
    if is_prestashop(project):
        project.run(['exec', '-T', 'php-fpm', 'php', '/opt/setup/runtime/prestashop-command.php', 'cache-clear'])
        return
    command = shlex.split(project.settings.get('CACHE_CLEAR_COMMAND') or '')
    if not command:
        print('No CACHE_CLEAR_COMMAND for this profile; no application cache was cleared.')
        return
    project.run(['exec', '-T', 'php-fpm', *command])


def reload_php(project):
    """USR2 to the php-fpm master (PID 1): new workers with an empty OPcache, so new code is served (make
    translations-migrate on a server). A deploy never reloads: that is the project's after-deploy script.
    Workers finish their requests within process_control_timeout (set in the CORE image)."""
    # kill is the shell builtin: the PHP images have no procps.
    project.run(['exec', '-T', 'php-fpm', 'sh', '-c', 'kill -USR2 1'])
    print('php-fpm reloaded (OPcache emptied).')


# Run in the cron container by make cron-reload: what the cron UI does after an edit. Rebuild the wrapped crontab
# with compose.php's cronCompose() (not compose.php as a script: its start-up step would record the jobs running
# now as interrupted), check it with supercronic -test, swap it in and SIGUSR2 to supercronic. A command, not a
# runtime file: stage/prod images carry the setup runtime they were built with.
CRON_RELOAD = r'''
target=${CRON_CRONTAB:-/tmp/crontab}
next=$target.next
jobs=$(CRON_CRONTAB=$next php -r 'require getenv("CRON_COMPOSE") ?: "/opt/setup/runtime/cron/compose.php"; echo count(cronCompose(cronFiles()));')
if ! problems=$(supercronic -test "$next" 2>&1); then
    rm -f "$next"
    echo "Cron: the crontab was refused; the previous schedule stays running: $problems" >&2
    exit 1
fi
mv "$next" "$target"
pid_file=${CRON_PID_FILE:-/tmp/supercronic.pid}
if [ -s "$pid_file" ] && kill -USR2 "$(cat "$pid_file")" 2>/dev/null; then
    echo "Cron: crontab reloaded ($jobs jobs)"
else
    echo "Cron: crontab rebuilt ($jobs jobs); the schedule is off (CRON_SCHEDULE=off), nothing to reload"
fi
'''


def reload_cron(project):
    """make cron-reload: the running cron container takes the crontab in config/cron/ now. supercronic reads it only
    at its start, and compose does not recreate a container whose mounted file alone changed. Running jobs go on.
    A crontab supercronic refuses is not applied: the schedule running now stays, and the command fails."""
    if files_only(project.settings):
        print(f'ENV={project.environment} is a files deploy target (DEPLOY_MODE=files): no cron container runs there, '
              'nothing to reload.')
        return
    if project.process_env.get('SETUP_ENABLE_CRON') != '1':
        print('No cron service in SERVICES: nothing to reload.')
        return
    try:
        project.run(['exec', '-T', 'cron', 'sh', '-e', '-c', CRON_RELOAD])
    except subprocess.CalledProcessError as error:
        raise ValueError(f'cron did not take the crontab (exit {error.returncode}); the previous schedule stays running. '
                         f'Fix config/cron and run make cron-reload ENV={project.environment} again') from None


def database_ready(project):
    """Waits once per deploy until the target's database answers over TCP (DatabaseClient.wait_ready): make
    deploy-images may have just restarted it, and its healthcheck can pass before it listens on TCP. Called right
    before setup's first own use of the database; a deploy that uses none never asks."""
    waited = []

    def ready():
        if not waited:
            project.database.wait_ready()
            waited.append(True)
    return ready


def deploy_code(project, ref=None, backup=False, rollback=False, attempt=None, to=None, variables=None):
    """make deploy, under the environment's lock: make deploy-health and pipeline runs write the same history.
    to: with rollback, the commit of the completed deploy to return to; variables: the project variables the scripts
    after the copy get ({name: value}, or make deploy's vars= text: NAME=value, or a bare NAME from the environment)."""
    from project_attempts import environment_lock
    if not isinstance(variables, dict):
        variables = project_scripts.parse_variables(variables, os.environ)
    for name, value in variables.items():
        project_scripts.check_variable(name, value)
    with environment_lock(project.directory, project.environment):
        return locked_deploy(project, ref, backup, rollback, attempt, to, variables)


def deployed_entry(entries, commit):
    """The latest completed deploy of commit (a full commit, or an unambiguous prefix of 7+ characters); ValueError
    naming the recent completed deploys otherwise, or when it is the code live now."""
    completed = [entry for entry in entries if not entry.get('failed')]
    wanted = (commit or '').strip().lower()
    matches = [entry for entry in completed if len(wanted) >= 7 and entry['commit'].startswith(wanted)]
    if len({entry['commit'] for entry in matches}) > 1:
        raise ValueError(f'{commit} names more than one deployed commit; give the full commit')
    if not matches:
        recent = list(dict.fromkeys(f"{entry['commit'][:12]} ({entry['ref']}, {entry['at'][:10]})"
                                    for entry in reversed(completed)))[:5]
        raise ValueError(f'No completed deploy of {commit} to roll back to; recent ones: {", ".join(recent) or "none"}')
    if entries and not entries[-1].get('failed') and entries[-1]['commit'] == matches[-1]['commit']:
        raise ValueError(f'{matches[-1]["commit"][:12]} is the code live now: nothing to roll back')
    return matches[-1]


def migrations_after(entries, commit, key='migrations'):
    """The setup migrations (key script_migrations: the script migrations) the deploys after the latest completed
    deploy of commit applied, in the order they were applied (make db-rollback / script-rollback deployed=COMMIT undo
    them, newest first)."""
    index = max(position for position, entry in enumerate(entries)
                if entry['commit'] == commit and not entry.get('failed'))
    names = []
    for entry in entries[index + 1:]:
        names += [name for name in entry.get(key) or [] if name not in names]
    return names


def replace_last(project, entry):
    """The history's last entry (this deploy's provisional one) becomes entry."""
    entries = history(project)
    write_history(project, entries[:-1] + [entry])


def write_history(project, entries):
    from project_attempts import write_json
    write_json(deploy_directory(project) / 'deployments.json', entries)


def locked_deploy(project, ref, backup, rollback, attempt, to=None, variables=None):
    from project_attempts import Attempt, check_attempt
    from project_release import check_project_root, release_model, release_settings
    if to and not rollback:
        raise ValueError('to=COMMIT goes with rollback=1 (deploy a commit with ref=)')
    # Every deploy script directory and the script migrations, before anything changes.
    project_scripts.check_all(project.directory)
    import script_migrations
    script_migrations.check(project.directory)
    variables = dict(variables or {})
    if attempt:
        check_attempt(attempt, 'attempt')
    # A rollback's stages are one event, rollback, which make pipeline-deploy writes.
    events = Attempt(project.directory, project.environment, None if rollback else attempt)
    context, deploy_path = release_settings(project)
    files = files_only(project.settings)
    if files and backup:
        raise ValueError(f'{NO_DATABASE}: ENV={project.environment} is a files deploy target (DEPLOY_MODE=files), '
                         'so make deploy backup=1 has nothing to back up; nothing was changed')
    from release_sandbox import Sandbox, check as check_isolation, isolation
    isolated = isolation(project)
    if isolated:
        check_isolation(project)  # before anything changes: a target on this machine, no host network for the build
    # The hooks, upgrades and migrations run in the containers of this name: they must be this project's.
    # A files target runs no container: no model to check (release isolation, which needs one, refuses it).
    model = None if files else release_model(project, deploy_path)
    if not files:
        check_project_root(project, context, model, deploy_path)
    if isolated:
        # The threat model's precondition, before anything is built or copied: no directory above the release or the
        # code tree that the application or another account could change, none mounted into a container.
        from release_sandbox import check_trusted, trusted_paths
        check_trusted(trusted_paths(project, deploy_path, code_path(project, deploy_path)), model)
    entries = history(project)
    if rollback:
        # The latest other release whose deploy completed; a failed one is never a rollback target.
        previous = deployed_entry(entries, to) if to else rollback_entry(entries)
        if not previous:
            raise ValueError('No previous deployment to roll back to')
        release = deploy_directory(project) / 'code' / previous['commit'][:12]
        if not release_built(release):
            if not to:
                raise ValueError(f'The previous release {previous["commit"][:12]} is no longer on this machine; deploy ref={previous["ref"]}')
            release, _ = build_code(project, previous['commit'])
        ref, commit = previous['ref'], previous['commit']
        print(f'==> rolling back to {ref} ({commit[:12]}); restore the database from the pre-deploy backup if needed')
        applied = migrations_after(entries, commit) if to else entries[-1].get('migrations') or []
        if to and applied:
            print(f'    The deploys after it applied {len(applied)} setup migrations ({", ".join(applied)}); unless '
                  f'make db-rollback ENV={project.environment} deployed={commit[:12]} ran first (make pipeline-rollback '
                  'does), the database keeps them.')
        elif applied:
            print(f'    The release rolled back applied {len(applied)} migrations ({", ".join(applied)}); the database keeps them.\n'
                  f'    Undo them with: make db-rollback ENV={project.environment} steps={len(applied)} '
                  '(dry=1 shows the SQL first)')
        ran = migrations_after(entries, commit, 'script_migrations') if to else \
            entries[-1].get('script_migrations') or []
        if ran:
            print(f'    The deploys after it ran {len(ran)} script migrations ({", ".join(ran)}); unless make script-rollback '
                  f'ENV={project.environment} deployed={commit[:12]} ran first (make pipeline-rollback does), they stay.')
    else:
        if not ref:
            raise ValueError('Name the shop release to deploy: make deploy ENV=... ref=TAG')
        release, commit = build_code(project, ref)
    path = code_path(project, deploy_path)
    relative_code = path[len(f'{deploy_path}/'):] if path != deploy_path else ''
    # Release isolation: the copy, the protected directories, the module listing and the removals in the sandbox.
    target = Sandbox(project, release, (deploy_path, relative_code)) if isolated else deploy_target(project)
    if isolated:
        # Again, now that the release copy, the code tree and its parent exist: what setup created is checked too.
        from release_sandbox import check_trusted, trusted_paths
        check_trusted(trusted_paths(project, deploy_path, path), model)
    # The release's modules: read in the sandbox with isolation (no link followed on this machine).
    release_modules = target.release_directories('modules') if isolated else \
        {child.name for child in (release / 'modules').iterdir() if child.is_dir()} if (release / 'modules').is_dir() else set()
    prestashop = is_prestashop(project)
    excludes = protected_paths(project)
    # PrestaShop modules installed only on the target stay; for other profiles modules/ is plain code.
    protected = sorted(target.directories(path + '/modules') - release_modules) \
        if prestashop and release_modules else []
    backup_file = None
    ready = database_ready(project)
    if backup:
        ready()
        from database_backup import backup_database
        print('==> backing up the target database (table registry)', flush=True)
        backup_file = backup_database(project, registry=True)
        size = Path(backup_file).stat().st_size if Path(backup_file).is_file() else None
        events.event('backup', 'ok', file=Path(backup_file).name, bytes=size)
    entry = {'ref': ref, 'commit': commit, 'at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
             'rollback': rollback, 'backup': str(backup_file) if backup_file else None}
    if prestashop:
        entry['ps_version'] = project.settings.get('PS_VERSION')
    if variables:
        entry['variables'] = variables
        print(f'==> project variables for the scripts: {" ".join(f"{name}={value}" for name, value in variables.items())}',
              flush=True)
    if attempt:
        entry['attempt'] = attempt
    # A rollback to=COMMIT after make script-rollback / db-rollback deployed=COMMIT: what the later deploys applied.
    undone = migrations_after(entries, commit) if rollback and to else []
    undone_scripts = migrations_after(entries, commit, 'script_migrations') if rollback and to else []
    # The protected directories the release sends after its code: a link leading out of the release is refused now,
    # before anything is copied.
    protected_release_files(project, release)
    if files:
        # No make deploy-images prepares the directories there: the first deploy creates the code tree's parents.
        target.mkdir([path])
    options = code_rsync_options(excludes + [f'/modules/{name}/' for name in protected])
    if files and not entries:
        first_files_deploy_report(target, release, path, options)
    print(f'==> rsync {release} -> {target.label}{path}', flush=True)
    target.push(f'{release}/', f'{path}/', *options)
    # The target holds this code now: recorded at once, as failed until the deploy completes (a killed deploy stays
    # "incomplete", a failed step leaves its name), so the next deploy removes files against it, a rollback never
    # returns to it, and the code counts as reached.
    pending = {'removals': 'pending'}  # until the removal step is done: the next deploy then retries it
    record(project, {**entry, 'failed': 'incomplete', **pending})
    stage = ['protected-files']  # the step running now: a failure is recorded with its name
    try:
        push_protected_release_files(project, release, target, path)
        stage[0] = 'manifest'
        if not manifest_path(project, commit).is_file():
            write_manifest(project, release, commit, target.manifest() if isolated else None)
        stage[0] = 'removals'
        removed = removed_files(project, entries, commit)
        # The target resolves each name and keeps what the new release ships or protects there (a link may lead a
        # stale name onto one of its files).
        left = target.remove(path, removed, keep=read_manifest(project, commit) or [], protected=excludes) or []
        if left:
            # Not removed is not done: kept in the history, the next deploy tries them again.
            entry['pending_removals'] = left
            print(f'Warning: {len(left)} files could not be removed from the target yet: {" ".join(left[:5])}; '
                  'the next deploy tries them again.')
        pending.clear()
        replace_last(project, {**entry, 'failed': 'incomplete'})
        if removed:
            print(f'Removed {len(removed)} files that the previous release shipped and this one does not.')
        elif not entries:
            print('First deploy: nothing removed on the target (files it already had stay).')
        for name in protected:
            print(f'Warning: module {name} exists only on the target and was left as is; '
                  f'make module-pull ENV={project.environment} name={name} brings it into the code.')
        events.event('code', 'ok', removed_files=len(removed))
        if files:
            stage[0] = 'after-rsync'
            return finish_files_deploy(project, entries, commit, ref, rollback, target, path, entry, events, stage,
                                       variables)
        stage[0] = 'environment'
        return finish_deploy(project, entries, commit, ref, rollback, deploy_path, entry, events, stage, ready,
                             variables, undone, undone_scripts)
    except Exception:
        if stage[0] != 'completed':
            replace_last(project, {**entry, 'failed': stage[0], **pending})
        raise


def first_files_deploy_report(target, release, path, options):
    """A files target's first deploy from here: its code root may hold a shop already (copied by hand, another tool).
    Before the copy, what it replaces is said (an existing file whose content differs from the release's); nothing is
    deleted on a first deploy (no --delete, removals only against an earlier release's manifest) and what the
    target has outside the release stays, protected paths included."""
    lines = target.changes(f'{release}/', f'{path}/', *options) if hasattr(target, 'changes') else None
    if lines is None:
        print('==> first deploy here: what it replaces could not be listed (rsync --dry-run failed); nothing is deleted')
        return
    replaced = [line.split(' ', 1)[1] for line in lines if line.startswith('>f') and not line.startswith('>f+++')
                and ' ' in line]
    added = sum(1 for line in lines if line.startswith('>f+++'))
    if not replaced:
        print(f'==> first deploy here: {added} files added; no existing file is replaced, nothing is deleted', flush=True)
        return
    print(f'==> first deploy here: {len(replaced)} existing files differ from the release and are replaced, {added} '
          'added; nothing is deleted (files the release does not have stay):', flush=True)
    for name in replaced[:50]:
        print(f'    {name}')
    if len(replaced) > 50:
        print(f'    … and {len(replaced) - 50} more')


def finish_deploy(project, entries, commit, ref, rollback, deploy_path, entry, events, stage, ready=lambda: None,
                  variables=None, undone=(), undone_scripts=()):
    """After the copy: environment files, the after-rsync scripts, migrations, translation migrations, the schema
    report, the script migrations, the after-deploy scripts, then the completed entry. stage[0] names the step running,
    which a failure is recorded with. undone: the migrations a rollback's make db-rollback undid (DEPLOY_MIGRATIONS);
    undone_scripts: the script migrations its make script-rollback undid (DEPLOY_SCRIPT_MIGRATIONS)."""
    # The environment files the containers mount follow the deployed commit too (DEPLOY_PATH elsewhere).
    from project_release import sync_environment
    sync_environment(project, deploy_path)
    stage[0] = 'after-rsync'
    values, changed = script_values(project, entries, commit, rollback, variables)
    started = time.monotonic()
    try:
        hooked = run_scripts(project, project_scripts.phase_scripts(project.directory, 'after-rsync', project.environment),
                             values, changed, stage, 'migrations and the after-deploy scripts')
    except ValueError:
        # The history tells which code the target holds: the next deploy removes files against it,
        # and rollback=1 returns to the release before it.
        events.event('hook', 'failed', seconds=round(time.monotonic() - started, 1))
        raise
    if hooked:
        events.event('hook', 'ok', seconds=round(time.monotonic() - started, 1))
    from database_migrations_guarded import migrate, migrations_directory, migrations_enabled
    import script_migrations
    if rollback:
        # Older code: nothing new to apply, and the environment checkout (a separate shop repository's stays at the
        # pipeline commit) still holds what make script-rollback / db-rollback deployed= just undid.
        print('==> a rollback applies no setup, translation or script migrations', flush=True)
    if not rollback and migrations_enabled(project) and migrations_directory(project).is_dir():
        ready()
        stage[0] = 'migrations'
        # Recorded with the deploy: rollback=1 names them for make db-rollback.
        entry['migrations'] = migrate(project)
        events.event('migrations', 'ok', applied=entry['migrations'])
    if is_prestashop(project) and not rollback:
        # The developers' translations: each translation migration once, recorded in setup_migrations.
        from project_translations import migrate_translations, migrations_directory as translation_migrations
        if translation_migrations(project).is_dir():
            ready()
            stage[0] = 'translations'
            entry['translations'] = migrate_translations(project)
    if project.settings.get('SCHEMA_DIRECTORY'):
        stage[0] = 'schema'
        from database_schema import schema_report
        schema_report(project)
    if not rollback and script_migrations.migration_files(project.directory):
        ready()
        stage[0] = 'script-migrations'
        started = time.monotonic()
        # Recorded with the deploy: a rollback to an earlier deploy names them for make script-rollback.
        entry['script_migrations'] = script_migrations.migrate(project, values, changed, stage=stage)
        events.event('script-migrations', 'ok', seconds=round(time.monotonic() - started, 1),
                     applied=entry['script_migrations'])
    values = {**values, **applied_values(entry, undone, undone_scripts)}
    after_deploy(project, values, changed, stage, events)
    replace_last(project, entry)
    stage[0] = 'completed'  # recorded: what follows only reports
    from project_release import publish_release_info
    publish_release_info(project, deploy_path)
    from project_policy import report_traffic_classes
    report_traffic_classes(project)
    print(f'Deployed {ref} ({commit[:12]}) to ENV={project.environment}.')
    return commit


def applied_values(entry, undone=(), undone_scripts=()):
    """DEPLOY_MIGRATIONS (what this deploy applied, or the rollback's make db-rollback undid), DEPLOY_TRANSLATIONS and
    DEPLOY_SCRIPT_MIGRATIONS (what this deploy ran, or the rollback's make script-rollback undid) for the after-deploy
    scripts."""
    return {'DEPLOY_MIGRATIONS': ' '.join(entry.get('migrations') or undone or ()),
            'DEPLOY_TRANSLATIONS': ' '.join(entry.get('translations') or ()),
            'DEPLOY_SCRIPT_MIGRATIONS': ' '.join(entry.get('script_migrations') or undone_scripts or ())}


def after_deploy(project, values, changed, stage, events, target=None, path=None):
    """The after-deploy scripts, an event of the attempt."""
    scripts = project_scripts.phase_scripts(project.directory, 'after-deploy', project.environment)
    if not scripts:
        return
    started = time.monotonic()
    try:
        run_scripts(project, scripts, values, changed, stage,
                    'the rest of the after-deploy scripts', target, path)
    except ValueError:
        events.event('after-deploy', 'failed', seconds=round(time.monotonic() - started, 1), script=stage[0])
        raise
    events.event('after-deploy', 'ok', seconds=round(time.monotonic() - started, 1),
                 scripts=[script.label for script in scripts])


def finish_files_deploy(project, entries, commit, ref, rollback, target, path, entry, events, stage, variables=None):
    """DEPLOY_MODE=files, after the copy: the after-rsync and after-deploy scripts on the target itself, then the
    completed entry. Nothing there runs in a container or reaches a database setup manages: those steps are left out,
    said once."""
    print('DEPLOY_MODE=files: no container or database on the target: environment files, setup migrations, '
          'translation migrations, the schema report and the script migrations are left out.', flush=True)
    values, changed = script_values(project, entries, commit, rollback, variables)
    started = time.monotonic()
    try:
        hooked = run_scripts(project, project_scripts.phase_scripts(project.directory, 'after-rsync', project.environment,
                                                                    files=True),
                             values, changed, stage, 'the after-deploy scripts', target, path)
    except ValueError:
        events.event('hook', 'failed', seconds=round(time.monotonic() - started, 1))
        raise
    if hooked:
        events.event('hook', 'ok', seconds=round(time.monotonic() - started, 1))
    after_deploy(project, {**values, **applied_values(entry)}, changed, stage, events, target, path)
    replace_last(project, entry)
    stage[0] = 'completed'
    print(f'Deployed {ref} ({commit[:12]}) to ENV={project.environment} (files only).')
    return commit


def module_pull(project, name):
    """Copy a module that exists only on the target into the local shop checkout."""
    from project_release import release_settings
    if not is_prestashop(project):
        raise ValueError('module-pull copies PrestaShop modules; it needs PROFILE=prestashop')
    if not re.fullmatch(r'[A-Za-z0-9_]+', name or ''):
        raise ValueError('Name the module: make module-pull ENV=... name=MODULE')
    _, deploy_path = release_settings(project)
    local = shop_checkout(project) / 'modules' / name
    if local.exists():
        raise ValueError(f'{local} already exists; the code copy wins')
    deploy_target(project).pull(f'{code_path(project, deploy_path)}/modules/{name}/', f'{local}/', '-a', '--exclude=/cache/',
                                '--exclude=/var/')
    print(f'Pulled module {name} into {local}; review and commit it to the shop repository.')
    return local
