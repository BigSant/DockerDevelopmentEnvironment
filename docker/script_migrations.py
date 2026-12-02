"""One-time scripts of the environment repository: scripts/migrations/<YYYYMMDDHHMMSS>-<name>.sh, each run once per
environment, like the setup SQL migrations and the translation migrations (e.g. installing a module the code just
brought, or running a module's upgrade).

Each pending script runs in name order with sh -e from the code root in the environment's php-fpm container, with the
values the deploy scripts get (project_scripts.wrapper: DEPLOY_* and the project variables on a deploy, DEPLOY_ENV on
a command). A script that succeeds is recorded in setup_script_migrations of the main database (name, checksum,
applied_at): never again in that environment. A failing one is not recorded and stops the run. A script changed after
it was applied is not run again, only reported. A sibling <name>.rollback.sh is its way back: make script-rollback
and a rollback deploy (make pipeline-rollback) run it, newest first, and forget the script; one without it is never
undone (the whole rollback is refused before anything changes).

A deploy runs them after the SQL and translation migrations and the schema report, before the after-deploy scripts
(DEPLOY_SCRIPT_MIGRATIONS names them there); db-import, db-load and test-prepare after the load's migrations, once
php-fpm runs. A DEPLOY_MODE=files target has no database setup manages to record them in: left out there.
"""

from datetime import datetime, timezone
import hashlib
from pathlib import Path
import re
import subprocess

DIRECTORY = 'scripts/migrations'
TABLE = 'setup_script_migrations'
NAME = re.compile(r'\d{14}-[a-z0-9][a-z0-9._-]*\.sh')
ROLLBACK_SUFFIX = '.rollback.sh'
SLUG = re.compile(r'[a-z0-9][a-z0-9._-]*')
SKELETON = '#!/bin/sh\nset -eu\n'


class Migration:
    """One script: name (its file name, the identity recorded), path, rollback (the .rollback.sh path or None)."""

    def __init__(self, name, path, rollback=None):
        self.name, self.path, self.rollback = name, Path(path), rollback

    def checksum(self):
        return hashlib.sha256(self.path.read_bytes()).hexdigest()

    def __repr__(self):
        return f'Migration({self.name!r})'


def migrations_directory(project):
    return Path(project.directory) / DIRECTORY


def migration_files(directory):
    """[Migration] of an environment repository, in name order; ValueError for anything else in the folder."""
    root = Path(directory) / DIRECTORY
    if not root.exists():
        return []
    if root.is_symlink() or not root.is_dir():
        raise ValueError(f'{DIRECTORY} must be a directory')
    mains, rollbacks = {}, {}
    for entry in sorted(root.iterdir()):
        if entry.name.startswith('.'):
            continue
        if entry.is_symlink() or not entry.is_file() or not NAME.fullmatch(entry.name):
            raise ValueError(f'{DIRECTORY}/{entry.name}: a script migration is a file named '
                             '<YYYYMMDDHHMMSS>-<name>.sh (lowercase letters, digits, - _ .), with an optional '
                             '<YYYYMMDDHHMMSS>-<name>.rollback.sh beside it; nothing was changed')
        if entry.name.endswith(ROLLBACK_SUFFIX):
            rollbacks[entry.name[:-len(ROLLBACK_SUFFIX)] + '.sh'] = entry
        else:
            mains[entry.name] = entry
    orphans = [path.name for main, path in rollbacks.items() if main not in mains]
    if orphans:
        raise ValueError(f'{DIRECTORY}/{orphans[0]}: a rollback script without its script '
                         f'({orphans[0][:-len(ROLLBACK_SUFFIX)]}.sh); nothing was changed')
    return [Migration(name, path, rollbacks.get(name)) for name, path in sorted(mains.items())]


def check(directory):
    """Before a deploy changes anything: the folder holds only script migrations."""
    migration_files(directory)


def applied(project):
    """{name: checksum} of the scripts this environment ran; the table is created on first use."""
    project.database.execute(f'CREATE TABLE IF NOT EXISTS {TABLE} (name varchar(255) NOT NULL PRIMARY KEY, '
                             'checksum char(64) NOT NULL, applied_at datetime NOT NULL) ENGINE=InnoDB;\n')
    return dict(project.database.query(f'SELECT name, checksum FROM {TABLE};\n'))


def pending(project):
    """([Migration] not run here yet, [names changed since they ran])."""
    files = migration_files(project.directory)
    if not files:
        return [], []
    done = applied(project)
    waiting, changed = [], []
    for migration in files:
        if migration.name not in done:
            waiting.append(migration)
        elif done[migration.name] != migration.checksum():
            changed.append(migration.name)
    return waiting, changed


def command_values(project, rollback=False):
    """What a script gets outside a deploy: DEPLOY_ENV and DEPLOY_ROLLBACK."""
    return {'DEPLOY_ENV': project.environment, 'DEPLOY_ROLLBACK': '1' if rollback else '0'}


def literal(value):
    from database_client import literal as quote
    return quote(value)


def run_script(project, label, path, values, changed=None):
    """One script with sh -e from the code root in php-fpm, through the deploy scripts' wrapper."""
    from project_scripts import Script, wrapper
    script = Script(label, path)
    project.run(['exec', '-T', 'php-fpm', 'sh', '-s'], input=wrapper(script, values, changed).encode())


