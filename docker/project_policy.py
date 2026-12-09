"""Resolve independent runtime switches; environment identity never follows cache mode."""
import ipaddress
import json
from pathlib import Path
import re
import subprocess
from urllib.parse import urlsplit

from project_environments import is_server
from project_prestashop import is_prestashop

# Defaults are resolved once, before service Compose interpolation.
DEFAULTS = {
    'CACHE_MODE': 'auto', 'PHP_OPCACHE': 'auto', 'PHP_APCU': 'auto',
    'PHP_OPCACHE_VALIDATE_TIMESTAMPS': 'auto', 'PHP_OPCACHE_REVALIDATE_FREQ': '0',
    # OPcache's shared memory, the same for every PHP version (runtime/php-policy/90-cache.ini); empty is derived
    # from PHP_MEMORY (OPCACHE_MEMORY_DEFAULT_MB, at most half of it). Its interned strings buffer is an eighth of it.
    'PHP_OPCACHE_MEMORY': '',
    'PS_SMARTY_CACHE': 'auto', 'PS_SMARTY_COMPILE': 'auto', 'PS_ASSET_CACHE': 'auto',
    'PS_OBJECT_CACHE': 'auto', 'MAIL_MODE': 'auto', 'HTTP_FORCE_HTTPS': 'auto',
    # A product image the copy lacks (img/p): the shop's "no picture" image of that type, served by Apache.
    'PRODUCT_IMAGE_FALLBACK': 'auto',
    # After a DB import: shop SSL flag, and the external integrations left enabled (local/test/stage).
    'PS_SSL': 'on', 'INTEGRATIONS_ENABLED': '',
    # Schema snapshot, table registry, migrations, data sets and the schema commit hook.
    'DATABASE_AS_CODE': 'on',
    # off: the project migrates its own database (e.g. Doctrine); the snapshot and its hook stay.
    'DATABASE_MIGRATIONS': 'on',
    'PS_DEBUG_MODE': '', 'PS_DEBUG_IPS': '',
    # off keeps the cron service and its UI (run now, history) but runs nothing on schedule.
    'CRON_SCHEDULE': 'on',
    # One time zone for PHP, the database, web servers and cron.
    'TZ': 'Europe/Vilnius',
    # Xdebug 3 mode (local/test images only); empty resolves to debug on local and off on test (the e2e and PHPUnit
    # runs need no debugger; a developer who debugs a case sets debug in env/test.env and restarts, no rebuild).
    'XDEBUG_MODE': '',
    'CONTAINER_LOG_MAX_SIZE': '10m', 'CONTAINER_LOG_MAX_FILES': '3',
    'MIN_FREE_DISK_MB': '1024', 'BACKUP_KEEP_LAST': '5',
    # Empty pool sizes are derived from PHP_MEMORY; explicit values win.
    'PHP_FPM_MAX_CHILDREN': '',
    'PHP_FPM_START_SERVERS': '',
    'PHP_FPM_MIN_SPARE_SERVERS': '',
    'PHP_FPM_MAX_SPARE_SERVERS': '',
    'PHP_FPM_MAX_REQUESTS': '500',
    'PHP_FPM_PROCESS_MEMORY': '',
    'DATABASE_BUFFER_POOL': '',
    # Query statistics for the DB monitor; off saves several hundred MB of database memory.
    'DATABASE_PERFORMANCE_SCHEMA': 'off',
    'MEMCACHED_CACHE_MB': '',
    'REDIS_MAXMEMORY_MB': '',
    # Where nginx-proxy publishes its ports: loopback behind DirectAdmin / the host Nginx,
    # or one interface address (e.g. a VPN) that clients reach directly.
    'PUBLISH_ADDRESS': '127.0.0.1',
    # nginx-proxy's connect/send/read timeout towards the site, in seconds (empty: WEBSERVICE_TIMEOUT_DEFAULT).
    'WEBSERVICE_TIMEOUT': '',
    # The project's Playwright workers of an e2e run when the run names none (E2E_WORKERS_DEFAULT per environment).
    'AUTOTEST_WORKERS_DEFAULT': '',
    # ENV=test only (project_test_tmpfs): off, cache (var/cache) or on / all (var/cache and the database's data and tmp).
    'TEST_TMPFS': 'off', 'TEST_TMPFS_DB_SIZE': '', 'TEST_TMPFS_CACHE_SIZE': '',
}

