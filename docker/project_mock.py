"""ENV=test's outside-service simulator: WireMock answers the outside hosts the shop's code calls (a payment gateway, a
courier's label or tracking API), inside the internal test network, so that code runs unchanged - for PHP, cron,
after-load and the tests alike.

- Always on in ENV=test; MOCKS=off (env file) leaves it out: no mock container, no CA, no AUTOTEST_MOCK_* (the
  framework's mock tests then skip).
- Stub sets, two layers: the shared test framework's sets the project names in tests/project.json "mocks"
  (test-framework mocks/<service>/, project_manifest; nothing else of it is loaded), then every project
  MOCKS_DIRECTORY/<service>/ (default tests/mocks, from the environment repository root). Each set has hosts.txt
  (hostnames, one per line), mappings/ (WireMock stub mappings, JSON) and optionally __files/ (response bodies). The
  same name in both: merged, the project winning - its hosts are added; every shared stub gets priority + 1000 (a
  stub's own priority, 1..999, default 5, keeps its order inside its set), so a project stub always beats a shared
  stub for the same request; its __files replace same-named ones. Two services never claim one host. All of it is
  data, checked before anything starts: no proxying to a real host, no webhook (a test sends callbacks itself), sizes
  bounded. A project stub that replaces a shared happy path keeps "requiredScenarioState": "Started", so the shared
  set's error scenarios still answer.
- The service `mock` (docker/mock) joins the project network with every listed host as a network alias: HTTPS 443 with
  a leaf certificate naming them all, HTTP and the admin API on 8080 (http://mock:8080/__admin). A throwaway CA signs
  the leaf and is then deleted (its key never outlives the generation); only ENV=test's PHP trusts it, besides its
  normal bundle (curl.cainfo, openssl.cafile, SSL_CERT_FILE, CURL_CA_BUNDLE). Playwright gets AUTOTEST_MOCK_ADMIN
  (mock:8080), AUTOTEST_MOCK_CA, AUTOTEST_MOCK_HOSTS and AUTOTEST_MOCK_SERVICES (the stub sets loaded); AUTOTEST_MOCK_ADDRESSES, the mock container's attested address,
  comes from make autotest-prepare's stack check (a developer) or session-env.cjs (a session). The framework
  lets its browser reach exactly those hosts, at exactly that address, and runs a mock spec only when its set is loaded.
- Generated: .generated/test/mock/ (the merged mappings and files WireMock reads), .generated/test/mock-ca/ (the CA
  certificate, PHP's bundle and ini), .generated/test/mock-tls/ (the leaf keystore, the mock container's only), and
  .generated/test-mock.yml (the aliases, the fingerprints that recreate the containers when any of it changes, the
  trust and the Playwright values). make test-prepare starts over with a new CA.
- After make e2e: the requests no stub answered (an outside call nobody expected) go to
  .generated/test/results/mock-unmatched.json and a one-line summary; the run's exit stays the tests'.
"""
import hashlib
import json
import re
import shutil
import subprocess
from pathlib import Path

