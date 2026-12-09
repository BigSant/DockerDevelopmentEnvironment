"""ENV=test's opt-in tmpfs (TEST_TMPFS, project_policy.resolve_test_tmpfs): the e2e copy's caches and test database in
memory instead of on disk.

- cache: one named volume of the local driver's tmpfs type at PrestaShop's var/cache, shared by the services that run
  the shop's PHP on its tree (php-fpm, cron), so a cache one of them clears is cleared for both, as on disk; mode 1777
  (over the shop's own var/cache a tmpfs would be root's, and the ${HOST_UID} user could not create var/cache/prod).
- on: also the database's data directory (/var/lib/mysql, its bind mount left out) and /tmp as tmpfs, owned by the
  service's user.

A tmpfs's pages count against its container's memory, so each service's mem_limit grows by the caps it mounts: a full
tmpfs is a full disk to the program, never an OOM kill. Added before the session overlay renders the model, so a test
session's budget (session-budget.json) includes them. A tmpfs is empty again whenever its container is recreated or
restarted: the test database then has to be loaded again (make test-prepare).
"""
import json

from project_ide import write_overlay
from project_policy import megabytes

CACHE_TARGET = '/var/www/html/var/cache'
SHOP_SERVICES = ('php-fpm', 'cron')
DATABASE_DATA = '/var/lib/mysql'
DATABASE_TMP_MB = 512
MB = 1024 * 1024


def overlay_text(model, settings, name):
    """The Compose overlay of TEST_TMPFS for a rendered ENV=test model, or None when it is off. name: the Compose
    project's name (the volume's prefix, as validate_test_model wants it)."""
    mode = str(settings.get('TEST_TMPFS') or 'off')
    if mode == 'off':
        return None
    cache_mb = int(megabytes(settings['TEST_TMPFS_CACHE_SIZE']))
    lines, cache_used = ['services:'], False
    for service_name, service in sorted(model.get('services', {}).items()):
        volumes = list(service.get('volumes') or [])
        kept, tmpfs, extra_mb = volumes, [], 0
        if service_name in SHOP_SERVICES and any(v.get('target', '').rstrip('/') == '/var/www/html' for v in volumes) \
                and not any(v.get('target', '').rstrip('/') == CACHE_TARGET for v in volumes):
            kept = volumes + [{'type': 'volume', 'source': 'test_tmpfs_cache', 'target': CACHE_TARGET}]
            extra_mb, cache_used = cache_mb, True
        if mode == 'on' and service_name == 'database':
            kept = [v for v in kept if v.get('target', '').rstrip('/') != DATABASE_DATA]
            uid, _, gid = str(service.get('user') or '').partition(':')
            owner = f'uid={uid},gid={gid},mode=0700' if uid.isdigit() and gid.isdigit() else 'mode=1777'
            db_mb = int(megabytes(settings['TEST_TMPFS_DB_SIZE']))
            tmpfs = [*(service.get('tmpfs') or []), f'{DATABASE_DATA}:size={db_mb}m,{owner}', f'/tmp:size={DATABASE_TMP_MB}m,mode=1777']
            extra_mb += db_mb + DATABASE_TMP_MB
        if not extra_mb:
            continue
        # Compose interpolates again when reading this overlay; preserve literal dollars (as project_mounts does).
        lines += [f'  {json.dumps(service_name)}:', '    volumes: !override ' + json.dumps(kept).replace('$', '$$')]
        if tmpfs:
            lines.append('    tmpfs: !override ' + json.dumps(tmpfs))
        memory = int(service['mem_limit']) if str(service.get('mem_limit') or '').isdigit() else 0
        if memory:
            lines.append(f'    mem_limit: {memory + extra_mb * MB}')
    if cache_used:
        lines += ['volumes:', '  test_tmpfs_cache:', f'    name: {json.dumps(name + "-tmpfs-cache")}', '    driver: local',
                  '    driver_opts:', '      type: tmpfs', '      device: tmpfs', f'      o: "size={cache_mb}m,mode=1777"']
    return '\n'.join(lines) + '\n' if len(lines) > 1 else None


def attach_test_tmpfs(project):
    """ENV=test with TEST_TMPFS on or cache: the overlay joins the project's Compose files (nothing in any other
    environment, whose policy resolves TEST_TMPFS to off)."""
    if project.environment != 'test' or str(project.settings.get('TEST_TMPFS') or 'off') == 'off':
        return
    text = overlay_text(project.model(), project.settings, project.name)
    if text:
        project.command += ['-f', str(write_overlay(project, 'test-tmpfs', text.encode()))]
