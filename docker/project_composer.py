"""The project's own Composer packages (config/composer) in a test session's copy of the shop (TEST_SESSION=on).

Elsewhere make setup and make deploy run composer install on the shop itself, with a network. A session's copy is a
caller's code from a branch, which runs only in confined containers without a network. Its vendor/ is defined by the
environment repository's config/composer/composer.json and composer.lock (the trusted commit), never by the caller, and is
made in three one-off containers of ENV=test's PHP image, each with the session's confinement (project_build):

  1. fetch, on the bridge network: composer install --no-scripts --no-plugins of those two files alone, to fill
     .generated/test/composer-cache. No code of the caller, no credentials, no package code runs. Before it, a lock
     file with a package that is not a GitHub archive of an exact commit is refused.
  2. install, --network none, that cache read-only: into .generated/test/composer-stage, where the caller's code is not
     mounted either. No scripts; composer/installers is the only plugin (it puts modules and themes in their folders).
  3. merge, --network none, the stage read-only: a module or theme folder the copy lacks is added, one it has is left as
     it is; the autoloader is dumped for the copy's own code, and only then the result gets the name vendor/.

The shop's own composer.json and composer.lock, when it tracks them, must be the project's: a branch that changes its
packages is refused plainly instead of being tested with other ones.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess

import project_build

FILES = ('composer.json', 'composer.lock')
SOURCE = 'config/composer'
CACHE_MOUNT = '/setup-composer-cache'
STAGE_MOUNT = '/setup-composer'
PLUGIN = 'composer/installers'
# The folders packages may bring beside vendor/ (what composer/installers uses for PrestaShop).
SHARED = ('modules', 'themes')
PACKAGE = re.compile(r'[a-z0-9][a-z0-9_.-]*/[a-z0-9][a-z0-9_.-]*')
# Archives of one commit: their content cannot change under the lock file.
_NAME = r'[A-Za-z0-9_][A-Za-z0-9_.-]*'
ARCHIVE = re.compile(rf'https://(?:api\.github\.com/repos/{_NAME}/{_NAME}/(?:zipball|tarball)'
                     rf'|codeload\.github\.com/{_NAME}/{_NAME}/(?:legacy\.)?(?:zip|tar\.gz))/[0-9a-f]{{40}}')
# What of composer.json's config the session keeps; the rest (credentials, hosts, plugins, directories) is not its business.
CONFIG = ('platform', 'platform-check', 'classmap-authoritative', 'apcu-autoloader', 'prepend-autoloader',
          'autoloader-suffix')
INSTALL = 'composer install --no-dev --no-scripts --no-autoloader --prefer-dist --no-interaction --no-progress'
# vendor.setup-new becomes vendor/ last, so a failure leaves no half made one.
MERGE = f'''set -eu
cd /var/www/html
rm -rf vendor vendor.setup-new
trap 'rm -rf vendor.setup-new' EXIT
for folder in {' '.join(SHARED)}; do
  for package in {STAGE_MOUNT}/project/$folder/*; do
    [ -d "$package" ] || continue
    target=$folder/${{package##*/}}
    if [ -e "$target" ] || [ -L "$target" ]; then continue; fi
    mkdir -p "$folder"
    cp -R --preserve=mode,timestamps "$package" "$target"
    echo "Composer: $target added"
  done
done
cp -R --preserve=mode,timestamps,links {STAGE_MOUNT}/project/vendor vendor.setup-new
for file in {' '.join(FILES)}; do
  rm -f "$file"
  cp {STAGE_MOUNT}/trusted/$file "$file"
done
COMPOSER={STAGE_MOUNT}/project/composer.json COMPOSER_VENDOR_DIR=vendor.setup-new \\
  composer dump-autoload --no-dev --optimize --no-scripts --no-interaction
mv vendor.setup-new vendor
'''


def composer_files(project):
    """{name: bytes} of the project's config/composer (regular files only), both present."""
    files = {name: project_build.read_inside(project.directory, f'{SOURCE}/{name}', project_build.LOCK_LIMIT)
             for name in FILES}
    missing = [name for name, data in files.items() if data is None]
    if missing:
        raise ValueError(f'{SOURCE}/{" and ".join(missing)} missing: a test session installs only what a lock file pins')
    return files