def migrate(project, values=None, changed=None, dry=False, stage=None):
    """Run the pending scripts in order; stop at the first failure (not recorded). Returns the names run.
    stage: a deploy's [running step], set to script-migrations/<file> for each script (a failure is recorded so)."""
    waiting, changed_names = pending(project)
    for name in changed_names:
        print(f'Warning: {DIRECTORY}/{name} changed after it ran here; it is not run again.')
    if not waiting:
        print('No pending script migrations.')
        return []
    if dry:
        for migration in waiting:
            print(f'Would run {DIRECTORY}/{migration.name}')
        return []
    values = values if values is not None else command_values(project)
    done = []
    for migration in waiting:
        if stage is not None:
            stage[0] = f'script-migrations/{migration.name}'
        print(f'==> script migration {DIRECTORY}/{migration.name} in php-fpm', flush=True)
        try:
            run_script(project, f'script-migrations/{migration.name}', migration.path,
                       {**values, 'DEPLOY_SCRIPT_MIGRATION': migration.name}, changed)
        except subprocess.CalledProcessError as error:
            raise ValueError(f'Script migration {migration.name} failed (exit {error.returncode}); it is not recorded. '
                             'Fix it and run it again (make script-migrate, or the next deploy).') from None
        project.database.execute(f'INSERT INTO {TABLE} (name, checksum, applied_at) VALUES '
                                 f'({literal(migration.name)}, {literal(migration.checksum())}, NOW());\n')
        done.append(migration.name)
    print(f'Ran {len(done)} script migrations.')
    return done


def rollback_plan(project, steps=1, to=None, names=None):
    """[Migration] a rollback undoes, newest first, each checked (its file and its .rollback.sh) before anything
    changes. to=<name>: everything run after it (it stays); names: exactly those still recorded (what the deploys
    after a deployed commit ran); otherwise the last steps."""
    if names is not None and not names:
        return []
    applied(project)
    rows = [row[0] for row in project.database.query(f'SELECT name FROM {TABLE} ORDER BY applied_at DESC, name DESC;\n')]
    if names is not None:
        targets = [row for row in rows if row in names]
        gone = [name for name in names if name not in rows]
        if gone:
            print(f'Script migrations not recorded here any more (skipped): {", ".join(gone)}')
    elif to:
        if to not in rows:
            raise ValueError(f'{to} is not recorded here; recorded: {", ".join(rows[:5]) or "none"}')
        targets = rows[:rows.index(to)]
    else:
        if steps < 1:
            raise ValueError('steps must be at least 1')
        targets = rows[:steps]
    files = {migration.name: migration for migration in migration_files(project.directory)}
    plans = []
    for name in targets:
        migration = files.get(name)
        if migration is None:
            raise ValueError(f'{DIRECTORY}/{name} ran here but its file is missing; check out the commit that has it '
                             '(nothing was changed)')
        if migration.rollback is None:
            raise ValueError(f'{DIRECTORY}/{name} has no {name[:-3]}{ROLLBACK_SUFFIX}: it cannot be undone. Write one '
                             '(safe to run again) or restore a backup; nothing was changed')
        plans.append(migration)
    return plans


def rollback(project, steps=1, to=None, names=None, dry=False, values=None, plans=None):
    """Run the .rollback.sh of the latest scripts, newest first, and forget them. Returns the names undone."""
    plans = rollback_plan(project, steps, to, names) if plans is None else plans
    if not plans:
        print('No script migration to roll back.')
        return []
    if dry:
        for migration in plans:
            print(f'Would roll back {DIRECTORY}/{migration.name} ({migration.rollback.name})')
        return []
    values = values if values is not None else command_values(project, rollback=True)
    done = []
    for migration in plans:
        print(f'==> rolling back {DIRECTORY}/{migration.name} ({migration.rollback.name}) in php-fpm', flush=True)
        try:
            run_script(project, f'script-migrations/{migration.rollback.name}', migration.rollback,
                       {**values, 'DEPLOY_SCRIPT_MIGRATION': migration.name})
        except subprocess.CalledProcessError as error:
            raise ValueError(f'The rollback of {migration.name} failed (exit {error.returncode}); it stays recorded. Fix '
                             f'{migration.rollback.name} and run it again.') from None
        project.database.execute(f'DELETE FROM {TABLE} WHERE name = {literal(migration.name)};\n')
        done.append(migration.name)
    print(f'Rolled back {len(done)} script migrations.')
    return done


def php_running(project):
    return 'php-fpm' in project.capture(['ps', '--status', 'running', '--services']).split()


def after_load(project):
    """db-import / db-load / test-prepare: the pending scripts, once php-fpm runs (else they wait for make
    script-migrate). Returns the names run."""
    if not migration_files(project.directory):
        return []
    if not php_running(project):
        print(f'Script migrations wait: php-fpm is not running (make script-migrate ENV={project.environment} runs them).',
              flush=True)
        return []
    return migrate(project)


def scaffold(project, name):
    """make script-migration name=NAME: scripts/migrations/<now>-NAME.sh and its .rollback.sh, both empty scripts."""
    slug = (name or '').strip().lower()
    if not SLUG.fullmatch(slug) or slug.endswith('.rollback') or slug.endswith('.sh'):
        raise ValueError('Name the script: make script-migration name=install-prnewmodule (lowercase letters, digits, '
                         '- _ .)')
    stamp = datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')
    directory = migrations_directory(project)
    path = directory / f'{stamp}-{slug}.sh'
    back = directory / f'{stamp}-{slug}{ROLLBACK_SUFFIX}'
    if path.exists() or back.exists():
        raise ValueError(f'{path} exists already; wait a second and run it again')
    directory.mkdir(parents=True, exist_ok=True)
    for file in (path, back):
        file.write_text(SKELETON)
        file.chmod(0o755)
    relative = path.relative_to(project.directory)
    print(f'Created {relative} and {back.name}: write the commands (and the way back), then commit them; every '
          'environment runs it once.')
    return path
