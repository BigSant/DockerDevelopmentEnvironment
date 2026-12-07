"""make autotest-check: offline proof that what a project owns for setup's e2e runner is consistent (no Docker, no
database, no network). make test-prepare runs it before it loads the ENV=test database and stops on a problem.

The project owns data only: tests/playwright/shop.ts (isolatedSentinels, isolatedModules, boPath), tests/project.json
(the shared stub sets, core seed and module seeds it takes), its database/after-import SQL, config/autotest/egress-allow.txt and
its data set; the shared test framework (tests/test-framework, with its runner contract runner/contract.json) is
required with playwright in SERVICES. Four checks:

1. settings: setup's runner is selected with the project's shop key (E2E_SHOP vs the overlay's export, no old runner
   copies, no PLAYWRIGHT_COMMAND, boPath = PS_ADMIN_DIR, no shop-named overlay folder next to shop.ts, specs import the
   framework and not values from @playwright/test, SERVICES has playwright, no committed env file hides Server OPS'
   per-run AUTOTEST_* values);
2. egress allowlist: config/autotest/egress-allow.txt parses with the framework's rules (egressConfig);
3. module review: every module the data set (database/data/dev) leaves able to run is either switched off by the
   after-import SQL or reviewed in isolatedModules (skipped, with a note, while there is no data set);
4. after-import result: the isolation SQL ENV=test runs (setup's profile, every integrations/ file with
   INTEGRATIONS_ENABLED ignored, the shared seeds tests/project.json names (core, modules), the project's common/ and
   test/ scripts numbered below 060) runs on SQLite over tables PRE-FILLED with unsafe values built from the sentinels
   (the project's shop.ts ones and the declared seeds' seed/sentinels.json) and the data set's shop URLs; then every
   sentinel must hold as the framework's gate reads it, every switched-off module must be off in every shop (and
   nothing else), and every shop must answer on a test domain. A file SQLite cannot run fails the check (fail closed);
   setup's own MySQL-only ENV=test files are skipped only while they touch no sentinel. The project's fixture seeds
   (numbered 060 and above: test data, validated by the MySQL load itself) are not simulated; they must not write a
   sentinel, shop_url or a module's active state.
"""
import re
import sqlite3
from pathlib import Path
from types import SimpleNamespace

from database_import import DOCKER_ROOT, after_import_directory, after_import_hooks, hook_values, render_hook
from project_manifest import framework_directory, seed_directory, shared_sentinels
from project_prestashop import is_prestashop

BAD = 'PREFILLED-NOT-SAFE'
OUTSIDE = 'prefilled-outside.invalid'
CONTROL_MODULE = 'autotest_control_module'
CONTROL_FIELD = 'autotest_control_field'
LABEL = r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?'
EGRESS_ENTRY = re.compile(rf'^(\*\.)?({LABEL}(?:\.{LABEL})+):([0-9]{{1,5}})$')
INTERNAL = ('.local', '.internal', '.localhost')
RUN_VALUES = ('AUTOTEST_WORKERS', 'AUTOTEST_EGRESS_PROXY', 'AUTOTEST_EGRESS_ALLOW')
SWITCH_OFF = re.compile(r"^UPDATE `\$\{DB_PREFIX\}module` SET `active` = 0 WHERE `name` = '([a-z0-9_]+)';$", re.M)
# The project's after-import scripts from this number on are fixture seeds (test data), the rest isolation SQL.
FIXTURE_FROM = 60
NUMBERED = re.compile(r'^([0-9]{3})-')
WRITE = re.compile(r'^\s*(?:UPDATE(?:\s+IGNORE)?|INSERT(?:\s+IGNORE)?\s+INTO|REPLACE\s+INTO|DELETE\s+FROM|TRUNCATE(?:\s+TABLE)?)\s+'
                   r'`?([A-Za-z0-9_]+)`?', re.I)