# <SERVICE>_MEMORY / <SERVICE>_CPUS with local-machine defaults; stage/prod set them per server.
RESOURCES = {
    'PHP': ('1g', '2'), 'DATABASE': ('2g', '2'), 'WEBSERVER': ('256m', '1'), 'PROXY': ('128m', '0.5'),
    'CRON': ('512m', '1'), 'MEMCACHED': ('256m', '0.5'), 'REDIS': ('256m', '0.5'), 'PMA': ('256m', '0.5'),
    'MAILPIT': ('256m', '0.5'), 'DBMONITOR': ('128m', '0.25'), 'METRICS': ('128m', '0.25'),
    'BACKUP': ('128m', '0.25'),
    # Static analysis (make psalm / make phpstan): every module and override of a shop is analysed (only the core is
    # left out); Psalm's taint run over ~150 modules needs more than the 4g it was fixed at.
    'PSALM': ('6g', '2'), 'PHPSTAN': ('4g', '2'),
    # ENV=test's outside-service simulator (WireMock, a JVM; MOCKS=off leaves it out).
    'MOCK': ('384m', '0.5'),
    # Playwright (make e2e): its test runner and one Chromium per worker, bounded wherever it runs (ENV=test or url=).
    # Its defaults follow the run's workers (playwright_resources); this pair is only the shape of the table.
    'PLAYWRIGHT': ('', ''),
}
# ENV=test's own defaults: its e2e runs drive 3-4 Playwright workers and their AJAX at once. Measured on a PrestaShop 9
# shop (2026-12-06, 82 e2e cases): OPcache held at most 244 MB of its 512 MB (interned strings 42 of 64 MB) at 99.8 %
# hits and an FPM child kept 19-33 MB of its own; 1g left 4 children beside OPcache's 512 MB, 1536m leaves 8 (11
# without OPcache).
# The simulator (WireMock, a JVM) keeps every request of a run in its journal (10000 entries with their bodies): at 384m
# its heap (a quarter of the limit by the JVM's default) ran out in a long run (2026-12-06: admin calls slowed to
# seconds, then OutOfMemoryError; on a test server the container was killed at 94 % of 384m and lost the run's stubs).
# 512m, of which the JVM may take 60 % for its heap (docker/mock/docker-compose.yml), holds a full journal.
# phpMyAdmin of ENV=test is opened by hand now and then (14 MB measured): its 128m pays for the simulator's 128m, so
# ENV=test with three workers still fits a 7.7 GiB Docker Desktop VM (project_health's engine warning).
TEST_RESOURCES = {'PHP': ('1536m', '2'), 'MOCK': ('512m', '0.5'), 'PMA': ('128m', '0.5')}
# Measured FPM child RSS with OPcache on is ~19-80 MB; 96m keeps 10 workers at 1536m (5 at 1g) without OOMing.
FPM_PROCESS_MEMORY_DEFAULT = '128m'
TEST_FPM_PROCESS_MEMORY = '96m'

# Playwright workers of an e2e run: AUTOTEST_WORKERS (the run's: make autotest-e2e workers=N, make e2e
# run_env="AUTOTEST_WORKERS=N"), else the project's AUTOTEST_WORKERS_DEFAULT, else this default of the environment.
# ENV=test: 3, the most that fits a 7.7 GiB Docker Desktop VM beside the stack with the measured sizes below; other
# environments (url= runs against a real address) keep one worker.
E2E_WORKERS_DEFAULT = {'test': 3}
E2E_WORKERS_RANGE = (1, 8)
# nginx-proxy's wait for the site when the project sets no WEBSERVICE_TIMEOUT. ENV=test drives the shop's own cron and
# queue endpoints the way the server's cron does, without a proxy in front: a module's update URL that polls its queue
# for 285 s (prgenericsync) got nginx-proxy's 504 at 90 s there, a limit only the test copy has. 330 s leaves it room;
# Apache's Timeout/ProxyTimeout (300 s, docker/apache) still ends a request that hangs.
WEBSERVICE_TIMEOUT_DEFAULT = {'test': '330'}
WEBSERVICE_TIMEOUT_FALLBACK = '90'
# The Playwright container's defaults: the test runner and the reporter, plus one Chromium and one worker process per
# worker; a CPU per worker and one for the runner. Measured 2026-12-06 on 82 e2e cases of a PrestaShop 9 shop (its
# heaviest back-office and checkout pages): the container's own use was at most 1326 MiB with one worker and 2131 MiB
# with three (about 926 + 400 per worker; Chrome of one of three workers was killed at 2g before), CPU 116 % / 173 % on
# average. The defaults keep 15-20 % above that: 1600m for one worker, 2496m for three, which with ENV=test's other
# limits still fits a 7.7 GiB Docker Desktop VM (project_health's engine warning adds them up).
PLAYWRIGHT_BASE_MB = 1152
PLAYWRIGHT_WORKER_MB = 448


