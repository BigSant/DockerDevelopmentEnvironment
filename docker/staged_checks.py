"""pre-commit checks of what a commit adds (git_hooks.py runs them): gitleaks for secrets, oxlint for JavaScript.

Both look at the staged changes only, never at the history or the whole tree (that is CI's): gitleaks scans the
staged diff; oxlint lints the staged JavaScript files of the shop scope and stops the commit only for an error on a
line the commit adds or changes, so what was there before never blocks it. Both tools are pinned binaries in .tools/
of the setup checkout (hook_tools.py, fetched by make setup and make git-hooks); a missing one is skipped with a
warning.

--config is the environment repository's config/ directory: config/gitleaks/gitleaks.toml and config/oxlint/
(scope.txt, oxlintrc.json) replace setup's defaults in docker/config/. --prefix names the shop folder in this
repository ('' when the repository is the shop); without it oxlint does not run. Run in the work tree being
committed, like gitignore_check.py."""

import argparse
import fnmatch
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys

from hook_tools import TOOLS_DIR

DEFAULTS = Path(__file__).with_name('config')
SCRIPTS = ('.js', '.mjs', '.cjs', '.jsx', '.ts', '.tsx', '.vue')
HUNK = re.compile(r'^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@')


def config_file(config, name):
    """The project's file in config/ of the environment repository, else setup's default."""
    own = Path(config) / name if config else None
    return own if own and own.is_file() else DEFAULTS / name


def git(*args):
    result = subprocess.run(['git', *args], capture_output=True)
    if result.returncode:
        raise ValueError(f'git {args[0]} failed: ' + result.stderr.decode(errors='replace').strip())
    return result.stdout.decode(errors='replace')


def tool(name):
    found = shutil.which(str(TOOLS_DIR / name)) or shutil.which(name)
    if not found:
        print(f'[warn] {name} is not installed: its pre-commit check is skipped (make git-hooks fetches it into '
              f'{TOOLS_DIR}).', file=sys.stderr)
    return found


def gitleaks(config):
    binary = tool('gitleaks')
    if not binary:
        return 0
    result = subprocess.run([binary, 'git', '--pre-commit', '--staged', '--redact', '--verbose', '--no-banner',
                             '--log-level', 'warn', '--config', str(config_file(config, 'gitleaks/gitleaks.toml')), '.'])
    if result.returncode:
        print('Commit stopped: gitleaks found a secret in the staged changes (above, redacted). Take it out of the '
              'code (environment variable or private env file), or allow a false positive with a '
              '"gitleaks:allow" comment on its line. Nothing was committed.', file=sys.stderr)
    return result.returncode


def read_scope(path):
    includes, excludes = [], []
    for raw in Path(path).read_text().splitlines():
        line = raw.split('#', 1)[0].strip()
        if line.startswith('!'):
            excludes.append(line[1:].strip())
        elif line:
            includes.append(line)
    return includes, excludes


def in_scope(relative, includes, excludes):
    """relative (to the shop root) lies under an include glob and matches no ! pattern; the patterns mean what they
    mean in config/semgrep/scope.txt: a path glob, a file or directory name, or a path prefix."""
    parts = relative.split('/')
    if any(fnmatch.fnmatch(relative, p) or fnmatch.fnmatch(parts[-1], p) or relative.startswith(p.rstrip('/') + '/')
           or any(fnmatch.fnmatch(part, p) for part in parts) for p in excludes):
        return False
    return any(fnmatch.fnmatch('/'.join(parts[:n]), p) for p in includes for n in range(1, len(parts) + 1))


def added_lines(diff):
    """{path: {line numbers}} of the lines a git diff -U0 adds or changes, in the new file."""
    lines, path = {}, None
    for line in diff.splitlines():
        if line.startswith('+++ '):
            path = line[6:] if line.startswith('+++ b/') else None
        elif path and (match := HUNK.match(line)):
            start, count = int(match[1]), int(match[2] or 1)
            lines.setdefault(path, set()).update(range(start, start + count))
    return lines


def oxlint(config, prefix):
    staged = [name for name in git('diff', '--cached', '--name-only', '-z', '--diff-filter=ACMR').split('\0') if name]
    includes, excludes = read_scope(config_file(config, 'oxlint/scope.txt'))
    files = [name for name in staged if name.startswith(prefix) and name.endswith(SCRIPTS)
             and in_scope(name[len(prefix):], includes, excludes)]
    if not files:
        return 0
    binary = tool('oxlint')
    if not binary:
        return 0
    # shortcut: oxlint reads the work tree, not the index; a file staged in part is linted as it is on disk.
    result = subprocess.run([binary, '--config', str(config_file(config, 'oxlint/oxlintrc.json')), '--format', 'json',
                             *files], capture_output=True, text=True)
    try:
        diagnostics = json.loads(result.stdout)['diagnostics']
    except (ValueError, KeyError):
        print(result.stdout + result.stderr, file=sys.stderr)
        print('[warn] oxlint gave no report: its pre-commit check is skipped.', file=sys.stderr)
        return 0
    new = added_lines(git('diff', '--cached', '-U0', '--no-color', '--no-ext-diff', '--', *files))
    blocking, other = [], 0
    for item in diagnostics:
        line = item['labels'][0]['span']['line'] if item.get('labels') else None
        if item.get('severity') == 'error' and line in new.get(item.get('filename'), ()):
            blocking.append(f"  {item['filename']}:{line}: {item.get('code') or ''} {item['message']}")
        else:
            other += 1
    if other:
        print(f'oxlint: {other} finding(s) on lines this commit does not change, or warnings (not blocking).',
              file=sys.stderr)
    if blocking:
        print('Commit stopped: oxlint errors on lines this commit adds or changes:\n' + '\n'.join(blocking) + '\n'
              'Fix them, or leave a file out of the check in config/oxlint/scope.txt of the environment repository. '
              'Nothing was committed.', file=sys.stderr)
        return 1
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--config', help="the environment repository's config/ directory")
    parser.add_argument('--prefix', help="the shop folder in this repository ('' for the repository root)")
    args = parser.parse_args(argv)
    status = gitleaks(args.config)
    if args.prefix is not None:
        status = oxlint(args.config, args.prefix) or status
    return 1 if status else 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except ValueError as error:
        print(f'[error] {error}', file=sys.stderr)
        sys.exit(1)
