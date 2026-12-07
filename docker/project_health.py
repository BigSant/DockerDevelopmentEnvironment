"""Start containers and wait for their Docker healthchecks."""
import subprocess

from project_environments import is_server

# What a developer machine's Docker engine keeps for itself (its daemon, Docker Desktop's VM services, its kernel).
ENGINE_RESERVED_MB = 512


def start_project(project, timeout=90):
    # First: every later step (the PHP preflight runs the PHP image) needs the images of the current fingerprint.
    from project_images import require_images
    require_images(project)
    from project_policy import preflight_php
    preflight_php(project)
    check_engine_memory(project)
    # A directory a newer setup binds (data/metrics) did not exist when the project was initialised.
    from project_environment import runtime_directories
    created, replaced = runtime_directories(project)
    if created:
        print("Prepared runtime directories: " + ", ".join(str(path.relative_to(project.root)) for path in created))
    project.run(['up', '-d', '--no-build', '--pull', 'never', '--wait', '--wait-timeout', str(timeout)])
    # A running container still holds the root-owned directory that was replaced.
    active = set(project.active_model()['services']) if replaced else set()
    if replaced & active:
        project.run(['up', '-d', '--no-build', '--pull', 'never', '--wait', '--wait-timeout', str(timeout), '--force-recreate',
                     '--no-deps', *sorted(replaced & active)])
    from project_prestashop import ensure_htaccess
    ensure_htaccess(project)


def engine_memory():
    """The Docker engine's memory in MB (docker info MemTotal: Docker Desktop's VM, else the host); None when unknown."""
    try:
        result = subprocess.run(['docker', 'info', '--format', '{{.MemTotal}}'], capture_output=True, text=True, timeout=20)
        return int(result.stdout.strip()) // 1024 ** 2
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None


def memory_limits(model, playwright=False):
    """{service: MB} of the model's services that start together (no profile) and of Playwright when an e2e run adds it."""
    limits = {}
    for name, service in model.get('services', {}).items():
        if service.get('mem_limit') and (not service.get('profiles') or (playwright and name == 'playwright')):
            limits[name] = int(service['mem_limit']) // 1024 ** 2
    return limits


def engine_memory_warning(limits, engine, environment):
    """A warning when the containers' limits together pass the engine's memory (less ENGINE_RESERVED_MB), else None.
    Each limit holds one container, not the machine they share: Docker Desktop runs them all in one VM, and when their
    real use passes it, the VM's kernel kills its largest process (mysqld, Chrome) without a log (docker inspect says
    OOMKilled=false, the host's kernel log is empty) and tests fail at random."""
    total = sum(limits.values())
    if engine is None or total + ENGINE_RESERVED_MB <= engine:
        return None
    gib = lambda mb: f'{mb / 1024:.1f} GiB'
    largest = ', '.join(f'{name} {gib(mb)}' for name, mb in sorted(limits.items(), key=lambda item: -item[1])[:4])
    return (f'Warning: the Docker engine has {gib(engine)} of memory, but the containers of ENV={environment} may take '
            f'{gib(total)} together ({largest}, ...). When their real use passes the engine\'s memory, its kernel kills '
            'the largest process (mysqld, Chrome) without a log and tests fail at random. Give the engine at least '
            f'{gib(total + ENGINE_RESERVED_MB)} (Docker Desktop: Settings > Resources > Memory) or set smaller limits '
            f'(DATABASE_MEMORY, PLAYWRIGHT_MEMORY, PHP_MEMORY) in env/{environment}.env.')


def check_engine_memory(project, playwright=None):
    """On a developer machine (local/test): warn when the containers that start, with Playwright for an e2e run (None:
    when SERVICES has it), may together take more memory than the Docker engine has. Returns the warning (None: they
    fit or the engine is unknown)."""
    if is_server(project.environment):
        return None
    if playwright is None:
        playwright = 'playwright' in str(project.settings.get('SERVICES') or '').split()
    warning = engine_memory_warning(memory_limits(project.model(), playwright), engine_memory(), project.environment)
    if warning:
        print(warning, flush=True)
    return warning