class Report:
    def __init__(self):
        self.problems, self.notes = [], []

    def fail(self, area, message):
        self.problems.append(f'{area}: {message}')

    def note(self, area, message):
        self.notes.append(f'{area}: {message}')


def shop_key(project):
    return project.settings.get('E2E_SHOP') or project.settings.get('PROJECT_NAME') or ''


def overlay_path(directory, shop):
    """tests/playwright/shop.ts, None without it."""
    path = directory / 'tests/playwright/shop.ts'
    return path if path.is_file() else None


def strip_comments(text):
    return re.sub(r'(?<!:)//[^\n]*', '', text)


def declared_block(text, name, closing):
    start = text.find(f'const {name}')
    if start < 0:
        return None
    end = text.find(closing, start)
    return text[start:end if end >= 0 else len(text)] + '\n'


def sentinels(text):
    """Every sentinel of the overlay: (kind, data). Raises on a shape this parser does not know."""
    body = declared_block(strip_comments(text), 'isolatedSentinels', '\n];')
    if body is None:
        return []
    out = []
    for m in re.finditer(r"\{\s*config:\s*'([A-Za-z0-9_]+)',\s*expect:\s*\[([^\]]*)\](,\s*missingIsSafe:\s*(true|false))?", body):
        out.append(('config', {'name': m.group(1), 'expect': re.findall(r"'([^']*)'", m.group(2)),
                               'missingIsSafe': m.group(4) == 'true'}))
    helpers = re.findall(r"\.\.\.cleared\(\s*'(?:[^'\\]|\\.)*'\s*,(.*?)\),\n", body, re.S)
    for names in helpers:
        for name in re.findall(r"'([A-Za-z0-9_]+)'", names):
            out.append(('config', {'name': name, 'expect': [''], 'missingIsSafe': True}))
    lists = re.findall(r'\.\.\.\[([^\]]*)\]\.map\((.*?)\),\n', body, re.S)
    for names, tail in lists:
        if "expect: ['']" not in tail or 'missingIsSafe: true' not in tail:
            raise ValueError(f'autotest-check: unknown .map sentinel shape: {tail[:80]}')
        for name in re.findall(r"'([A-Za-z0-9_]+)'", names):
            out.append(('config', {'name': name, 'expect': [''], 'missingIsSafe': True}))
    for m in re.finditer(r"\{\s*emptyTable:\s*'([a-z0-9_]+)'", body):
        out.append(('emptyTable', {'table': m.group(1)}))
    for m in re.finditer(r"emptyValues:\s*'([a-z0-9_]+)',\s*keyColumn:\s*'([a-z_]+)',\s*valueColumn:\s*'([a-z_]+)',\s*keys:\s*\[([^\]]*)\]", body):
        out.append(('emptyValues', {'table': m.group(1), 'key': m.group(2), 'value': m.group(3),
                                    'keys': re.findall(r"'([A-Za-z0-9_]+)'", m.group(4))}))
    singles = len(re.findall(r"\b(?:config|emptyTable|emptyValues):\s*'", body))
    parsed = sum(1 for kind, _ in out if kind != 'config') + len(re.findall(r"\{\s*config:\s*'[A-Za-z0-9_]+',\s*expect:", body))
    if singles != parsed or len(re.findall(r'\.\.\.cleared\(', body)) != len(helpers) \
            or len(re.findall(r'\.\.\.\[[^\]]*\]\.map\(', body)) != len(lists):
        raise ValueError('autotest-check: isolatedSentinels has a declaration shape this check cannot read')
    return out


def sentinel_names(sents):
    return {sent['name'] if kind == 'config' else sent['table'] for kind, sent in sents}