def parsed(data, name):
    try:
        value = json.loads(data)
    except ValueError:
        value = None
    if not isinstance(value, dict):
        raise ValueError(f'{name} is not a JSON object')
    return value


def shop_problem(code, files):
    """Why the shop's own composer files are not the project's, or None (a shop without them is fine)."""
    for name, data in files.items():
        path = Path(code) / name
        if not os.path.lexists(path):
            continue
        own = (project_build.read_inside(code, name, project_build.LOCK_LIMIT)
               if stat.S_ISREG(os.lstat(path).st_mode) else None)
        if own is None:
            return f'the shop\'s {name} is not a regular file'
        if own == data:
            continue
        try:
            same = json.loads(own) == json.loads(data)
        except ValueError:
            same = False
        if not same:
            return f'the shop\'s {name} differs from {SOURCE}/{name}'
    return None


def lock_problem(lock):
    """Why composer install --no-dev of this lock file could fetch anything but a GitHub archive of a commit, or None."""
    packages = lock.get('packages')
    if not isinstance(packages, list):
        return 'it has no list of packages'
    for package in packages:
        if not isinstance(package, dict) or not PACKAGE.fullmatch(str(package.get('name', ''))):
            return 'it has an entry that is not a package'
        name, dist = package['name'], package.get('dist')
        if package.get('type') == 'metapackage' and dist is None:
            continue  # nothing to install
        if not isinstance(dist, dict) or not dist.get('url'):
            return f'{name} has no archive (source only)'
        if dist.get('type') not in ('zip', 'tar'):
            return f'{name} comes from a {dist.get("type")!r}, not an archive'
        if dist.get('mirrors') or package.get('transport-options'):
            return f'{name} names mirrors or transport options'
        if not ARCHIVE.fullmatch(str(dist['url'])):
            shown = re.sub(r'//[^/@]*@', '//', str(dist['url']))  # never a credential in a message
            return f'{name} comes from {shown!r}, not a GitHub archive of one commit'
    return None


def session_manifest(manifest):
    """composer.json as the session's containers read it: no scripts, no other plugin, of config only what the
    autoloader and the platform need. The lock file's content-hash covers none of what is taken out."""
    config = manifest.get('config') or {}
    if not isinstance(config, dict):
        raise ValueError(f'{SOURCE}/composer.json: config is not an object')
    if str(config.get('vendor-dir', 'vendor')).rstrip('/') != 'vendor':
        raise ValueError(f'{SOURCE}/composer.json: a test session installs into vendor/ only (config.vendor-dir)')
    repositories = manifest.get('repositories') or []
    for repository in repositories.values() if isinstance(repositories, dict) else repositories:
        if isinstance(repository, dict) and repository.get('type') in ('path', 'artifact'):
            raise ValueError(f'{SOURCE}/composer.json: a {repository["type"]} repository is a folder of one machine; '
                             'a test session does not have it')
    kept = {key: value for key, value in manifest.items() if key not in ('scripts', 'scripts-descriptions')}
    kept['config'] = {**{key: config[key] for key in CONFIG if key in config},
                      'allow-plugins': {PLUGIN: True, '*': False},
                      # Composer's own cleaning would drop packages of a large lock file between the two steps.
                      'cache-files-maxsize': '8GiB', 'cache-files-ttl': 315360000}
    return kept


def without_sources(lock):
    """The lock file of the fetch step: no Git source Composer could fall back to when an archive fails."""
    return {**lock, 'packages': [{key: value for key, value in package.items() if key != 'source'}
                                 for package in lock['packages']]}


def cache_directory(test):
    return Path(test.directory) / '.generated/test/composer-cache'


def stage_directory(test):
    return Path(test.directory) / '.generated/test/composer-stage'


def check_packages(project, test):
    """Everything that can be refused before a container runs or the copy changes. The files' bytes."""
    files = composer_files(project)
    problem = shop_problem(test.web_directory, files)
    if problem:
        raise ValueError(f'{problem}. A test session installs the packages of the environment repository\'s trusted commit '
                         'only: change them there first')
    problem = lock_problem(parsed(files['composer.lock'], f'{SOURCE}/composer.lock'))
    if problem:
        raise ValueError(f'{SOURCE}/composer.lock: {problem}. A test session cannot install it')
    session_manifest(parsed(files['composer.json'], f'{SOURCE}/composer.json'))
    return files