DEFAULT_DIRECTORY = 'tests/mocks'
# The layers' labels: the shared test framework's sets (tests/project.json "mocks"), then the project's.
SHARED_LABEL, SHARED, PROJECT = 'test-framework mocks', 'shared', 'project'
# A shared stub loses to every project stub of the same service: priority + LAYER_BAND.
LAYER_BAND, DEFAULT_PRIORITY = 1000, 5
SERVICE = re.compile(r'[a-z0-9]+(?:-[a-z0-9]+)*')
LABEL = r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?'
HOST = re.compile(rf'{LABEL}(?:\.{LABEL})+')
# Names inside the project or on this machine never go to the simulator: the shop, its services, the host.
RESERVED_SUFFIXES = ('.local', '.localhost', '.internal', '.lan', '.home.arpa')
MAX_SERVICES, MAX_HOSTS, MAX_FILES = 50, 200, 2000
MAX_FILE_BYTES, MAX_TOTAL_BYTES = 8 * 1024 * 1024, 64 * 1024 * 1024
# Keys of a stub mapping that would reach beyond the simulator: a proxy to a real host, a webhook after a request.
REFUSED_KEYS = ('proxyBaseUrl', 'serveEventListeners', 'postServeActions', 'proxyUrlPrefixToRemove')
ADMIN_ADDRESS = 'mock:8080'
CA_TARGET = '/opt/setup/mock-ca'
PLAYWRIGHT_CA_TARGET = '/e2e/mock-ca'
# php-fpm's and cron's PHP_INI_SCAN_DIR (docker/php-fpm, docker/cron) with the mock CA's ini appended.
PHP_INI_SCAN_DIR = ':/opt/setup/runtime/php-policy:/usr/local/etc/php/project.r:/usr/local/etc/php/project.r.env'
SYSTEM_BUNDLES = ('/etc/ssl/certs/ca-certificates.crt', '/etc/pki/tls/certs/ca-bundle.crt', '/etc/ssl/cert.pem')
CERT_DAYS = 30


def enabled(project):
    """MOCKS (on by default): off leaves the simulator out of ENV=test."""
    value = str(project.settings.get('MOCKS') or 'on')
    if value not in ('on', 'off'):
        raise ValueError('MOCKS must be on or off')
    return value == 'on'


def active(project):
    """True in ENV=test with MOCKS on and at least one stub set."""
    return project.environment == 'test' and enabled(project) and bool(service_names(project))


def service_names(project):
    """Every service name with a stub set in one of the layers (layers()), sorted."""
    names = sorted({name for _, _, sets in layers(project) for name in sets})
    if len(names) > MAX_SERVICES:
        raise ValueError(f'mock services: more than {MAX_SERVICES} stub sets')
    return names


def project_directory(project):
    """(label, directory) of the project's MOCKS_DIRECTORY (default tests/mocks); directory None when absent."""
    value = str(project.settings.get('MOCKS_DIRECTORY') or DEFAULT_DIRECTORY).strip().rstrip('/')
    relative = Path(value)
    if not value or relative.is_absolute() or '..' in relative.parts:
        raise ValueError('MOCKS_DIRECTORY must be a path inside the environment repository (relative, no ..)')
    directory = project.directory / relative
    if directory.is_symlink():
        raise ValueError(f'MOCKS_DIRECTORY: {directory} must not be a link')
    return value, (directory if directory.is_dir() else None)


def layers(project):
    """[(label, origin, {set name: directory})] in loading order: the shared sets tests/project.json names (in
    test-framework mocks/), then every set of the project's MOCKS_DIRECTORY. A layer without a set is left out."""
    from project_manifest import shared_mock_sets
    found = []
    shared = dict(shared_mock_sets(project))
    if shared:
        found.append((SHARED_LABEL, SHARED, shared))
    label, directory = project_directory(project)
    own = {}
    for path in sorted(directory.iterdir()) if directory else ():
        if path.name.startswith('.') or not path.is_dir() and not path.is_symlink():
            continue
        if path.is_symlink():
            raise ValueError(f'{label}/{path.name}: links are not allowed')
        if not SERVICE.fullmatch(path.name):
            raise ValueError(f'{label}/{path.name}: not a stub set name (a-z, 0-9, -)')
        own[path.name] = path
    if own:
        found.append((label, PROJECT, own))
    return found


def regular_files(root, label):
    """Every file under root (sorted relative paths), refusing links and anything that is not a file or directory."""
    found = []
    for path in sorted(root.rglob('*')):
        relative = path.relative_to(root)
        if path.is_symlink():
            raise ValueError(f'{label}/{relative}: links are not allowed')
        if path.is_dir():
            continue
        if not path.is_file():
            raise ValueError(f'{label}/{relative}: not a regular file')
        if any(part.startswith('.') for part in relative.parts):
            continue
        found.append(relative)
    return found


