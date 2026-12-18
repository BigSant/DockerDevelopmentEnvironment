"""The isolated ENV=test: prepare it with the mock data set and run PHPUnit suites only there.

Tests never start on their own: make test-prepare and make phpunit are the only entry points, and
both always act on ENV=test, whose database, containers and application copy are separate from
local. The application copy is refreshed incrementally before each run.
"""

from pathlib import Path
import hashlib
import os
import re
import shutil
import subprocess
import tempfile

def clean_revision(root, *, environment=False):
    """Return a clean source revision, or None for a dirty or unavailable checkout."""
    nested = not (root / '.git').exists()
    if nested and not any((parent / '.git').exists() for parent in (root.parent, root.parent.parent)):
        return None
    git = ['git', '--no-optional-locks', '-C', str(root)]
    try:
        if nested:
            # Single-repository layouts track the shop inside the environment checkout.
            subprocess.run([*git, 'ls-files', '--error-unmatch', '--', '.'], check=True, timeout=15,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        status = [*git, 'status', '--porcelain', '--untracked-files=normal', '--', '.']
        if environment:
            # The framework has its own stamp, including deliberate mutation checkouts.
            status += [':(exclude)tests/test-framework']
        if subprocess.check_output(status, stderr=subprocess.DEVNULL, timeout=15):
            return None
        sha = subprocess.check_output([*git, 'rev-parse', 'HEAD'], text=True, stderr=subprocess.DEVNULL,
                                      timeout=15).strip()
    except (OSError, subprocess.SubprocessError):
        return None
    return sha if re.fullmatch(r'[0-9a-f]{40}', sha) else None


SUITE_NAMES = ('phpunit.xml', 'phpunit.xml.dist')
# Setup's PHPUnit when neither the module nor the shop brings one: the newest line for the PHP version, pinned to one
# release and its SHA-256. The phar is fetched when its image is built (docker/phpunit/Dockerfile, ADD --checksum), never
# at run time: a run copies it out of the image. A new release here is a new pin (version and sha256 together).
PHPUNIT_FOR_PHP = (((8, 1), '10.5'), ((7, 3), '9.6'), ((7, 2), '8.5'), ((7, 1), '7.5'), ((7, 0), '6.5'), ((5, 6), '5.7'))
PHPUNIT_PINS = {
    '10.5': ('10.5.67', '0635a0a340df88ea3a2c4e726a0df14160fbb542550a36cbda70921dbd756f95'),
    '9.6': ('9.6.39', '4c744cafd21b1a1f85f2a05e764fadba001a7e0758e2369fff71748988aa2187'),
    '8.5': ('8.5.57', 'f9bf6e8b61bb6eaafe76412da64874421451f568a5a19cd768c32141dcbc7515'),
    '7.5': ('7.5.20', '472b6e275e4479bab71f2f7744d2e22ace9566a4e3cef37952e4d9c07f6d3a92'),
    '6.5': ('6.5.14', '3ac5d3234ed2b2dd9aaaa1b33e5c275ce5d7d8f2e07ec7fa930f5036894cc689'),
    '5.7': ('5.7.27', 'f0300a13f2653bee10b0ce24dbc8d94e65dc9be8966d822b9e455b6b294be16e'),
}
PHPUNIT_IMAGE = 'setup-phpunit:{version}'


def test_project(project, overrides=None):
    from project import Project
    if project.environment == 'test':
        return Project(project.directory, 'test', project.root, run_overrides=overrides) if overrides else project
    if project.environment != 'local':
        raise ValueError('Tests run only in the isolated ENV=test, prepared from ENV=local')
    if not (project.directory / 'env/test.env').is_file():
        raise ValueError('ENV=test is not prepared; run make test-prepare first')
    test = Project(project.directory, 'test', project.root, **({'run_overrides': overrides} if overrides else {}))
    if test.settings['DATABASE_NAME'] == project.settings['DATABASE_NAME']:
        raise ValueError('ENV=test must use its own database; refusing to run tests against the local one')
    return test


def prepare_tests(project, dataset='dev', dump=None, media=None, backup=None, backup_kind=None):
    """Copy or refresh the application, load the mock data set (or, with dump, that .sql/.sql.gz dump instead; with
    backup, a server backup, anonymised by the registry when TEST_ANONYMIZE asks) into the test DB and start ENV=test.
    media: a media set (make media-set) extracted into the copy."""
    from database_load import plan_load, run_load
    from project_bootstrap import initialize_test
    from project_health import start_project
    if project.environment != 'local':
        raise ValueError('Run make test-prepare from ENV=local')
    if dump is not None and not dump:
        raise ValueError('dump= needs the path of a .sql or .sql.gz file')
    if backup is not None and not backup:
        raise ValueError('backup= needs the path of a server backup (.sql.gz)')
    if dump and backup:
        raise ValueError('Use dump=FILE or backup=FILE, not both')
    if backup_kind is not None and (not backup or backup_kind not in ('db', 'db-short')):
        raise ValueError('backup_kind=db or db-short requires backup=FILE')
    if backup:
        from database_anonymise import mode
        mode(project)  # a bad TEST_ANONYMIZE stops here, before anything changes
    # The images ENV=test starts, of the current fingerprint: checked first (before the copy, the build step that runs the
    # PHP image and the database start), so a missing one stops here and not as a late failure. ENV=test's first
    # prepare (no test-init yet: env/test.env may still lack its generated values) checks them right after test-init.
    from project_images import require_images
    if (project.directory / '.generated/test/initialized').is_file():
        require_images(test_project(project))
    # What the project owns for the e2e runner (shop.ts, after-import SQL, egress allowlist, module review) is checked
    # offline first: a problem stops here, before the copy is refreshed or the database loaded.
    from project_autotest_check import autotest_check
    autotest_check(project)
    initialize_test(project, refresh=(project.directory / '.generated/test/initialized').is_file())
    # Every prepare starts the outside-service simulator with a new throwaway CA (project_mock).
    from project_mock import rotate as rotate_mock_ca
    rotate_mock_ca(project)
    test = test_project(project)
    require_images(test)
    # A session's shop code comes from Git alone: the release layer (PS_RELEASE_PATHS) is added here, after each copy.
    from project_application import release_into_test
    release_into_test(project, test)
    # The project's build step (config/deploy/build.sh) on the copy: confined and offline in a session (project_build).
    from project_build import build_test_copy
    build_test_copy(test, session=getattr(project, 'session', None))
    if media:
        from project_media import extract_media_set
        print(f'==> media set {media} into the test copy', flush=True)
        extract_media_set(test.web_directory, media)
    print('==> starting the test database', flush=True)
    test.run(['up', '-d', '--wait', 'database'])
    if backup:
        # A full import changes the table filter only. Anonymisation still precedes after-import SQL.
        from database_anonymise import mode
        scope = mode(project)
        print(f'==> importing backup {backup} into {test.settings["DATABASE_NAME"]} (TEST_ANONYMIZE={scope})', flush=True)
        plan = plan_load(test, dump=backup, skip=backup_kind != 'db', interactive=False, strict=False)
        plan.anonymise = scope != 'off'
        run_load(test, plan)
        record_source(project, 'backup', backup, backup_kind)
    elif dump:
        # The dump replaces the data set: an unclassified table is named, not a stop (no question asked), then the
        # after-import SQL of common/ and test/ runs as after make db-import.
        print(f'==> importing {dump} into {test.settings["DATABASE_NAME"]}', flush=True)
        run_load(test, plan_load(test, dump=dump, interactive=False, strict=False))
        record_source(project, 'dump', dump)
    else:
        print(f'==> loading data set {dataset} into {test.settings["DATABASE_NAME"]}', flush=True)
        run_load(test, plan_load(test, dataset=dataset, replace=True))
        record_source(project, 'dataset', dataset)
    print('==> starting ENV=test', flush=True)
    start_project(test, 180)
    # The copy's .htaccess came with the shop tree (ENV=local's domains); the load's own regeneration runs only when
    # ENV=test's php-fpm was already up. Rewrite it for the test domain now that the shop runs, or every friendly URL
    # answers 404.
    from project_prestashop import ensure_htaccess
    ensure_htaccess(test, regenerate=True)
    # The one-time scripts the data set has not run (scripts/migrations/), in the started shop.
    from script_migrations import after_load as script_migrations
    script_migrations(test)
    # The project's own maintenance after a load (search index, layered navigation, …), in the started shop.
    from database_load import after_load_scripts, run_after_load
    run_after_load(test, required=bool(after_load_scripts(test)))
    print(f'ENV=test is ready on https://{test.settings["DOMAIN"]}:{test.settings.get("LOCALHOST_PORT_SSL", "")}/ '
          '— run make phpunit [module=NAME] [filter=PATTERN].')
    return test


SOURCE_FILE = '.generated/test/database-source.json'


def record_source(project, kind, value, backup_kind=None):
    """What ENV=test's database was loaded from (a report names it): kind, file name, its time, when, anonymisation."""
    from datetime import datetime, timezone
    import json
    record = {'kind': kind, 'loaded': datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}
    if kind == 'dataset':
        record['name'] = value
    else:
        path = Path(value)
        record['file'] = path.name
        record['modified'] = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    if kind == 'backup':
        from database_anonymise import mode
        record['anonymised'] = mode(project)
        record['backup_kind'] = backup_kind or 'db-short'
    target = project.directory / SOURCE_FILE
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(record, indent=2) + '\n')
    return record


