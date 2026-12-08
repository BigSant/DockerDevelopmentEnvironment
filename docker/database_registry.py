"""The table registry: every database table has a group, a base data-set rule and a LIVE import rule.

The project registry (database/table-registry.txt beside the schema directory) is read first, then the
profile defaults. Lines: `table group base live`; table may use * wildcards and {p} for the prefix.
A table of an extra schema (DATABASE_EXTRA_SCHEMAS) is named schema.table; a line without a dot is about
the main database only, a line with one only about the extra schemas.
"""

from fnmatch import fnmatchcase
from pathlib import Path
import re
import sys

from database_client import split_name

BASE_RULES = ('full', 'slice', 'faker', 'empty', 'drop')
LIVE_RULES = ('import', 'skip', '-')
DOCKER_ROOT = Path(__file__).resolve().parent
# Setup's own bookkeeping (applied migrations) travels with the data and needs no classification.
SETUP_TABLES = ('setup_migrations', 'setup_script_migrations')
HEADER = ('# Project table registry: table  group  base-rule(full|slice|faker|empty|drop)  live-import(import|skip)\n'
          '# Read before the profile defaults; every table must be classified (make schema-resolve).\n'
          '# A table of an extra schema (DATABASE_EXTRA_SCHEMAS) is schema.table.\n')


def registry_file(project):
    from database_schema import schema_directory
    return schema_directory(project).parent / 'table-registry.txt'


def prefix(project):
    """The PrestaShop table prefix behind {p}; None for a generic project, whose tables are named in full."""
    from project_prestashop import is_prestashop
    return (project.settings.get('PS_DATABASE_PREFIX') or 'ps_') if is_prestashop(project) else None


def expand_prefix(line, source, table_prefix):
    if '{p}' not in line:
        return line
    if table_prefix is None:
        from project_prestashop import generic_refusal
        raise generic_refusal(f'The table prefix {{p}} in {source}')
    return line.replace('{p}', table_prefix)


def parse(text, source, table_prefix):
    entries = []
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.split('#', 1)[0].strip()
        if not line:
            continue
        fields = line.split()
        if len(fields) != 4 or fields[2] not in BASE_RULES or fields[3] not in LIVE_RULES:
            raise ValueError(f'{source}:{number}: expected "table group base live" with base in {BASE_RULES} '
                             f'and live in import/skip')
        entries.append((expand_prefix(fields[0], f'{source}:{number}', table_prefix), fields[1], fields[2], fields[3]))
    return entries


def load(project):
    entries = []
    project_file = registry_file(project)
    if project_file.is_file():
        entries += parse(project_file.read_text(), project_file.name, prefix(project))
    from project_prestashop import is_prestashop
    profile = project.settings.get('PROFILE')
    defaults = DOCKER_ROOT / 'database-profile' / ('prestashop' if is_prestashop(project) else str(profile)) / 'table-registry.txt'
    if profile and defaults.is_file():
        entries += parse(defaults.read_text(), str(defaults.relative_to(DOCKER_ROOT)), prefix(project))
    return entries


def classify(entries, table):
    # A line with a dot is about the extra schemas (its schema part may be a pattern too).
    qualified = split_name(table)[0] is not None
    return next(((pattern, group, base, live) for pattern, group, base, live in entries
                 if ('.' in pattern) == qualified and fnmatchcase(table, pattern)), None)


def unknown_tables(entries, tables):
    return [table for table in tables if table not in SETUP_TABLES and classify(entries, table) is None]


def dropped(entries, tables):
    return [table for table in tables if (classify(entries, table) or ('', '', ''))[2] == 'drop']


def append_entries(project, rows):
    path = registry_file(project)
    if path.is_symlink():
        raise ValueError('The table registry must not be a symlink')
    text = path.read_text() if path.exists() else HEADER
    if text and not text.endswith('\n'):
        text += '\n'
    text += ''.join(f'{table:<48} {group:<12} {base:<6} {live}\n' for table, group, base, live in rows)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def remove_entries(project, tables):
    """Remove the project lines that name exactly one of these (dropped) tables; wildcard lines and the profile
    stay. Returns the tables whose line went."""
    path = registry_file(project)
    if not tables or not path.is_file() or path.is_symlink():
        return []
    table_prefix = prefix(project)
    removed, kept = [], []
    for raw in path.read_text().splitlines(keepends=True):
        fields = raw.split('#', 1)[0].split()
        name = fields[0] if len(fields) == 4 else None
        if name and '*' not in name and '{p}' in name and table_prefix is None:
            name = None  # A generic project has no prefix; parse() reports such a line.
        name = name.replace('{p}', table_prefix) if name and table_prefix is not None else name
        if name in tables:
            removed.append(name)
        else:
            kept.append(raw)
    if removed:
        path.write_text(''.join(kept))
    return removed


def guess(table, columns):
    """A starting classification offered by schema-resolve; the person decides."""
    if re.search(r'(^tmp_|^zz_|_bak_|_backup|_old$|_copy$)', table):
        return ('review', 'empty', 'skip')
    if re.search(r'(cache|_log$|_logs$|session|_stats?$|_index$|api_response)', table):
        return ('cache', 'empty', 'skip')
    if 'id_order' in columns or 'id_cart' in columns:
        return ('orders', 'faker', 'import')
    if 'id_customer' in columns or 'email' in columns:
        return ('customers', 'faker', 'import')
    if 'id_product' in columns:
        return ('catalog', 'slice', 'import')
    return ('config', 'full', 'import')


