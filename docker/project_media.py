"""The media set: the shop's own files a test copy's pages show, which the shop repository does not hold.

make media-set ENV=prod|stage|<extra> [set=dev] [file=PATH.tar.gz]
A data set (database/data/<set>, kept in Git) holds the rows of a product sample; the pages of an ENV=test loaded
with it miss the files those rows name: the sample's product images, the category and manufacturer images and
flags, the language packs (translations/<locale>/), the files modules write on the server (DEPLOY_PROTECTED_PATHS).
This copies exactly those from the Deploy target (read only, rsync, as make files-backup does; a files target's
DEPLOY_PATH is the code root) into a tar.gz: the image ids, categories, manufacturers and languages come from the data
set's own files, the paths from this checkout's settings (MEDIA_SET_PATHS adds a project's own; MEDIA_SET_EXCLUDE
leaves out what they would take: a path such as img/cms/Blog/ or img/*.png, or a name at any depth such as *.mp4).
Without a data set of that name (a project whose test database is a server backup, e.g. set=stage for
test-prepare backup=<a STAGE backup>) the set holds the paths alone: MEDIA_SET_PATHS (e.g. "img/p/ img/c/") and
DEPLOY_PROTECTED_PATHS; with neither a data set nor a path it is refused.
Never copied: PHP and other executable or configuration files
(*.php, .htaccess, .env*, keys, config/, app/config/, var/), links, anything outside the named paths; no placeholder
is made for a file the target lacks. At most MEDIA_SET_MB (1024) MB of files, else nothing is written. A mirror
beside the archive (.media-<set>-<env>/) makes the next run transfer only what changed; the archive is renamed into
place when complete, and <file>.json beside it says what it holds (data_set: whether a data set chose the sample).

make test-prepare set=dev|backup=FILE media=PATH.tar.gz
Extracts such an archive's regular files into ENV=test's copy of the shop after the copy is refreshed (they replace
what is there; the same exclusions apply again, nothing else is touched).
"""

from datetime import datetime, timezone
from fnmatch import fnmatchcase
import json
import os
from pathlib import Path
import re
import subprocess
import tarfile
import tempfile

from project_environments import is_server

SETTING = 'MEDIA_SET_PATHS'
LIMIT_SETTING = 'MEDIA_SET_MB'
EXCLUDE_SETTING = 'MEDIA_SET_EXCLUDE'
DEFAULT_LIMIT_MB = 1024
VANISHED = 24  # rsync: some source files vanished while it ran
CHUNK = 1024 * 1024
# Never part of a media set, whatever a path names: code, server configuration, secrets, caches.
EXCLUDED_NAMES = ('*.php', '*.phtml', '*.phar', '*.inc', '*.sh', '.htaccess', '.htpasswd', '.user.ini', '.env*',
                  '*.pem', '*.key', '*.p12', '*.pfx', '*.crt', '*.sql', '*.sql.gz', '.git')
EXCLUDED_ROOTS = ('config', 'app/config', 'var', 'cache', 'vendor')
ROW = re.compile(r"'((?:[^'\\]|\\.)*)'|NULL")
INSERT = re.compile(r'^INSERT INTO `([^`]+)` \((.*)\) VALUES$')
LOCALE = re.compile(r'[a-z]{2,3}-[A-Z]{2}')


def dataset_rows(directory, wanted):
    """{table: [{column: value}]} of the data set files for the tables wanted names ({table: (columns)})."""
    found = {table: [] for table in wanted}
    for path in sorted(Path(directory).glob('*.sql')):
        table = columns = None
        with open(path, encoding='utf-8', errors='replace') as handle:
            for line in handle:
                line = line.rstrip('\n')
                header = INSERT.match(line)
                if header:
                    table = header[1] if header[1] in wanted else None
                    columns = [name.strip().strip('`') for name in header[2].split(',')] if table else None
                    continue
                if table and line.startswith('('):
                    values = [None if match[0] == 'NULL' else re.sub(r'\\(.)', r'\1', match[1])
                              for match in ROW.finditer(line)]
                    if len(values) == len(columns):
                        row = dict(zip(columns, values))
                        found[table].append({column: row.get(column) for column in wanted[table]})
                    if line.endswith(';'):
                        table = None
    return found


