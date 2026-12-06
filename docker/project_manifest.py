"""tests/project.json: what a project takes from the shared test framework (tests/test-framework, a git submodule; a
test session's E2E_FRAMEWORK_DIRECTORY).

    {"schema": 1, "mocks": ["everypay", "dpd"], "seeds": ["core", "preverypay", "dpdbaltics"]}

- mocks: shared stub sets, each a directory test-framework/mocks/<set>/ (project_mock loads them before the project's
  own MOCKS_DIRECTORY sets);
- seeds: the shared ENV=test seeds that run: "core" is test-framework/core/seed/*.sql (PrestaShop core settings every
  project needs), any other name a module, test-framework/modules/<module>/seed/*.sql. database_import runs them after
  integrations/ and before the project's test/ scripts: core first, then the modules in the manifest's order, each
  seed's files sorted. A seed's seed/sentinels.json holds the isolation sentinels it guarantees
  (project_autotest_check adds them to the project's). One mechanism for both: only the directory differs.

Nothing is taken that the manifest does not name (no "load everything"); a name the framework does not have is an
error. Other keys belong to the framework (its runner/project.schema.json describes the whole file) and are not read
here. No manifest: nothing shared. setup's e2e runner hands this same file, as is, to the framework's kit
(project_e2e.stage_manifest -> <work>/project.json, test-framework-v2).
"""
import json
import re
from pathlib import Path

MANIFEST = 'tests/project.json'
FRAMEWORK = 'tests/test-framework'
SCHEMA = 1
SET_NAME = re.compile(r'[a-z0-9]+(?:-[a-z0-9]+)*')
MODULE_NAME = re.compile(r'[a-z0-9_]+')
SENTINELS = 'sentinels.json'
# The seed name of test-framework/core/seed/; every other seed name is a module (modules/<module>/seed/).
CORE = 'core'


def framework_directory(project):
    """The shared test framework: a test session's E2E_FRAMEWORK_DIRECTORY, else the project's tests/test-framework."""
    session = getattr(project, 'session', None)
    return Path(session['framework']) if session else Path(project.directory) / FRAMEWORK


def names(data, key, pattern, what):
    value = data.get(key, [])
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueError(f'{MANIFEST}: "{key}" must be a list of {what} names')
    for item in value:
        if not pattern.fullmatch(item):
            raise ValueError(f'{MANIFEST}: "{key}": "{item}" is not a {what} name')
    repeated = sorted({item for item in value if value.count(item) > 1})
    if repeated:
        raise ValueError(f'{MANIFEST}: "{key}" names {", ".join(repeated)} more than once')
    return value


def load(project):
    """{'mocks': [...], 'seeds': [...]} of tests/project.json, validated; both empty without the file."""
    path = Path(project.directory) / MANIFEST
    if path.is_symlink():
        raise ValueError(f'{MANIFEST} must not be a link')
    if not path.is_file():
        return {'mocks': [], 'seeds': []}
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except ValueError as error:
        raise ValueError(f'{MANIFEST} is not valid JSON: {error}') from None
    if not isinstance(data, dict):
        raise ValueError(f'{MANIFEST} must be a JSON object')
    if data.get('schema') != SCHEMA:
        raise ValueError(f'{MANIFEST}: "schema" must be {SCHEMA} (this setup reads manifest schema {SCHEMA})')
    return {'mocks': names(data, 'mocks', SET_NAME, 'shared stub set'),
            'seeds': names(data, 'seeds', MODULE_NAME, 'module')}


def inside(path, root, what):
    """path, refused when it is a link or leaves root."""
    if path.is_symlink():
        raise ValueError(f'{what}: links are not allowed')
    if not path.resolve().is_relative_to(root.resolve()):
        raise ValueError(f'{what} must lie inside {root}')
    return path


def require_framework(project, manifest):
    framework = framework_directory(project)
    if (manifest['mocks'] or manifest['seeds']) and not framework.is_dir():
        raise ValueError(f'{MANIFEST} names shared stub sets or seeds, but there is no {framework} '
                         f'(git submodule update --init {FRAMEWORK})')
    return framework


def shared_mock_sets(project):
    """[(name, directory)] of the shared stub sets the manifest names, in its order."""
    manifest = load(project)
    framework = require_framework(project, manifest)
    root = framework / 'mocks'
    found = []
    for name in manifest['mocks']:
        directory = root / name
        if not directory.is_dir() and not directory.is_symlink():
            known = sorted(path.name for path in root.iterdir() if path.is_dir()) if root.is_dir() else []
            raise ValueError(f'{MANIFEST} mocks: test-framework has no shared stub set "{name}" '
                             f'(mocks/ has: {", ".join(known) or "none"})')
        found.append((name, inside(directory, root, f'test-framework mocks/{name}')))
    return found


def seed_directory(framework, name):
    """test-framework's directory of a seed name: core/seed/ for "core", else modules/<module>/seed/."""
    return framework / CORE / 'seed' if name == CORE else framework / 'modules' / name / 'seed'


def seed_origin(framework, path):
    """The seed name a file of test-framework belongs to ("core" or the module), else None."""
    resolved, root = Path(path).resolve(), Path(framework).resolve()
    parts = resolved.relative_to(root).parts if resolved.is_relative_to(root) else ()
    if parts[:2] == (CORE, 'seed'):
        return CORE
    if len(parts) > 2 and parts[0] == 'modules' and parts[2] == 'seed':
        return parts[1]
    return None


def shared_seeds(project):
    """[(seed name, [sql files, sorted])] of the seeds the manifest names: core first, then the modules in its order."""
    manifest = load(project)
    framework = require_framework(project, manifest)
    found = []
    for name in sorted(manifest['seeds'], key=lambda item: item != CORE):
        directory = seed_directory(framework, name)
        where = f'test-framework {directory.relative_to(framework)}'
        files = sorted(directory.glob('*.sql')) if directory.is_dir() else []
        if not files:
            what = 'core seed' if name == CORE else f'shared seed for module "{name}"'
            raise ValueError(f'{MANIFEST} seeds: test-framework has no {what} ({directory.relative_to(framework)}/*.sql)')
        inside(directory, framework / (CORE if name == CORE else 'modules'), where)
        found.append((name, [inside(path, directory, f'{where}/{path.name}').resolve() for path in files]))
    return found


def shared_sentinels(project):
    """[(seed name, [sentinel dicts])] of the declared seeds' seed/sentinels.json (a seed may have none)."""
    found = []
    framework = framework_directory(project)
    for module, files in shared_seeds(project):
        path = files[0].parent / SENTINELS
        if not path.exists() and not path.is_symlink():
            continue
        where = f'test-framework {seed_directory(framework, module).relative_to(framework)}/{SENTINELS}'
        inside(path, files[0].parent, where)
        try:
            data = json.loads(path.read_text(encoding='utf-8'))
        except ValueError as error:
            raise ValueError(f'{where} is not valid JSON: {error}') from None
        if not isinstance(data, list) or not all(isinstance(item, dict) for item in data):
            raise ValueError(f'{where} must be a list of sentinels')
        found.append((module, data))
    return found