def table_columns(project, tables):
    """{name: column names}; schema.table names are read from their extra schema."""
    from database_client import literal
    by_schema = {}
    for name in tables:
        schema, table = split_name(name)
        by_schema.setdefault(schema, []).append(table)
    columns = {}
    for schema, names in by_schema.items():
        listed = ','.join(literal(t) for t in names)
        # Extra schema names are validated (letters, digits, _), so they are safe inside the quotes.
        where = f"TABLE_SCHEMA = '{schema}'" if schema else 'TABLE_SCHEMA = DATABASE()'
        rows = project.database.query(f'SELECT TABLE_NAME, COLUMN_NAME FROM information_schema.COLUMNS WHERE '
                                      f'{where} AND TABLE_NAME IN ({listed});\n')
        for table, column in rows:
            columns.setdefault(f'{schema}.{table}' if schema else table, set()).add(column)
    return columns



ANSWER_HELP = """  i  include with the suggestion          n  include without data (group empty skip)
  e  edit: type group base live           d  drop with a migration
  s  skip: decide later (the import still stops)
  I N S       the same for this and every remaining table (I and N keep each table's own suggested group)
  i* n* e* s* d*  the same for this and every remaining table of the module (e.g. every dhl_ table)
  l  list the remaining tables with suggestions        ?  this help"""


def module_key(project, table):
    """The module part of a table name (dhl for ps_dhl_address): what a starred answer applies to."""
    schema, name = split_name(table)
    table_prefix = prefix(project)
    if table_prefix and name.startswith(table_prefix):
        name = name[len(table_prefix):]
    return schema, name.split('_', 1)[0]


def decide(project, tables, columns, ask):
    """Ask about each table; capital and starred answers settle many tables at once."""
    suggestion = {table: guess(table, columns.get(table, set())) for table in tables}
    decisions = {}

    def settle(table, answer, fields=None):
        group, base, live = suggestion[table]
        if answer == 'i':
            decisions[table] = (table, group, base, live)
        elif answer == 'n':
            decisions[table] = (table, group, 'empty', 'skip')
        elif answer == 'e':
            decisions[table] = (table, *fields)
        elif answer == 'd':
            decisions[table] = (table, 'drop', 'drop', '-')
        else:
            decisions[table] = None

    total = len(tables)
    for number, table in enumerate(tables, 1):
        if table in decisions:
            continue
        group, base, live = suggestion[table]
        module = module_key(project, table)[1]
        while True:
            answer = ask(f'[{number}/{total}] {table} (suggested: {group} {base} {live}): [i]nclude / [n]o data / '
                         f'[e]dit / [d]rop / [s]kip; I N S = all remaining, i* n* e* s* d* = every {module}_ table, '
                         f'? = help: ').strip()
            if answer == '':
                answer = 'i'
            if answer == '?':
                print(ANSWER_HELP)
                continue
            if answer == 'l':
                for other in tables[number - 1:]:
                    if other not in decisions:
                        print(f'  {other:<48} {" ".join(suggestion[other])}')
                continue
            letter, starred = answer[:1], answer[1:] == '*'
            if answer not in ('i', 'n', 'e', 'd', 's', 'I', 'N', 'S') and not (starred and letter in 'inesd'):
                print(f'Unknown answer {answer!r}; ? lists the answers.')
                continue
            if letter == 'd' and starred:
                same = [other for other in tables[number - 1:] if other not in decisions
                        and module_key(project, other) == module_key(project, table)]
                if ask(f'  Drop {len(same)} tables ({", ".join(same[:5])}{" …" if len(same) > 5 else ""})? '
                       f'Type yes: ').strip().lower() != 'yes':
                    continue
            fields = None
            if letter in ('e',):
                fields = ask('  group base live: ').split()
                if len(fields) != 3 or fields[1] not in BASE_RULES or fields[2] not in LIVE_RULES:
                    print(f'Expected: group base live, with base in {", ".join(BASE_RULES)} and live in import or skip.')
                    continue
            break
        if letter.isupper():
            scope = [other for other in tables[number - 1:] if other not in decisions]
        elif starred:
            scope = [other for other in tables[number - 1:] if other not in decisions
                     and module_key(project, other) == module_key(project, table)]
        else:
            scope = [table]
        for other in scope:
            settle(other, letter.lower(), fields)
        if len(scope) > 1:
            print(f'  {letter.lower()} for {len(scope)} tables')
    return [row for row in (decisions.get(table) for table in tables) if row]


def resolve(project, ask=input, interactive=None, tables=None, columns=None):
    """Classify every table the registry does not know: include it, or mark it for a guarded DROP.

    Without `tables` the database is read; db-import passes the dump's tables and their columns.
    """
    entries = load(project)
    if tables is None:
        from database_schema import registry_tables
        tables = registry_tables(project)
    tables = unknown_tables(entries, tables)
    if not tables:
        print('Every database table is classified.')
        return []
    interactive = sys.stdin.isatty() if interactive is None else interactive
    columns = table_columns(project, tables) if columns is None else columns
    if not interactive:
        print('Unclassified tables (run make schema-resolve in a terminal, or add them to the registry):')
        for table in tables:
            print(f'  {table:<48} suggested: {" ".join(guess(table, columns.get(table, set())))}')
        raise ValueError(f'{len(tables)} tables are not classified')
    rows = decide(project, tables, columns, ask)
    if rows:
        append_entries(project, rows)
        print(f'Added {len(rows)} tables to {registry_file(project)}; review and commit it with the schema.')
    return rows