# The environment repository's tests/ (outside the document root) arrive in the ENV=test copy here.
PROJECT_SUITE = '.setup-tests/project'


def find_suites(web_directory, prestashop):
    """PHPUnit configurations of the application (`shop` for PrestaShop, else `app`), of PrestaShop modules
    (module or module/tests) and of the project. modules/ is an ordinary folder of a generic application."""
    suites = {}
    modules = sorted(path for path in (web_directory / 'modules').glob('*') if path.is_dir()) if prestashop else []
    for base in [web_directory, *modules]:
        for folder in (base, base / 'tests'):
            names = [name for name in SUITE_NAMES if (folder / name).is_file()]
            if names:
                key = ('shop' if prestashop else 'app') if base == web_directory else base.name
                suites.setdefault(key, folder / names[0])  # phpunit.xml overrides the .dist default
                break
    names = [name for name in SUITE_NAMES if (web_directory / PROJECT_SUITE / name).is_file()]
    if names:
        suites['project'] = web_directory / PROJECT_SUITE / names[0]
    return suites


def copy_project_suite(project, destination):
    """Bring the environment repository's PHPUnit suite (tests/, without the e2e specs and the shared test framework)
    into the test copy."""
    source = project.directory / 'tests'
    target = destination / PROJECT_SUITE
    if not any((source / name).is_file() for name in SUITE_NAMES):
        if target.exists():
            shutil.rmtree(target)
        return
    target.mkdir(parents=True, exist_ok=True)
    subprocess.run(['rsync', '-a', '--safe-links', '--delete', '--exclude=/playwright', '--exclude=/test-framework',
                    f'{source}/', f'{target}/'], check=True)


