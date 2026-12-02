"""The project's deploy scripts in the environment repository, after-import style: config/deploy/<phase>/common/*.sh,
then config/deploy/<phase>/<ENV>/*.sh, each group in the order of its file names (NNN-name.sh, digits first).

  build/        the release build (make deploy, in the release PHP image, before the copy) and ENV=local / ENV=test
                (project_build: make setup, app-prepare, test-prepare, app-build); groups common, local, test and the
                server environments
  after-rsync/  the new code is on the target: before module upgrades, migrations, the cache clear (php-fpm container;
                DEPLOY_MODE=files: sh on the target itself, in the code tree)
  after-deploy/ last: after migrations, translation migrations, the cache clear, MEDIA_VERSION and the php-fpm reload
  scripts/      never automatic: make deploy scripts="a b" (pipeline SCRIPTS) runs scripts/<name>.sh after after-deploy

Every script runs with sh -e from the code root; the first failing one stops the deploy and names itself in the
history ("failed": "after-rsync/common/010-x.sh"). The single hooks of earlier setups (config/deploy/build.sh,
after-rsync.sh, after-rsync-files.sh) still run first in their phase, with a note to move them. Everything is checked
before a deploy changes anything: a file name that is not NNN-name.sh, a group that is not common or an environment
of that phase, an unknown script name.
"""

from pathlib import Path
import re
import secrets
import shlex

DIRECTORY = 'config/deploy'
PHASES = ('build', 'after-rsync', 'after-deploy')
MANUAL = 'scripts'
LEGACY = {'build': 'config/deploy/build.sh', 'after-rsync': 'config/deploy/after-rsync.sh'}
LEGACY_FILES = 'config/deploy/after-rsync-files.sh'
FILE = re.compile(r'[0-9]+-[A-Za-z0-9][A-Za-z0-9._-]*\.sh')
NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]*')


class Script:
    """One script: label (how logs and the history name it), path, legacy (a single hook of an earlier setup: plain
    sh as before, not sh -e)."""

    def __init__(self, label, path, legacy=False):
        self.label, self.path, self.legacy = label, Path(path), legacy

    @property
    def name(self):
        """How the output names it: the legacy hook's own path, else the label."""
        if self.legacy:
            return f'{DIRECTORY}/{self.path.name}'
        return self.label

    def text(self):
        return self.path.read_text()

    def __repr__(self):
        return f'Script({self.label!r})'


def groups(phase, environments):
    """The group directories a phase may have: common and the environments it runs in."""
    if phase == 'build':
        return ('common', 'local', 'test', *environments)
    return ('common', *environments)


def server_environments_of(directory):
    from project_environments import server_environments
    return server_environments(directory)


def check_phase(directory, phase, environments=None):
    """{group: [file names in order]} of one phase directory; ValueError for anything else in it."""
    root = Path(directory) / DIRECTORY / phase
    if not root.exists():
        return {}
    if root.is_symlink() or not root.is_dir():
        raise ValueError(f'{DIRECTORY}/{phase} must be a directory')
    allowed = groups(phase, server_environments_of(directory) if environments is None else environments)
    found = {}
    for entry in sorted(root.iterdir()):
        if entry.name.startswith('.'):
            continue
        if entry.name not in allowed or entry.is_symlink() or not entry.is_dir():
            raise ValueError(f'{DIRECTORY}/{phase}/{entry.name}: a {phase} script group is common or an environment '
                             f'({", ".join(allowed[1:])}); move its scripts into one of them')
        names = []
        for file in sorted(entry.iterdir()):
            if file.name.startswith('.'):
                continue
            if not FILE.fullmatch(file.name) or file.is_symlink() or not file.is_file():
                raise ValueError(f'{DIRECTORY}/{phase}/{entry.name}/{file.name}: deploy scripts are files named '
                                 'NNN-name.sh (digits, a dash, a name), e.g. 010-assets.sh')
            names.append(file.name)
        found[entry.name] = names
    return found