def image_folder(identifier):
    return '/'.join(identifier)


def prestashop_patterns(project, directory):
    """The data set's media as anchored rsync patterns, and what they count."""
    from database_registry import prefix
    p = prefix(project)
    rows = dataset_rows(directory, {f'{p}image': ('id_image',), f'{p}category': ('id_category',),
                                    f'{p}manufacturer': ('id_manufacturer',), f'{p}lang': ('id_lang', 'locale')})
    numbers = lambda table, column: sorted({row[column] for row in rows[f'{p}{table}'] if (row[column] or '').isdigit()},
                                           key=int)
    images, categories = numbers('image', 'id_image'), numbers('category', 'id_category')
    manufacturers, languages = numbers('manufacturer', 'id_manufacturer'), numbers('lang', 'id_lang')
    locales = sorted({row['locale'] for row in rows[f'{p}lang'] if LOCALE.fullmatch(row['locale'] or '')})
    patterns = [f'/img/p/{image_folder(number)}/{number}[-.]*' for number in images]
    patterns += [f'/img/c/{number}[-_.]*' for number in categories]
    patterns += [f'/img/m/{number}[-_.]*' for number in manufacturers]
    patterns += [f'/img/l/{number}.*' for number in languages]
    patterns += [f'/translations/{locale}/' for locale in locales]
    counts = {'images': len(images), 'categories': len(categories), 'manufacturers': len(manufacturers),
              'languages': locales}
    return patterns, counts


def has_dataset(project, dataset):
    """Whether the data set exists (database/data/<set>/ holds .sql files); a project without database as code has
    none. The name is checked either way."""
    from database_dataset import SET_NAME, dataset_directory
    if not SET_NAME.fullmatch(dataset or ''):
        raise ValueError('Name the media set with set=dev (letters, digits, _ and -)')
    try:
        directory = dataset_directory(project, dataset)
    except ValueError:
        return False  # DATABASE_AS_CODE=off: no data sets
    return directory.is_dir() and any(directory.glob('*.sql'))


def media_patterns(project, dataset):
    """(rsync patterns anchored at the code root, counts, the patterns the .json lists) of a media set: a data set's
    media plus the named paths, or the named paths alone when there is no data set of that name."""
    from database_dataset import dataset_directory, dataset_files
    from project_deploy import code_tree_patterns
    from project_prestashop import is_prestashop
    paths = code_tree_patterns(project, 'DEPLOY_PROTECTED_PATHS') + code_tree_patterns(project, SETTING)
    patterns, counts = [], {}
    if has_dataset(project, dataset):
        dataset_files(project, dataset)  # its files are regular files
        if is_prestashop(project):
            patterns, counts = prestashop_patterns(project, dataset_directory(project, dataset))
        counts['data_set'] = True
    elif paths:
        counts['data_set'] = False
    else:
        raise ValueError(f'Nothing to copy for media set {dataset}: there is no data set {dataset} '
                         f'(database/data/{dataset}/, make db-dataset set={dataset}) and DEPLOY_PROTECTED_PATHS and '
                         f'{SETTING} are empty (e.g. {SETTING}="img/p/ img/c/ img/m/" in env/common.env)')
    sample = set(patterns) - {pattern for pattern in patterns if pattern.startswith('/translations/')}
    patterns += paths
    if not patterns:
        raise ValueError(f'Nothing to copy: the data set names no media and DEPLOY_PROTECTED_PATHS and {SETTING} are '
                         f'empty (e.g. {SETTING}="var/uploads/" in env/common.env)')
    patterns = list(dict.fromkeys(patterns))
    return patterns, counts, [pattern for pattern in patterns if pattern not in sample]