def refused_key(value):
    """The first key of REFUSED_KEYS anywhere in a parsed mapping, else None."""
    if isinstance(value, dict):
        for key, item in value.items():
            if key in REFUSED_KEYS:
                return key
            found = refused_key(item)
            if found:
                return found
    elif isinstance(value, list):
        for item in value:
            found = refused_key(item)
            if found:
                return found
    return None


def check_host(host, service):
    if not HOST.fullmatch(host) or len(host) > 253:
        raise ValueError(f'mock service {service}: "{host}" in hosts.txt is not a hostname (lower case, at least one dot)')
    if host.rsplit('.', 1)[-1].isdigit():
        raise ValueError(f'mock service {service}: "{host}" looks like an IP address; list hostnames')
    if host.endswith(RESERVED_SUFFIXES):
        raise ValueError(f'mock service {service}: "{host}" is a local name (the shop and its services are never mocked)')


def stub_mappings(parsed):
    """The stub mappings of one mapping file: a single mapping or {"mappings": [...]}."""
    if isinstance(parsed, dict) and isinstance(parsed.get('mappings'), list):
        return parsed['mappings']
    if isinstance(parsed, dict):
        return [parsed]
    raise ValueError('not a stub mapping')


def layer_mappings(label, stubs, offset, seen_ids):
    """[(relative path, bytes)] of a service directory's mappings, each stub's priority moved up by offset."""
    found, total = [], 0
    for relative in regular_files(stubs, f'{label}: mappings'):
        path = stubs / relative
        data = path.read_bytes()
        total += len(data)
        if path.suffix != '.json':
            raise ValueError(f'{label}: mappings/{relative} is not a .json stub mapping')
        if len(data) > MAX_FILE_BYTES:
            raise ValueError(f'{label}: mappings/{relative} is larger than {MAX_FILE_BYTES // 1024 // 1024} MB')
        try:
            parsed = json.loads(data)
            mappings = stub_mappings(parsed)
        except ValueError:
            raise ValueError(f'{label}: mappings/{relative} is not valid JSON stub mapping(s)') from None
        key = refused_key(parsed)
        if key:
            raise ValueError(f'{label}: mappings/{relative} uses {key} - the simulator never calls out (a test sends '
                             'callbacks itself)')
        for mapping in mappings:
            if not isinstance(mapping, dict):
                raise ValueError(f'{label}: mappings/{relative} holds something that is not a stub mapping')
            priority = mapping.get('priority', DEFAULT_PRIORITY)
            if not isinstance(priority, int) or isinstance(priority, bool) or not 1 <= priority < LAYER_BAND:
                raise ValueError(f'{label}: mappings/{relative}: priority must be a whole number 1..{LAYER_BAND - 1}')
            mapping['priority'] = priority + offset
            for field in ('id', 'uuid'):
                if field in mapping:
                    if mapping[field] in seen_ids:
                        raise ValueError(f'{label}: mappings/{relative}: {field} {mapping[field]} is used by another stub')
                    seen_ids.add(mapping[field])
        found.append((relative, (json.dumps(parsed, indent=2) + '\n').encode()))
    return found, total