def install_packages(test, files):
    """vendor/ and the packages' modules and themes of files (check_packages) in ENV=test's copy of the shop."""
    from project_deploy import remove_tree
    code = Path(test.web_directory)
    if code.is_symlink() or not code.is_dir():
        raise ValueError('ENV=test has no copy of the application yet; run make test-prepare')
    image, service = project_build.php_image(test)
    cache = project_build.private_directory(cache_directory(test))
    fetched = project_build.private_directory(cache / '.setup-fetched')
    stage = stage_directory(test)
    manifest = json.dumps(session_manifest(parsed(files['composer.json'], 'composer.json')), indent=4).encode()
    lock = parsed(files['composer.lock'], 'composer.lock')

    def clear():
        if os.path.lexists(stage):
            remove_tree(stage.parent, stage.name)

    def project_files(folder, lock_bytes):
        # Without the root autoload: its files are the shop's code, which these two steps do not see.
        project_build.private_directory(folder)
        (folder / 'composer.json').write_text(json.dumps(
            {key: value for key, value in json.loads(manifest).items() if key not in ('autoload', 'autoload-dev')}))
        (folder / 'composer.lock').write_bytes(lock_bytes)

    def container(step, network, mounts, command, environment=()):
        options = [option for mount in mounts for option in ('-v', mount)]
        for value in ('HOME=/tmp', 'COMPOSER_HOME=/tmp/composer', f'COMPOSER_CACHE_DIR={CACHE_MOUNT}', *environment):
            options += ['-e', value]
        try:
            project_build.docker(test, [
                'run', '--rm', '--network', network, '--user', f'{os.getuid()}:{os.getgid()}',
                *project_build.confinement(test, service), '--label', 'setup.managed=1',
                '--label', f'setup.service=composer-{step}', *options, '--workdir', '/tmp', '--entrypoint', 'sh', image,
                '-c', command])
        except subprocess.CalledProcessError as error:
            raise ValueError(f'{SOURCE}: the composer {step} step failed (exit {error.returncode}); the test copy did '
                             'not get its vendor/') from None

    offline = ('COMPOSER_DISABLE_NETWORK=1', 'COMPOSER_CACHE_READ_ONLY=1')
    clear()
    try:
        project_build.private_directory(stage)
        digest = hashlib.sha256(b'\0'.join((image.encode(), manifest, files['composer.lock']))).hexdigest()
        if (fetched / digest).is_file():
            print(f'==> the packages of {SOURCE}/composer.lock are fetched already', flush=True)
        else:
            print(f'==> packages of {SOURCE}/composer.lock from GitHub (composer install, no scripts, no plugins)', flush=True)
            project_files(stage / 'fetch', json.dumps(without_sources(lock)).encode())
            container('fetch', 'bridge', [f'{stage / "fetch"}:{STAGE_MOUNT}', f'{cache}:{CACHE_MOUNT}'],
                      f'{INSTALL} --no-plugins --working-dir={STAGE_MOUNT}')
            (fetched / digest).write_text('')
            remove_tree(stage, 'fetch')
        print('==> composer install of them (confined, no network)', flush=True)
        project_files(stage / 'project', files['composer.lock'])
        container('install', 'none', [f'{stage / "project"}:{STAGE_MOUNT}', f'{cache}:{CACHE_MOUNT}:ro'],
                  f'{INSTALL} --working-dir={STAGE_MOUNT}', offline)
        others = sorted({entry.name for entry in os.scandir(stage / 'project')} - {*FILES, *SHARED, 'vendor'})
        if others:
            raise ValueError(f'{SOURCE}: its packages install into {", ".join(others)}; a test session adds only vendor/, '
                             + ' and '.join(f'{folder}/' for folder in SHARED))
        trusted = project_build.private_directory(stage / 'trusted')
        for name, data in files.items():
            (trusted / name).write_bytes(data)
        (stage / 'project/composer.json').write_bytes(manifest)
        print('==> vendor/ into the test copy (confined, no network)', flush=True)
        container('merge', 'none', [f'{code}:/var/www/html', f'{stage}:{STAGE_MOUNT}:ro'], MERGE,
                  ('COMPOSER_DISABLE_NETWORK=1',))
    finally:
        clear()
    return True
