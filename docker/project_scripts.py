"""The project's deploy scripts in the environment repository, after-import style: config/deploy/<phase>/common/*.sh,
then config/deploy/<phase>/<ENV>/*.sh, each group in the order of its file names (NNN-name.sh, digits first).

  build/        the release build (make deploy, in the release PHP image, before the copy) and ENV=local / ENV=test
                (project_build: make setup, app-prepare, test-prepare, app-build); groups common, local, test and the
                server environments
  after-rsync/  the new code is on the target: before setup's migrations (php-fpm container; DEPLOY_MODE=files: sh on
                the target itself, in the code tree)
  after-deploy/ last: after the migrations, translation migrations and schema report (the cache, OPcache: the
                project clears them here; setup reloads no php-fpm)

What a deploy does to the code (the application cache, OPcache, module upgrades, CSS/JS versions) is the project's: its
scripts decide it from what they get (script_environment) and from the project's own pipeline variables (variables).
Every script runs with sh -e from the code root; the first failing one stops the deploy and names itself in the
history ("failed": "after-rsync/common/010-x.sh"). The single hooks of earlier setups (config/deploy/build.sh,
after-rsync.sh, after-rsync-files.sh) still run first in their phase, with a note to move them. Everything is checked
before a deploy changes anything: a file name that is not NNN-name.sh, a group that is not common or an environment
of that phase, a config/deploy/scripts/ directory (asked-for scripts are gone: a phase script reads a project
variable instead), a project variable setup cannot pass on.
"""

from pathlib import Path
import re
import secrets
import shlex

DIRECTORY = 'config/deploy'
PHASES = ('build', 'after-rsync', 'after-deploy')
RETIRED = 'scripts'
LEGACY = {'build': 'config/deploy/build.sh', 'after-rsync': 'config/deploy/after-rsync.sh'}
LEGACY_FILES = 'config/deploy/after-rsync-files.sh'
FILE = re.compile(r'[0-9]+-[A-Za-z0-9][A-Za-z0-9._-]*\.sh')
# Project variables: a pipeline variable the project's pipeline file declares, passed on to the after-copy scripts.
VARIABLE = re.compile(r'[A-Z][A-Z0-9_]*')
SETUP_VARIABLES = ('REF', 'APP_REF', 'SHOP_REF', 'IMAGES', 'CRON', 'BACKUP', 'ROLLBACK', 'HEALTH')
RESERVED_PREFIXES = ('DEPLOY_', 'SETUP_', 'BITBUCKET_', 'GITHUB_')
VALUE_LIMIT = 1024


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


def check_all(directory):
    """Before a deploy changes anything: every phase directory, and no config/deploy/scripts/ left."""
    retired = Path(directory) / DIRECTORY / RETIRED
    if retired.exists() and any(not entry.name.startswith('.') for entry in retired.iterdir()):
        raise ValueError(f'{DIRECTORY}/{RETIRED}/ is no longer run: setup runs only the phase directories. Move each '
                         f'script into {DIRECTORY}/after-deploy/common/ (or after-rsync/) as NNN-name.sh and let it '
                         'decide from a project pipeline variable (e.g. MEDIA_VERSION=yes) when it acts; nothing was '
                         'changed')
    for phase in PHASES:
        check_phase(directory, phase)


def check_variable(name, value):
    """A project variable setup passes on: ValueError for a name or value it cannot."""
    if not VARIABLE.fullmatch(name or '') or name in SETUP_VARIABLES or name.startswith(RESERVED_PREFIXES):
        raise ValueError(f'{name!r} cannot be a project variable: capital letters, digits and _, starting with a letter, '
                         f'not one of setup\'s ({" ".join(SETUP_VARIABLES)}) and not starting with '
                         f'{", ".join(RESERVED_PREFIXES)}')
    if '\n' in value or '\r' in value or '\0' in value or len(value) > VALUE_LIMIT:
        raise ValueError(f'The project variable {name} must be one line of at most {VALUE_LIMIT} characters')


def parse_variables(value, environ):
    """make deploy vars="NAME=value NAME ..." -> {name: value}: NAME=value sets the value, a bare NAME takes it from
    the environment (the pipeline passes names, the values stay in its process environment); a bare name the
    environment lacks is left out."""
    import shlex as shell
    found = {}
    for word in shell.split(value or ''):
        name, given, text = word.partition('=')
        if not given:
            if name not in environ:
                check_variable(name, '')
                continue
            text = environ[name]
        check_variable(name, text)
        found[name] = text
    return found