def e2e_workers(settings, environment):
    """The Playwright workers of an e2e run in this environment (1..8)."""
    value = str(settings.get('AUTOTEST_WORKERS') or settings.get('AUTOTEST_WORKERS_DEFAULT')
                or E2E_WORKERS_DEFAULT.get(environment, 1))
    low, high = E2E_WORKERS_RANGE
    if not re.fullmatch(r'\d+', value) or not low <= int(value) <= high:
        raise ValueError(f'AUTOTEST_WORKERS / AUTOTEST_WORKERS_DEFAULT must be {low}..{high}, got {value!r}')
    return int(value)


def playwright_resources(workers):
    """(PLAYWRIGHT_MEMORY, PLAYWRIGHT_CPUS) defaults for a run of `workers` workers."""
    return f'{PLAYWRIGHT_BASE_MB + workers * PLAYWRIGHT_WORKER_MB}m', str(workers + 1)
REMOTE_REQUIRED = ('PHP', 'DATABASE', 'WEBSERVER', 'PROXY')
for _name, (_memory, _cpus) in RESOURCES.items():
    DEFAULTS[f'{_name}_MEMORY'] = ''
    DEFAULTS[f'{_name}_CPUS'] = ''


# A large PrestaShop 9 shop (47k PHP files) compiles ~600 MB of scripts and ~230 MB of interned strings when every
# file is cached; its requests use about half of that.
OPCACHE_MEMORY_DEFAULT_MB = 512
OPCACHE_MEMORY_RANGE_MB = (64, 4096)
# What php-fpm keeps outside its children without OPcache: the master process.
FPM_RESERVED_MB = 128


class MissingLimits(ValueError):
    def __init__(self, environment, missing):
        self.environment, self.missing = environment, missing
        super().__init__(f'{environment} requires explicit container limits: {", ".join(missing)}')


def megabytes(size):
    match = re.fullmatch(r'([1-9]\d*)([kmg])', size)
    if not match:
        raise ValueError(f'Invalid size {size!r}; use a value such as 256m or 2g')
    return int(match[1]) * {'k': 1 / 1024, 'm': 1, 'g': 1024}[match[2]]