def load(project):
    """{services, hosts, directories, origins, mappings: [(target, bytes)], files: [(target, bytes)]} of every stub set,
    the shared and the project's merged (see the module doc), every rule checked; None when the simulator is off or has
    no set. origins: {service: ['shared', 'project'] - the layers it comes from}."""
    if project.environment != 'test' or not enabled(project):
        return None
    names = service_names(project)
    if not names:
        return None
    directories = layers(project)
    hosts, owners, mappings, files, file_owners, seen_ids, total = [], {}, [], {}, {}, set(), 0
    origins = {}
    for name in names:
        found = [(entry, origin, sets[name]) for entry, origin, sets in directories if name in sets]
        origins[name] = [origin for _, origin, _ in found]
        service_hosts, stub_count = [], 0
        for position, (entry, origin, directory) in enumerate(found):
            label = f'mock service {name} in {entry}'
            listing = directory / 'hosts.txt'
            if listing.is_symlink() or not listing.is_file():
                raise ValueError(f'{label}: hosts.txt is missing (it may be empty when the shared set lists the hosts)')
            if listing.is_file():
                for line in listing.read_text().splitlines():
                    host = line.strip()
                    if not host:
                        continue
                    check_host(host, name)
                    if owners.get(host, name) != name:
                        raise ValueError(f'{label}: {host} is already a host of mock service {owners[host]}')
                    owners[host] = name
                    if host not in service_hosts:
                        service_hosts.append(host)
            stubs = directory / 'mappings'
            if stubs.is_symlink():
                raise ValueError(f'{label}: mappings must not be a link')
            if stubs.is_dir():
                offset = LAYER_BAND * (len(found) - 1 - position)
                stubs_found, size = layer_mappings(label, stubs, offset, seen_ids)
                total += size
                stub_count += len(stubs_found)
                mappings += [(Path(name) / origin / relative, data) for relative, data in stubs_found]
            bodies = directory / '__files'
            if bodies.is_symlink():
                raise ValueError(f'{label}: __files must not be a link')
            if bodies.is_dir():
                for relative in regular_files(bodies, f'{label}: __files'):
                    data = (bodies / relative).read_bytes()
                    total += len(data)
                    if len(data) > MAX_FILE_BYTES:
                        raise ValueError(f'{label}: __files/{relative} is larger than {MAX_FILE_BYTES // 1024 // 1024} MB')
                    if file_owners.get(relative, name) != name:
                        raise ValueError(f'{label}: __files/{relative} is also a file of mock service '
                                         f'{file_owners[relative]} (keep bodies under __files/<service>/)')
                    file_owners[relative] = name
                    files[relative] = data  # a later directory replaces the same-named body
        if not service_hosts:
            raise ValueError(f'mock service {name}: no hosts.txt of it lists a host')
        if not stub_count:
            raise ValueError(f'mock service {name}: no mappings/ of it holds a stub mapping')
        hosts += service_hosts
    if len(hosts) > MAX_HOSTS or len(mappings) + len(files) > MAX_FILES or total > MAX_TOTAL_BYTES:
        raise ValueError(f'mock services: at most {MAX_HOSTS} hosts, {MAX_FILES} files and '
                         f'{MAX_TOTAL_BYTES // 1024 // 1024} MB together')
    return {'services': names, 'hosts': hosts, 'service_hosts': {n: [h for h in hosts if owners[h] == n] for n in names}, 'directories': [entry for entry, _, _ in directories],
            'origins': origins, 'mappings': mappings, 'files': sorted(files.items())}


def write_tree(target, entries):
    """target/<relative path> = bytes for every entry, after emptying target in place (a running container keeps its
    bind mount of the directory)."""
    target.mkdir(parents=True, exist_ok=True)
    for item in target.iterdir():
        if item.is_dir() and not item.is_symlink():
            shutil.rmtree(item)
        else:
            item.unlink()
    for relative, data in entries:
        path = target / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        path.chmod(0o644)


def digest(definition):
    hashed = hashlib.sha256()
    hashed.update('\n'.join(definition['hosts']).encode())
    for kind in ('mappings', 'files'):
        for relative, data in definition[kind]:
            hashed.update(f'\0{kind}\0{relative}\0'.encode())
            hashed.update(hashlib.sha256(data).digest())
    return hashed.hexdigest()


def openssl(*arguments, cwd):
    result = subprocess.run(['openssl', *arguments], cwd=cwd, capture_output=True, text=True)
    if result.returncode:
        raise ValueError(f'openssl {arguments[0]} failed while making the mock certificates: {result.stderr.strip()[:300]}')
    return result.stdout


def certificates_current(ca_directory, tls_directory, hosts):
    ca, keystore, listing = ca_directory / 'ca.pem', tls_directory / 'mock.p12', ca_directory / 'hosts.txt'
    if not (ca.is_file() and keystore.is_file() and listing.is_file()):
        return False
    if listing.read_text().split() != ['mock', *hosts]:
        return False
    return subprocess.run(['openssl', 'x509', '-noout', '-in', str(ca), '-checkend', str(2 * 86400)],
                          capture_output=True).returncode == 0


