"""The host tools setup runs: gitleaks and oxlint in the pre-commit (staged_checks.py), gitleaks and jscpd in make test
kind=secrets / kind=duplicates (project_test_kinds.py). Pinned, in .tools/ of the setup checkout, shared by every
project on this machine; the versions match GITLEAKS_VERSION and JSCPD_VERSION in docker/.env.

make setup (ENV=local) and make git-hooks fetch them from their GitHub releases when the version there differs, check
each archive against the sha256 below (a mismatch writes nothing) and unpack the one binary. Linux and macOS, x64 and
arm64; elsewhere the hook skips the tool with a warning. To move a version: new version, URL and sha256 values (the
release's checksums file or the asset digest), then make git-hooks."""

import hashlib
import os
from pathlib import Path
import platform
import subprocess
import tarfile
import tempfile

TOOLS_DIR = Path(__file__).resolve().parents[1] / '.tools'
TOOLS = {
    'gitleaks': {
        'version': '8.30.1',
        'url': 'https://github.com/gitleaks/gitleaks/releases/download/v8.30.1/gitleaks_8.30.1_{asset}.tar.gz',
        'member': 'gitleaks',
        'assets': {
            ('Linux', 'x64'): ('linux_x64', '551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb'),
            ('Linux', 'arm64'): ('linux_arm64', 'e4a487ee7ccd7d3a7f7ec08657610aa3606637dab924210b3aee62570fb4b080'),
            ('Darwin', 'x64'): ('darwin_x64', 'dfe101a4db2255fc85120ac7f3d25e4342c3c20cf749f2c20a18081af1952709'),
            ('Darwin', 'arm64'): ('darwin_arm64', 'b40ab0ae55c505963e365f271a8d3846efbc170aa17f2607f13df610a9aeb6a5'),
        },
    },
    'jscpd': {
        'version': '5.4.3',
        'url': 'https://github.com/kucherenko/jscpd/releases/download/v5.4.3/jscpd-{asset}.tar.gz',
        'member': 'jscpd',
        'assets': {
            ('Linux', 'x64'): ('linux-x64-gnu', 'a19d719331b21a047a7537f982566dabcf6d6e5f51581c3b80d9c420979cc92c'),
            ('Linux', 'arm64'): ('linux-arm64-gnu', '221a62a254ab4cc42f26e076943ca79ecd311ae41646a76a08e4b790ed8c5fbe'),
            ('Darwin', 'x64'): ('darwin-x64', '7e5b81a0b30f1d261bf9cd8d8e72be43f0ce55a54a9374f1111123bb29362362'),
            ('Darwin', 'arm64'): ('darwin-arm64', 'e119c4c5388118ad348a799c478589f7ad0fa707c0b7c819d6febc94f6f98522'),
        },
    },
    'oxlint': {
        'version': '1.97.0',
        'url': 'https://github.com/oxc-project/oxc/releases/download/oxlint_v1.97.0/oxlint-{asset}.tar.gz',
        'member': 'oxlint-{asset}',
        'assets': {
            ('Linux', 'x64'): ('x86_64-unknown-linux-gnu', '4bec99880b5826776df4e1bf46f51c80258bd4807281e4bd6a0dba4212dbcef2'),
            ('Linux', 'arm64'): ('aarch64-unknown-linux-gnu', '53c4403774bf89b65b9cfd28de9a8566ebd62a3ed0fba13bcc62696adc50a6fc'),
            ('Darwin', 'x64'): ('x86_64-apple-darwin', 'ab521295666909850486bb288c61016cf783151c101de8f38ec3c9ed9f2b45db'),
            ('Darwin', 'arm64'): ('aarch64-apple-darwin', '4db3dcb0bf7e0b615a693187382798768b30978192ab94660efba1eec1e19035'),
        },
    },
}


def machine():
    arch = {'x86_64': 'x64', 'amd64': 'x64', 'aarch64': 'arm64', 'arm64': 'arm64'}.get(platform.machine().lower(), '')
    return platform.system(), arch


def ensure_tool(name, spec, system, arch, directory=TOOLS_DIR):
    """One tool at its pinned version in directory; returns what happened."""
    binary = directory / name
    try:
        current = subprocess.run([str(binary), '--version'], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        current = ''
    if spec['version'] in current:
        return f'{name} {spec["version"]}'
    if (system, arch) not in spec['assets']:
        return f'{name} skipped ({system} {arch})'
    asset, sha256 = spec['assets'][(system, arch)]
    with tempfile.TemporaryDirectory() as temporary:
        archive = Path(temporary) / 'tool.tar.gz'
        subprocess.run(['curl', '-fsSL', '--max-time', '180', '-o', str(archive), spec['url'].format(asset=asset)],
                       check=True)
        if hashlib.sha256(archive.read_bytes()).hexdigest() != sha256:
            return f'{name} refused: checksum mismatch'
        with tarfile.open(archive) as tar:
            data = tar.extractfile(spec['member'].format(asset=asset)).read()
    directory.mkdir(parents=True, exist_ok=True)
    partial = binary.with_name(name + '.partial')
    partial.write_bytes(data)
    partial.chmod(0o755)
    os.replace(partial, binary)
    return f'{name} {spec["version"]} installed'


def ensure_tools(directory=TOOLS_DIR):
    """Every tool, one failing not stopping the others or the caller; prints one line."""
    system, arch = machine()
    statuses = []
    for name, spec in TOOLS.items():
        try:
            statuses.append(ensure_tool(name, spec, system, arch, directory))
        except Exception as error:  # a download problem must not stop make setup
            statuses.append(f'{name} failed: {error}')
    print(f'Pre-commit tools in {directory}: ' + ', '.join(statuses) + '.')
    return statuses
