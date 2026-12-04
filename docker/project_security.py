"""make security-sqlmap: sqlmap against the isolated ENV=test shop only.

The gate is the one PHPUnit and e2e use (project_testing.test_project): ENV=local or ENV=test, ENV=test prepared and
on its own database; STAGE, LIVE and the extra environments are refused before anything runs. The host is never the
caller's: every request goes to ENV=test's own DOMAIN on ENV=test's Compose network, and the targets file only
gives paths, parameters and POST bodies (a full URL in it must name that same host). The options are fixed here:
no --os-*, no file read/write, no dumping, no crawling, no redirects; the container runner checks the plan again.
"""
from dataclasses import dataclass
import json
from pathlib import Path
import re
import shlex
from urllib.parse import urlsplit

TARGETS = 'security/sqlmap-targets.txt'
# Moderate and bounded: level 2 adds cookies/headers to the tested places, risk 1 never sends OR-based payloads that
# could change many rows; every technique, time-based with a 3 s delay; one thread and a pause between requests.
OPTIONS = ('--batch', '--level=2', '--risk=1', '--technique=BEUST', '--time-sec=3', '--flush-session', '--threads=1',
           '--delay=0.2', '--timeout=15', '--retries=1', '--ignore-redirects', '--disable-coloring', '--skip-waf',
           '--answers=follow=N')
# What a plan may never contain (the runner refuses it too): OS access, files, dumps, shells, crawling, other hosts.
FORBIDDEN = re.compile(r'^--(os-|file-|dump|sql-shell|sql-query|sql-file|reg-|priv-esc|crawl|forms|proxy|tor|'
                       r'eval|tamper|shell|purge|update|wizard|search|common-|all\b|passwords|users|schema)')
PARAMETER = re.compile(r'[A-Za-z0-9_.\[\]-]{1,64}')
PATH = re.compile(r'/[^\s#]*')
BODY = re.compile(r'[^\s]*')
EXAMPLE = ('# config/security/sqlmap-targets.txt: one request per line, relative to the ENV=test shop.\n'
           '#   [GET|POST] /path?query [POST body] [@ param,param]   (@ limits the tested parameters)\n'
           '/index.php?controller=search&s=test @ s\n'
           'POST /module/prdemo/ajax action=add&id_product=1 @ id_product\n')


@dataclass
class Target:
    method: str
    path: str
    data: str
    parameters: tuple


def parse_targets(text, host):
    """[Target] of a targets file; refuses a URL on another host than ENV=test's."""
    targets = []
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith('#'):
            continue
        line, _, limit = line.partition(' @ ')
        words = line.split()
        method = 'GET'
        if words and words[0].upper() in ('GET', 'POST'):
            method = words.pop(0).upper()
        if not words or len(words) > 2:
            raise ValueError(f'{TARGETS}:{number}: [GET|POST] /path?query [POST body] [@ param,param]')
        location, data = words[0], words[1] if len(words) == 2 else ''
        if '://' in location:
            url = urlsplit(location)
            if url.scheme not in ('http', 'https') or url.hostname != host or url.username or url.password:
                raise ValueError(f'{TARGETS}:{number}: {url.hostname or location} is not the isolated ENV=test host '
                                 f'({host}); sqlmap runs only against ENV=test, never STAGE, LIVE or another host')
            location = url.path + (f'?{url.query}' if url.query else '')
        if not PATH.fullmatch(location) or '..' in location.split('?')[0].split('/'):
            raise ValueError(f'{TARGETS}:{number}: the path must start with / (no spaces, no ..)')
        if data and (method != 'POST' or not BODY.fullmatch(data)):
            raise ValueError(f'{TARGETS}:{number}: a body goes with POST, without spaces')
        parameters = tuple(p.strip() for p in limit.split(',') if p.strip())
        if any(not PARAMETER.fullmatch(p) for p in parameters):
            raise ValueError(f'{TARGETS}:{number}: parameter names are letters, digits, _ . [ ] -')
        targets.append(Target(method, location, data, parameters))
    if not targets:
        raise ValueError(f'{TARGETS} lists no request')
    return targets


def command(host, target):
    """sqlmap's arguments for one target (the runner adds the program and the output directory). ENV=test always
    serves HTTPS (TEST_TLS mkcert or self-signed; sqlmap does not check the certificate)."""
    arguments = ['-u', f'https://{host}{target.path}', *OPTIONS]
    if target.method == 'POST':
        arguments += ['--method=POST', f'--data={target.data}']
    if target.parameters:
        arguments.append('-p' + ','.join(target.parameters))
    return arguments


def check_plan(plan, host):
    """The same rules the runner applies in the container: one host, fixed options, nothing forbidden."""
    for arguments in plan:
        if arguments[:1] != ['-u'] or urlsplit(arguments[1]).hostname != host:
            raise ValueError(f'sqlmap plan: every request must go to {host}')
        for argument in arguments[2:]:
            if FORBIDDEN.match(argument):
                raise ValueError(f'sqlmap plan: {argument} is not allowed')


def sqlmap(project, targets=None, dry=False):
    from project_testing import test_project
    test = test_project(project)  # refuses anything but the prepared, separate ENV=test
    if test.environment != 'test':
        raise ValueError('make security-sqlmap runs only against the isolated ENV=test')
    host = test.settings['DOMAIN']
    if project.environment == 'local' and host == project.settings['DOMAIN']:
        raise ValueError('ENV=test must have its own DOMAIN; refusing to send sqlmap to the local shop')
    if 'sqlmap' not in test.services:
        raise ValueError('Add sqlmap to SERVICES (env/common.env): its container runs on ENV=test\'s network')
    source = Path(targets) if targets else Path(project.process_env['PROJECT_CONFIG_DIRECTORY']) / TARGETS
    if not source.is_file():
        raise ValueError(f'{source} is missing. Example:\n{EXAMPLE}')
    plan = [command(host, target) for target in parse_targets(source.read_text(), host)]
    check_plan(plan, host)
    if dry:
        print(f'make security-sqlmap: {len(plan)} requests against ENV=test ({host}), nothing sent (dry=1):')
        for arguments in plan:
            print('  sqlmap ' + shlex.join(arguments))
        return 0
    output = Path(test.process_env['PROJECT_DATA_DIRECTORY']) / 'sqlmap'
    output.mkdir(parents=True, exist_ok=True)
    (output / 'plan.json').write_text(json.dumps({'host': host, 'requests': plan}, indent=1))
    test.run(['run', '--rm', '--no-deps', 'sqlmap', 'setup-sqlmap', '/sqlmap/out/plan.json'], profiles='sqlmap')
    return 0