def phase_scripts(directory, phase, environment, files=False, say=print):
    """The scripts one phase runs for ENV=environment, in order: the legacy hook (with a note), common/, <ENV>/.
    files: a DEPLOY_MODE=files target (after-rsync: its own legacy hook, after-rsync-files.sh)."""
    directory = Path(directory)
    found = check_phase(directory, phase)
    scripts = []
    legacy = LEGACY_FILES if (files and phase == 'after-rsync') else LEGACY.get(phase)
    if legacy and (directory / legacy).is_file():
        target = f'{DIRECTORY}/{phase}/common/'
        say(f'Note: {legacy} still runs; move it to {target}010-{Path(legacy).stem}.sh (setup runs that directory in '
            'every deploy).')
        scripts.append(Script(phase, directory / legacy, legacy=True))
    if files and phase == 'after-rsync' and (directory / LEGACY['after-rsync']).is_file():
        say(f'DEPLOY_MODE=files: {LEGACY["after-rsync"]} runs in a php-fpm container, which this target has not; it was '
            f'not run ({DIRECTORY}/after-rsync/ scripts run on the target itself).')
    for group in ('common', environment):
        for name in found.get(group, []):
            scripts.append(Script(f'{phase}/{group}/{name}', directory / DIRECTORY / phase / group / name))
    return scripts


def manual_scripts(directory, names):
    """scripts/<name>.sh for each name, in the given order; ValueError for a name without a script."""
    directory = Path(directory)
    root = directory / DIRECTORY / MANUAL
    scripts, missing = [], []
    for name in names:
        name = name.removesuffix('.sh')
        path = root / f'{name}.sh'
        if not NAME.fullmatch(name) or path.is_symlink() or not path.is_file():
            missing.append(name)
            continue
        scripts.append(Script(f'{MANUAL}/{name}.sh', path))
    if missing:
        known = sorted(path.stem for path in root.glob('*.sh')) if root.is_dir() else []
        raise ValueError(f'No deploy script {", ".join(missing)} in {DIRECTORY}/{MANUAL}/ (it has: '
                         f'{", ".join(known) or "none"}); nothing was changed')
    return scripts


def parse_names(value):
    return [name for name in str(value or '').replace(',', ' ').split() if name]


def check_all(directory, names=()):
    """Before a deploy changes anything: every phase directory and the requested manual scripts."""
    for phase in PHASES:
        check_phase(directory, phase)
    return manual_scripts(directory, names)


def environment_values(environment, commit, previous):
    values = {'DEPLOY_ENV': environment, 'DEPLOY_COMMIT': commit or ''}
    if previous is not None:
        values['DEPLOY_PREVIOUS_COMMIT'] = previous or ''
    return values


def wrapper(script, values, changed=None):
    """A shell script (for sh -s) that runs one deploy script from the current directory with values exported and,
    when changed is a list, DEPLOY_CHANGED_FILES naming a temporary file with one changed path per line. The script
    goes into a temporary file too: neither it nor the list ever is a command-line argument."""
    marker = f'SETUP_{secrets.token_hex(8).upper()}'
    lines = ['set -e', 'setup_script=$(mktemp)', 'setup_changed=']
    lines.append("trap 'rm -f \"$setup_script\" ${setup_changed:+\"$setup_changed\"}' EXIT")
    lines += [f'export {key}={shlex.quote(value)}' for key, value in values.items()]
    if changed is not None:
        lines += ['setup_changed=$(mktemp)', f"cat > \"$setup_changed\" <<'{marker}'",
                  *[name for name in sorted(changed) if '\n' not in name and name != marker], marker,
                  'export DEPLOY_CHANGED_FILES="$setup_changed"']
    body = script.text()
    if not body.endswith('\n'):
        body += '\n'
    lines += [f"cat > \"$setup_script\" <<'{marker}'", body.rstrip('\n'), marker]
    lines.append('sh "$setup_script"' if script.legacy else 'sh -e "$setup_script"')
    return '\n'.join(lines) + '\n'