def make_certificates(ca_directory, tls_directory, hosts):
    """A throwaway CA, a leaf for mock and every host, the leaf keystore; the CA and leaf keys are deleted."""
    if not shutil.which('openssl'):
        raise ValueError("ENV=test's outside-service simulator needs openssl on this machine (its certificates; MOCKS=off "
                         'leaves it out)')
    for directory in (ca_directory, tls_directory):
        if directory.exists():
            shutil.rmtree(directory)
    ca_directory.mkdir(parents=True)
    tls_directory.mkdir(mode=0o700, parents=True)
    work = tls_directory / 'work'
    work.mkdir(mode=0o700)
    try:
        openssl('req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', str(CERT_DAYS), '-subj',
                '/CN=setup ENV=test mock CA (throwaway)', '-keyout', 'ca.key', '-out', 'ca.pem',
                '-addext', 'basicConstraints=critical,CA:TRUE', '-addext', 'keyUsage=critical,keyCertSign,cRLSign', cwd=work)
        openssl('req', '-newkey', 'rsa:2048', '-nodes', '-keyout', 'leaf.key', '-subj', '/CN=mock', '-out', 'leaf.csr',
                cwd=work)
        names = ','.join(f'DNS:{name}' for name in ['mock', *hosts])
        (work / 'leaf.ext').write_text('basicConstraints=CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\n'
                                       f'extendedKeyUsage=serverAuth\nsubjectAltName={names}\n')
        serial = '0x' + hashlib.sha256(names.encode() + (work / 'leaf.csr').read_bytes()).hexdigest()[:16]
        openssl('x509', '-req', '-in', 'leaf.csr', '-CA', 'ca.pem', '-CAkey', 'ca.key', '-set_serial', serial,
                '-days', str(CERT_DAYS), '-out', 'leaf.pem', '-extfile', 'leaf.ext', cwd=work)
        openssl('pkcs12', '-export', '-inkey', 'leaf.key', '-in', 'leaf.pem', '-certfile', 'ca.pem', '-name', 'mock',
                '-out', str(tls_directory / 'mock.p12'), '-passout', 'pass:setup-mock', cwd=work)
        shutil.copyfile(work / 'ca.pem', ca_directory / 'ca.pem')
    finally:
        shutil.rmtree(work, ignore_errors=True)
    (tls_directory / 'mock.p12').chmod(0o600)
    ca_pem = (ca_directory / 'ca.pem').read_text()
    system = next((Path(path) for path in SYSTEM_BUNDLES if Path(path).is_file()), None)
    bundle = ca_pem + ('\n' + system.read_text() if system else '')
    (ca_directory / 'php-bundle.pem').write_text(bundle)
    (ca_directory / 'php').mkdir()
    (ca_directory / 'php/zz-mock-ca.ini').write_text(f'curl.cainfo = {CA_TARGET}/php-bundle.pem\n'
                                                      f'openssl.cafile = {CA_TARGET}/php-bundle.pem\n')
    (ca_directory / 'hosts.txt').write_text('\n'.join(['mock', *hosts]) + '\n')
    for path in ca_directory.rglob('*'):
        path.chmod(0o755 if path.is_dir() else 0o644)
    ca_directory.chmod(0o755)


def ca_fingerprint(ca_directory):
    return hashlib.sha256((ca_directory / 'ca.pem').read_bytes()).hexdigest()


def quoted(value):
    return json.dumps(value)


def trust_lines(service, ca_directory, fingerprint):
    return [f'  {service}:', '    environment:', f'      SETUP_MOCK_CA_FINGERPRINT: {quoted(fingerprint)}',
            f'      PHP_INI_SCAN_DIR: {quoted(PHP_INI_SCAN_DIR + ":" + CA_TARGET + "/php")}',
            f'      SSL_CERT_FILE: {quoted(CA_TARGET + "/php-bundle.pem")}',
            f'      CURL_CA_BUNDLE: {quoted(CA_TARGET + "/php-bundle.pem")}',
            '    volumes:', f'      - type: bind', f'        source: {quoted(str(ca_directory))}',
            f'        target: {quoted(CA_TARGET)}', '        read_only: true']