def phpunit_binary(project, config, web_directory):
    """Container path of the PHPUnit to use: the suite's own, the module's, the shop's, else setup's."""
    module = config.parent.parent if config.parent.name == 'tests' else config.parent
    for candidate in (config.parent / '.tools/phpunit.phar', module / '.tools/phpunit.phar',
                      module / 'vendor/bin/phpunit', web_directory / 'vendor/bin/phpunit'):
        if candidate.is_file():
            return '/var/www/html/' + candidate.relative_to(web_directory).as_posix()
    return setup_phpunit(project, web_directory)


def phpunit_pin(project):
    """(release, sha256) of setup's PHPUnit for the project's PHP_VERSION."""
    match = re.match(r'(\d+)\.(\d+)', str(project.settings.get('PHP_VERSION', '')))
    if not match:
        raise ValueError('Set PHP_VERSION to choose a PHPUnit version')
    php = (int(match[1]), int(match[2]))
    line = next((phpunit for minimum, phpunit in PHPUNIT_FOR_PHP if php >= minimum), None)
    if not line:
        raise ValueError(f'No PHPUnit version is known for PHP {match[0]}')
    return PHPUNIT_PINS[line]


def phpunit_image(version, sha256, environment=None):
    """The image that holds setup's PHPUnit phar of this release, built (fetch + checksum) when it is missing."""
    image = PHPUNIT_IMAGE.format(version=version)
    if subprocess.run(['docker', 'image', 'inspect', image], capture_output=True, env=environment).returncode:
        context = Path(__file__).resolve().parent / 'docker' / 'phpunit'
        print(f'==> building {image} (PHPUnit {version}, sha256 {sha256[:12]}...)', flush=True)
        subprocess.run(['docker', 'build', '--quiet', '--label', 'setup.managed=1', '--label', 'setup.service=phpunit',
                        '--build-arg', f'PHPUNIT_VERSION={version}', '--build-arg', f'PHPUNIT_SHA256={sha256}',
                        '--tag', image, str(context)], check=True, env={**(environment or os.environ), 'DOCKER_BUILDKIT': '1'})
    return image