def json_sentinel(item, where):
    """One sentinel of a seed/sentinels.json (the kit's IsolatedSentinel shape) as (kind, data)."""
    strings = lambda value: isinstance(value, list) and all(isinstance(entry, str) for entry in value)
    if isinstance(item.get('config'), str) and strings(item.get('expect')):
        return 'config', {'name': item['config'], 'expect': item['expect'], 'missingIsSafe': item.get('missingIsSafe') is True}
    if isinstance(item.get('emptyTable'), str):
        return 'emptyTable', {'table': item['emptyTable']}
    if isinstance(item.get('emptyValues'), str) and strings(item.get('keys')) and \
            all(isinstance(item.get(key), str) for key in ('keyColumn', 'valueColumn')):
        return 'emptyValues', {'table': item['emptyValues'], 'key': item['keyColumn'], 'value': item['valueColumn'],
                               'keys': item['keys']}
    raise ValueError(f'{where}: {str(item)[:80]} is not a sentinel (config + expect, emptyTable, or emptyValues)')


def shared_sentinel_list(project):
    """The sentinels of the declared seeds (tests/project.json "seeds": core and modules), as (kind, data)."""
    framework = framework_directory(project)
    return [json_sentinel(item, f'test-framework {seed_directory(framework, name).relative_to(framework)}/sentinels.json')
            for name, items in shared_sentinels(project) for item in items]


def fixture_seed(project, path):
    """True for the project's after-import scripts numbered FIXTURE_FROM and above (test data, not isolation)."""
    directory = after_import_directory(project)
    number = NUMBERED.match(path.name)
    return path.resolve().is_relative_to(directory) and path.parent.name != 'integrations' and bool(number) \
        and int(number.group(1)) >= FIXTURE_FROM


def fixture_writes(sql, sents, prefix):
    """What a fixture seed's statements write that only isolation SQL may: a sentinel, shop_url, a module's active."""
    configs = {sent['name'] for kind, sent in sents if kind == 'config'}
    tables = {f"{prefix}{sent['table']}" for kind, sent in sents if kind != 'config'}
    found = []
    for statement in statements(sql):
        m = WRITE.match(re.sub(r'^(\s*--[^\n]*\n)+', '', statement))
        if not m:
            continue
        table = m.group(1)
        if table == f'{prefix}shop_url':
            found.append('shop_url')
        elif table == f'{prefix}module_shop' or table == f'{prefix}module' and re.search(r'\bactive\b', statement):
            found.append(f'{table[len(prefix):]} (a module\'s active state)')
        elif table in tables:
            found.append(f'sentinel table {table[len(prefix):]}')
        elif table == f'{prefix}configuration':
            found += [f'sentinel {name}' for name in sorted(configs) if re.search(r'\b%s\b' % re.escape(name), statement)]
    return sorted(set(found))


def reviewed_modules(text):
    body = declared_block(strip_comments(text), 'isolatedModules', '\n};')
    if body is None:
        return set()
    return set(re.findall(r"'([a-z0-9_]+)'", body.split('].map')[0])) | set(re.findall(r'^\s+([a-z0-9_]+):', body, re.M))


def committed_env_files(directory):
    env = directory / 'env'
    return [path for path in [env / 'common.env', *sorted(env.glob('*.env.example'))] if path.is_file()]


def env_value(path, name):
    value = None
    for line in path.read_text(encoding='utf-8').splitlines():
        m = re.match(rf'^\s*(?:export\s+)?{name}\s*=\s*(.*)$', line)
        if m:
            value = m.group(1).strip().strip('"\'')
    return value