def _blocks(text, key):
    """The lines of each block a key opens (key: alone or after '- ', an anchor allowed), by indentation: a light
    reading of the YAML a pipeline file is written in, no YAML library (setup runs on a plain Python)."""
    lines = text.splitlines()
    opener = re.compile(rf'^(\s*)(?:-\s+)?{key}:\s*(?:&\S+)?\s*$')
    for index, line in enumerate(lines):
        match = opener.match(line)
        if not match:
            continue
        indent, block = len(match[1]), []
        for following in lines[index + 1:]:
            if not following.strip() or following.lstrip().startswith('#'):
                continue
            if len(following) - len(following.lstrip()) <= indent:
                break
            block.append(following)
        yield block


def declared_variables(directory):
    """The variable names the project's own pipeline files declare, setup's own and reserved ones left out: every
    `- name: X` of a variables: list in bitbucket-pipelines.yml, and every workflow_dispatch input of
    .github/workflows/*.yml (upper-cased, - as _: the job passes it so by the template's convention)."""
    directory = Path(directory)
    names = []
    bitbucket = directory / 'bitbucket-pipelines.yml'
    if bitbucket.is_file():
        for block in _blocks(bitbucket.read_text(errors='replace'), 'variables'):
            names += [match[1] for line in block
                      if (match := re.match(r'^\s*-\s+name:\s*["\']?([A-Za-z_][A-Za-z0-9_]*)["\']?\s*$', line))]
    workflows = directory / '.github' / 'workflows'
    for workflow in sorted(workflows.glob('*.y*ml')) if workflows.is_dir() else ():
        text = workflow.read_text(errors='replace')
        for dispatch in _blocks(text, 'workflow_dispatch'):
            for block in _blocks('\n'.join(dispatch), 'inputs'):
                if not block:
                    continue
                child = len(block[0]) - len(block[0].lstrip())
                names += [match[1].upper().replace('-', '_') for line in block
                          if len(line) - len(line.lstrip()) == child
                          and (match := re.match(r'^\s*([A-Za-z_][A-Za-z0-9_-]*):', line))]
    setup = set(SETUP_VARIABLES) | {'OPERATION', 'ENVIRONMENT'}
    return [name for name in dict.fromkeys(names) if name not in setup and VARIABLE.fullmatch(name)
            and not name.startswith(RESERVED_PREFIXES)]


def script_environment(environment, commit, previous, rollback, ps_version=None, variables=None):
    """What a script after the copy gets: DEPLOY_ENV, DEPLOY_COMMIT, DEPLOY_PREVIOUS_COMMIT (the history's last entry,
    empty on the first deploy), DEPLOY_PREVIOUS_FAILED (1 when that entry failed), DEPLOY_ROLLBACK (1/0), on a
    PrestaShop project DEPLOY_PS_VERSION and DEPLOY_PREVIOUS_PS_VERSION (the last entry's, empty when unknown), and the
    project variables. DEPLOY_CHANGED_FILES, DEPLOY_MIGRATIONS and DEPLOY_TRANSLATIONS come with the run (wrapper)."""
    values = dict(variables or {})
    values.update({'DEPLOY_ENV': environment, 'DEPLOY_COMMIT': commit or '',
                   'DEPLOY_PREVIOUS_COMMIT': (previous or {}).get('commit') or '',
                   'DEPLOY_PREVIOUS_FAILED': '1' if previous and previous.get('failed') else '0',
                   'DEPLOY_ROLLBACK': '1' if rollback else '0'})
    if ps_version is not None:
        values['DEPLOY_PS_VERSION'] = ps_version or ''
        values['DEPLOY_PREVIOUS_PS_VERSION'] = (previous or {}).get('ps_version') or ''
    return values


def environment_values(environment, commit):
    """What a build script gets: DEPLOY_ENV and DEPLOY_COMMIT (empty in ENV=local / ENV=test)."""
    return {'DEPLOY_ENV': environment, 'DEPLOY_COMMIT': commit or ''}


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