def tools_directory(web_directory, *parts):
    """web_directory/.setup-tools[/parts] as real directories: a link there (the shop's code writes the ENV=test copy
    while it runs) is removed first, so the host never writes, reads or deletes through it."""
    path = Path(web_directory)
    for part in ('.setup-tools', *parts):
        path = path / part
        if path.is_symlink() or (path.exists() and not path.is_dir()):
            path.unlink()
        path.mkdir(exist_ok=True)
    return path


def setup_phpunit(project, web_directory):
    """Container path of setup's PHPUnit in the ENV=test copy: copied out of its image (built with the pinned checksum)
    into .setup-tools/phpunit-<release>.phar, checked again after the copy."""
    version, sha256 = phpunit_pin(project)
    target = tools_directory(web_directory) / f'phpunit-{version}.phar'
    if target.is_symlink() or (target.exists() and not target.is_file()):
        target.unlink()
    if not target.is_file() or hashlib.sha256(target.read_bytes()).hexdigest() != sha256:
        target.parent.mkdir(parents=True, exist_ok=True)
        environment = project.child_env()
        image = phpunit_image(version, sha256, environment)
        created = subprocess.run(['docker', 'create', image, '/phpunit.phar'], capture_output=True, text=True, check=True,
                                 env=environment).stdout.strip()
        try:
            with tempfile.TemporaryDirectory(dir=target.parent) as scratch:
                copy = Path(scratch) / 'phpunit.phar'
                subprocess.run(['docker', 'cp', f'{created}:/phpunit.phar', str(copy)], check=True, capture_output=True,
                               env=environment)
                if hashlib.sha256(copy.read_bytes()).hexdigest() != sha256:
                    raise ValueError(f'{image}: /phpunit.phar does not match its pinned sha256')
                copy.chmod(0o644)
                copy.replace(target)
        finally:
            subprocess.run(['docker', 'rm', created], capture_output=True, env=environment)
    return '/var/www/html/' + target.relative_to(web_directory).as_posix()


def run_phpunit(project, module=None, test_filter=None, sync=True, junit=None, group=None):
    """make phpunit [module=] [filter=]; make test kind=phpunit also passes junit (a host directory: one
    <suite>.xml per suite, PHPUnit's --log-junit, for the run report) and group (PHPUnit --group, e.g. area:checkout)."""
    from project_bootstrap import initialize_test
    local = project
    test = test_project(project)
    if sync and local.environment == 'local':
        initialize_test(local, refresh=True)
    from project_prestashop import is_prestashop
    suites = find_suites(test.web_directory, is_prestashop(test))
    if module:
        if module not in suites:
            raise ValueError(f'No PHPUnit suite for {module}; found: {", ".join(sorted(suites)) or "none"}')
        suites = {module: suites[module]}
    if not suites:
        print('No PHPUnit suites found (phpunit.xml or phpunit.xml.dist in the application, the environment '
              'repository tests/' + (', a module or its tests/ folder' if is_prestashop(test) else '') + ').')
        return []
    failed = []
    for name, config in sorted(suites.items()):
        binary = phpunit_binary(test, config, test.web_directory)
        # Symfony's PHPUnit bridge (loaded by the shop autoloader) fails a green run over deprecation
        # notices; they are still reported, but the exit status follows the tests.
        command = ['exec', '-T', '-w', '/var/www/html', '-e', 'SYMFONY_DEPRECATIONS_HELPER=weak', 'php-fpm', 'php', binary,
                   '-c', '/var/www/html/' + config.relative_to(test.web_directory).as_posix()]
        if test_filter:
            command += ['--filter', test_filter]
        if group:
            command += ['--group', group]
        if junit is not None:
            log = tools_directory(test.web_directory, 'junit') / f'{name}.xml'
            log.unlink(missing_ok=True)
            command += ['--log-junit', '/var/www/html/' + log.relative_to(test.web_directory).as_posix()]
        print(f'==> PHPUnit {name}: {config.relative_to(test.web_directory)} ({binary.rsplit("/", 1)[-1]})', flush=True)
        try:
            test.run(command)
        except subprocess.CalledProcessError:
            failed.append(name)
        if junit is not None and log.is_file() and not log.is_symlink():
            Path(junit).mkdir(parents=True, exist_ok=True)
            # Opened without following a link: PHPUnit (the shop's code) wrote it.
            descriptor = os.open(log, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
            with os.fdopen(descriptor, 'rb') as reader, open(Path(junit) / f'{name}.xml', 'wb') as writer:
                shutil.copyfileobj(reader, writer)
    if failed:
        raise ValueError(f'PHPUnit failed: {", ".join(failed)}')
    print(f'PHPUnit passed: {", ".join(sorted(suites))}')
    return sorted(suites)