def check_settings(project, overlay, report):
    directory, shop = project.directory, shop_key(project)
    copies = sorted(str(path.relative_to(directory)) for path in (directory / 'bin').glob('autotest-*'))
    if copies:
        report.fail('settings', f'old copies of setup\'s runner: {", ".join(copies)} (setup provides make autotest-*)')
    named = [path.name for path in committed_env_files(directory) if env_value(path, 'PLAYWRIGHT_COMMAND') is not None]
    if named:
        report.fail('settings', f'PLAYWRIGHT_COMMAND in {", ".join(named)}: setup\'s runner sets its own')
    if not re.fullmatch(r'[a-z0-9_]+', shop):
        report.fail('settings', f'E2E_SHOP (default PROJECT_NAME) {shop!r} is not a framework shop key ([a-z0-9_]+)')
    text = overlay.read_text(encoding='utf-8')
    if not re.search(rf'export const {re.escape(shop)}\b', text):
        report.fail('settings', f'{overlay.relative_to(directory)} exports no `{shop}` (E2E_SHOP)')
    if (directory / f'tests/playwright/{shop}').exists():
        report.fail('settings', f'tests/playwright/{shop}/ is left beside shop.ts: one shop per env repo, no shop-named folder')
    specs = directory / 'tests/playwright/specs'
    for spec in sorted(specs.rglob('*.spec.ts')) if specs.is_dir() else []:
        if re.search(r"^import (?!type\b)[^;]*from '@playwright/test'", spec.read_text(encoding='utf-8'), re.M):
            report.fail('settings', f'{spec.relative_to(directory)} imports a value from @playwright/test: use the framework fixtures')
    for path in committed_env_files(directory):
        services = env_value(path, 'SERVICES')
        if path.name in ('common.env', 'local.env.example') and services is not None and 'playwright' not in services.split():
            report.fail('settings', f'{path.name} SERVICES has no playwright')
        hidden = [name for name in RUN_VALUES if env_value(path, name) is not None]
        if hidden:
            report.fail('settings', f'{path.name} names {", ".join(hidden)}: it would hide Server OPS\' per-run values')
    if (directory / 'env/test.env.example').is_file():
        report.fail('settings', 'env/test.env.example: a committed ENV=test file could override SERVICES in a session')
    if is_prestashop(project):
        admin = project.settings.get('PS_ADMIN_DIR') or ''
        # Wherever the overlay writes it: on a line of its own or inline ({ data: { boPath: 'admin123/', … } }).
        bo = re.search(r"""\bboPath\s*:\s*(['"`])([^'"`]*)\1""", text)
        if bo and admin and bo.group(2) != f'{admin}/':
            report.fail('settings', f"boPath '{bo.group(2)}' is not PS_ADMIN_DIR + '/' ('{admin}/')")
    if (directory / 'tests/autotest').is_dir():
        report.note('settings', 'tests/autotest/ is left: these checks are setup\'s now (make autotest-check)')