def derived_buffer_pool(memory_mb):
    """innodb_buffer_pool_size (MB) for a database container of memory_mb: the largest size the server keeps as it is that
    leaves at least 30 % of the container to connections, temporary tables and the server itself. MySQL rounds the pool
    UP to a multiple of chunk (128M) x instances, and a pool of 1 GB or more runs as 8 instances: 0.6 x 2048 = 1228M
    became 2G in a 2 GiB container and mysqld was killed during an import. So below 1 GB a multiple of 128M, from 1 GB a
    multiple of 1 GB, never above 0.7 of the container."""
    ceiling = int(memory_mb * 0.7)
    step = 1024 if ceiling >= 1024 else 128
    return max(64, ceiling // step * step)


TEST_TMPFS_CACHE_DEFAULT = '512m'


def resolve_test_tmpfs(values, environment):
    """TEST_TMPFS of ENV=test (off | cache | on, all = on) and its sizes; every other environment resolves to off: the
    copy's caches and database in memory are an e2e speed-up only, never local work or a server's data. The database
    tmpfs defaults to twice DATABASE_MEMORY (at least 1 GiB), the cache tmpfs to TEST_TMPFS_CACHE_DEFAULT."""
    mode = choice(values, 'TEST_TMPFS', ('off', 'cache', 'on', 'all'))
    mode = 'off' if environment != 'test' else ('on' if mode == 'all' else mode)
    values['TEST_TMPFS'] = mode
    if mode == 'off':
        values['TEST_TMPFS_DB_SIZE'] = values['TEST_TMPFS_CACHE_SIZE'] = ''
        return
    values['TEST_TMPFS_CACHE_SIZE'] = values['TEST_TMPFS_CACHE_SIZE'] or TEST_TMPFS_CACHE_DEFAULT
    if mode == 'on':
        values['TEST_TMPFS_DB_SIZE'] = values['TEST_TMPFS_DB_SIZE'] or f"{max(1024, 2 * int(megabytes(values['DATABASE_MEMORY'])))}m"
    else:
        values['TEST_TMPFS_DB_SIZE'] = ''
    for name in ('TEST_TMPFS_DB_SIZE', 'TEST_TMPFS_CACHE_SIZE'):
        if values[name] and megabytes(values[name]) < 64:
            raise ValueError(f'{name} must be at least 64m')


def resolve_resources(settings, values, environment):
    """Container limits per service and the internal sizes derived from them. A files target (DEPLOY_MODE=files)
    runs no container: its limits are not required."""
    from project_target import files_only
    get = lambda key: str(settings.get(key) or '')
    missing = []
    required = is_server(environment) and not files_only(settings)
    workers = e2e_workers(settings, environment)
    values['AUTOTEST_WORKERS_DEFAULT'] = str(settings.get('AUTOTEST_WORKERS_DEFAULT') or E2E_WORKERS_DEFAULT.get(environment, 1))
    for name, defaults in RESOURCES.items():
        memory, cpus = TEST_RESOURCES.get(name, defaults) if environment == 'test' else defaults
        if name == 'PLAYWRIGHT':
            memory, cpus = playwright_resources(workers)
        explicit_memory = get(f'{name}_MEMORY')
        explicit_cpus = get(f'{name}_CPUS')
        if required and name in REMOTE_REQUIRED:
            missing += [f'{name}_{kind}' for kind, value in (('MEMORY', explicit_memory), ('CPUS', explicit_cpus)) if not value]
        values[f'{name}_MEMORY'] = explicit_memory or memory
        values[f'{name}_CPUS'] = explicit_cpus or cpus
    if missing:
        raise MissingLimits(environment, missing)
    for name in RESOURCES:
        megabytes(values[f'{name}_MEMORY'])
        cpus = values[f'{name}_CPUS']
        if not re.fullmatch(r'\d+(?:\.\d+)?', cpus) or not 0 < float(cpus) <= 1024:
            raise ValueError(f'{name}_CPUS must be greater than 0 and at most 1024')
    if not values['DATABASE_BUFFER_POOL']:
        values['DATABASE_BUFFER_POOL'] = f"{derived_buffer_pool(megabytes(values['DATABASE_MEMORY']))}M"
    if not re.fullmatch(r'[1-9]\d*[KMG]?', values['DATABASE_BUFFER_POOL']):
        raise ValueError('DATABASE_BUFFER_POOL must be a size such as 1228M or 12G')
    values['MEMCACHED_CACHE_MB'] = values['MEMCACHED_CACHE_MB'] or str(
        max(16, int(megabytes(values['MEMCACHED_MEMORY']) * 0.9)))
    if not re.fullmatch(r'[1-9]\d*', values['MEMCACHED_CACHE_MB']):
        raise ValueError('MEMCACHED_CACHE_MB must be a positive number of megabytes')
    values['REDIS_MAXMEMORY_MB'] = values['REDIS_MAXMEMORY_MB'] or str(max(16, int(megabytes(values['REDIS_MEMORY']) * 0.9)))
    if not re.fullmatch(r'[1-9]\d*', values['REDIS_MAXMEMORY_MB']):
        raise ValueError('REDIS_MAXMEMORY_MB must be a positive number of megabytes')
    php_memory = megabytes(values['PHP_MEMORY'])
    opcache = resolve_opcache_memory(values, php_memory)
    values['PHP_FPM_PROCESS_MEMORY'] = values['PHP_FPM_PROCESS_MEMORY'] or (
        TEST_FPM_PROCESS_MEMORY if environment == 'test' else FPM_PROCESS_MEMORY_DEFAULT)
    process = megabytes(values['PHP_FPM_PROCESS_MEMORY'])
    # OPcache's shared memory counts against the php-fpm container limit: the children share what is left.
    reserved = max(FPM_RESERVED_MB, opcache if values.get('PHP_OPCACHE') == 'on' else 0)
    children = values['PHP_FPM_MAX_CHILDREN'] or str(min(256, max(2, int((php_memory - reserved) // process))))
    if re.fullmatch(r'\d+', children):
        count = int(children)
        spare = max(1, count // 4)
        # ENV=test bursts parallel Playwright workers immediately: pre-fork every worker when none of the
        # spare/start overrides were given so bursts pay zero fork latency and idle workers are not torn down.
        test_static = environment == 'test' and not any(
            values[k] for k in ('PHP_FPM_START_SERVERS', 'PHP_FPM_MIN_SPARE_SERVERS', 'PHP_FPM_MAX_SPARE_SERVERS'))
        defaults = {'PHP_FPM_MAX_CHILDREN': children,
                    'PHP_FPM_START_SERVERS': str(count if test_static else spare),
                    'PHP_FPM_MIN_SPARE_SERVERS': str(count if test_static else spare),
                    'PHP_FPM_MAX_SPARE_SERVERS': str(count if test_static else max(spare, count // 2))}
        for key, value in defaults.items():
            values[key] = values[key] or value
    return values


def resolve_opcache_memory(values, php_memory):
    """PHP_OPCACHE_MEMORY in MB and the ini values derived from it (PHP_OPCACHE_MEMORY_MB,
    PHP_OPCACHE_INTERNED_STRINGS_MB); empty = OPCACHE_MEMORY_DEFAULT_MB, at most half of PHP_MEMORY."""
    low, high = OPCACHE_MEMORY_RANGE_MB
    if values['PHP_OPCACHE_MEMORY']:
        size = megabytes(values['PHP_OPCACHE_MEMORY'])
        if size != int(size) or not low <= size <= high:
            raise ValueError(f'PHP_OPCACHE_MEMORY must be whole megabytes from {low}m to {high // 1024}g; '
                             f"got {values['PHP_OPCACHE_MEMORY']!r}")
        if values.get('PHP_OPCACHE') == 'on' and size >= php_memory:
            raise ValueError(f"PHP_OPCACHE_MEMORY ({values['PHP_OPCACHE_MEMORY']}) must be smaller than "
                             f"PHP_MEMORY ({values['PHP_MEMORY']}): OPcache's shared memory is part of the php-fpm container")
    else:
        size = max(low, min(OPCACHE_MEMORY_DEFAULT_MB, int(php_memory // 2)))
        values['PHP_OPCACHE_MEMORY'] = f'{size}m'
    size = int(size)
    # The interned strings buffer is carved out of memory_consumption.
    values['PHP_OPCACHE_MEMORY_MB'] = str(size)
    values['PHP_OPCACHE_INTERNED_STRINGS_MB'] = str(size // 8)
    return size


def suggested_limits(total_bytes, cpus):
    """Starting limits for a server dedicated to one project (divide when shared)."""
    total = total_bytes / 1024 ** 2
    size = lambda share, floor: f'{max(floor, int(total * share // 64 * 64))}m'
    cpu = lambda share, floor: f'{max(floor, round(cpus * share * 2) / 2):g}'
    return {'PHP_MEMORY': size(0.30, 512), 'PHP_CPUS': cpu(0.5, 1),
            'DATABASE_MEMORY': size(0.45, 1024), 'DATABASE_CPUS': cpu(0.5, 1),
            'WEBSERVER_MEMORY': size(0.04, 256), 'WEBSERVER_CPUS': cpu(0.25, 0.5),
            'PROXY_MEMORY': size(0.02, 128), 'PROXY_CPUS': cpu(0.125, 0.5)}


def choice(settings, name, allowed):
    value = settings[name]
    if value not in allowed:
        raise ValueError(f'{name} must be one of: {", ".join(allowed)}')
    return value


def publish_address(value):
    """'proxy' for loopback (a host proxy forwards clients), 'direct' for an interface clients reach themselves."""
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        address = None
    if address is None or address.is_unspecified or '%' in value:
        raise ValueError(f'PUBLISH_ADDRESS must be one IPv4 or IPv6 address of this host such as 127.0.0.1 or '
                         f'a VPN interface address, without port, CIDR or zone (0.0.0.0/:: would publish on '
                         f'every interface); got {value!r}')
    return 'proxy' if address.is_loopback else 'direct'


def resolve_policy(settings, environment):
    # An empty setting means 'not set': the default applies.
    values = {key: str(settings.get(key) or default) for key, default in DEFAULTS.items()}
    development = environment in ('local', 'test')
    cache = choice(values, 'CACHE_MODE', ('auto', 'off', 'on'))
    # Only local defaults to uncached (live code edits); ENV=test runs a frozen copy and needs full caching.
    values['CACHE_MODE'] = ('off' if environment == 'local' else 'on') if cache == 'auto' else cache
    for name in ('PHP_OPCACHE', 'PHP_APCU', 'PS_SMARTY_CACHE', 'PS_ASSET_CACHE'):
        if choice(values, name, ('auto', 'off', 'on')) == 'auto':
            values[name] = values['CACHE_MODE']
    if choice(values, 'PHP_OPCACHE_VALIDATE_TIMESTAMPS', ('auto', 'off', 'on')) == 'auto':
        values['PHP_OPCACHE_VALIDATE_TIMESTAMPS'] = 'on' if environment == 'local' else 'off'
    values['PHP_OPCACHE_FILE_OVERRIDE'] = ('1' if environment == 'test' and values['PHP_OPCACHE'] == 'on'
                                           and values['PHP_OPCACHE_VALIDATE_TIMESTAMPS'] == 'off' else '0')
    values['PHP_REALPATH_CACHE_SIZE'] = '16M' if environment == 'test' else '4096K'
    if choice(values, 'PS_SMARTY_COMPILE', ('auto', 'never', 'check', 'always')) == 'auto':
        values['PS_SMARTY_COMPILE'] = 'check' if values['CACHE_MODE'] == 'off' else 'never'
    if choice(values, 'PS_OBJECT_CACHE', ('auto', 'preserve', 'off', 'on')) == 'auto':
        values['PS_OBJECT_CACHE'] = 'off' if values['CACHE_MODE'] == 'off' else 'preserve'
    if choice(values, 'MAIL_MODE', ('auto', 'off', 'preserve', 'mailpit')) == 'auto':
        mailpit = 'mailpit' in str(settings.get('SERVICES') or '').split()
        values['MAIL_MODE'] = 'preserve' if environment == 'prod' else 'mailpit' if mailpit else 'off'
    elif values['MAIL_MODE'] == 'mailpit' and 'mailpit' not in str(settings.get('SERVICES') or '').split():
        raise ValueError('MAIL_MODE=mailpit requires mailpit in SERVICES')
    choice(values, 'PS_SSL', ('on', 'off'))
    choice(values, 'DATABASE_AS_CODE', ('on', 'off'))
    choice(values, 'DATABASE_MIGRATIONS', ('on', 'off'))
    choice(values, 'DATABASE_PERFORMANCE_SCHEMA', ('on', 'off'))
    choice(values, 'CRON_SCHEDULE', ('on', 'off'))
    if not re.fullmatch(r'[a-z0-9_-]*(?: [a-z0-9_-]+)*', ' '.join(values['INTEGRATIONS_ENABLED'].split())):
        raise ValueError('INTEGRATIONS_ENABLED lists integration names (letters, digits, - and _) separated by spaces')
    if choice(values, 'HTTP_FORCE_HTTPS', ('auto', 'off', 'on')) == 'auto':
        values['HTTP_FORCE_HTTPS'] = 'off' if development else 'on'
    if choice(values, 'PRODUCT_IMAGE_FALLBACK', ('auto', 'off', 'on')) == 'auto':
        values['PRODUCT_IMAGE_FALLBACK'] = 'on' if development else 'off'
    for name in ('PHP_OPCACHE_REVALIDATE_FREQ', 'MIN_FREE_DISK_MB', 'BACKUP_KEEP_LAST', 'CONTAINER_LOG_MAX_FILES'):
        if not re.fullmatch(r'\d+', values[name]) or int(values[name]) > 1000000:
            raise ValueError(f'{name} must be an integer between 0 and 1000000')
    if int(values['BACKUP_KEEP_LAST']) < 1 or int(values['CONTAINER_LOG_MAX_FILES']) < 1:
        raise ValueError('BACKUP_KEEP_LAST and CONTAINER_LOG_MAX_FILES must be positive')
    if not re.fullmatch(r'[1-9]\d*[kmg]', values['CONTAINER_LOG_MAX_SIZE']):
        raise ValueError('CONTAINER_LOG_MAX_SIZE must be a positive size such as 10m')
    values['SETUP_DIRECT_CLIENTS'] = '1' if publish_address(values['PUBLISH_ADDRESS']) == 'direct' else '0'
    values['WEBSERVICE_TIMEOUT'] = values['WEBSERVICE_TIMEOUT'] or WEBSERVICE_TIMEOUT_DEFAULT.get(environment, WEBSERVICE_TIMEOUT_FALLBACK)
    if not re.fullmatch(r'[1-9]\d{0,3}', values['WEBSERVICE_TIMEOUT']) or int(values['WEBSERVICE_TIMEOUT']) > 3600:
        raise ValueError(f"WEBSERVICE_TIMEOUT must be seconds between 1 and 3600, got {values['WEBSERVICE_TIMEOUT']!r}")
    # Clients reach directly published ports themselves, so a trusted range that covers them would let
    # them forge X-Forwarded-For past every allowlist. Only an explicit override keeps such a list.
    direct_trust = str(settings.get('TRUSTED_PROXIES_DIRECT') or 'off')
    if direct_trust not in ('on', 'off'):
        raise ValueError('TRUSTED_PROXIES_DIRECT must be on or off')
    if values['SETUP_DIRECT_CLIENTS'] == '1' and str(settings.get('TRUSTED_PROXIES') or '').strip() and direct_trust == 'off':
        raise ValueError(f"TRUSTED_PROXIES is set but PUBLISH_ADDRESS={values['PUBLISH_ADDRESS']} publishes the ports to clients "
                         'directly: any client inside a trusted range could forge X-Forwarded-For and pass the IP allowlists. '
                         'Remove TRUSTED_PROXIES, or set TRUSTED_PROXIES_DIRECT=on if the list holds only real proxies '
                         'that clients cannot use')
    if not re.fullmatch(r'[A-Za-z][A-Za-z0-9_+-]*(/[A-Za-z0-9_+-]+)*', values['TZ']):
        raise ValueError('TZ must be a zone name such as Europe/Vilnius or UTC')
    if development:
        values['XDEBUG_MODE'] = values['XDEBUG_MODE'] or ('off' if environment == 'test' else 'debug')
        modes = values['XDEBUG_MODE'].split(',')
        allowed = {'off', 'develop', 'coverage', 'debug', 'gcstats', 'profile', 'trace'}
        if not set(modes) <= allowed or ('off' in modes and len(modes) > 1):
            raise ValueError('XDEBUG_MODE must be off or a comma list of: develop, coverage, debug, gcstats, profile, trace')
    elif values['XDEBUG_MODE']:
        raise ValueError('XDEBUG_MODE applies to local/test only; stage/prod images have no Xdebug')
    resolve_resources(settings, values, environment)
    resolve_test_tmpfs(values, environment)
    for name in ('PHP_FPM_MAX_CHILDREN', 'PHP_FPM_START_SERVERS', 'PHP_FPM_MIN_SPARE_SERVERS',
                 'PHP_FPM_MAX_SPARE_SERVERS', 'PHP_FPM_MAX_REQUESTS'):
        if not re.fullmatch(r'\d+', values[name]) or not 0 <= int(values[name]) <= 100000:
            raise ValueError(f'{name} must be an integer between 0 and 100000')
        if name != 'PHP_FPM_MAX_REQUESTS' and int(values[name]) == 0:
            raise ValueError(f'{name} must be positive')
    minimum, start, maximum, children = (int(values[name]) for name in (
        'PHP_FPM_MIN_SPARE_SERVERS', 'PHP_FPM_START_SERVERS',
        'PHP_FPM_MAX_SPARE_SERVERS', 'PHP_FPM_MAX_CHILDREN'))
    if not minimum <= start <= maximum <= children:
        raise ValueError('FPM requires MIN_SPARE_SERVERS <= START_SERVERS <= MAX_SPARE_SERVERS <= MAX_CHILDREN')
    if is_prestashop(settings):
        mode = choice(values, 'PS_DEBUG_MODE', ('', 'off', 'on', 'ip'))
        ips = values['PS_DEBUG_IPS'].strip()
        if mode:
            try:
                for ip in ips.split(',') if ips else []:
                    if '%' in ip: raise ValueError()
                    ipaddress.ip_address(ip.strip())
            except ValueError:
                raise ValueError('PS_DEBUG_IPS requires comma-separated IPv4/IPv6 addresses without ports or CIDR') from None
            if mode == 'ip' and not ips:
                raise ValueError('PS_DEBUG_MODE=ip requires PS_DEBUG_IPS')
    return values


def validate_configuration(project):
    """Read-only checks, including optional project-owned service env contracts."""
    model = project.active_model()
    services = model['services']
    php = services.get('php-fpm', {}).get('environment', {})
    if is_prestashop(project):
        for name in ('DATABASE_HOST', 'DATABASE_PORT', 'DATABASE_NAME', 'DATABASE_USER', 'DATABASE_PASSWORD'):
            if not php.get(name): raise ValueError(f'PHP runtime requires {name}')
        if not str(php['DATABASE_PORT']).isdigit() or not 1 <= int(php['DATABASE_PORT']) <= 65535:
            raise ValueError('APP_DATABASE_PORT must be between 1 and 65535')
        root = project.web_directory
        version = project.settings.get('PS_VERSION', '')
        if not version:
            raise ValueError('Set PS_VERSION in env/common.env (the PrestaShop version of the shop code)')
        from project_prestashop import SHOP_CODE_MISSING, config_file, required_keys, shop_code_missing
        if project.settings.get('SETUP_COMPATIBILITY_CHECK', '') != 'off':
            from compatibility import check
            engine = 'mariadb' if services.get('database', {}).get('image', '').startswith('mariadb-') else 'mysql'
            errors, warnings = check(version, project.settings['PHP_VERSION'], engine,
                                     project.settings.get('MARIADB_VERSION' if engine == 'mariadb' else 'MYSQL_VERSION', ''))
            for warning in warnings:
                print(f'Warning: {warning}')
            if errors:
                raise ValueError('; '.join(errors) + ' (SETUP_COMPATIBILITY_CHECK=off skips this for forks)')
        if not config_file(root, version).is_file():
            missing = [key for key in required_keys(version) if not php.get(key)]
            if missing:
                raise ValueError(f"No {config_file(root, version).relative_to(root)} yet and no keys to create it: "
                                 f"set {', '.join(missing)} (make bootstrap generates them locally)")
        if shop_code_missing(root):
            print(SHOP_CODE_MISSING.format(root))
        elif php.get('PS_DEBUG_MODE') and not (root / 'config/defines.inc.php').is_file():
            raise ValueError('Restore config/defines.inc.php before setting PS_DEBUG_MODE')
    file = project.directory / 'config/environment.json'
    if file.is_symlink(): raise ValueError('config/environment.json must not be a symlink')
    if file.exists():
        contracts = json.loads(file.read_text())
        if not isinstance(contracts, dict): raise ValueError('Environment contract must be an object of service names')
        for service, rules in contracts.items():
            if service not in services: continue  # Optional profiles are validated when selected.
            if not isinstance(rules, dict): raise ValueError('Environment service contract must be an object')
            for name, rule in rules.items():
                if not isinstance(rule, dict) or set(rule) - {'required', 'type', 'choices'}:
                    raise ValueError(f'Invalid environment contract rule: {service}/{name}')
                if ('required' in rule and not isinstance(rule['required'], bool)) or ('choices' in rule and
                        (not isinstance(rule['choices'], list) or any(not isinstance(v, str) for v in rule['choices']))):
                    raise ValueError(f'Invalid environment contract rule: {service}/{name}')
                kind = rule.get('type', 'string')
                if kind not in ('string', 'integer', 'boolean', 'url'):
                    raise ValueError(f'Unknown environment contract type: {service}/{name}')
                value = services[service].get('environment', {}).get(name)
                if value in (None, ''):
                    if rule.get('required', False): raise ValueError(f'Missing required environment key: {service}/{name}')
                    continue
                value = str(value)
                valid = kind == 'string' or (kind == 'integer' and re.fullmatch(r'-?\d+', value))
                valid = valid or (kind == 'boolean' and value in ('0', '1', 'true', 'false'))
                if kind == 'url':
                    parsed = urlsplit(value)
                    valid = parsed.scheme in ('http', 'https') and bool(parsed.hostname)
                if not valid or ('choices' in rule and value not in rule['choices']):
                    raise ValueError(f'Invalid environment value: {service}/{name}')
    return model


def preflight_php(project):
    validate_configuration(project)
    if is_prestashop(project):
        project.capture(['run', '--rm', '--pull', 'never', '--no-deps', '--entrypoint', 'php', 'php-fpm',
                         '/opt/setup/runtime/prestashop-command.php', 'validate'])
    check_traffic_classes(project)


TRAFFIC_CLASSES_FILE = 'metrics/traffic.php'
TRAFFIC_CLASSES_SCRIPT = '/opt/setup/runtime/metrics/traffic-config.php'
# traffic-config.php's exit status for an invalid file.
TRAFFIC_CLASSES_INVALID = 3


def traffic_classes_file(project):
    """The project's traffic classes (config/metrics/traffic.php) when the metrics service runs and the file exists."""
    # PROJECT_CONFIG_DIRECTORY, as project_mounts reads it.
    file = project.root / 'app/config' / TRAFFIC_CLASSES_FILE
    if not file.exists() and not file.is_symlink():
        return None
    return file if 'metrics' in project.active_model()['services'] else None


def run_traffic_classes_check(project, args):
    """traffic-config.php through compose (args: how it reaches the metrics service): (exit status, its output, the
    errors of an invalid file)."""
    result = subprocess.run(project.command + args, env=project.compose_env(args, None), capture_output=True, text=True)
    errors = [line.strip() for line in result.stderr.strip().split('\n')[1:]] if result.returncode == TRAFFIC_CLASSES_INVALID else []
    return result.returncode, result.stdout.strip(), '; '.join(errors)


def check_traffic_classes(project):
    """make up / restart: the metrics service's own PHP checks config/metrics/traffic.php before the containers
    start. The service would apply the built-in classes and show the error; this stops it before that."""
    if traffic_classes_file(project) is None:
        return
    status, output, errors = run_traffic_classes_check(
        project, ['run', '--rm', '--pull', 'never', '--no-deps', '-T', '--entrypoint', 'php', 'metrics', TRAFFIC_CLASSES_SCRIPT])
    if status == TRAFFIC_CLASSES_INVALID:
        raise ValueError(f'config/{TRAFFIC_CLASSES_FILE} is not valid: {errors}')
    if status:
        # Compose errors can include interpolated credentials; keep diagnostics private.
        raise ValueError(f'Could not check config/{TRAFFIC_CLASSES_FILE} (compose run exit {status}); '
                         'make build builds the metrics image')
    print(output)


def report_traffic_classes(project):
    """make deploy: the running metrics service checks the config/metrics/traffic.php the deploy has just copied. It
    reads the file live, so a mistake is already in effect (the built-in classes, the error on the dashboard): a
    warning, not a failed deploy. Nothing when the service is not running."""
    if traffic_classes_file(project) is None:
        return
    status, output, errors = run_traffic_classes_check(project, ['exec', '-T', 'metrics', 'php', TRAFFIC_CLASSES_SCRIPT])
    if status == TRAFFIC_CLASSES_INVALID:
        print(f'Warning: config/{TRAFFIC_CLASSES_FILE} is not valid, the built-in traffic classes apply: {errors}', flush=True)
    elif not status:
        print(output, flush=True)
