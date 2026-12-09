"""Bring this setup checkout up to the release a project needs, on a build server (make pipeline-deploy).

A project names the oldest setup it runs with (SETUP_MIN_VERSION). On a setup-server worker the shared
checkout belongs to the runner's own account, so a deploy that needs a newer setup does not have to stop:
it fetches the tags and checks out the newest release tag of the same MAJOR version that is new enough
(a MAJOR version changes the project contract: that stays a person's decision), then starts again on it.
Only release tags (vX.Y.Z), only a clean checkout, never on a developer's machine.

It never moves setup back (check_target): a target that does not contain the current commit (an older release, or a
tag beside the branch checked out here) or that lacks a capability the current setup advertises (docker/project.mk
SETUP_CAPABILITIES, what `make setup-capabilities` prints and Server OPS relies on) is refused unless a person allows
it (SETUP_ALLOW_DOWNGRADE=1 for a deploy's self-update, --allow-downgrade here). setup-server's own update can ask the
same question before it moves the checkout:

    python3 docker/setup_self_update.py check <ref> [--allow-downgrade]     exit 0 allowed, 1 refused, 2 not checkable
"""

import argparse
from pathlib import Path
import re
import subprocess
import sys

from project_env_files import DOCKER_ROOT, version_tuple

RELEASE_TAG = re.compile(r'v(\d+\.\d+\.\d+)')
CAPABILITIES = re.compile(r'^SETUP_CAPABILITIES\s*:=(.*)$', re.M)
MAKEFILE = 'docker/project.mk'
FORCE_VARIABLE = 'SETUP_ALLOW_DOWNGRADE'


def git(root, *args, run=subprocess.run):
    return run(['git', '-C', str(root), *args], capture_output=True, text=True, check=True).stdout


def capabilities(root, commit, run=subprocess.run):
    """The capabilities setup at commit advertises (its docker/project.mk SETUP_CAPABILITIES); none without one."""
    result = run(['git', '-C', str(root), 'show', f'{commit}:{MAKEFILE}'], capture_output=True, text=True)
    match = CAPABILITIES.search(result.stdout) if result.returncode == 0 else None
    return set(match[1].split()) if match else set()


def version_at(root, commit, run=subprocess.run):
    """The VERSION file at commit, or '' when absent."""
    result = run(['git', '-C', str(root), 'show', f'{commit}:VERSION'], capture_output=True, text=True)
    return result.stdout.strip() if result.returncode == 0 else ''


def check_target(root, target, force=False, run=subprocess.run):
    """Refuse (ValueError) moving the checkout at root to target when that goes back: target does not contain the
    current commit, lacks a capability the current commit advertises, or carries a lower VERSION. force: a person allowed it."""
    head = git(root, 'rev-parse', '--verify', 'HEAD^{commit}', run=run).strip()
    commit = git(root, 'rev-parse', '--verify', f'{target}^{{commit}}', run=run).strip()
    if force or commit == head:
        return
    ancestor = run(['git', '-C', str(root), 'merge-base', '--is-ancestor', head, commit], capture_output=True, text=True)
    if ancestor.returncode not in (0, 1):
        raise ValueError(f'Cannot tell whether {target} contains {head[:12]}: {ancestor.stderr.strip()}')
    reasons = []
    if ancestor.returncode == 1:
        reasons.append(f'{target} does not contain the current commit {head[:12]} (it is older, or on another line)')
    missing = capabilities(root, head, run) - capabilities(root, commit, run)
    if missing:
        reasons.append(f'{target} lacks {", ".join(sorted(missing))}, which this setup offers (make setup-capabilities)')
    current_version, target_version = version_at(root, head, run), version_at(root, commit, run)
    current_tuple, target_tuple = version_tuple(current_version), version_tuple(target_version)
    if current_tuple is not None and target_tuple is not None and target_tuple < current_tuple:
        reasons.append(f'{target} has VERSION {target_version}, older than the current {current_version}')
    if reasons:
        raise ValueError(f'Refusing to move setup at {root} back to {target}: {"; ".join(reasons)}. Projects and '
                         f'Server OPS may rely on what would be lost; a person can allow it ({FORCE_VARIABLE}=1 for a '
                         'deploy, --allow-downgrade for setup_self_update.py check)')


def newest_release(tags, current, wanted):
    """The newest vX.Y.Z of current's MAJOR that is at least wanted; None when there is none."""
    major = version_tuple(current)[0]
    fitting = [(version_tuple(match[1]), tag) for tag in tags if (match := RELEASE_TAG.fullmatch(tag))
               and version_tuple(match[1])[0] == major and version_tuple(match[1]) >= version_tuple(wanted)]
    return max(fitting)[1] if fitting else None


def update_setup(wanted, root=None, run=subprocess.run, force=False):
    """Check out the release tag a project needs; returns (previous version, tag). ValueError when it cannot, or when
    the tag would move setup back (check_target; force: a person allowed it)."""
    root = root or DOCKER_ROOT.parent
    if git(root, 'status', '--porcelain', '--untracked-files=no', run=run).strip():
        raise ValueError(f'{root} has local changes; setup is not updated over them')
    current = (root / 'VERSION').read_text().strip()
    if version_tuple(current) is None:
        raise ValueError(f'{root}/VERSION is not a version ({current!r})')
    if version_tuple(wanted)[0] > version_tuple(current)[0]:
        raise ValueError(f'The project needs setup {wanted}, a new MAJOR version (the setup here is {current}): '
                         f'update it by hand (setup-server: bin/update --setup-ref v{wanted})')
    git(root, 'fetch', '--quiet', '--tags', 'origin', run=run)
    tag = newest_release(git(root, 'tag', '--list', 'v*', run=run).split(), current, wanted)
    if not tag:
        raise ValueError(f'No setup release tag v{version_tuple(current)[0]}.x is {wanted} or newer at origin: '
                         'tag one first')
    check_target(root, tag, force, run)
    git(root, 'checkout', '--quiet', '--detach', tag, run=run)
    return current, tag


def main(argv=None):
    parser = argparse.ArgumentParser(description='Would moving this setup checkout to REF move it back?')
    sub = parser.add_subparsers(dest='command', required=True)
    check = sub.add_parser('check', help='exit 0 when REF contains the current commit and every capability it offers')
    check.add_argument('ref')
    check.add_argument('--allow-downgrade', action='store_true', help='a person allows moving back')
    check.add_argument('--root', type=Path, default=DOCKER_ROOT.parent, help='the setup checkout (default: this one)')
    args = parser.parse_args(argv)
    try:
        check_target(args.root, args.ref, force=args.allow_downgrade)
    except ValueError as error:
        print(f'setup_self_update: {error}', file=sys.stderr)
        return 1
    except subprocess.CalledProcessError as error:
        print(f'setup_self_update: {(error.stderr or "").strip() or error}', file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())