def overlay_text(project, definition, fingerprint, ca_directory, ca_hash):
    services = project.services
    lines = ['# Generated by setup (project_mock) from the stub sets; do not edit.', 'services:',
             '  mock:', '    environment:', f'      SETUP_MOCK_FINGERPRINT: {quoted(fingerprint)}',
             f'      SETUP_MOCK_CA_FINGERPRINT: {quoted(ca_hash)}', '    networks:', '      network_app:',
             f'        aliases: {quoted(definition["hosts"])}']
    lines += trust_lines('php-fpm', ca_directory, ca_hash)
    if 'cron' in services:
        lines += trust_lines('cron', ca_directory, ca_hash)
    if 'playwright' in services:
        lines += ['  playwright:', '    environment:', f'      AUTOTEST_MOCK_ADMIN: {quoted(ADMIN_ADDRESS)}',
                  f'      AUTOTEST_MOCK_CA: {quoted(PLAYWRIGHT_CA_TARGET + "/ca.pem")}',
                  f'      AUTOTEST_MOCK_HOSTS: {quoted(",".join(definition["hosts"]))}',
                  f'      AUTOTEST_MOCK_SERVICE_HOSTS: {quoted(json.dumps(definition["service_hosts"]))}',
                  f'      AUTOTEST_MOCK_SERVICES: {quoted(",".join(definition["services"]))}', '    volumes:',
                  '      - type: bind', f'        source: {quoted(str(ca_directory))}',
                  f'        target: {quoted(PLAYWRIGHT_CA_TARGET)}', '        read_only: true']
    return '\n'.join(lines) + '\n'


def compose_files(project, root_directory):
    """ENV=test with the simulator on: prepare its files and return its -f arguments. ENV=local (whose images ENV=test
    reuses, IMAGE_ENV=local): the service only in the build_only profile, so make build builds its image and nothing
    starts it. Any other environment, or MOCKS=off: []."""
    if project.environment == 'local':
        if not (enabled(project) and service_names(project)):
            return []
        return ['-f', str(Path(root_directory) / 'docker/mock/docker-compose.yml'),
                '-f', str(Path(root_directory) / 'docker/mock/build-only.yml')]
    if project.environment != 'test':
        return []
    definition = load(project)
    if not definition:
        return []
    generated = project.directory / '.generated'
    write_tree(generated / 'test/mock/mappings', definition['mappings'])
    write_tree(generated / 'test/mock/__files', definition['files'])
    ca_directory, tls_directory = generated / 'test/mock-ca', generated / 'test/mock-tls'
    if not certificates_current(ca_directory, tls_directory, definition['hosts']):
        make_certificates(ca_directory, tls_directory, definition['hosts'])
    overlay = generated / 'test-mock.yml'
    temporary = overlay.with_name('.test-mock.yml.tmp')
    temporary.write_text(overlay_text(project, definition, digest(definition), ca_directory.resolve(),
                                      ca_fingerprint(ca_directory)))
    temporary.replace(overlay)
    project.mock = definition
    files = ['-f', str(Path(root_directory) / 'docker/mock/docker-compose.yml'), '-f', str(overlay)]
    # No way out of the stack (the e2e runner's overlay already does it): a stub must never be bypassed.
    if str(Path(root_directory) / 'docker/playwright/autotest.yml') not in project.command:
        files += ['-f', str(Path(root_directory) / 'docker/mock/isolation.yml')]
    return files


def rotate(project):
    """make test-prepare: the next ENV=test start makes a new CA (the old one is forgotten)."""
    for name in ('test/mock-ca', 'test/mock-tls'):
        path = project.directory / '.generated' / name
        if path.exists():
            shutil.rmtree(path)