def exclude_patterns(project):
    """MEDIA_SET_EXCLUDE as rsync patterns: an entry with a / is a code tree path anchored at the code root, as in
    MEDIA_SET_PATHS (img/cms/Blog/ a directory, img/*.png the files of one); one without is a name at any depth (*.mp4)."""
    from project_deploy import PROTECTED_PATH
    patterns = []
    for entry in (project.settings.get(EXCLUDE_SETTING) or '').split():
        parts = entry.strip('/').split('/')
        if not PROTECTED_PATH.fullmatch(entry) or any(part in ('', '.', '..') for part in parts) or \
                not parts[0].strip('*'):
            raise ValueError(f'{EXCLUDE_SETTING} entry is not a plain path inside the code tree or a file name: {entry!r} '
                             '(e.g. img/cms/Blog/ for a directory, img/*.png for files, *.mp4 for a name anywhere)')
        patterns.append('/' + entry.lstrip('/') if '/' in entry else entry)
    return list(dict.fromkeys(patterns))


def filter_rules(patterns, excludes=()):
    """rsync merge-file rules: the exclusions first (setup's, then MEDIA_SET_EXCLUDE), then every pattern with the
    directories on its way."""
    rules = [f'- {name}' for name in EXCLUDED_NAMES] + [f'- /{root}/' for root in EXCLUDED_ROOTS]
    rules += [f'- {pattern}' for pattern in excludes]
    seen = set()
    for pattern in patterns:
        parts = pattern.strip('/').split('/')
        steps = ['/' + '/'.join(parts[:depth]) + '/' for depth in range(1, len(parts))]
        steps.append('/' + '/'.join(parts) + ('/***' if pattern.endswith('/') else ''))
        for step in steps:
            if step not in seen:
                seen.add(step)
                rules.append(f'+ {step}')
    return rules + ['- *']


def excluded(name):
    """Whether a code tree path is one a media set never holds (as filter_rules leaves it out)."""
    parts = name.split('/')
    return any(fnmatchcase(part, pattern) for part in parts for pattern in EXCLUDED_NAMES) or \
        any(name == root or name.startswith(root + '/') for root in EXCLUDED_ROOTS)


def limit_bytes(project):
    value = str(project.settings.get(LIMIT_SETTING) or DEFAULT_LIMIT_MB)
    if not value.isdigit() or not 1 <= int(value) <= 102400:
        raise ValueError(f'{LIMIT_SETTING} is a number of megabytes (1–102400)')
    return int(value) * 1048576


def tree_size(mirror):
    files = size = 0
    for directory, _, entries in os.walk(mirror):
        for name in entries:
            path = Path(directory) / name
            if path.is_file() and not path.is_symlink():
                files += 1
                size += path.stat().st_size
    return files, size


