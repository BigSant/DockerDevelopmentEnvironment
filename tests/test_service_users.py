"""No container setup starts writes into the project tree as root.

A file a container writes as root into a bind-mounted project directory (data/, .generated/, config/, the shop's
code) cannot be removed by the checkout's owner: a Server OPS session that ran kind=phpstan could not be destroyed
(setup #29). Two generic checks, so a new service or a new `docker run` is held to the rule without being listed:
- every Compose service of docker/docker/ with a writable bind mount of the project tree runs as a project account
  (`user: "${HOST_UID}:${HOST_GID}"`, `${DATABASE_UID…}`, `${APP_UID…}`), unless EXCEPTIONS says why it writes nothing;
- every `docker run` setup's Python starts itself names `--user`, unless it mounts nothing writable.
(A Compose `run` of a service takes the service's user: the first check covers it.)
"""
import ast
from pathlib import Path
import re
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
# A bind source in the project tree: the directories project.py hands Compose, or a path relative to the compose file.
PROJECT_SOURCE = re.compile(r'^\$\{(PROJECT_[A-Z_]+|ROOT_DIRECTORY)\}|^\.\.?/')
PROJECT_ACCOUNT = re.compile(r'^\$\{(HOST|DATABASE|APP)_UID\b')
# Services that start as root with a writable project mount, and why that writes nothing there as root.
EXCEPTIONS = {
    'webserver': 'Apache starts as root to bind its ports and serves the shop tree as its daemon user; it writes '
                 'nothing into the tree',
}


class ComposeLoader(yaml.SafeLoader):
    """yaml.safe_load plus Compose's merge tags (!reset, !override), read as plain values."""


def _tagged(loader, suffix, node):
    if isinstance(node, yaml.MappingNode):
        return loader.construct_mapping(node, deep=True)
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node, deep=True)
    return loader.construct_scalar(node)


ComposeLoader.add_multi_constructor('!', _tagged)


def writable_project_mount(volume):
    """The mount's text when it binds a project directory writable (a variable mode may be rw: writable), else None."""
    if isinstance(volume, dict):
        source = str(volume.get('source', ''))
        if volume.get('type', 'bind') == 'bind' and PROJECT_SOURCE.match(source) and not volume.get('read_only'):
            return source
        return None
    text = str(volume)
    match = re.match(r'^(\$\{[^}]*\}[^:]*|[^:]*):([^:]*)(?::(.*))?$', text)
    if not match or not PROJECT_SOURCE.match(match.group(1)):
        return None
    mode = match.group(3) or ''
    return None if mode == 'ro' or mode.startswith('ro,') else text


def compose_services():
    """{service: (users, writable project mounts)} over every compose file of docker/docker/, merged by name as
    Compose merges overlays."""
    services = {}
    for path in sorted((ROOT / 'docker/docker').rglob('*.yml')):
        data = yaml.load(path.read_text(), ComposeLoader) or {}
        for name, service in (data.get('services') or {}).items():
            if not isinstance(service, dict):
                continue
            users, mounts = services.setdefault(name, ([], []))
            if 'user' in service:
                users.append(str(service['user']))
            mounts += [f'{path.relative_to(ROOT)}: {m}' for m in map(writable_project_mount, service.get('volumes') or []) if m]
    return services


def root_writers():
    return {name: mounts for name, (users, mounts) in compose_services().items()
            if mounts and not any(PROJECT_ACCOUNT.match(user) for user in users)}


def _text(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return ''.join(part.value if isinstance(part, ast.Constant) else '{}' for part in node.values)
    return None


def docker_runs_without_user():
    """file:line of each `docker run` in docker/*.py (an argument list ['docker', 'run', …] or ['run', …] given to a
    docker() helper, or a command string) that mounts something writable and names no --user."""
    found = []
    for path in sorted((ROOT / 'docker').glob('*.py')):
        tree = ast.parse(path.read_text())
        parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
        for node in ast.walk(tree):
            where = f'{path.relative_to(ROOT)}:{getattr(node, "lineno", 0)}'
            if isinstance(node, ast.List) and node.elts:
                items = [_text(element) for element in node.elts]
                parent = parents.get(node)
                helper = isinstance(parent, ast.Call) and isinstance(parent.func, ast.Name) and parent.func.id == 'docker'
                if items[:2] != ['docker', 'run'] and not (items[0] == 'run' and helper):
                    continue
                if '--user' in items or '-u' in items:
                    continue
                mounts = [items[i + 1] for i, item in enumerate(items[:-1]) if item in ('-v', '--volume', '--mount')]
                writable = [m for m in mounts if m is None or not re.search(r'(:ro$|:ro,|\breadonly\b|\bro\b)', m)]
                hidden = [element for element in node.elts if isinstance(element, ast.Starred)]
                if writable or hidden:
                    found.append(where)
            elif (text := _text(node)) and text.startswith('docker run ') and not isinstance(parents.get(node), ast.Expr):
                if '--user' not in text and re.search(r'\s(-v|--volume|--mount)\s', text):
                    found.append(where)
    return found


class ServiceUserTest(unittest.TestCase):
    def test_no_compose_service_writes_into_the_project_tree_as_root(self):
        writers = root_writers()
        unexplained = {name: mounts for name, mounts in writers.items() if name not in EXCEPTIONS}
        self.assertEqual(unexplained, {}, 'these services write into the project tree as root: give them '
                                          'user: "${HOST_UID}:${HOST_GID}" (or say in EXCEPTIONS why they write nothing)')
        self.assertEqual(sorted(set(EXCEPTIONS) - set(writers)), [], 'an exception no longer needed')

    def test_the_tools_that_write_reports_caches_and_code_run_as_the_host_user(self):
        services = compose_services()
        for name in ('php-phpstan', 'php-phpstan-ps', 'php-psalm', 'php-cs', 'php-doctrine-migrations', 'mailpit',
                     'php-lint', 'semgrep', 'sqlmap', 'playwright'):
            with self.subTest(service=name):
                self.assertIn('${HOST_UID}:${HOST_GID}', services[name][0])

    def test_every_docker_run_with_a_writable_mount_names_its_user(self):
        self.assertEqual(docker_runs_without_user(), [])

    def test_the_checks_see_a_root_writer(self):
        self.assertEqual(writable_project_mount('${PROJECT_DATA_DIRECTORY}/x/:/data'), '${PROJECT_DATA_DIRECTORY}/x/:/data')
        self.assertEqual(writable_project_mount('${PROJECT_CONFIG_DIRECTORY}/x/:/c/:${SETUP_X_ACCESS:-ro}'),
                         '${PROJECT_CONFIG_DIRECTORY}/x/:/c/:${SETUP_X_ACCESS:-ro}', 'a variable mode may be rw')
        for read_only in ('${PROJECT_DATA_DIRECTORY}/x/:/data:ro', '/var/run/docker.sock:/var/run/docker.sock',
                          'named-volume:/data', {'type': 'bind', 'source': '${PROJECT_WEB_DIRECTORY}', 'read_only': True}):
            with self.subTest(volume=read_only):
                self.assertIsNone(writable_project_mount(read_only))


if __name__ == '__main__':
    unittest.main()