# --- the running simulator -------------------------------------------------------------------------------------------

def admin(project, path, method='GET'):
    """The admin API's JSON answer, asked inside the mock container (nothing of it is reachable from the host)."""
    command = ['exec', '-T', 'mock', 'curl', '-sS', '--fail', '--max-time', '15', '-X', method,
               f'http://localhost:8080/__admin/{path}']
    try:
        text = project.capture(command)
    except ValueError:
        raise ValueError('the mock service does not answer (make test-prepare starts ENV=test with it)') from None
    return json.loads(text) if text.strip() else {}


def unmatched_requests(project):
    """[{method, host, path, logged}] of every request no stub answered."""
    found = []
    for request in admin(project, 'requests/unmatched').get('requests', []):
        headers = {str(key).lower(): value for key, value in (request.get('headers') or {}).items()}
        host = headers.get('host') or ''
        host = host[0] if isinstance(host, list) else host
        absolute = str(request.get('absoluteUrl') or '')
        if not host and '://' in absolute:
            host = absolute.split('://', 1)[1].split('/', 1)[0]
        found.append({'method': str(request.get('method') or ''), 'host': str(host),
                      'path': str(request.get('url') or ''), 'logged': request.get('loggedDateString') or ''})
    return found


def report(project, playwright_data=None):
    """After make e2e: the unmatched requests to .generated/test/results/mock-unmatched.json (and beside the
    Playwright results) and one summary line, when this ENV=test model has the simulator (compose_files loaded it).
    Never raises: the run's exit is the tests'."""
    if not getattr(project, 'mock', None):
        return None
    try:
        requests = unmatched_requests(project)
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        print(f'mock: the unmatched requests could not be read ({error})', flush=True)
        return None
    text = json.dumps({'count': len(requests), 'requests': requests}, indent=2) + '\n'
    targets = [project.directory / '.generated/test/results/mock-unmatched.json']
    if playwright_data:
        targets.append(Path(playwright_data) / 'mock-unmatched.json')
    for target in targets:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    first = ', '.join(f"{item['method']} {item['host']}{item['path']}" for item in requests[:3])
    more = f' (+{len(requests) - 3} more)' if len(requests) > 3 else ''
    print(f'mock: {len(requests)} unmatched outside requests' + (f': {first}{more}' if requests else ''), flush=True)
    return requests


def status(project):
    """make mock-status ENV=test."""
    if project.environment != 'test':
        raise ValueError('make mock-status ENV=test: the simulator runs in ENV=test only')
    definition = load(project)
    if not definition:
        print('No outside-service simulator in this ENV=test (MOCKS=off, or no stub set).')
        return
    print(f"Stub sets: {' then '.join(definition['directories'])} (the project's win)")
    print(f"Services: {' '.join(definition['services'])}")
    for origin in (SHARED, PROJECT, f'{SHARED}+{PROJECT}'):
        named = [name for name, found in definition['origins'].items() if '+'.join(found) == origin]
        if named:
            print(f"  {origin}: {' '.join(named)}")
    print(f"Hosts: {' '.join(definition['hosts'])}")
    print(f"Stub mappings: {len(definition['mappings'])} files, response bodies: {len(definition['files'])}")
    try:
        loaded = admin(project, 'mappings?limit=1').get('meta', {}).get('total', '?')
        print(f'Running: {loaded} mappings loaded, {len(unmatched_requests(project))} unmatched requests')
    except ValueError as error:
        print(f'Not running: {error}')


def reset(project):
    """make mock-reset ENV=test: the stubs back to their files, scenarios to their start, the request journal empty."""
    if project.environment != 'test':
        raise ValueError('make mock-reset ENV=test: the simulator runs in ENV=test only')
    if not load(project):
        raise ValueError('there is no outside-service simulator to reset (MOCKS=off, or no stub set)')
    admin(project, 'reset', method='POST')
    print('mock: stubs, scenarios and the request journal reset.')
