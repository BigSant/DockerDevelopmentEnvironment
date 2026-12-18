"""A loaded server copy anonymised in place by the table registry (make test-prepare backup=FILE).

The rows stay - the whole catalogue, orders, amounts and states - so ENV=test runs on the shop as the server has it.
TEST_ANONYMIZE (env/common.env) decides how far; the project decides:
- off (default): nothing is rewritten. The import omits skip rows unless backup_kind=db is explicit.
  Isolation, the outside-service mock and Mailpit keep it from reaching anyone, the project's
  after-import/integrations SQL clears keys (make autotest-check proves it), and the e2e runner gives its two test
  accounts @example.test e-mails itself; reports, traces and the agents reading them may see real customer names;
- full: every personal column of the registry's faker tables is rewritten as a data set does
  (database_dataset.anonymised: e-mails, names, addresses, phones, IPs, notes, passwords);
- contacts: only what the e2e safety checks need - customer/employee e-mails become <kind><id>@example.test, phones and
  passwords are reset; names, addresses, IPs and order data stay real (reports, traces and the agents reading them see
  real names).
contacts and full: every empty/drop table (secrets, runtime, cache: keys, tokens, queues) is emptied, credential-like configuration
values are cleared and contact e-mails/phones in other tables are rewritten.
"""

from database_client import identifier, literal
from database_dataset import DEV_PASSWORD, SECRET_NAME, SETTING_NAME, anonymised, table_metadata

MODES = ('off', 'contacts', 'full')
CONTACT_COLUMNS = ('email', 'passwd', 'password', 'secure_key', 'reset_password_token', 'reset_password_validity')


def mode(project):
    value = (project.settings.get('TEST_ANONYMIZE') or 'off').strip().lower()
    if value not in MODES:
        raise ValueError('TEST_ANONYMIZE must be off, contacts or full')
    return value


def legacy_key(project):
    """PrestaShop 1.6 hashes passwords with the cookie key: ENV=test's own (the copy's shop reads it)."""
    from project_prestashop import is_prestashop
    if not is_prestashop(project) or not str(project.settings.get('PS_VERSION', '')).startswith('1.6'):
        return None
    key = project.settings.get('PS_COOKIE_KEY') or ''
    if not key:
        raise ValueError('A PrestaShop 1.6 copy needs PS_COOKIE_KEY in env/test.env to reset its passwords')
    return key


def contact(column):
    c = column.lower()
    return c in CONTACT_COLUMNS or 'phone' in c or c in ('employee_firstname', 'employee_lastname')


def column_lengths(project):
    """{(table, column): maximum characters} of the string columns: a replacement never overflows a short one
    (phone_area varchar(4), a varchar(15) IP)."""
    rows = project.database.query('SELECT TABLE_NAME, COLUMN_NAME, CHARACTER_MAXIMUM_LENGTH FROM information_schema.COLUMNS '
                                  'WHERE TABLE_SCHEMA = DATABASE() AND CHARACTER_MAXIMUM_LENGTH IS NOT NULL;\n')
    return {(table, column): int(length) for table, column, length in rows if str(length).isdigit()}


def update_sql(table, columns, keys, rule, scope, password_key, lengths=None):
    """UPDATE rewriting one table's personal columns, or None when nothing in it is personal."""
    key = identifier(keys[0]) if keys else '0'
    names = {column[0] for column in columns}
    sets = []
    for column, kind, nullable, generated in columns:
        if generated:
            continue
        expression = None
        if rule == 'faker' and (scope == 'full' or contact(column)):
            expression = anonymised(table, column, kind, nullable, key, password_key)
        if expression is None and (column.lower() in ('email', 'employee_firstname', 'employee_lastname')
                                   or 'phone' in column.lower()):
            expression = anonymised(table, column, kind, nullable, key, password_key)
        if table.endswith('configuration') and column == 'value' and 'name' in names:
            expression = (f"CASE WHEN `name` REGEXP {literal(SETTING_NAME)} THEN `value` "
                          f"WHEN `name` REGEXP {literal(SECRET_NAME)} THEN IF(`value` IS NULL, NULL, '') "
                          "WHEN `value` LIKE '%@%.%' THEN 'shop@example.test' ELSE `value` END")
        if expression is not None:
            length = (lengths or {}).get((table, column))
            if length:
                expression = f'LEFT({expression}, {length})'
            sets.append(f'{identifier(column)} = {expression}')
    return f'UPDATE {identifier(table)} SET {", ".join(sets)};\n' if sets else None


def table_rule(entries, table, names):
    """The registry's base rule. An unclassified table (make test-prepare loads it) is emptied where schema-resolve
    would suggest empty (cache, logs, leftovers) and otherwise treated as faker: its personal columns are rewritten."""
    from database_registry import classify, guess
    entry = classify(entries, table)
    if entry is not None:
        return entry[2]
    return 'empty' if guess(table, names)[1] == 'empty' else 'faker'


def anonymise_database(project):
    """Rewrite the loaded copy by the registry; returns (mode, tables emptied, tables rewritten)."""
    from database_registry import SETUP_TABLES, load
    from database_schema import database_tables
    scope = mode(project)
    entries = load(project)
    if not entries:
        raise ValueError('Anonymising a copy follows the table registry, which has no tables yet (make schema-resolve)')
    password_key = legacy_key(project)
    columns, keys = table_metadata(project)
    lengths = column_lengths(project)
    emptied, rewritten = [], []
    for table in sorted(database_tables(project)):
        if table in SETUP_TABLES:
            continue
        rule = table_rule(entries, table, {column[0] for column in columns.get(table, [])})
        if rule in ('empty', 'drop'):
            project.database.execute(f'DELETE FROM {identifier(table)};\n')
            emptied.append(table)
            continue
        sql = update_sql(table, columns.get(table, []), keys.get(table, []), rule, scope, password_key, lengths)
        if sql:
            try:
                project.database.execute(sql)
            except Exception as error:
                raise ValueError(f'Anonymising {table} failed: {error}') from None
            rewritten.append(table)
    print(f'Anonymised ({scope}): {len(rewritten)} tables rewritten, {len(emptied)} emptied (secrets, runtime, cache); '
          f'logins <kind><id>@example.test / {DEV_PASSWORD}', flush=True)
    return scope, emptied, rewritten