def build_media_set(project, dataset='dev', destination=None):
    from project_deploy import code_path
    from project_files import size_text, write_archive
    from project_release import release_settings
    from project_storage import require_space
    from project_target import deploy_target
    environment = project.environment
    if not is_server(environment):
        raise ValueError('media-set copies a server environment\'s files: ENV=prod, stage or one STAGE_ENVIRONMENTS lists')
    patterns, counts, listed = media_patterns(project, dataset)
    excludes = exclude_patterns(project)
    limit = limit_bytes(project)
    _, deploy_path = release_settings(project, remote=False)
    target = Path(destination).expanduser().absolute() if destination else (
        project.directory / '.generated/media' / f'{dataset}.tar.gz')
    if not target.name.endswith('.tar.gz'):
        raise ValueError('The media set destination must end in .tar.gz')
    if target.is_symlink():
        raise ValueError(f'{target} is a symlink; remove it')
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    require_space(project, target.parent)
    mirror = target.parent / f'.media-{dataset}-{environment}'
    if mirror.is_symlink():
        raise ValueError(f'{mirror} is a symlink; remove it')
    mirror.mkdir(mode=0o700, exist_ok=True)
    source = deploy_target(project)
    path = code_path(project, deploy_path)
    if counts['data_set']:
        print(f'==> media set {dataset} from {source.label}{path}: {counts.get("images", 0)} product images, '
              f'{counts.get("categories", 0)} categories, {counts.get("manufacturers", 0)} manufacturers, '
              f'languages {" ".join(counts.get("languages", [])) or "-"}, {len(patterns)} paths', flush=True)
    else:
        print(f'==> media set {dataset} from {source.label}{path}: no data set {dataset}, the named paths alone '
              f'({SETTING}, DEPLOY_PROTECTED_PATHS): {" ".join(listed)}', flush=True)
    if excludes:
        print(f'    left out ({EXCLUDE_SETTING}): {" ".join(excludes)}', flush=True)
    with tempfile.NamedTemporaryFile('w', dir=target.parent, prefix='.media-filter-', suffix='.txt') as rules:
        rules.write('\n'.join(filter_rules(patterns, excludes)) + '\n')
        rules.flush()
        try:
            source.pull(f'{path}/', f'{mirror}/', '-rt', '--no-links', '--no-devices', '--no-specials', '--delete',
                        '--delete-excluded', '--prune-empty-dirs', f'--max-size={limit}', f'--filter=merge {rules.name}')
        except subprocess.CalledProcessError as error:
            if error.returncode != VANISHED:
                raise ValueError(f'rsync from {source.label}{path} failed (exit {error.returncode}); '
                                 'no media set written') from None
            print('warning: some files vanished on the target while they were copied; the others are in the set')
        finally:
            os.chmod(mirror, 0o700)
    files, size = tree_size(mirror)
    if size > limit:
        smaller = 'make the data set\'s sample smaller' if counts['data_set'] else f'name fewer paths in {SETTING}'
        smaller += f' (or leave more out with {EXCLUDE_SETTING})'
        raise ValueError(f'The media set would hold {size_text(size)}, over {LIMIT_SETTING} '
                         f'({size_text(limit)}); nothing written. Raise it or {smaller}')
    if not files:
        raise ValueError(f'None of the media set\'s {len(patterns)} paths matched a file on the target; nothing written')
    archived, archive_size = write_archive(mirror, target)
    meta = {'set': dataset, 'from': environment, 'created_at': datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
            'files': files, 'bytes': size, 'archive_bytes': archive_size, **counts,
            'paths': listed, 'excluded': excludes}
    temporary = target.with_name(target.name + '.json.tmp')
    temporary.write_text(json.dumps(meta, indent=1, sort_keys=True) + '\n')
    os.chmod(temporary, 0o600)
    os.replace(temporary, target.with_name(target.name + '.json'))
    print(f'Media set {dataset}: {files} files, {size_text(size)} ({size_text(archive_size)} packed) in {target}')
    return target


def extract_media_set(web_directory, archive_path):
    """Write the archive's regular files into the shop copy (never an excluded name, never through a link)."""
    from project_files import size_text
    archive_path = Path(archive_path)
    if not archive_path.is_file() or archive_path.is_symlink():
        raise ValueError(f'media= names no media set file: {archive_path}')
    root = Path(web_directory).resolve()
    written = skipped = size = 0
    with tarfile.open(archive_path, 'r:gz') as archive:
        for member in archive:
            name = member.name.strip('/')
            parts = name.split('/')
            if member.isdir():
                continue
            if not member.isfile() or not name or member.name.startswith('/') or '..' in parts or '.' in parts \
                    or excluded(name):
                skipped += 1
                continue
            target = root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            if not target.parent.resolve().is_relative_to(root) or target.is_symlink():
                skipped += 1
                continue
            with archive.extractfile(member) as source, tempfile.NamedTemporaryFile(dir=target.parent, prefix='.media-',
                                                                                    delete=False) as handle:
                while block := source.read(CHUNK):
                    handle.write(block)
            os.chmod(handle.name, 0o644)
            os.utime(handle.name, (member.mtime, member.mtime))
            os.replace(handle.name, target)
            written += 1
            size += member.size
    print(f'Media set: {written} files ({size_text(size)}) into the test copy'
          + (f'; {skipped} skipped (links, code or configuration)' if skipped else ''), flush=True)
    return written
