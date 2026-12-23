#!/usr/bin/env python3
"""Run the shared Compose sources for one project; rendered files are output only."""

import argparse
import functools
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile

from database_load import plan_load, run_load
from database_schema import check_schema, export_schema, install_schema_hook
from project_environment import doctor, initialize_directories, initialize_env, pull_images
from project_ide import initialize_ide, refresh_ide
from project_health import start_project
from project_metrics import check_token, resolve_metrics
from database_backup import backup_database
from database_client import extra_schemas, test_schemas
from setup_release import image_suffixes, setup_info, suffix_variable
from project_env_files import hides_process_value, project_root, read_dotenv
from project_environments import is_server, require as require_environment, stage_environments
from project_policy import DEFAULTS, MissingLimits, resolve_policy, suggested_limits, validate_configuration


DOCKER_ROOT = Path(__file__).resolve().parent
# Optional CORE services a project enables with SERVICES=...; the four core services always run.
SERVICE_CATALOGUE = ('pma', 'mailpit', 'cron', 'dbmonitor', 'backup', 'metrics', 'memcached', 'redis', 'playwright', 'php-phpstan', 'php-cs',
                     'php-psalm', 'semgrep', 'sqlmap', 'php-lint', 'php-doctrine-migrations')
# Long-running catalogue services start with `up`; the others are tools started by their command.
RUNTIME_PROFILES = {'cron': 'cron', 'backup': 'backup'}
# Web tools that a server environment (stage, prod, an extra one) starts only behind a client IP allowlist.
ALLOWLISTED_TOOLS = ('pma', 'mailpit', 'cron', 'dbmonitor', 'backup', 'metrics')
# With DEPLOY_CONTEXT, stage/prod containers run on the target: exec/ps/logs go there, builds
# and model rendering stay on this build machine, and lifecycle commands use the release model.
LOCAL_COMPOSE_COMMANDS = ('build', 'config', 'images', 'pull')
RELEASE_COMPOSE_COMMANDS = ('up', 'down', 'run', 'create', 'start', 'rm')
# PLAYWRIGHT_COMMAND when a project has no config/playwright/ of its own and sets none.
E2E_RUNNER_COMMAND = 'sh /e2e/config/run-e2e.sh --server-ops-session'
# The shared test framework's runner contract, relative to the framework (docker/runtime/e2e/run-e2e.sh reads it).
TEST_FRAMEWORK_CONTRACT = 'runner/contract.json'
def env_file_keys(env_files):
    """Keys the env files name, with the value the last one gives ('' when it leaves it blank)."""
    keys = {}
    for env_file in env_files:
        keys.update(read_dotenv(env_file))
    return keys


def validate_project_dockerfile(path):
    """A project Dockerfile may only extend the CORE PHP image, never replace it."""
    instructions = [line.strip() for line in path.read_text().splitlines()
                    if line.strip() and not line.strip().startswith('#')]
    first_from = next((line for line in instructions if line.upper().startswith('FROM ')), '')
    if not re.fullmatch(r'FROM\s+\$\{?SETUP_PHP_IMAGE\}?(\s+AS\s+\S+)?', first_from, re.I):
        raise ValueError(f"{path} must extend the CORE image: start with 'ARG SETUP_PHP_IMAGE' and 'FROM ${{SETUP_PHP_IMAGE}}'")


def limit_suggestion(error):
    """Values to start from, read from the Docker engine the command targets."""
    try:
        result = subprocess.run(["docker", "info", "--format", "{{.MemTotal}} {{.NCPU}}"],
                                capture_output=True, text=True, timeout=20)
        total, cpus = (int(v) for v in result.stdout.split())
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return f"Set them in env/{error.environment}.env (Docker host size unknown)."
    lines = [f"{key}={value}" for key, value in suggested_limits(total, cpus).items() if key in error.missing]
    return (f"Suggested for this Docker host ({total / 1024 ** 3:.1f} GiB RAM, {cpus} CPUs, one project; "
            f"divide when several projects share it):\n  " + "\n  ".join(lines))