def egress_entries(path):
    out, bad = [], []
    for number, raw in enumerate(path.read_text(encoding='utf-8').splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith('#'):
            continue
        m = EGRESS_ENTRY.match(line)
        if not m:
            bad.append(f"line {number}: '{line}' is not [*.]lower-case.dns.name:port")
            continue
        host, port = m.group(2), int(m.group(3))
        if re.fullmatch(r'[0-9]+', host.rsplit('.', 1)[-1]):
            bad.append(f"line {number}: '{line}' is an IP address")
        elif host == 'local' or host.endswith(INTERNAL):
            bad.append(f"line {number}: '{line}' is an internal name")
        elif port not in (80, 443):
            bad.append(f"line {number}: '{line}' - only ports 80 and 443")
        elif line in out:
            bad.append(f"line {number}: '{line}' is listed twice")
        else:
            out.append(line)
    return out, bad


def check_egress(project, report):
    path = project.directory / 'config/autotest/egress-allow.txt'
    if not path.is_file():
        report.note('egress', 'no config/autotest/egress-allow.txt: the session browser reaches only the test host')
        return []
    out, bad = egress_entries(path)
    for problem in bad:
        report.fail('egress', problem)
    return out


def insert_block(sql, table):
    m = re.search(r'INSERT INTO `%s` \(([^)]*)\) VALUES\n(.*?);\n' % re.escape(table), sql, re.S)
    if not m:
        return None, []
    columns = [column.strip('`') for column in m.group(1).split(', ')]
    rows = []
    for line in re.findall(r'^\((.*)\),?$', m.group(2), re.M):
        values = []
        for value in re.finditer(r"'((?:[^'\\]|\\.)*)'|NULL|(-?[0-9.]+)", line):
            if value.group(0) == 'NULL':
                values.append(None)
            elif value.group(1) is not None:
                values.append(re.sub(r'\\(.)', r'\1', value.group(1)))
            else:
                values.append(value.group(2))
        rows.append(values)
    return columns, rows


def data_set_text(directory):
    data = directory / 'database/data/dev'
    return ''.join(path.read_text(encoding='utf-8') for path in sorted(data.glob('*.sql'))) if data.is_dir() else None


def switched_off(hooks):
    names = []
    for path in hooks:
        names += [name for name in SWITCH_OFF.findall(path.read_text(encoding='utf-8')) if name not in names]
    return names


def check_module_review(project, overlay, hooks, prefix, report):
    data = data_set_text(project.directory)
    if data is None:
        report.note('modules', 'no data set database/data/dev yet: the module review is checked once it exists')
        return
    modules_cols, modules = insert_block(data, f'{prefix}module')
    _, module_shops = insert_block(data, f'{prefix}module_shop')
    if not modules_cols:
        report.fail('modules', f'the data set has no {prefix}module rows')
        return
    index = {name: i for i, name in enumerate(modules_cols)}
    in_shop = {row[0] for row in module_shops}
    can_run = {row[index['name']] for row in modules if str(row[index['active']]) == '1' or row[index['id_module']] in in_shop}
    off = set(switched_off(hooks))
    reviewed = reviewed_modules(overlay.read_text(encoding='utf-8'))
    for name in sorted(can_run - off - reviewed):
        report.fail('modules', f'{name} can run in ENV=test but is neither switched off nor in isolatedModules')
    for name in sorted(reviewed & off):
        report.fail('modules', f'{name} is switched off by the after-import SQL but listed in isolatedModules')
    for table, what in ((f'{prefix}employee', 'an active SuperAdmin (the BO test account)'),
                        (f'{prefix}customer', 'customers (the FO test account)')):
        if insert_block(data, table)[0] is None:
            report.fail('modules', f'the data set has no {table} rows: e2e needs {what}')


def statements(sql):
    """The SQL split into complete statements (quotes and comments respected by SQLite's own tokenizer)."""
    out, current = [], ''
    for line in sql.splitlines(keepends=True):
        current += line
        if sqlite3.complete_statement(current):
            if current.strip() and not re.fullmatch(r'\s*(--[^\n]*\n?\s*)*', current):
                out.append(current)
            current = ''
    if current.strip() and not re.fullmatch(r'\s*(--[^\n]*\n?\s*)*', current):
        out.append(current)
    return out


def sqlite_database(project, sents, modules, shop_urls, prefix):
    db = sqlite3.connect(':memory:')
    db.executescript(f'''
      CREATE TABLE {prefix}configuration (id_configuration INTEGER PRIMARY KEY, id_shop_group INT, id_shop INT, name TEXT,
        value TEXT, date_add TEXT, date_upd TEXT);
      CREATE TABLE {prefix}module (id_module INTEGER PRIMARY KEY, name TEXT, active INT, version TEXT);
      CREATE TABLE {prefix}module_shop (id_module INT, id_shop INT, enable_device INT);
      CREATE TABLE {prefix}shop_url (id_shop_url INTEGER PRIMARY KEY, id_shop INT, domain TEXT, domain_ssl TEXT,
        physical_uri TEXT, virtual_uri TEXT, main INT, active INT);
    ''')
    db.execute(f"INSERT INTO {prefix}configuration (id_shop_group, id_shop, name, value) VALUES (NULL, NULL, 'PS_SHOP_DEFAULT', ?)",
               (str(shop_urls[0][0]),))
    for shop, physical, virtual in shop_urls:
        db.execute(f'INSERT INTO {prefix}shop_url (id_shop, domain, domain_ssl, physical_uri, virtual_uri, main, active) '
                   'VALUES (?, ?, ?, ?, ?, 1, 1)', (shop, OUTSIDE, OUTSIDE, physical, virtual))
    shops = sorted({shop for shop, _, _ in shop_urls})
    for kind, sent in sents:
        if kind == 'config':
            for group, shop in [(None, None)] + [(1, shop) for shop in shops]:
                db.execute(f'INSERT INTO {prefix}configuration (id_shop_group, id_shop, name, value) VALUES (?, ?, ?, ?)',
                           (group, shop, sent['name'], BAD))
        elif kind == 'emptyTable':
            db.execute(f"CREATE TABLE IF NOT EXISTS {prefix}{sent['table']} (id INTEGER PRIMARY KEY, a TEXT, b TEXT, c TEXT, d TEXT, e TEXT)")
            db.execute(f"INSERT INTO {prefix}{sent['table']} (a) VALUES (?)", (BAD,))
        else:
            table, key, value = f"{prefix}{sent['table']}", sent['key'], sent['value']
            db.execute(f'CREATE TABLE IF NOT EXISTS {table} (id INTEGER PRIMARY KEY, {key} TEXT, {value} TEXT)')
            for name in sent['keys']:
                db.execute(f'INSERT INTO {table} ({key}, {value}) VALUES (?, ?)', (name, BAD))
            db.execute(f'INSERT INTO {table} ({key}, {value}) VALUES (?, ?)', (CONTROL_FIELD, 'KEEP-ME'))
    for number, name in enumerate([*modules, CONTROL_MODULE], start=1):
        db.execute(f'INSERT INTO {prefix}module (id_module, name, active) VALUES (?, ?, 1)', (number, name))
        for shop in shops:
            db.execute(f'INSERT INTO {prefix}module_shop (id_module, id_shop, enable_device) VALUES (?, ?, 7)', (number, shop))
    return db


def shop_urls_of(project, prefix):
    """(id_shop, physical_uri, virtual_uri) of every main shop URL in the data set; one shop without a data set."""
    data = data_set_text(project.directory)
    columns, rows = insert_block(data, f'{prefix}shop_url') if data else (None, [])
    if not columns:
        return [(1, '/', '')]
    index = {name: i for i, name in enumerate(columns)}
    return [(int(row[index['id_shop']]), row[index['physical_uri']], row[index['virtual_uri']])
            for row in rows if str(row[index['main']]) == '1'] or [(1, '/', '')]


def verify(db, sents, modules, domains, prefix):
    bad = []
    for kind, sent in sents:
        if kind == 'config':
            rows = db.execute(f'SELECT id_shop_group, id_shop, value FROM {prefix}configuration WHERE name = ?', (sent['name'],)).fetchall()
            if not sent['missingIsSafe'] and not any(group is None and shop is None for group, shop, _ in rows):
                bad.append(f"{sent['name']}: no global row")
            for group, shop, value in rows:
                if (value or '').strip() not in sent['expect']:
                    shown = 'the pre-filled value' if value == BAD else repr(value)
                    bad.append(f"{sent['name']} (group {group}/shop {shop}) = {shown}, expected one of {sent['expect']}")
        elif kind == 'emptyTable':
            left = db.execute(f"SELECT COUNT(*) FROM {prefix}{sent['table']}").fetchone()[0]
            if left:
                bad.append(f"table {sent['table']} keeps {left} row(s)")
        else:
            table, key, value = f"{prefix}{sent['table']}", sent['key'], sent['value']
            marks = ','.join('?' * len(sent['keys']))
            left = [row[0] for row in db.execute(f"SELECT {key} FROM {table} WHERE {key} IN ({marks}) AND COALESCE({value}, '') <> ''",
                                                 sent['keys'])]
            if left:
                bad.append(f"{sent['table']}: {', '.join(sorted(set(left)))} keep a value")
            keep = db.execute(f'SELECT {value} FROM {table} WHERE {key} = ?', (CONTROL_FIELD,)).fetchone()
            if not keep or keep[0] != 'KEEP-ME':
                bad.append(f"{sent['table']}: an unrelated row was changed - the clean-up is not selective")
    for name in modules:
        active = db.execute(f'SELECT active FROM {prefix}module WHERE name = ?', (name,)).fetchone()[0]
        shops = db.execute(f'SELECT COUNT(*) FROM {prefix}module_shop WHERE id_module = (SELECT id_module FROM {prefix}module WHERE name = ?)',
                           (name,)).fetchone()[0]
        if active or shops:
            bad.append(f'module {name}: active={active}, enabled in {shops} shop(s)')
    control = db.execute(f'SELECT active FROM {prefix}module WHERE name = ?', (CONTROL_MODULE,)).fetchone()[0]
    if control != 1:
        bad.append('a module nobody switches off was switched off too - the switch-off is not selective')
    for shop, domain, domain_ssl in db.execute(f'SELECT id_shop, domain, domain_ssl FROM {prefix}shop_url WHERE main = 1'):
        if domain not in domains or domain_ssl not in domains:
            bad.append(f'shop {shop} answers on {domain} / {domain_ssl}, not on a test domain ({", ".join(sorted(domains))})')
    return bad


def check_after_import(project, hooks, sents, prefix, report):
    if not sents:
        report.fail('after-import', 'the overlay declares no isolatedSentinels')
        return
    fixtures = [path for path in hooks if fixture_seed(project, path)]
    for path in fixtures:
        for what in fixture_writes(render_hook(project, path).decode('utf-8'), sents, prefix):
            report.fail('after-import', f'{path.name}: a fixture seed (from {FIXTURE_FROM:03d}) writes {what} - only '
                                        f'isolation SQL (below {FIXTURE_FROM:03d}, integrations/, shared seeds) may')
    hooks = [path for path in hooks if path not in fixtures]
    modules = switched_off(hooks)
    names = sentinel_names(sents)
    values = hook_values(project)
    domains = {value for name, (value, _, _) in values.items() if name == 'DOMAIN' or name.startswith('DOMAIN_')}
    db = sqlite_database(project, sents, modules, shop_urls_of(project, prefix), prefix)
    db.create_function('CONCAT', -1, lambda *parts: ''.join('' if part is None else str(part) for part in parts))
    modelled = {f'{prefix}configuration', f'{prefix}module', f'{prefix}module_shop', f'{prefix}shop_url'} \
        | {f"{prefix}{sent['table']}" for kind, sent in sents if kind != 'config'}
    skipped, unmodelled = [], set()
    for path in hooks:
        sql = render_hook(project, path).decode('utf-8')
        sql = re.sub(r'\bNOW\(\)', 'CURRENT_TIMESTAMP', sql)
        sql = re.sub(r'\s+FROM\s+DUAL\b', '', sql, flags=re.I)
        sql = re.sub(r'\b(INSERT|UPDATE)\s+IGNORE\b', r'\1 OR IGNORE', sql, flags=re.I)  # MySQL IGNORE = SQLite OR IGNORE
        own = path.resolve().is_relative_to(DOCKER_ROOT)
        touched = sorted(name for name in names if re.search(r'\b%s\b' % re.escape(name), sql))
        if own and not touched and re.search(r'\b(PREPARE|CREATE USER)\b', sql):
            skipped.append(path.name)
            continue
        for statement in statements(sql):
            try:
                db.execute(statement)
            except sqlite3.Error as error:
                missing = re.match(r'no such table: (\w+)', str(error))
                if missing and missing.group(1) not in modelled:
                    # A table this check does not model (a module's own data, e.g. home-page product lists) and no
                    # sentinel names: the statement cannot weaken a sentinel; the data set run proves it.
                    unmodelled.add(missing.group(1))
                    continue
                report.fail('after-import', f'{path.name}: {error} - a statement this check cannot evaluate faithfully')
                return
    for problem in verify(db, sents, modules, domains, prefix):
        report.fail('after-import', f'NOT SAFE AFTER IMPORT: {problem}')
    sql_text = '\n'.join(path.read_text(encoding='utf-8') for path in hooks)
    for name in sorted(n for n in names if not re.search(r'\b%s\b' % re.escape(n), sql_text)):
        report.fail('after-import', f'sentinel {name}: no after-import SQL sets it')
    if skipped:
        report.note('after-import', f'setup\'s MySQL-only ENV=test SQL not evaluated here: {", ".join(skipped)}')
    if unmodelled:
        report.note('after-import', f'statements on tables no sentinel names were not evaluated: {", ".join(sorted(unmodelled))}')
    report.note('after-import', f'{len(hooks)} isolation file(s) simulated, {len(fixtures)} fixture seed(s) checked, '
                                f'{len(sents)} sentinel(s), {len(modules)} module(s) switched off')


def test_view(project):
    """The project as ENV=test sees its after-import SQL, without needing a prepared ENV=test: settings of ENV=test when
    it exists (else ENV=local's), INTEGRATIONS_ENABLED ignored (a session switches every integration off)."""
    source = project
    if project.environment == 'local' and (project.directory / 'env/test.env').is_file():
        from project_testing import test_project
        source = test_project(project)
    settings = dict(source.settings)
    settings['INTEGRATIONS_ENABLED'] = ''
    return SimpleNamespace(environment='test', settings=settings, directory=source.directory, root=source.root,
                           session=getattr(source, 'session', None))


def run_checks(project):
    report = Report()
    shop = shop_key(project)
    overlay = overlay_path(project.directory, shop)
    own_runner = project.directory / 'config/playwright'
    if own_runner.is_dir() and any(path.is_file() for path in own_runner.iterdir()):
        report.note('settings', 'config/playwright/ has files: the project runs its own e2e runner, which checks itself')
        return report
    # setup's runner runs e2e only through the shared test framework.
    if 'playwright' in str(project.settings.get('SERVICES') or '').split() and \
            not (project.directory / 'tests/test-framework/runner/contract.json').is_file():
        report.fail('settings', 'no tests/test-framework/runner/contract.json: this project has no tests/test-framework '
                                '(git submodule update --init tests/test-framework); setup runs e2e only through the shared '
                                'test framework')
    if overlay is None:
        report.note('settings', 'no tests/playwright/shop.ts: no setup e2e runner data to check')
        return report
    view = test_view(project)
    try:
        hooks = after_import_hooks(view)
    except ValueError as error:
        report.fail('manifest', str(error))
        return report
    prefix = (view.settings.get('PS_DATABASE_PREFIX') or 'ps_') if is_prestashop(view) else ''
    check_settings(project, overlay, report)
    check_egress(project, report)
    sents = sentinels(overlay.read_text(encoding='utf-8'))
    try:
        shared = shared_sentinel_list(view)
    except ValueError as error:
        report.fail('manifest', str(error))
        return report
    if shared:
        report.note('after-import', f'{len(shared)} sentinel(s) from the shared seeds of tests/project.json')
    sents += shared
    check_module_review(project, overlay, hooks, prefix, report)
    check_after_import(view, hooks, sents, prefix, report)
    return report


def autotest_check(project, quiet=False):
    """make autotest-check; make test-prepare calls it first. Raises on a problem (the list is printed)."""
    report = run_checks(project)
    if not quiet:
        for note in report.notes:
            print(f'    {note}')
    for problem in report.problems:
        print(f'FAIL {problem}')
    if report.problems:
        raise ValueError(f'make autotest-check: {len(report.problems)} problem(s); fix them before the ENV=test database is loaded')
    print('autotest-check: the e2e settings, egress allowlist, module review and after-import SQL hold', flush=True)