class Project:
    def __init__(self, directory, environment="local", root=None, profiles=None, run_overrides=None):
        self.directory = Path(directory).resolve()
        self.root = Path(root).resolve() if root else project_root(self.directory)
        # stage, prod and the extra environments env/common.env lists (STAGE_ENVIRONMENTS) run on a server.
        self.environment = require_environment(self.directory, environment)
        build_environment = 'local' if environment == 'test' else environment
        self.web_directory = self.root / 'app/public'
        self.data_directory = self.root / 'data'
        if environment == 'test':
            self.web_directory = self.directory / '.generated/test/app'
            self.data_directory = self.directory / '.generated/test/data'
        elif environment != 'local':
            self.web_directory = self.root / 'app' / environment / 'public'
            self.data_directory = self.root / 'data' / environment
        common_env = self.directory / "env/common.env"
        private_env = self.directory / f"env/{environment}.env"
        source = self.directory / "compose/base.yaml"
        overrides = [self.directory / "compose/common.yaml", self.directory / f"compose/{environment}.yaml"]
        if not common_env.is_file():
            raise ValueError(f"Missing {common_env}; create the project with create-project")
        if not private_env.is_file():
            raise ValueError(f"Create {private_env} from its example")
        self.env_files = [DOCKER_ROOT / ".env", common_env, private_env]
        # Do not let a previous project's shell exports silently select this stack: env files win,
        # except a secret they leave blank, which a pipeline supplies as process environment.
        self.process_env = os.environ.copy()
        # Outside a pipeline a stage/prod command takes the Deployment variables from the stack's store.
        from project_secret_store import fill_from_store
        fill_from_store(self.directory, environment, self.process_env)
        for key, value in env_file_keys(self.env_files).items():
            if hides_process_value(key, value):
                self.process_env.pop(key, None)
        for key in ("COMPOSE_PROJECT_NAME", "COMPOSE_FILE", "COMPOSE_PROFILES",
                    "COMPOSE_ENV_FILES", "ENV_FILE"):
            self.process_env.pop(key, None)
        for key in DEFAULTS:
            self.process_env.pop(key, None)
        # A run's own limits (make e2e memory=): the only values a caller sets over the env files, checked by the caller.
        self.process_env.update(run_overrides or {})
        self.process_env.update({
            "ROOT_DIRECTORY": str(DOCKER_ROOT),
            "PROJECT_DIRECTORY": str(self.root),
            "PROJECT_APP_DIRECTORY": str(self.root / "app"),
            "PROJECT_WEB_DIRECTORY": str(self.web_directory),
            "PROJECT_CONFIG_DIRECTORY": str(self.root / "app/config"),
            "PROJECT_DATA_DIRECTORY": str(self.data_directory),
            "PROJECT_DOCKER_DIRECTORY": str(self.directory),
            # make e2e-install's npm dependencies of the specs: outside tests/playwright, mounted read-only.
            "PROJECT_E2E_MODULES_DIRECTORY": str(self.directory / ".generated/e2e/node_modules"),
            # The specs and their configuration Playwright mounts (a test session's own data directories instead).
            "PROJECT_E2E_TESTS_DIRECTORY": str(self.root / "app/tests/playwright"),
            "PROJECT_E2E_CONFIG_DIRECTORY": str(self.root / "app/config/playwright"),
            # The shop's code, read-only at /e2e/shop (AUTOTEST_SHOP_SOURCE): the checkout's (a session's own, below).
            "PROJECT_E2E_SHOP_DIRECTORY": str(self.root / "app/public"),
            "DOCKERFILE_DIRECTORY": str(self.directory if (self.directory / "Dockerfile").is_file()
                                        else DOCKER_ROOT / "docker/php-fpm/project"),
            "BUILD_ENV": build_environment, "IMAGE_ENV": build_environment,
            "ENV": environment, "HOST_UID": str(os.getuid()), "HOST_GID": str(os.getgid()),
            "COMPOSE_DISABLE_ENV_FILE": "true",
            "BUILDX_NO_DEFAULT_ATTESTATIONS": "1", "BUILDX_METADATA_PROVENANCE": "disabled",
        })
        self.command = ["docker", "compose", "--project-directory", str(self.directory)]
        for env_file in self.env_files:
            self.command += ["--env-file", str(env_file)]
        base_command = self.command.copy()
        # JSON preserves multiline/special dotenv values without reparsing text.
        self.command += ["--project-name", "setup-settings", "-f", str(DOCKER_ROOT / "project-settings.yaml")]
        settings = json.loads(self.capture(["config", "--format", "json"]))["services"]["settings"]["environment"]
        self.settings = settings
        # A test session of setup-server (TEST_SESSION=on, ENV=local/test): what a caller chose (specs, their
        # configuration, the shop code) lives in data directories outside this tree (project_isolation).
        from project_isolation import session_directories
        self.session = session_directories(self, settings, environment)
        if self.session:
            self.process_env.update(PROJECT_E2E_TESTS_DIRECTORY=str(self.session['tests']),
                                    PROJECT_E2E_CONFIG_DIRECTORY=str(self.session['config']),
                                    PROJECT_E2E_SHOP_DIRECTORY=str(self.session['app']))
        # The shared test framework setup's e2e runner runs (app/tests/test-framework; a session's own
        # E2E_FRAMEWORK_DIRECTORY), read-only at /e2e/framework; project_e2e refuses a run without its runner contract.
        self.process_env['PROJECT_E2E_FRAMEWORK_DIRECTORY'] = str(
            self.session['framework'] if self.session else self.root / 'app/tests/test-framework')
        # ... and the project's manifest for it (tests/project.json, the one project_manifest reads), staged by every
        # run of that runner (project_e2e.stage_manifest), read-only at /e2e/manifest.
        self.process_env['PROJECT_E2E_MANIFEST_DIRECTORY'] = str(self.directory / '.generated/e2e/manifest')
        # The e2e configuration: the project's (or a session's) config/playwright/ when it holds any file, else setup's
        # own runner (docker/runtime/e2e: run-e2e.sh for make autotest-prepare / autotest-e2e and Server OPS sessions,
        # with the autotest overlay in ENV=test). A project's own directory replaces setup's as a whole.
        own_e2e = Path(self.process_env['PROJECT_E2E_CONFIG_DIRECTORY'])
        self.e2e_runner = 'project' if own_e2e.is_dir() and any(own_e2e.iterdir()) else 'setup'
        if self.e2e_runner == 'setup':
            self.process_env['PROJECT_E2E_CONFIG_DIRECTORY'] = str(DOCKER_ROOT / 'runtime/e2e')
        if not settings.get('PLAYWRIGHT_COMMAND'):
            settings['PLAYWRIGHT_COMMAND'] = (E2E_RUNNER_COMMAND if self.e2e_runner == 'setup' else 'npx playwright test')
        settings['E2E_SHOP'] = settings.get('E2E_SHOP') or settings['PROJECT_NAME']
        if not re.fullmatch(r'[a-z0-9_]+', settings['E2E_SHOP']) and self.e2e_runner == 'setup' and 'playwright' in \
                settings.get('SERVICES', '').split():
            raise ValueError(f"E2E_SHOP '{settings['E2E_SHOP']}' is not a framework shop key (a-z, 0-9, _): set E2E_SHOP in "
                             'env/common.env')
        self.process_env['E2E_SHOP'] = settings['E2E_SHOP']
        stage_environments(settings)  # a bad name stops here, whatever ENV this command is for
        profile = settings['PROFILE']
        if profile == 'ps': profile = 'prestashop'
        settings['PROFILE'] = profile
        self.process_env['PROFILE'] = profile
        # DOMAIN may list several hostnames; from here on it is the primary one (project_domains).
        from project_domains import apply_domains
        apply_domains(self, settings)
        if is_server(environment) and settings.get('APP_UID'):
            # Server containers run as the hosting account (e.g. the DirectAdmin user), not the builder.
            if not (str(settings['APP_UID']).isdigit() and str(settings.get('APP_GID', '')).isdigit()):
                raise ValueError('APP_UID and APP_GID must both be numeric ids of the account on the server')
            self.process_env.update(HOST_UID=str(settings['APP_UID']), HOST_GID=str(settings['APP_GID']))
        # DEPLOY_MODE=files: the target takes the code files only; no container runs there (compose_env refuses
        # every command but the local ones), setup manages no database (database) and asks no secret store.
        from project_target import files_only
        self.files = is_server(environment) and files_only(settings)
        if self.files and settings.get('DEPLOY_CONTEXT'):
            raise ValueError(f'DEPLOY_MODE=files sends ENV={environment} the code only: it takes no DEPLOY_CONTEXT '
                             '(setup-server registers such a target as files:ssh://… or files:local:…)')
        if is_server(environment) and settings.get('DEPLOY_CONTEXT'):
            if not settings.get('APP_UID'):
                raise ValueError(f'DEPLOY_CONTEXT runs ENV={environment} on a server: set APP_UID and APP_GID '
                                 'to the hosting account there')
            self.process_env['DOCKER_CONTEXT'] = settings['DEPLOY_CONTEXT']
        try:
            policy = resolve_policy(settings, environment)
        except MissingLimits as error:
            raise ValueError(f"{error}\n{limit_suggestion(error)}") from None
        settings.update(policy)
        self.process_env.update(policy)
        if settings['DATABASE_AS_CODE'] == 'off':
            settings['SCHEMA_DIRECTORY'] = ''  # every database-as-code step checks this one setting
        elif not settings['SCHEMA_DIRECTORY'] and self.directory.is_relative_to(self.root):
            settings['SCHEMA_DIRECTORY'] = str((self.directory / 'database/schema').relative_to(self.root))
        # The table registry lives beside the schema; the backup service mounts that directory.
        schema = (self.root / settings['SCHEMA_DIRECTORY']) if settings['SCHEMA_DIRECTORY'] else self.directory / 'database/schema'
        self.process_env['PROJECT_DATABASE_DIRECTORY'] = str(schema.resolve().parent)
        for key, attribute in [('DATA_DIRECTORY', 'data_directory'), ('APP_SOURCE_DIRECTORY', 'web_directory')]:
            if settings[key]:
                path = (self.root / settings[key]).resolve()
                if not path.is_relative_to(self.root):
                    raise ValueError(f'{key} must stay inside the project')
                if environment == 'test' and not path.is_relative_to(self.directory / '.generated/test'):
                    raise ValueError('Test data and code must stay inside .generated/test')
                setattr(self, attribute, path)
        self.process_env.update(PROJECT_DATA_DIRECTORY=str(self.data_directory), PROJECT_WEB_DIRECTORY=str(self.web_directory))
        if (self.directory / "Dockerfile").is_file():
            validate_project_dockerfile(self.directory / "Dockerfile")
        # Release source for the CORE PHP layer (see docker/Dockerfile): PrestaShop only.
        if profile != 'prestashop':
            from project_prestashop import generic_refusal
            for key in ("PS_RELEASE_PATHS", "PS_ADMIN_DIR"):
                if settings[key]:
                    raise generic_refusal(key)
            if settings["PS_RELEASE"] == "on":
                raise generic_refusal("PS_RELEASE=on")
        release_on = settings["PS_RELEASE"] == "on"
        if settings["PS_RELEASE"] not in ("", "on", "off"):
            raise ValueError("PS_RELEASE must be on or off")
        if release_on and not settings["PS_VERSION"]:
            raise ValueError("PS_RELEASE=on requires PS_VERSION")
        modern_release = release_on and not settings["PS_VERSION"].startswith("1.6")
        # Empty selects the base image (an empty /var/www/html) through the Compose default.
        self.process_env["PS_RELEASE_IMAGE"] = f"prestashop/prestashop:{settings['PS_VERSION']}" if modern_release else ""
        for key in ("PS_RELEASE_PATHS", "PS_ADMIN_DIR"):
            if any(part in ("", ".", "..") or part.startswith("/") for entry in settings[key].split()
                   for part in [entry] + entry.split("/")):
                raise ValueError(f"{key} entries must be relative paths inside the shop")
        if not settings["DATABASE_ROOT_PASSWORD"] and not self.files:
            raise ValueError(f"Set DATABASE_ROOT_PASSWORD in {private_env} (make bootstrap generates one locally)")
        if settings["DATABASE_ROOT_PASSWORD"] and settings["DATABASE_ROOT_PASSWORD"] == settings.get("DATABASE_PASSWORD"):
            raise ValueError("DATABASE_ROOT_PASSWORD must differ from DATABASE_PASSWORD")
        extra_schemas(settings)
        if test_schemas(settings) and is_server(environment):
            raise ValueError(f'DATABASE_TEST_SCHEMAS is for local and test only: tests never run on the '
                             f'ENV={environment} database')
        name = settings.get("PROJECT_NAME", "")
        if not isinstance(name, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", name):
            raise ValueError(f"Set a valid lowercase PROJECT_NAME in {common_env}")
        self.name = f"{name}-{environment}"
        services = settings["SERVICES"].split()
        unknown = [name for name in services if name not in SERVICE_CATALOGUE]
        if 'backup' in services and not settings['SCHEMA_DIRECTORY']:
            raise ValueError('The backup service edits the table registry of database as code, which is off (DATABASE_AS_CODE=off)')
        if unknown:
            raise ValueError(f"Unknown SERVICES entry: {', '.join(unknown)}; available: {' '.join(SERVICE_CATALOGUE)}")
        if self.session:
            # The metrics service reads the Docker socket and its network is not internal: never in a test session.
            services = [name for name in services if name != 'metrics']
        self.services = services
        self.process_env.update(resolve_metrics(settings))
        if profiles is None:
            selected = [p for p in re.split(r'[,\s]+', settings["PROFILES"]) if p]
            selected += [RUNTIME_PROFILES[name] for name in services if name in RUNTIME_PROFILES]
            profiles = ",".join(dict.fromkeys(selected))
        self.profiles = profiles
        self.command = base_command + ["--project-name", self.name]
        # The four core services come from setup; a project's base.yaml only adds or overrides.
        engine = settings["DATABASE_ENGINE"] or "mysql"
        if engine not in ("mysql", "mariadb"):
            raise ValueError("DATABASE_ENGINE must be mysql or mariadb")
        self.command += ["-f", str(DOCKER_ROOT / "docker/network.yml")]
        for name in ("nginx-proxy", "apache", engine, "php-fpm"):
            self.command += ["-f", str(DOCKER_ROOT / "docker" / name / "docker-compose.yml")]
        # The FPM slowlog needs ptrace: SYS_PTRACE only when PHP_FPM_SLOWLOG_SECONDS asks for it.
        slowlog = str(settings.get('PHP_FPM_SLOWLOG_SECONDS') or '')
        if slowlog:
            if not re.fullmatch(r'\d+', slowlog) or not 1 <= int(slowlog) <= 600:
                raise ValueError('PHP_FPM_SLOWLOG_SECONDS must be 1 to 600 seconds (empty: off)')
            self.command += ["-f", str(DOCKER_ROOT / "docker/php-fpm/slowlog.yml")]
        # The application's own settings (APP_ENVIRONMENT) for the services that run its code; before
        # the project's sources, so a name a project still lists itself keeps the project's definition.
        from project_app_environment import application_environment
        self.command += application_environment(self, settings, services)
        if source.is_file():
            self.command += ["-f", str(source)]
        # Selected catalogue services load right after the project's base sources.
        for name in services:
            self.command += ["-f", str(DOCKER_ROOT / "docker" / name / "docker-compose.yml")]
        # setup's e2e runner in ENV=test: the stack has no way out (the project's compose/test.yaml merges on top).
        if environment == 'test' and 'playwright' in services and self.e2e_runner == 'setup':
            self.command += ["-f", str(DOCKER_ROOT / "docker/playwright/autotest.yml")]
        # ... and the shared test framework it runs, read-only.
        if 'playwright' in services and self.e2e_runner == 'setup':
            self.command += ["-f", str(DOCKER_ROOT / "docker/playwright/test-framework.yml")]
        # ENV=test's outside-service simulator unless MOCKS=off (project_mock).
        from project_mock import compose_files as mock_compose_files
        self.command += mock_compose_files(self, DOCKER_ROOT)
        # The metrics service reads the cron history only when the project runs cron.
        if 'metrics' in services and 'cron' in services:
            self.command += ["-f", str(DOCKER_ROOT / "docker/metrics/cron.yml")]
        # ... and what the last backup found about the table registry, with database as code.
        if 'metrics' in services and settings['SCHEMA_DIRECTORY']:
            self.command += ["-f", str(DOCKER_ROOT / "docker/metrics/registry.yml")]
        # ... and the cache group, with Redis or memcached.
        for cache in ('redis', 'memcached'):
            if 'metrics' in services and cache in services:
                self.command += ["-f", str(DOCKER_ROOT / "docker/metrics" / f"{cache}.yml")]
        # Stage/prod keep their Deployment variables for the commands run outside a pipeline.
        from project_secret_store import secret_store, store_names
        self.command += secret_store(self, [] if self.files else store_names(self.directory, environment))
        extras = []
        for entry in shlex.split(settings["EXTRA_COMPOSE_FILES"]):
            extra = (self.directory / entry).resolve()
            if not extra.is_relative_to(self.directory) or not extra.is_file():
                raise ValueError(f"PROJECT_COMPOSE_FILES must reference existing files inside {self.directory}")
            extras.append(extra)
        # Explicit component files (e.g. Redis) load before environment overrides.
        for override in [overrides[0], *extras, overrides[1]]:
            if override.is_file():
                self.command += ["-f", str(override)]
        # A test session (ENV=test, TEST_HOST_ROUTE=off): no published ports, an internal project network. Last, so
        # nothing of the project's own files can publish them again.
        if environment == 'test' and str(settings.get('TEST_HOST_ROUTE') or 'on') == 'off':
            self.command += ["-f", str(DOCKER_ROOT / "docker/test-session.yml")]
        # The cron UI edits the crontab only where git is not the deploy path. Set before the
        # optional-mount overlay, which freezes the interpolated volume list.
        # ENV=test (a developer's or a session's) reads them: only .generated/test is written there.
        self.process_env['SETUP_CRON_CONFIG_ACCESS'] = 'rw' if environment == 'local' else 'ro'
        self.process_env['SETUP_DOCTRINE_CONFIG_ACCESS'] = 'rw' if environment == 'local' else 'ro'
        # The QA tools' reports (psalm, php-lint) and their configuration (config/<tool>/): ENV=test (make test kind= in a
        # test session runs them there, confined) keeps the reports in .generated/test/qa and reads the configuration only.
        self.process_env['PROJECT_QA_DIRECTORY'] = str(self.directory / ('.generated/test/qa' if environment == 'test'
                                                                         else '.generated'))
        self.process_env['SETUP_QA_CONFIG_ACCESS'] = 'ro' if environment == 'test' else 'rw'
        # The backup UI edits the table registry the same way: locally, servers through git.
        self.process_env['SETUP_BACKUP_ACCESS'] = self.process_env['SETUP_CRON_CONFIG_ACCESS']
        if self.session:
            # Before anything reads the model's inputs: no compose file, env_file, build context or Dockerfile of the
            # caller's (the model rendered without reading env files).
            from project_isolation import check_sources, check_inputs
            check_sources(self)
            check_inputs(self, json.loads(self.capture(["config", "--format", "json", "--no-env-resolution"], profiles="*")))
        from project_domains import domain_aliases
        self.command += domain_aliases(self)
        from project_mounts import attach_optional_config_mounts
        attach_optional_config_mounts(self)
        # ENV=test's opt-in caches and test database in memory (TEST_TMPFS); after the mounts are final, before the
        # session overlay renders the model it confines and budgets.
        from project_test_tmpfs import attach_test_tmpfs
        attach_test_tmpfs(self)
        active = self.active_model()['services']
        if is_server(environment) and not self.files:
            from project_tool_access import server_addresses
            # setup-server's addresses (tool-access/<env>/allowed-ips) join every tool's list on the target.
            server_list = server_addresses(self)
            for tool in ALLOWLISTED_TOOLS:
                if tool in active and not (settings[f'{tool.upper()}_ALLOWED_IPS'] or settings['ALLOWED_IPS'] or server_list):
                    raise ValueError(f'{tool} on {environment} requires {tool.upper()}_ALLOWED_IPS or ALLOWED_IPS')
            if 'metrics' in active:
                check_token(settings, environment)
        self.process_env.update(SETUP_ENABLE_PMA='1' if 'pma' in active else '0',
                                SETUP_ENABLE_MAILPIT='1' if 'mailpit' in active else '0',
                                SETUP_ENABLE_CRON='1' if 'cron' in active else '0',
                                SETUP_ENABLE_DBMONITOR='1' if 'dbmonitor' in active else '0',
                                SETUP_ENABLE_BACKUP='1' if 'backup' in active else '0',
                                SETUP_ENABLE_METRICS='1' if 'metrics' in active else '0')
        # One fingerprint per built image, computed from that image's own inputs only.
        self.image_suffixes = image_suffixes(profile, self.model()['services'])
        self.process_env.update({suffix_variable(name): value for name, value in self.image_suffixes.items()})
        if environment == 'test' and self.session:
            # Last of all: confinement derived from the rendered model (every service and network), then checked.
            from project_isolation import session_overlay
            self.command += ["-f", str(session_overlay(self, json.loads(self.capture(["config", "--format", "json"],
                                                                                    profiles="*"))))]
        if environment == 'test':
            self.validate_test_isolation()

    def validate_test_isolation(self, profiles=None):
        from project_isolation import validate_test_model
        model = json.loads(self.capture(['config', '--format', 'json'], profiles=profiles))
        validate_test_model(self, model)

    def child_env(self, profiles=None):
        selected = getattr(self, "profiles", None) if profiles is None else profiles
        return {**self.process_env, **({"COMPOSE_PROFILES": selected} if selected is not None else {})}

    def compose_env(self, args, profiles=None):
        """Environment for one Compose command: images build here, running containers live on the target."""
        env = self.child_env(profiles)
        if getattr(self, 'files', False) and args and args[0] not in LOCAL_COMPOSE_COMMANDS:
            raise ValueError(f"ENV={self.environment} is a files deploy target (DEPLOY_MODE=files): nothing runs in "
                             f"containers there, so compose {args[0]} has nothing to reach")
        context = env.get("DOCKER_CONTEXT")
        if context and args and args[0] in LOCAL_COMPOSE_COMMANDS:
            env.pop("DOCKER_CONTEXT")
        elif context and args and args[0] in RELEASE_COMPOSE_COMMANDS:
            raise ValueError(f"ENV={self.environment} runs on {context} from the release model; "
                             f"use make deploy-images ENV={self.environment} instead of compose {args[0]}")
        return env

    def capture(self, args, profiles=None):
        result = subprocess.run(self.command + args, env=self.compose_env(args, profiles),
                                capture_output=True, text=True)
        if result.returncode:
            # Compose errors can include interpolated credentials; keep diagnostics private.
            raise ValueError(f"Compose {args[0]} failed (exit {result.returncode}); check the source YAML and env files")
        return result.stdout

    def run(self, args, profiles=None, input=None):
        """docker compose with args; input: bytes for its standard input (a deploy script for exec … sh -s)."""
        if self.environment == 'test' and profiles is not None:
            self.validate_test_isolation(profiles)
        subprocess.run(self.command + args, env=self.compose_env(args, profiles), check=True, input=input)

    @functools.cached_property
    def database(self):
        """The Database client (database_client.DatabaseClient); tests assign a fake instead."""
        if self.files:
            from project_target import NO_DATABASE
            raise ValueError(f'ENV={self.environment}: {NO_DATABASE}')
        from database_client import DatabaseClient
        return DatabaseClient(self)

    def active_model(self):
        """The Compose model of the profiles this command runs: what up, ps and exec see."""
        return json.loads(self.capture(["config", "--format", "json"]))

    def model(self):
        """The Compose model of every profile: images to build, mounts and services a profile may start."""
        return json.loads(self.capture(["config", "--format", "json"], profiles="*"))

    def render(self):
        contents = self.capture(["config"], profiles="*")
        output_dir = self.directory / ".generated"
        output_dir.mkdir(mode=0o700, exist_ok=True)
        target = output_dir / f"compose.{self.environment}.yaml"
        # Each invocation owns its temporary file, even for the same project.
        with tempfile.NamedTemporaryFile(mode="w", dir=output_dir, delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(contents)
        try:
            os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)
        return target


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--docker-directory", required=True)
    parser.add_argument("--project-directory")
    parser.add_argument("--env", default="local", help="local, test, stage, prod or an extra environment that "
                        "STAGE_ENVIRONMENTS in env/common.env lists")
    parser.add_argument("--profiles", help="Explicit profiles; an empty value selects core services")
    parser.add_argument("action", choices=["check", "config", "up", "build", "down", "ps", "logs",
                                           "phpstan", "phpstan-baseline", "phpcs", "php-lint", "php-lint-baseline", "psalm", "psalm-baseline", "semgrep", "semgrep-baseline", "security-sqlmap", "e2e", "e2e-install", "doctrine", "doctrine-diff", "doctrine-build",
                                           "restart", "composer", "npm", "cache-clear", "db-backup-prune", "image-prune", "runtime-info",
                                           "db-import", "db-import-plan", "db-restrict-grants", "db-monitor-user", "db-fixtures-load", "db-fixtures-plan", "schema-export", "schema-check",
                                           "schema-hook-install", "git-hooks", "schema-commit", "schema-resolve", "db-migrate", "db-rollback", "migration-draft", "db-dataset", "db-load", "test-prepare", "test-sync", "phpunit", "test", "release", "deploy-images", "deploy", "deploy-health", "deploy-status", "setup-capabilities", "cron-reload", "tool-access", "pipeline-deploy", "pipeline-rollback", "deploy-variables", "module-pull", "init", "doctor", "pull", "shell", "app-prepare", "app-build", "setup", "ide-init", "ide-refresh", "db-backup", "files-backup", "media-set", "db-pull", "files-pull", "media-pull", "translations-migration", "translations-migrate", "translations-base", "script-migration", "script-migrate", "script-rollback", "mock-status", "mock-reset", "autotest-check", "autotest-context", "ssh", "db-prepare", "bootstrap", "test-init", "setup-info", "db-after-load"])
    parser.add_argument("--docker-server", help="Existing PhpStorm Docker connection name for ide-init")
    parser.add_argument("--ide-config-directory", type=Path, help="PhpStorm configuration directory for Docker connection discovery")
    parser.add_argument("--command", help="QA command override, parsed as arguments (no shell); ssh: the command to run")
    parser.add_argument("--workdir", default=".", help="Composer/npm directory relative to application sources")
    parser.add_argument("--ref", default="HEAD", help="Committed schema baseline for doctrine-diff (default: HEAD)")
    parser.add_argument("--dump", help=".sql or .sql.gz dump for db-import / db-import-plan; test-prepare: import it "
                        "into ENV=test instead of the data set")
    parser.add_argument("--db-fixtures", help="Fixture set for db-fixtures-* or optional SQL after db-import hooks")
    parser.add_argument('--backup', action='store_true', help='Create a private backup first (db-import, db-load, db-pull import, deploy)')
    parser.add_argument('--dry', action='store_true', help='db-migrate/db-rollback: print the SQL without running it; '
                        'translations-migrate: show what would be written; script-migrate/script-rollback: list them')
    parser.add_argument('--steps', type=int, default=1, help='db-rollback, script-rollback: how many applied migrations to roll back (default 1)')
    parser.add_argument('--to', help='db-rollback, script-rollback: roll back every migration applied after this one')
    parser.add_argument('--deployed', help='db-rollback, script-rollback: roll back the setup (script) migrations the deploys '
                        'after this deployed commit applied (a completed deploy of ENV)')
    parser.add_argument('--full', action='store_true', help='db-backup: dump the data of every table, ignoring registry skip rules; '
                        'db-pull: the newest full backup (every table\'s data) instead of the registry one')
    parser.add_argument('--fresh', action='store_true', help='db-pull, files-pull: have the server make a new backup now and '
                        'download it')
    parser.add_argument('--extract', action='store_true', help='files-pull: write the files into the local code tree')
    parser.add_argument('--skip', action='store_true', help='db-import: leave out the data of the tables the registry marks skip')
    parser.add_argument('--media', help='test-prepare: a media set (make media-set, media-pull) to extract into the ENV=test copy')
    parser.add_argument('--backup-kind', choices=('db', 'db-short'), help='test-prepare: full or registry import')
    parser.add_argument('--from-backup', help='test-prepare: a server DB backup (.sql.gz) to load into ENV=test, '
                        'anonymised by the table registry (TEST_ANONYMIZE)')
    parser.add_argument('--set', default='dev', help='db-dataset/db-load: data set name (default dev)')
    parser.add_argument('--replace', action='store_true', help='db-load: drop every table of a non-empty database first; '
                        'deploy-variables: also replace the Bitbucket / GitHub variables that exist')
    parser.add_argument('--from', dest='source', help='deploy-variables: create the missing variables from this dotenv file (0600); '
                        'db-pull, ssh: stage, prod or an extra environment (default prod)')
    parser.add_argument('--root', action='store_true', help='ssh: root in the php-fpm container (level phpfpm)')
    parser.add_argument('--readonly', action='store_true', help='ssh: the php-fpm container without the application account')
    parser.add_argument('--host', action='store_true', help='ssh: the server itself, in the project directory (level full)')
    parser.add_argument('--docker', help='ssh: one Docker request on the project containers (level docker), e.g. "ps -a"')
    parser.add_argument('--access', action='store_true', help='ssh: list what this key may reach through the server')
    parser.add_argument('--import', dest='import_now', action='store_true', help='db-pull: load the downloaded backup (as db-import)')
    parser.add_argument('--configure', action='store_true', help='db-pull: ask again for this machine\'s backup server (setup docker/.env.backup)')
    parser.add_argument('--token-file', help='deploy-variables: access token file (0600); default BITBUCKET_ACCESS_TOKEN, '
                        'on GitHub GH_TOKEN or GITHUB_TOKEN')
    parser.add_argument('--names', action='store_true', help='deploy-variables: print the list only (no network)')
    parser.add_argument('--grep', help='e2e: only the tests whose title (with tags) matches this regular expression')
    parser.add_argument('--grep-invert', help='e2e: leave out the tests whose title (with tags) matches this')
    parser.add_argument('--files', help='e2e: spec file filters inside tests/playwright, separated by spaces (FILE[:LINE])')
    parser.add_argument('--json', action='store_true', help='e2e: also write Playwright\'s JSON report (data/playwright/report.json)')
    parser.add_argument('--url', help='e2e: run against this address (a STAGE or LIVE site) instead of ENV=test')
    parser.add_argument('--storage-states', help='e2e: ROLE=/path/state.json ..., each mounted read-only as /e2e/auth/ROLE.json')
    parser.add_argument('--data', help='e2e with url=: the results directory (default the environment\'s data/playwright)')
    parser.add_argument('--container', help='e2e: the Playwright container\'s name (so a caller can stop it)')
    parser.add_argument('--cpus', help='e2e: Playwright CPUs for this run (1..64)')
    parser.add_argument('--memory', help='e2e: this run\'s Playwright memory limit (e.g. 3072m) instead of PLAYWRIGHT_MEMORY')
    parser.add_argument('--run-env', help='e2e: AUTOTEST_NAME=VALUE ..., given to the Playwright container')
    parser.add_argument('--report', choices=['add', 'new'], help='e2e: add this run to the existing unified run report '
                        '(make autotest-e2e report=add) or start it again (new; a session\'s run: setup-server)')
    parser.add_argument('--projects', help='e2e: Playwright projects to run (candidate project project-alone ...), each a --project')
    parser.add_argument('--shard', help='e2e: this run is Playwright\'s shard i of N (i/N, e.g. 2/4): --shard=i/N')
    parser.add_argument('--framework-content', help='e2e: a directory of the test framework\'s spec directories (modules/, '
                        'core/, theme/, mocks/) from another commit, used over the framework\'s own for this run')
    parser.add_argument('--module', help='phpunit: run only this module suite (or shop)')
    parser.add_argument('--filter', dest='test_filter', help='phpunit: --filter pattern')
    parser.add_argument('--no-sync', action='store_true', help='phpunit, test kind=phpunit|smarty: do not refresh the test application copy first')
    parser.add_argument('--kind', help='test: the check kind (e2e, unit-ts, phpunit, phpstan, psalm-taint, deps-audit, '
                        'exposed-files, leaks, smarty, php-compat, secrets, duplicates, migrations, integrity)')
    parser.add_argument('--area', help='test: the tests of this area (@area:A; PHPUnit group area:A)')
    parser.add_argument('--asana', help='test: the tests linked to this Asana task')
    parser.add_argument('--changed', help='test: what changed since this Git revision')
    parser.add_argument('--suite', help='test: one suite (PHPUnit suite name; module.M for integrity)')
    parser.add_argument('--case', help='test: one case (its code, a PHPUnit filter, a check id)')
    parser.add_argument('--report-dir', help='test: the run report directory (default data/playwright/report of ENV=test)')
    parser.add_argument('--workers', help='test kind=e2e: Playwright workers (as make autotest-e2e workers=)')
    parser.add_argument('--allow-dirty', action='store_true', help='release: allow uncommitted setup changes (not for real releases)')
    parser.add_argument('--no-transfer', action='store_true', help='deploy-images: images are already on the target')
    parser.add_argument('--release-ref', help='deploy: shop tag or commit to deploy')
    parser.add_argument('--rollback', action='store_true', help='deploy: deploy the previous release again; '
                        'deploy-health: check the rollback of the attempt')
    parser.add_argument('--attempt', help='deploy, deploy-health, deploy-status: the deploy attempt id (DEPLOY_ATTEMPT)')
    parser.add_argument('--field', help='deploy-status: print one value only (live, code_reached, outcome)')
    parser.add_argument('--fetch', action='store_true', help='deploy-status: fetch the build root first (proves its deploy key)')
    parser.add_argument('--run-id', help='deploy-status: the CI run id for the document\'s run')
    parser.add_argument('--run-attempt', help='deploy-status: the CI run attempt for the document\'s run')
    parser.add_argument('--request-id', help='deploy-status: the caller\'s request id for the document\'s run')
    parser.add_argument('--operation', help='deploy-status: the caller\'s operation (deploy, status) for the document\'s run')
    parser.add_argument('--deploy-variables', help='deploy: project variables for the scripts after the copy, '
                        '"NAME=value NAME ..." (a bare NAME takes its value from the environment)')
    parser.add_argument('--rollback-to', help='deploy: with --rollback, the completed deploy\'s commit to return to')
    parser.add_argument('--name', help='module-pull: module directory name; migration-draft, translations-migration, script-migration: file name after the time '
                        '(default schema)')
    parser.add_argument('--refresh-test', action='store_true', help='Stop and refresh the isolated test application checkout')
    parser.add_argument('--output', help='New backup destination (db-backup: .sql or .sql.gz; files-backup: .tar.gz)')
    parser.add_argument('--timeout', type=int, default=90, help='Container readiness timeout in seconds')
    parser.add_argument('--service', help='One enabled service for logs/restart')
    parser.add_argument('--follow', action='store_true')
    parser.add_argument('--tail', type=int, default=100)
    parser.add_argument('--day', help='logs: the log collector\'s files of one day (YYYY-MM-DD, today, yesterday)')
    parser.add_argument('--apply', action='store_true', help='Apply the pruning plan')
    parser.add_argument('--php', help='php-lint, php-lint-baseline: check for this PHP version (x.y) instead of PHP_VERSION')
    parser.add_argument('--paths', help='php-lint: only these paths of the shop (space-separated) instead of config/php-lint/scope.txt')
    parser.add_argument('--prestashop', help='phpstan: analyse against this PrestaShop release\'s core (make phpstan ps=<version>)')
    parser.add_argument('--targets', help='security-sqlmap: the targets file (default config/security/sqlmap-targets.txt)')
    parser.add_argument('--cache', action='store_true', help='image-prune: include the Docker build cache')
    args = parser.parse_args()
    if args.timeout < 1:
        parser.error('--timeout must be positive')
    if args.tail < 0: parser.error('--tail must not be negative')
    if args.action == 'setup-info':
        setup_info()
        return 0
    try:
        from project_env_files import require_setup_version
        require_setup_version(args.docker_directory)
        require_environment(args.docker_directory, args.env)
        if args.action in ('pipeline-deploy', 'pipeline-rollback'):
            # Before Project: the step writes env/<env>.env itself and runs each make step afresh.
            from project_pipeline import pipeline_deploy
            return pipeline_deploy(args.docker_directory, args.env, args.project_directory,
                                   kind='rollback' if args.action == 'pipeline-rollback' else 'deploy')
        if args.action == 'deploy-health':
            # Before Project, as pipeline-deploy: a workflow step without the environment's secrets runs it.
            from project_deploy_health import deploy_health
            return deploy_health(args.docker_directory, args.env, attempt=args.attempt, rollback=args.rollback)
        if args.action == 'setup-capabilities':
            # Data only: the env files of ENV, no project code (before Project, which would also need its secrets).
            from release_sandbox import BASE_CAPABILITIES, CAPABILITY, capabilities
            hardened, reason = capabilities(args.docker_directory, args.env)
            print(' '.join(BASE_CAPABILITIES + ((CAPABILITY,) if hardened else ())))
            if reason:
                print(f'{CAPABILITY}: no ({reason})', file=sys.stderr)
            return 0
        if args.action == 'deploy-status':
            from project_attempts import deploy_status
            run = {'operation': args.operation, 'request_id': args.request_id,
                   'run_id': int(args.run_id) if (args.run_id or '').isdigit() else args.run_id,
                   'run_attempt': int(args.run_attempt) if (args.run_attempt or '').isdigit() else args.run_attempt}
            return deploy_status(args.docker_directory, args.env, attempt=args.attempt, field=args.field, fetch=args.fetch,
                                 run=run if any(run.values()) else None)
        if args.action == 'deploy-variables':
            from project_ci import deploy_variables
            return deploy_variables(args.docker_directory, args.env, source=args.source, replace=args.replace,
                                    token_file=args.token_file, names_only=args.names)
        if args.action in ("init", "ide-init", "bootstrap", "setup"):
            initialize_env(args.docker_directory, args.env)
            from project_bootstrap import ensure_generated_secrets
            ensure_generated_secrets(args.docker_directory, args.env)
        project = Project(args.docker_directory, args.env, args.project_directory, args.profiles)
        if args.action == 'runtime-info':
            from project_policy import DEFAULTS
            from project_prestashop import is_prestashop
            print(f'Environment: {project.environment}; project: {project.name}; profile: {project.settings["PROFILE"] or "generic"}')
            for key in DEFAULTS:
                if is_prestashop(project) or not key.startswith('PS_'):
                    print(f'{key}={project.settings[key]}')
        elif args.action == 'image-prune':
            from project_images import prune_images
            prune_images(project, args.apply, args.cache)
        elif args.action == 'db-backup-prune':
            from project_storage import prune_backups
            prune_backups(project, args.apply)
        elif args.action in ('restart', 'logs', 'composer', 'npm', 'cache-clear'):
            from project_commands import restart, logs, composer, npm, cache_clear
            if args.action == 'restart': restart(project, args.service, args.timeout)
            elif args.action == 'logs': logs(project, args.service, args.follow, args.tail, args.day)
            elif args.action == 'composer': composer(project, args.command, args.workdir)
            elif args.action == 'npm': npm(project, args.command, args.workdir)
            else: cache_clear(project)
        elif args.action == 'test-init':
            from project_bootstrap import initialize_test
            initialize_test(project, refresh=args.refresh_test)
        elif args.action == 'bootstrap':
            from project_bootstrap import bootstrap
            project = bootstrap(project)
        elif args.action == 'db-after-load':
            from database_load import run_after_load
            if not run_after_load(project, required=True):
                print('No after-load scripts (config/after-load/common/*.php, config/after-load/<ENV>/*.php).')
        elif args.action == 'db-prepare':
            project.run(['up', '-d', '--no-deps', '--no-build', '--pull', 'never', '--wait', '--wait-timeout', str(args.timeout), 'database'])
        elif args.action == 'db-monitor-user':
            from database_grants import create_monitor_user
            create_monitor_user(project)
        elif args.action == 'db-restrict-grants':
            from database_grants import restrict_grants
            restrict_grants(project)
        elif args.action == 'db-backup':
            # Server backups follow the table registry: structure of every table, data of imported ones.
            # An export follows the table registry (skip tables: structure only); full=1 dumps everything.
            backup_database(project, args.output, registry=not args.full)
        elif args.action == 'media-set':
            from project_media import build_media_set
            build_media_set(project, args.set, args.output)
        elif args.action == 'files-backup':
            from project_files import backup_files
            backup_files(project, args.output)
        elif args.action == "ide-init":
            initialize_ide(project, args.docker_server, args.ide_config_directory)
        elif args.action == "ide-refresh":
            refresh_ide(project)
        elif args.action == "init":
            initialize_directories(project)
        elif args.action == "setup":
            from project_setup import run_setup
            project = run_setup(project, args.timeout)
        elif args.action == "app-prepare":
            from project_application import prepare_application
            prepare_application(project)
        elif args.action == "app-build":
            from project_build import app_build
            app_build(project)
        elif args.action == "doctor":
            doctor(project)
        elif args.action == "pull":
            pull_images(project)
        elif args.action == "shell":
            project.run(["exec", "php-fpm", "sh"])
        elif args.action == "check":
            project.capture(["config", "--quiet"], profiles="*")
            validate_configuration(project)
            print(f"Valid: {project.name}; sources: {project.directory}")
        elif args.action == "config":
            print(project.render())
        elif args.action == "build":
            from project_images import build_images
            build_images(project)
        elif args.action == "up":
            start_project(project, args.timeout)
        elif args.action in ("down", "ps"):
            project.run([args.action])
        elif args.action == "schema-commit":
            from database_schema import commit_schema
            commit_schema(project)
        elif args.action == "schema-resolve":
            from database_registry import resolve
            resolve(project)
        elif args.action == "db-migrate":
            from database_migrations_guarded import migrate
            migrate(project, dry=args.dry)
        elif args.action == "migration-draft":
            from database_migrations_guarded import draft_migrations
            draft_migrations(project, name=args.name or 'schema')
        elif args.action == "db-rollback":
            from database_migrations_guarded import rollback
            if args.deployed:
                from project_deploy import deployed_entry, history, migrations_after
                entries = history(project)
                names = migrations_after(entries, deployed_entry(entries, args.deployed)['commit'])
                rollback(project, names=names, dry=args.dry)
            else:
                rollback(project, steps=args.steps, to=args.to, dry=args.dry)
        elif args.action == "db-dataset":
            from database_dataset import build_dataset
            build_dataset(project, args.set)
        elif args.action == "db-load":
            run_load(project, plan_load(project, dataset=args.set, replace=args.replace), backup=args.backup)
        elif args.action == "test-prepare":
            from project_testing import prepare_tests
            prepare_tests(project, args.set, dump=args.dump, media=args.media, backup=args.from_backup,
                          backup_kind=args.backup_kind)
        elif args.action == "test-sync":
            from project_bootstrap import initialize_test
            initialize_test(project, refresh=(project.directory / '.generated/test/initialized').is_file())
        elif args.action == "release":
            from project_release import build_release
            build_release(project, allow_dirty=args.allow_dirty)
        elif args.action == "deploy-images":
            from project_release import deploy_images
            deploy_images(project, transfer=not args.no_transfer)
        elif args.action == "deploy":
            from project_deploy import deploy_code
            deploy_code(project, args.release_ref, backup=args.backup, rollback=args.rollback, attempt=args.attempt,
                        to=args.rollback_to, variables=args.deploy_variables or '')
        elif args.action == "cron-reload":
            from project_deploy import reload_cron
            reload_cron(project)
        elif args.action == "tool-access":
            if not is_server(project.environment):
                raise ValueError('make tool-access applies setup-server\'s tool access to a server: ENV=stage, prod or an extra environment')
            from project_tool_access import apply_tool_access
            apply_tool_access(project)
        elif args.action == "module-pull":
            from project_deploy import module_pull
            module_pull(project, args.name)
        elif args.action == "test":
            from project_test_kinds import run_test_kind
            selection = {name: getattr(args, name) for name in ('area', 'module', 'asana', 'changed', 'suite', 'case')}
            run_test_kind(project, args.kind or '', selection, report=args.report, report_dir=args.report_dir,
                          sync=not args.no_sync, workers=args.workers)
        elif args.action == "phpunit":
            from project_testing import run_phpunit
            run_phpunit(project, args.module, args.test_filter, sync=not args.no_sync)
        elif args.action == "git-hooks":
            from git_hooks import install_git_hooks
            from hook_tools import ensure_tools
            ensure_tools()
            install_git_hooks(project)
        elif args.action in ("schema-export", "schema-check", "schema-hook-install"):
            {"schema-export": export_schema, "schema-check": check_schema,
             "schema-hook-install": install_schema_hook}[args.action](project)
        elif args.action == "db-pull":
            from database_pull import pull
            target = pull(project, args.source or 'prod', reconfigure=args.configure, full=args.full, fresh=args.fresh,
                          then_import=args.import_now, backup=args.backup)
            if not args.import_now:
                print(f'Load it: make db-import file={target}   (or next time: make db-pull import=1)')
        elif args.action == "files-pull":
            from project_files import pull_files
            target = pull_files(project, args.source or 'prod', fresh=args.fresh, extract=args.extract,
                                reconfigure=args.configure)
            if not args.extract:
                print(f'Put them in the code tree: make files-pull extract=1   (or by hand: tar -xzf {target})')
        elif args.action == "media-pull":
            from project_files import pull_files
            target = pull_files(project, args.source or 'prod', reconfigure=args.configure, word='media')
            print(f'Put it in the test copy: make test-prepare backup=FILE media={target}')
        elif args.action == "script-migration":
            from script_migrations import scaffold
            scaffold(project, args.name)
        elif args.action == "script-migrate":
            from script_migrations import migrate
            migrate(project, dry=args.dry)
        elif args.action == "script-rollback":
            import script_migrations
            if args.deployed:
                from project_deploy import deployed_entry, history, migrations_after
                entries = history(project)
                commit = deployed_entry(entries, args.deployed)['commit']
                plans = script_migrations.rollback_plan(project, names=migrations_after(entries, commit,
                                                                                         'script_migrations'))
                # The rollback deploy undoes the setup migrations next (make db-rollback deployed=): every one is
                # checked now too, so nothing changes when either cannot be undone.
                from database_migrations_guarded import migrations_directory, migrations_enabled, rollback
                sql = migrations_after(entries, commit)
                if sql and migrations_enabled(project) and migrations_directory(project).is_dir():
                    rollback(project, names=sql, check=True)
                script_migrations.rollback(project, plans=plans, dry=args.dry)
            else:
                script_migrations.rollback(project, steps=args.steps, to=args.to, dry=args.dry)
        elif args.action == "translations-migration":
            from project_translations import draft_migration
            draft_migration(project, args.name)
        elif args.action == "translations-base":
            from project_prestashop import is_prestashop, generic_refusal
            from project_translations import take_base
            if not is_prestashop(project):
                raise generic_refusal('translations-base')
            if project.environment != 'local':
                raise ValueError('make translations-base reads the local shop: run it with ENV=local')
            take_base(project)
        elif args.action == "translations-migrate":
            from project_translations import migrate_translations
            if migrate_translations(project, dry=args.dry) and project.environment != 'local':
                # The shop reads the new texts only from a cleared cache and new php-fpm workers (OPcache), as after a deploy.
                from project_deploy import clear_cache, reload_php
                clear_cache(project)
                reload_php(project)
        elif args.action == "ssh":
            from server_access import connect
            return connect(project, args.source or 'prod', root=args.root, readonly=args.readonly, host=args.host,
                           command=args.command or '', docker=args.docker or '', access=args.access)
        elif args.action in ("db-import", "db-import-plan"):
            # Every dump table must be classified; the plan only reports, the import may ask.
            plan = plan_load(project, dump=args.dump or '', fixtures=args.db_fixtures, skip=args.skip,
                             interactive=False if args.action == "db-import-plan" else None)
            if args.action == "db-import-plan":
                print('\n'.join(plan.lines(project)))
            else:
                run_load(project, plan, backup=args.backup)
        elif args.action in ("db-fixtures-load", "db-fixtures-plan"):
            plan = plan_load(project, fixtures=args.db_fixtures)
            if args.action == "db-fixtures-plan":
                print('\n'.join(plan.lines(project)))
            else:
                print(plan.lines(project)[0])
                run_load(project, plan)
        elif args.action == "phpstan-baseline":
            baseline = project.settings["PHPSTAN_BASELINE_FILE"]
            if not baseline or not baseline.startswith("/"):
                raise ValueError("Set PHPSTAN_BASELINE_FILE to the mounted baseline file's container path")
            project.run(["run", "--rm", "--no-deps", "--entrypoint", "phpstan", "php-phpstan",
                         "analyse", "--configuration=/tmp/phpstan/config/phpstan.neon",
                         f"--generate-baseline={baseline}", "--allow-empty-baseline"], profiles="phpstan")
        elif args.action == "doctrine-build":
            project.run(["build", "php-doctrine-migrations"], profiles="doctrine")
        elif args.action == "doctrine-diff":
            from database_migrations import generate_migration
            generate_migration(project, args.ref)
        elif args.action == "doctrine":
            arguments = shlex.split(args.command or "status")
            project.run(["run", "--rm", "--no-deps", "php-doctrine-migrations"] + arguments, profiles="doctrine")
        elif args.action == "e2e":
            from project_e2e import run as run_e2e
            run_e2e(project, args.command, grep=args.grep, grep_invert=args.grep_invert, files=args.files,
                    json_report=args.json, url=args.url, states=args.storage_states, data=args.data, name=args.container,
                    memory=args.memory, cpus=args.cpus, run_env=args.run_env, report=args.report, projects=args.projects,
                    framework_content=args.framework_content, shard=args.shard)
        elif args.action in ("php-lint", "php-lint-baseline"):
            from project_upgrade import php_lint
            php_lint(project, args.php, args.paths, baseline=args.action == "php-lint-baseline")
        elif args.action == "phpstan" and args.prestashop:
            from project_upgrade import phpstan_prestashop
            phpstan_prestashop(project, args.prestashop, args.command)
        elif args.action == "security-sqlmap":
            from project_security import sqlmap
            sqlmap(project, args.targets, args.dry)
        elif args.action == "autotest-check":
            from project_autotest_check import autotest_check
            autotest_check(project)
        elif args.action == "autotest-context":
            from project_autotest import context_lines
            print('\n'.join(context_lines(project)), flush=True)
        elif args.action == "mock-status":
            from project_mock import status as mock_status
            mock_status(project)
        elif args.action == "mock-reset":
            from project_mock import reset as mock_reset
            mock_reset(project)
        elif args.action == "e2e-install":
            from project_e2e import install as install_e2e
            install_e2e(project, container=args.container)
        else:
            from project_commands import run_qa
            run_qa(project, args.action, args.command)
        if args.action not in ('ide-init', 'ide-refresh', 'test-init', 'setup-info', 'autotest-context') and (project.directory / '.idea/php.xml').is_file():
            refresh_ide(project)
        return 0
    except (ValueError, OSError, EOFError, subprocess.CalledProcessError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
