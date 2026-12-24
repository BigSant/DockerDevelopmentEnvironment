# Architecture

Reference for agents and maintainers: structure, contracts and the rules that keep projects safe.
The user guide is Lithuanian (`doc/lt/`); this file is the only English document.

## 1. What this repository is

One shared checkout (`~/Projects/setup`) builds and runs an isolated Docker stack per PHP project
(PrestaShop 1.6–9, Akeneo or generic PHP). Projects keep only their own settings and sources; every
recipe, image and command lives here. Nothing is copied into projects except what `create-project`
scaffolds once.

The Release workflow publishes `master`, its version tag and `deploy/local` atomically after CI.
setup-server's optional local updater follows `deploy/local` over Git SSH and fast-forwards clean
administrator-owned master checkouts only. It keeps local edits/branches, runs both repositories' A-level
tests and journals rollback/recovery. It updates Git sources, not installed root-owned host helper copies.

```
setup/
  create-project, create_project.py   new project scaffold / wizard (writes the --ci bitbucket|github pipeline)
  install-host, install_host.py       once per machine: packages, root-owned host helpers, sudoers rule
  docker/
    project.py, project.mk            the runner and the Make front end every project includes
    project-settings.yaml             the list of project settings (only these reach the runner)
    project_*.py, database_*.py       runner modules (policy, bootstrap, IDE, testing, release, deploy, DB)
    docker/<service>/                 Dockerfile + docker-compose.yml per service (catalogue)
    profile/<profile>/                image-baked per-profile config (prestashop, akeneo)
    database-profile/<profile>/       NOT baked: default table registry, data-set recipe, safe after-import SQL
    runtime/                          scripts used inside containers (start, templates, PS adapters, cron, dbmonitor, metrics,
                                      e2e/: the e2e runner mounted as /e2e/config; it runs the shared test framework)
    autotest/                         host side of the e2e runner: make autotest-prepare / autotest-e2e / autotest-egress-probe
    project_autotest_check.py         make autotest-check (offline: e2e settings, egress list, module review, after-import result)
    project_mock.py, docker/mock/     ENV=test's outside-service simulator (WireMock; MOCKS=off leaves it out); its shared
                                      stub sets are the test framework's mocks/, as tests/project.json names them
    project_manifest.py               tests/project.json: the shared stub sets and seeds (core, modules) a project takes
    compatibility.json                PrestaShop line -> supported PHP / MySQL / MariaDB
  templates/                          create-project sources (minimal, shared Makefile), pipelines/ (Bitbucket, GitHub)
  tools/live-probe/                   setup-probe.php: read-only PHP 5.6+ probe uploaded to a LIVE server -> setup settings report
  tools/release.py                    the next release from doc/RELEASES.md's Unreleased section (CI runs it on master)
  tests/                              unittest suite (A: no Docker; B: opt-in disposable containers)
```

A project (example `~/Projects/beta`):

```
beta/
  app/                 environment repository (beta_docker)
    Makefile           includes setup/docker/project.mk
    env/common.env     shared settings (git);  env/<env>.env private settings (not in git)
    compose/           optional Compose overrides (base, per env)
    config/<service>/  optional drop-ins per container (php, apache, nginx-proxy, mysql, cron, …)
    database/          schema/ (snapshot), migrations/, table-registry.txt, after-import/, data/<set>/, fixtures/
    public/            the shop's own repository (never managed by setup)
  data/                runtime data (DB files, Mailpit, cron history, TLS, profiling); nginx-proxy alone
                       reads ssl/ (Apache is plain HTTP); an empty stage/prod ssl/ gets a self-signed pair
                       generated inside the container, a provisioned or half pair is never replaced
```

## 2. The runner

`make <action>` → `project.py --docker-directory app --project-directory <root> --env <ENV> <action>`.
Before anything else every action except `setup-info` checks `SETUP_MIN_VERSION` (env/common.env)
against `VERSION`. `pipeline-deploy` and `deploy-variables` then run without `Project` (no Compose,
no env/<env>.env needed): they read the committed env files with `project_env_files` and start
`make` steps afresh. Constructing `Project` is the contract every other action relies on:

1. Env files: `setup/docker/.env` (versions) → `env/common.env` → `env/<env>.env`, read by one dotenv parser
   (`project_env_files`; an unreadable line stops with its line number). A key named in
   an env file is dropped from the process environment (`hides_process_value`, shared with the Deployment variables list), so a previous project's exports never select
   this stack. Exception: the pipeline secrets (`PROCESS_SECRETS`: DB/monitor passwords, dbmonitor
   and metrics tokens, PS keys) keep their process value when the env files leave them blank or
   unset, and Compose gives the process environment precedence — that is how Bitbucket Deployment
   variables and GitHub environment secrets (expanded by `pipeline-deploy`) arrive. Setup's own `.env` sets no secret defaults. `APP_ENVIRONMENT` names have no
   blank exception: a server env file must not mention them at all for the process value to arrive.
2. Settings: only the keys in `project-settings.yaml` are read. A new setting must be added there.
   `DOMAIN` may list hostnames and `DOMAIN_<NAME>` variable names (`project_domains`; names, not `${…}`,
   because setup's dotenv parser does not interpolate and Compose does). Right after the settings are read
   `DOMAIN` becomes the first hostname, in the settings and in the process environment (which Compose
   prefers to `--env-file`), so every existing use keeps one hostname; `SETUP_DOMAIN_HOSTS` carries them
   all to nginx-proxy's site `server_name`, a generated network-alias overlay, the default `METRICS_URLS`
   and, locally, `/etc/hosts`, the host Nginx route and the mkcert certificate. Setup writes none of them
   into the database: after-import SQL may use `${DOMAIN_<NAME>}` for the names `DOMAIN` lists.
3. Policy (`project_policy.resolve_policy`): defaults, validation and derived values: cache modes,
   MAIL_MODE (mailpit when the service runs), TZ, resources (`<SERVICE>_MEMORY/_CPUS` → buffer pool,
   FPM pool, memcached/redis memory), OPcache's size, PS_SSL, DATABASE_PERFORMANCE_SCHEMA. Results go into the process
   environment used for Compose interpolation. OPcache is sized once for every PHP version: `PHP_OPCACHE_MEMORY`
   (empty: 512m, at most half of `PHP_MEMORY`) becomes `PHP_OPCACHE_MEMORY_MB` and `PHP_OPCACHE_INTERNED_STRINGS_MB`
   (an eighth) for `runtime/php-policy/90-cache.ini`, which also sets `max_accelerated_files`,
   `max_wasted_percentage`, `opcache.enable_file_override` (always `0`: PrestaShop deletes and rebuilds PHP files at run
   time) and `realpath_cache_size` (`16M` in `ENV=test`, else `4096K`); no per-version `php.ini` sets the
   OPcache sizing keys (a test guards it). Its shared memory is part of the
   php-fpm container, so with OPcache on the derived `PHP_FPM_MAX_CHILDREN` is
   `(PHP_MEMORY − max(128 MB, PHP_OPCACHE_MEMORY)) // PHP_FPM_PROCESS_MEMORY` (2 to 256); with it off, 128 MB for the master.
   ENV=test runs a frozen copy of the shop, so `CACHE_MODE=auto` defaults to `on` (`PHP_OPCACHE_VALIDATE_TIMESTAMPS=off`,
   `PS_SMARTY_COMPILE=never`, `XDEBUG_MODE=off`; an explicit `CACHE_MODE=off` still overrides it), `TEST_RESOURCES` sets
   `PHP_MEMORY` 1536m with `PHP_FPM_PROCESS_MEMORY` 96m (10 pre-forked FPM children beside a 512 MB OPcache, or 5 at 1g,
   with `start/min/max_spare = max_children` unless overridden), Apache disables `mod_deflate` and `proxy_fcgi:trace2`,
   `nginx-proxy` disables `gzip` and raises `keepalive_requests` to 100000 (`http2 on;`, `proxy_buffering on;` and an
   upstream `keepalive_timeout` below Apache's `KeepAliveTimeout` apply everywhere), and
   `runtime/database-entrypoint.sh` writes `ENV=test`-only `zz-test.cnf` (`innodb_doublewrite = OFF`,
   `innodb_flush_log_at_trx_commit = 0`, `tmp_table_size = 128M`, `max_heap_table_size = 128M`), leaving `local`,
   `stage` and `prod` untouched.
   On a developer machine (local/test) `project_health.check_engine_memory` warns when the limits of the containers
   that start, with Playwright for an e2e run, add up to more than the Docker engine's memory (`docker info` MemTotal,
   less 512 MB for the engine itself): Docker Desktop runs them all in one VM, and when their real use passes it, the
   VM's kernel kills its largest process (mysqld, Chrome) with `OOMKilled=false` and nothing in the host's kernel log.
4. Compose files: the project network and the four core services (`DATABASE_ENGINE` picks mysql or
   mariadb; a project `include` of them is refused), the generated `APP_ENVIRONMENT` overlay
   (`project_app_environment`: `NAME: ${NAME-}` for each listed name in php-fpm and, when enabled,
   cron; references only, content-addressed under `.generated/`, refused for invalid names and names
   setup owns — every setting plus `DATABASE_`, `PS_`, `PHP_`, `CRON_`, … — and loaded before the
   project files so an explicit project definition wins), the project's optional compose sources, every `SERVICES=` catalogue entry
   (`docker/<name>/docker-compose.yml`), env overrides, the generated network aliases of a `DOMAIN` list,
   then a generated overlay that drops optional config mounts whose source is absent (Compose would
   create them root-owned).
5. Guards: stage/prod require explicit core limits; stage/prod tools (pma, mailpit, cron, dbmonitor, metrics)
   require an allowlist (their tokens are optional; a metrics token that is set needs 24+ characters); test must be isolated (own code copy, data and DB).
6. Per-image fingerprints (`setup_release.image_suffixes`): each built image's tag ends in a hash of
   only its own inputs (Dockerfile, COPY sources, build args, profile, parent fingerprint).
7. Stage/prod: `APP_UID/APP_GID` become the container user; with `DEPLOY_CONTEXT`, exec/ps/logs go
   to that Docker context while build/config stay local, and up/down/run are refused (use the release).
   A files target (`DEPLOY_MODE=files`, `project.files`): every compose command but build/config/images/pull is
   refused, `project.database` refuses ("files deploy target: no database managed here"), no secret store overlay,
   and neither container limits, tool allowlists nor `DATABASE_ROOT_PASSWORD` are required; `DEPLOY_CONTEXT` is refused.

## 3. Images

```
php-fpm-base-<env>-<php>-…      setup/docker/docker/php-fpm/<php>/Dockerfile (extensions incl. memcached/redis, not enabled)
  └─ <project>-php-fpm-core      setup/docker/Dockerfile: profile overlay, optional PrestaShop release, setup runtime
       └─ <project>-php-fpm      project Dockerfile, must start FROM ${SETUP_PHP_IMAGE} (pass-through by default)
cron, dbmonitor, metrics         reuse the project PHP image
mysql / mariadb, webserver (apache), nginx-proxy, pma, mailpit, redis, memcached   one image each
php-phpstan, php-cs, php-lint, php-psalm, semgrep, sqlmap, playwright   QA tools: started only by their make target (make psalm …), never by up
php-phpstan-ps                  php-phpstan + a PrestaShop release as /var/www/html, one per make phpstan ps=<version>
```

The setup runtime is baked into the PHP image (targets need no setup checkout) and bind-mounted over
it locally. `make image-prune` lists setup images (labels `setup.*`) that nothing uses or whose
fingerprint is outdated; it removes only with `apply=1`.

## 4. Container contracts

- **Drop-ins**: each container reads project files at a fixed level (PHP ini, Apache global/vhost,
  nginx http/server/location, MySQL cnf + `init.d`, redis). Files ending `.template` are rendered at
  start by `runtime/render-templates.sh` with strict `${VAR}` substitution from the container env.
  An unknown variable is a start error. CORE files are never edited by projects.
- **Application environment**: php-fpm and cron (the services that run the application code; PHPUnit
  runs in php-fpm) get the same DB connection (`DATABASE_HOST/PORT/NAME/USER/PASSWORD`), `DOMAIN`,
  `PROJECT_NAME`, `SETUP_ENV` and every `APP_ENVIRONMENT` name. Project-defined services get neither.
- **MySQL `init.d`** (`*.sql`, `*.sql.template`, `*.sh`) runs once, when the data directory is created.
- **Who writes the project tree**: a service with a writable bind mount of the project tree (`${PROJECT_*}`,
  `${ROOT_DIRECTORY}`) runs as a project account (`user: "${HOST_UID}:${HOST_GID}"`, `${DATABASE_UID…}`,
  `${APP_UID…}`), so its files stay removable by the checkout's owner (a session's destroy); only `webserver` starts as
  root (Apache binds, then serves as its daemon user and writes nothing there). A `docker run` setup starts itself
  passes `--user` unless it mounts nothing writable. `tests/test_service_users.py` checks every compose file of
  `docker/docker/` and every `docker run` of `docker/*.py`, so a new service or command is held to it unlisted.
- **Optional QA configuration.** PHP lint, Psalm, PHPStan, PHP CS Fixer and Semgrep use the project's files
  under `config/<tool>/` when present. The tool image supplies each missing default under `/opt`. In
  `ENV=test`, setup omits empty directories and mounts populated ones read-only. The runner can read the
  defaults even when the only writable mount holds reports. A writable project directory receives missing
  defaults on first use. Accepting findings with php-lint, Psalm or Semgrep requires that writable mount.
- **Psalm taint analysis** (`SERVICES=php-psalm`, `docker/docker/php-psalm/`): one image (Psalm PHAR pinned by
  `PSALM_VERSION` + `PSALM_SHA256`, run on `PSALM_PHP_VERSION`) analyses the code for the project's `PHP_VERSION`.
  The container reads the shop offline through a read-only mount. Psalm and the reason check use the same
  baseline even when the project only provides `psalm.xml`. Reports and cache go to `.generated/psalm/`.
  Each run generates `class X extends XCore {}` for the core classes the shop does not override
  as code (an extraFiles directory, not a stub: a stub class whose parent is a project override is never
  analysed), and setup's `stubs/prestashop.phpstub` adds the taint sources, sinks and escapers on the `*Core`
  classes. Every baseline entry carries a `<!-- reason: … -->`; `make psalm` fails without one.
- **php -l and PHPCompatibility** (`SERVICES=php-lint`, `docker/docker/php-lint/`, `project_upgrade.py`): two
  images, run one after the other by `make php-lint`. `php-lint` is the official `php:<x.y>-cli-alpine` of the
  version the code must run on (`PHP_LINT_VERSION`, set by `php=`; default the project's `PHP_VERSION`), one per PHP
  version and shared by every project; `php-lint-compat` is PHP_CodeSniffer 4 + PHPCompatibility 10 (pinned by version
  and sha256) on `PHP_LINT_TOOL_PHP_VERSION` with `setup-php-lint`, which walks `config/php-lint/scope.txt` (pruning
  `!` excludes) into `.generated/php-lint/targets.txt`, reads `php -l`'s `syntax-<x.y>.txt`, runs PHPCompatibility with
  that version as `testVersion`, and gates errors on `config/php-lint/baseline.json` (entries per PHP version: check,
  rule, path, message, each with a reason). Both read the shop read-only, have no network and run as the developer.
- **PHPStan against another PrestaShop release** (`make phpstan ps=<version>`, `php-phpstan-ps`): the
  `prestashop` target of `docker/docker/php-phpstan/Dockerfile` copies the release into `/var/www/html` of the
  PHPStan image (from `prestashop/prestashop:<version>` for 1.7+, as `PS_RELEASE=on` does; the GitHub release zip for
  1.6), one image per release (Docker's cache is the release cache). The runner mounts only the shop's own
  `modules/`, `override/` and `themes/` over it read-only (`docker compose run -v`), so every `/var/www/html` path
  of the project's unchanged `phpstan.neon` (paths, `bootstrapFiles`, `scanDirectories`) resolves against the target
  core. The entrypoint wraps the configuration (`data/phpstan/prestashop-<version>/phpstan.neon`: own `tmpDir`,
  `reportUnmatchedIgnoredErrors: false`); reports go to the same directory. No network, `_PS_ROOT_DIR_=/var/www/html`
  for php-dev-tools' bootstrap. The default `php-phpstan` service is unchanged.
- **Semgrep** (`SERVICES=semgrep`, `docker/docker/semgrep/`): the official image plus setup's PrestaShop rules and
  `setup-semgrep`, offline (`--metrics=off`, no version check, no registry), shop read-only at `/src` (semgrep's Docker
  convention). The runner walks `config/semgrep/scope.txt` itself and prunes `!` excludes before semgrep sees them (a
  module's vendor tree costs minutes to stat over Docker Desktop's file sharing), adds the project's
  `config/semgrep/*.yml` rules, ignores inline `nosemgrep`, and gates ERROR/WARNING findings on
  `config/semgrep/baseline.yml` (rule + path + code, each with a reason); INFO is a review list.
- **sqlmap** (`SERVICES=sqlmap`, `docker/docker/sqlmap/`, `project_security.py`): `make security-sqlmap` goes through
  `project_testing.test_project` (ENV=test only, prepared, own database; stage/prod/extra refused), targets only
  ENV=test's `DOMAIN` on its Compose network (a targets-file URL on another host is refused), with fixed options (no
  `--os-*`/`--file-*`/dump/crawl/proxy). The container (`setup-sqlmap`) re-checks host and options from `SQLMAP_HOST`,
  runs without capabilities as the developer, and writes only `.generated/test/data/sqlmap/`.
- **PrestaShop config** (`parameters.php` / `settings.inc.php`) is generated from env keys at PHP start;
  a missing key is an error. `bootstrap` generates local/test keys only. `PS_VERSION` must match the code.
  An empty or missing web directory (no checkout yet) skips every PrestaShop step and writes nothing there.
- **Target metrics** (`SERVICES=metrics`, `runtime/metrics/`): the tool site `metrics.<domain>` (`sites.metrics.conf`,
  HTTP and HTTPS servers like `cron.`/`backup.`; the main site has no `/metrics`). Prometheus `/metrics` and the text
  report `/feed` there are guarded by the allowlist and the service's optional bearer token; every other page by the
  allowlist and the optional `METRICS_HTPASSWD` Basic-auth, which `location ~ ^/(metrics|feed)$` turns off because
  both use the `Authorization` header.
  Collection is the sampler's (`sampler.php`, started with `php -S` by `start.sh`): its minute loop collects every
  group a few seconds after each minute starts into `snapshot.json` in `data/<env>/metrics` (bind mount
  `/var/lib/setup-metrics`, kept when the container is recreated; `problems` holds, per group, why its failed parts
  failed or what a part with complete figures warns about (`MetricsWarning`, the group stays up), each message once,
  printable ASCII, 500 characters at most) and appends the families of up to 16 samples (of a larger one with a `cpu`
  label only `cpu="all"`; the cron exit codes and container states whole, which the Overview's lines count),
  without per-client, per-query, per-table or per-process lists, to `history/<UTC hour>.jsonl`, whole hours kept 48 h.
  `/metrics` only serves the latest snapshot plus `setup_metrics_snapshot_timestamp_seconds`, so scrapes change
  neither the load nor the windows; a snapshot older than three sampler intervals (or none) is served as every
  `setup_metrics_group_up` 0 and nothing else. The website probes are the sampler's second loop (`--probes`, every
  `METRICS_PROBE_INTERVAL` = 300 s, curl `--max-time` 30; a timeout is time 30, status 0) into `probes.json`, which
  the minute's sample reads with `setup_website_probe_timestamp_seconds`; older than three intervals fails the group.
  Each loop runs every round as its own process (`sampler.php [--probes|--traffic] --once`): what a round caches
  (the database connection or its failure, the server status, the Docker collector's snapshot) never reaches the
  next. A loop that stops is restarted by `start.sh`. `PHP_CLI_SERVER_WORKERS=4` keeps a slow page from blocking a scrape.
  The HTTP window defaults to one minute, as often as the sampler samples and Prometheus scrapes.
  Dashboard (`dashboard.php`, the pages other than `/metrics`): PHP rendering plus a few lines of vanilla JS, self-
  contained like the cron and backup UIs, and computing nothing: tabs read the snapshot, the history or the log
  collector's files. Overview (`overview.php`): one card per area from the flat `name{labels}` map of the snapshot,
  coloured by fixed limits (load > 0.7 x cores warns, > cores is bad; I/O wait 5/15 %; RAM and disk 80/90 %; any 5xx
  warns, 10/min is bad; p95 1/3 s; DB connections 60/80 % of max; any container stopped or not healthy; a failing or
  overdue cron job; a page check at 0, >= 400 or over 3 s), the same function giving each point of its 24-hour line
  (the highest value of each 10 minutes). The body refreshes from `?fragment=1` every minute; `dashboard_page`
  answers it with the body alone for every tab that refreshes (Overview, Database, Containers, Cron). A card without
  its figures is not shown (p95 until the traffic analysis, cron without the service). Text fits without breaking a
  word: table names and figures stay on one line (`tabs_table` cell classes `id`, `num`, `text`; only a query and
  a `wrap` column, the cron name and the image, wrap), a time breaks between date and time, a traffic URL after a
  slash (`<wbr>`), a card's note keeps a number with its unit (`h_units`); a table wider than the page scrolls in its
  panel, and the grids take one column below their minimum width. A chart shows the time and value of the slot under
  the pointer (`data-tips`); every table sorts by a click on a heading (a figure by its raw `data-v`), kept per page
  and table for the session across the minute's refresh; a row lights up under the pointer. Cron leaves out the job
  id and the file while every job is in the same one, and a job whose last run failed is red; Logs is a table per
  service, two side by side (one below 1000 px); the traffic lists show a name on two lines at most (the whole one as its title). `metrics.php` sets PHP's zone
  from `TZ` (`metrics_timezone`): the service does not load `php-policy`, so `date()` followed the image's php.ini.
  Logs (`logs.php`, `/logs/`): the collector's files by service and day, the last 100/500/2000 lines of one matching a
  level (errors, warnings, 5xx, 4xx: fixed patterns) and a text, and the file itself to download (`.gz` as it is). A
  file is named only by `<service>/<kind>-<day>.log[.gz]` matched against that pattern and found among the listed
  regular files under the collector's directory (no symbolic links, `realpath` inside it). A plain file is read
  backwards in 64 KiB chunks until enough lines match, a gzipped one forwards keeping only the last matches, a shown
  line cut at 4 KiB: memory stays bounded whatever the size.
  Traffic (`traffic.php`, `traffic-tab.php`, `/traffic` and `/traffic.json`), scan_access_file.sh's successor: each
  nginx-proxy access line (tool sites left out) is one class, the first that matches: `attack` (fixed patterns: the
  script's SQLi `<word>%20`, path traversal, probes such as `/.env`, `/wp-login`, `/.git/`, XSS), the project's own
  classes, `bot` (agent names one of setup's crawlers, `METRICS_BOTS` or the project file's `bots`), `asset` (GET of a
  static file), `api` (an HTTP library or command-line tool by agent prefix: curl, Wget, python-requests/httpx/urllib,
  aiohttp, GuzzleHttp, okhttp, Apache-HttpClient, Java, Go-http-client, node-fetch, axios, PostmanRuntime,
  libwww-perl, or no agent), `human`. Bots are counted per name by agent like the script (an attack's too); suspicious
  IPs (an attack) and regular IPs count human and attack requests (the script counted every non-asset, non-bot line;
  it had no class for scripts). Tested against the script's own result.txt on `tests/fixtures/traffic`.
  The project's classes (`traffic-config.php`) are `config/metrics/traffic.php` of `PROJECT_CONFIG_DIRECTORY`, mounted
  read-only at `/host/metrics-config` (optional like `/host/cron-config`) and read by every analysis, so a change
  applies without a restart; `IMAGE_PATHS` leaves `config/metrics` out. A PHP file, not YAML (neither the PHP images
  nor setup's Python parse YAML): it returns `classes` (name => `label`, `match`) and `bots`. `match` is a list of
  rules, any of which matches, each an array of fields that must all match (`path` and `url` regexes without and with
  the query, `agent` regex, `method`, `ip` addresses and CIDRs, `status`, `host`), or a closure that gets those
  fields (its warnings are silenced and an exception is no match). Named functions, class declarations and
  `exit`/`die` are refused before the file runs (token scan): the dashboard and the sampler include it, where a name
  may already exist and no try/catch survives either. At most 10 classes (`setup_http_class_requests` labels), names
  `^[a-z][a-z0-9_]{0,31}$`; `api` is the one
  built-in class a project changes (`'extend' => true` adds rules, without it they replace the agents, `false` turns
  it off). The file is refused whole for any mistake (syntax, unknown key or field, a regex that does not compile, a
  bad CIDR, a built-in name): the built-in classes apply, the HTTP group's own part `metrics_http_traffic_rules` throws a
  `MetricsWarning` (the message reaches the snapshot's `problems` whatever else failed, the group stays up) and the
  Traffic tab and `/feed` say why.
  `make up` and `make restart` check it first with the metrics image's PHP (`compose run --rm --no-deps metrics php
  traffic-config.php`, exit 3 for an invalid file, whose errors are shown; another failure only says the check could
  not run, because compose output can hold interpolated secrets); `make deploy` runs the same check in the running
  service after copying the file and warns. A cached hour records the hash of the rules it was built with (setup's
  `TRAFFIC_RULES_VERSION`, the file, the bot words); a different hash is a missing hour, built again from the day
  files by the next traffic round; a page meanwhile takes the hour of the previous classes (`traffic_cached($hour,
  true)`), so it never reads a week of logs itself. A window (15 min, 1 h, 24 h and 7 d from a
  whole hour, or a local day) merges closed hours from `traffic/<hour>.json` in the sampler's directory and reads
  only the rest, in one pass per day file (plain backwards, gzipped forwards); the sampler's third loop (`--traffic`,
  every 5 minutes) caches every missing closed hour of 7 days, a local day per pass, and removes those past 8. An hour
  is cached once it ended 2 minutes ago and the log collector's state says it has written every line Docker held
  since then (`caught_up`: every open stream sent a line from after its opening, or was quiet for 2 s; kept across a
  collector restart). Before the collector's first state, while it is down and while it back-fills, nothing is
  cached, so those lines still count (a first deploy cached 7 days of empty hours otherwise). A state without
  `caught_up` falls back to its save time; a failed JSON encoding writes no file. A cached hour keeps the 500 busiest entries
  of each list (the suspicious IPs' counts always) and response times per millisecond (percentiles of any window);
  lists are trimmed while a file is read and while hours merge, so memory stays bounded and counts below the top
  of a busy hour are approximate. Agents stay as nginx escaped them (ASCII), so they always encode.
  Database, Containers and Cron (`tabs.php`): the snapshot's families of the group as tables whose rows are label
  sets (a query, a schema and table, a container, a job with its file and line) and columns families or an info
  family's labels; a sample with only some of the row labels fills every row that agrees with it. Without figures
  the tab says why: the snapshot's `problems` of its group (`dashboard_problems`), else a general hint (cron not
  enabled, no Docker collector snapshot, no DB monitor account). The Overview lists every group's `problems` above
  its cards. The parts' messages say what to set or run; the database part tells a missing
  `DATABASE_MONITOR_PASSWORD` from an account that cannot log in (`[1045]`: `make db-monitor-user ENV=<env>`).
  `/feed` (`feed.php`): the latest snapshot as the old monitoring script's results.txt sections, under its headers
  in its order ("Header:", the body, a line of dashes; families as `name{labels} value`, the website probes as the
  script wrote them, "not collected by setup" for its file I/O, CPU users and ping sections), then `Traffic …`
  sections of the last 24 hours' analysis. Text for people and LLMs; server_stats_viewer does not parse it.
  PHP group (`php.php`): with metrics php-fpm joins the metrics network, and the service asks it over FastCGI
  (`METRICS_PHP_FPM_ADDRESS`, `php-fpm:9001,php-fpm:9000`: the first that accepts a connection) for the pool's
  `pm.status_path = /setup-fpm-status` (zz-setup-global.conf; Apache's `FilesMatch \.php$` passes php-fpm only existing
  .php files, so visitors never reach it) and runs `runtime/metrics/fpm-opcache.php` there, because OPcache's
  statistics live in the php-fpm master's shared memory. The status has no `pm.max_children`: the service gets
  `PHP_FPM_MAX_CHILDREN` as php-fpm does and serves it as `setup_php_fpm_max_children`, which the PHP workers card
  counts the active workers against. The card also warns on OPcache (`overview_opcache_problem`): memory full (under
  5 % free or an `oom` restart), no room for more scripts, or under 90 % hits after a million loads. PHP 8.0+ images also get `zz-setup-status.conf`
  (`pm.status_listen = 9001`): php-fpm answers there from a hidden one-worker pool, so the figures come while every
  www worker is busy (on 9000 the request waited in the very queue it reports, and the group went down at saturation)
  and the request is not counted as an active worker. PHP before 8.0 has no such directive and answers on 9000.
  The FPM slowlog (`request_slowlog_timeout = ${SETUP_FPM_SLOWLOG_TIMEOUT}`, default 0, to stderr) needs ptrace:
  `docker/php-fpm/slowlog.yml`, loaded only with `PHP_FPM_SLOWLOG_SECONDS`, adds `SYS_PTRACE`.
  Cache group (`cache.php`), only with `SERVICES` holding redis or memcached and metrics: `docker/metrics/redis.yml`
  / `memcached.yml` put the cache on the metrics network and set `METRICS_REDIS` / `METRICS_MEMCACHED`; the service
  sends Redis's `INFO` (RESP) and memcached's `stats` itself. Without either the group is absent, not down.
  The HTTP group adds that analysis of its own window as a bounded set (`metrics_http_traffic`): per class (the
  project's too), the 20
  busiest bots, every attack type, the 10 busiest URLs and those with the most 5xx, the requests over
  `METRICS_SLOW_REQUEST_SECONDS`, and the p50/p95 response times as gauges of the window (a summary's quantiles
  would be over its lifetime, and promtool rejects `quantile` on a gauge).
  The HTTP group's parts are down when the collector's state is missing or older than 2 minutes
  (`metrics_logs_check`; it is saved at least every 5 s): a stopped or hung collector leaves files without the
  latest lines, which would read as a quiet site with no 5xx. Likewise a part whose file in the window ends with the
  collector's bound note (`metrics_logs_complete`): during a flood the access file stops at its share of
  `LOGS_MAX_MB`, and the request figures would fall exactly when the alerts matter.
  Names, labels and units are the old monitoring script's, because the Grafana dashboards and alerts
  query them; `tests/fixtures/grafana-metric-names.json` records every name they use and
  `tests/grafana_names.py` assigns each to a group. A group is `runtime/metrics/<group>.php` with
  `metrics_<group>_parts()`, listed in `metrics_groups()` (metrics.php) and in `IMPLEMENTED` (test_metrics). Host numbers come from
  the read-only host `/proc` (network from `/proc/1/net`) and `statfs` of the project data directory; the
  service is on its own network with nginx-proxy, because the project network aliases `DOMAIN` to the proxy.
  HTTP figures come from the log collector's day files (below), its volume mounted read-only at `/host/logs`:
  `nginx-proxy/access-<day>.log` (client IPs after the real-IP handling; lines whose `host=` is a tool site,
  `<tool>.DOMAIN` of setup's tools or `PROXY_TOOLS`, are left out) and `webserver/` and `php-fpm/error-<day>.log`
  (PHP's messages carry their own time because `php-policy/70-errors.ini` sets `error_log` to stderr; without it
  php-fpm passes them untimed). Only today's and yesterday's plain files are read: the collector gzips a day two
  hours after its last line, after the longest window. No collector directory means the group is down; no file
  means no requests or errors. The `<project>-<env>-http-logs` volume holds only nginx-proxy's TCP table snapshot.
  Files are read backwards in chunks only until the window has passed, never loaded whole.
  The database joins the metrics network for the database group, which reads statistics only with the DB monitor
  account; the digest numbers are windowed against the previous scrape (the monitor cannot truncate them).
  Containers: the web-facing metrics service has no Docker access. `metrics-docker` (`docker-collector.php`,
  same image) holds the socket. Its `:ro` mount does not restrict the Docker API (the socket is
  root-equivalent either way); the protection is that the collector has `network_mode: none`, no capabilities,
  a read-only root and code that sends GET requests only for the project's own containers (`com.docker.compose.project`) and writes a snapshot
  (state, health, restart count, last exit/OOM, `oom` events as a persisted counter, OS/Docker versions) into
  the `<project>-<env>-metrics-docker` volume the metrics service mounts read-only; a snapshot older than three
  `METRICS_DOCKER_INTERVAL`s clears the group. For each running container it also GETs
  `/containers/{id}/stats?stream=false&one-shot=true` (no wait for a second sample): CPU time (CPU % from the
  change since its previous snapshot of the same container id), memory without the inactive page cache (as
  `docker stats`) against `HostConfig.Memory` (mem_limit), block I/O; a container whose stats fail keeps its state. With `SERVICES="cron metrics"` (`docker/metrics/cron.yml`) the
  cron group reads the crontab and `data/cron/history.jsonl` read-only and labels jobs by id, never by command:
  `setup_cron_job_info` adds `name` (`cronJobName`: the program and up to three targets, wrappers such as flock, nice,
  timeout, env and `cd … &&` and every option with its value left out, words split as the shell does, a URL as host and
  path, a query or fragment never (with a scheme or without), `key=…`, long tokens, texts with spaces and the word after
  one naming a secret (token, password, key, Bearer …) as `…`, then the line's `#` comment, masked the same way),
  shown on the Cron tab and on
  the Overview card for a failing job.
  Release group (`release.php`): `current.json` in `data/<env>/release` (mounted read-only at `/host/release`), which
  `make deploy` and `make deploy-images` write on `DEPLOY_PATH` through the deploy target
  (`project_release.publish_release_info`: the lock's setup version, when the images started, the last completed
  deploy's ref, commit and time; `deployments.json` stays where make deploy runs; the setup version changes only with
  deploy-images, and a failed write is a warning, since the deploy is done). `setup_release_info{setup,ref,commit}`
  and the deploy and images timestamps; ENV local/test without the file serves nothing (the Overview card says "no
  release here"), stage/prod without it fail the group. `/feed` has a Release section after the Snapshot.
  The host group sums `/proc/<pid>` per `argv[0]` (arguments can hold secrets) as `ps %cpu/%mem` did.
  Logs: `metrics-logs` (`log-collector.php`, the same guards as `metrics-docker`) follows the stdout and stderr of
  every project container except itself through `GET /containers/{id}/logs?follow=1&timestamps=1` and appends the
  lines as written to the `<project>-<env>-logs` volume: `<service>/<access|output|error>-YYYY-MM-DD.log` (stdout is
  `access` for nginx-proxy, webserver and php-fpm, `output` for the rest; the day is the Docker time in `TZ`). Each
  container's last Docker time (and how many lines shared it) is kept in `.collector-state.json`, so `since=`
  re-reads after a collector restart or for a recreated container skip exactly what was written; lines are never
  dropped for arriving out of time order (stdout and stderr reach the daemon's file side by side), and parts docker
  split over 16 KiB are joined. A finished day is gzipped two hours after its last write (a late line becomes
  another gzip member); days past `LOGS_RETENTION_DAYS` go, then the oldest while the files exceed `LOGS_MAX_MB`,
  never today's. Today's are bounded as they are written instead (`LogWriter`): one file takes a quarter of
  `LOGS_MAX_MB`, all of a day's files `LOGS_MAX_MB`; past that the file gets one note line and the rest of the day's
  lines stay only in docker logs (a crash loop or a warning on every request filled the disk within a day otherwise;
  Docker's own cap is `CONTAINER_LOG_MAX_SIZE` × `CONTAINER_LOG_MAX_FILES`). A day that takes all of `LOGS_MAX_MB`
  makes the maintenance delete every earlier day, oldest first: the limit is the disk's, not a per-day budget. A late
  line for a day older than the three the writer tracks is written uncounted (a collector down for days). `make logs day=` prints a day through `log-collector.php --print` in that container. The state is
  saved every second lines were written; the three metrics containers run with `init: true`, because PHP as PID 1
  ignores SIGTERM. A stopped container is read again when its `StartedAt` changed (it ran between two looks); a
  compression that fails (disk full) keeps the plain file, is reported and tried again in a minute, while the
  deletions of that maintenance still run; stale `*.log.gz.<pid>` temporaries are removed.
- **Container logs**: requests go to stdout, errors to stderr, nothing to files inside a container, so `docker logs`
  keep the two streams apart. nginx-proxy: every access log in the `setup` format (combined, then `rt=` request time,
  `urt=` upstream time, `host=`). Apache: `ErrorLog /proc/self/fd/2`, no access log (`CustomLog /dev/null`; the proxy
  logs the request with the client address). PHP writes its messages to stderr itself, timed
  (`php-policy/70-errors.ini`). php-fpm points its own stdout at /dev/null, so `start.sh` keeps the container's stdout as fd 3 and sets
  `SETUP_FPM_ACCESS_LOG=/proc/self/fd/3` for `zz-setup-global.conf`'s `access.log` (URL, status, `ms=`, `kb=`,
  `cpu=`); php-fpm started any other way gets the image's `/proc/self/fd/2`. The `%{mili}d` spelling is the one
  PHP before 8 accepts.
- **Security defaults**: published ports bind to `PUBLISH_ADDRESS` (127.0.0.1 unless a server publishes on
  its VPN interface); nginx-proxy renders allow/deny per entry point and takes the client IP and scheme
  (`X-Forwarded-For`/`-Proto`) only from trusted peers: on loopback the Docker gateway the host proxy
  arrives through (plus loopback), on any other address nobody (`SETUP_DIRECT_CLIENTS=1`), or
  `TRUSTED_PROXIES` (with direct clients only plus `TRUSTED_PROXIES_DIRECT=on`, else the runner refuses); upstreams get only the resolved `$remote_addr`, never the client-sent chain; Apache hides dot-paths
  (except `.well-known`), `*.sql`, backups and composer files; the application DB user has rights on
  its own database (and `DATABASE_EXTRA_SCHEMAS`) only, root has its own password.

## 5. Database as code

- **Database client** (`database_client.DatabaseClient`, `project.database`): the only way setup reaches a
  project database from the host. It runs the installed client inside the database service (`docker compose
  exec`, so stage/prod reach `DEPLOY_CONTEXT`) and chooses the account: `query` (rows), `extract` (raw bytes),
  `execute` and `dump` as the application user, `load` (a byte stream) as root, because dumps may carry DEFINER
  or GTID statements. `execute` and `load` run their whole input in one session and stop at the first error, so
  a migration and the row recording it fail together. A failure is a `DatabaseError` naming the operation and
  the client's own error line; Compose output never reaches it. The two grant scripts (`database_grants`) are
  self-contained programs and run through `project.run`.
- `database/schema/`: one normalised `CREATE TABLE` per table plus a manifest; the pre-commit hook
  (`make schema-hook-install`) exports it, stops the commit on change and drafts a guarded migration.
  Before it, a PrestaShop shop's pre-commit runs `gitignore_check.py`: a .gitignore other than the shop root's
  (vendor/ packages excepted) stops the commit with what to merge; a shop with a repository of its own gets a
  pre-commit there with that check and the staged-change checks (`git_hooks.shop_gitignore`).
  Every pre-commit then runs `staged_checks.py` on what the commit adds, never on history or the whole tree (CI's):
  `gitleaks git --pre-commit --staged` (secrets, redacted) and, in the shop folder, `oxlint` on the staged
  JavaScript of `config/oxlint/scope.txt` (the shop's own places, never the core, native modules or bundles), which
  stops only for an error on a line the commit adds or changes. The environment repository's `config/gitleaks/`
  and `config/oxlint/` replace the defaults in `docker/config/`. Both tools, and jscpd for `make test
  kind=duplicates`, are pinned host binaries in `.tools/` of the setup checkout (`hook_tools.py`: `make setup` on
  ENV=local and `make git-hooks` fetch them from the GitHub release when the version differs, sha256-checked,
  Linux/macOS x64/arm64; the versions match `docker/.env`); a missing one is skipped with a warning.
  It only warns when the DB is unreachable. With one database the files are flat; with
  `DATABASE_EXTRA_SCHEMAS` every schema has its own directory (`<DATABASE_NAME>/`, `<schema>/`; the
  manifest names an extra schema's table `schema.table`). Only the export picks the layout (a change is a
  move, no migration); every reader follows the manifest by table name.
- `table-registry.txt` (project first, then `database-profile/<profile>/`): every table has
  `group base-rule(full|slice|faker|empty|drop) live-rule(import|skip)`. Unknown tables stop commits,
  imports and data-set builds; `make schema-resolve` classifies them. `make test-prepare` only names them and loads
  them (`strict=False`); its anonymiser treats one as `faker`, or empties it where `guess` suggests `empty`. The backup UI lists every table,
  the profile's too, and saving a profile table with other values writes the project's own line.
- Migrations (`database/migrations/*.sql`) are idempotent: `CREATE TABLE IF NOT EXISTS`, columns and
  keys only after an information_schema check, drops guarded the same way; changed keys and table
  options as `-- TODO:` for a person. A commit that
  changes the snapshot needs a staged migration without TODO for every changed database; a schema's first
  snapshot is its baseline. Below `-- Rollback:` a draft holds the way back (structure, not data) for
  `make db-rollback`. With extra schemas each database's migrations are in its own directory and run in that
  schema. Applied ones are recorded in `setup_migrations` of the main database (outside the snapshot; an extra
  schema's as `<schema>/<file>`). The hook stops while committed migrations are not applied locally.
  `DATABASE_MIGRATIONS=off` leaves migrations to the project (Doctrine); the snapshot and hook stay.
- Load (`database_load`; `db-import`, `db-pull import=1`, `db-load`, `test-prepare`, `db-fixtures-load`):
  `plan_load` checks everything without writing (files readable, hooks rendered, dump intact, its schemas, every
  dump table classified, disk space) and is what `db-import-plan`/`db-fixtures-plan` print; `run_load` holds the
  import lock for the whole run: existing-table check (a data set without `replace=1` stops here), backup, drop
  (data set), data, after-import SQL and fixtures, after-load steps. Fixtures alone skip the after-load steps.
- Load sequence (import, data set, test): data → safe after-import (profile defaults outside prod,
  project scripts — `<group>/*.sql` in the main database, then `<group>/<schema>/*.sql` in that extra
  schema — integration switches unless `INTEGRATIONS_ENABLED`) → pending migrations → shop
  policy → schema report (warning only). `db-import` loads the whole dump (`skip=1` leaves out the data of `skip` tables); the live rule applies
  to exports: `db-backup` in every environment (`full=1` dumps everything) and the deploy backup. The backup
  `db-import`/`db-load backup=1` takes before changing the database is always complete.
- `DATABASE_EXTRA_SCHEMAS`: further project schemas. The first start creates them and grants the
  application user the main database's rights on them. Every database grant, the main one included,
  escapes `_`, which would otherwise match any character (`shop_main` would cover `shopXmain`). Backups dump all schemas in one `mysqldump --databases` run (one transaction,
  `CREATE DATABASE IF NOT EXISTS` + `USE` per schema), so a restore recreates each under its own name;
  an import refuses a dump that `USE`s any other schema; `db-restrict-grants` grants (and creates) them.
  The registry, snapshot, migrations and after-import cover them; the data set, `db-load` and the Doctrine
  diff stay on `DATABASE_NAME`. Without the setting nothing changes. An extra schema's table is named
  `schema.table` (manifest, registry, backups), read only by `database_client.split_name`; each per-schema
  directory stays with its module (`doc/adr/0001-schema-topology-stays-with-its-modules.md`).
- Base data set (`make db-dataset`, local only): registry rules + recipe (product sample, slice
  conditions), personal columns faked, credentials blanked, rows sorted by key, one row per line.
  The output is deterministic. `make db-load set=dev` loads snapshot + set + fixtures.

## 6. Environments

| ENV | Code | Notes |
|---|---|---|
| local | `app/public` | developer stack; tools open without allowlist |
| test | `.generated/test/app` copy | own DB/containers; `make test-prepare [set=|dump=]`, `make phpunit`, e2e only here (`TEST_TLS`, `TEST_HOST_ROUTE` for a server) |
| stage / prod | release on the target | limits, allowlists and `APP_UID` required; started from the release model |
| extra (e.g. `demo`) | release on the target | listed in `STAGE_ENVIRONMENTS` (env/common.env); a stage in every rule |

`project_environments` owns the list. `ENV` is local, test, stage, prod or a name `STAGE_ENVIRONMENTS` lists
(`[a-z][a-z0-9]{1,15}`, not one of those four); the runner refuses any other before it reads anything else, and a bad
name in the list stops every command. Every check that means "a server environment" asks `is_server` (anything but
local and test), so an extra environment gets stage's guards, secret store, mail policy, after-import rules and
untagged releases; only `== 'prod'` checks set prod apart. Its deployment (Bitbucket) or GitHub environment carries
its own name (`deployment_name`; staging and production stay stage's and prod's): `pipeline-deploy` takes such a
name provisionally and refuses the step when the deployed commit's `env/common.env` does not list it. Backups keep
their names with the environment's (`worker-<env>-…`, `<PROJECT_NAME>-<env>-<time>`), which `db-pull` matches for
the environment it asked for.

**The build step outside a deploy** (`project_build`): the project's build scripts (`project_scripts`: `config/deploy/build/common/`
then `build/local|test/`, an earlier setup's `config/deploy/build.sh` first; each its own container, `sh -e`) run in
ENV=local's shop tree and in ENV=test's copy too, so a shop repository can stop tracking its build output. Same script,
same container contract as the release build (`in_release_image`): a one-off `docker run` of the environment's php-fpm
image (no Compose project), this machine's uid:gid, cwd `/var/www/html` = the code, `HOME=/tmp`,
`SETUP_BUILD_CACHE=/setup-build-cache`, npm's cache under it, the script mounted read-only. `node_modules` is the script's
business, as in a deploy. When: `make setup`/`make app-prepare` (ENV=local, after the profile step) and `make
test-prepare` (after the copy and the session's release layer, before ENV=test starts) when `APP_BUILD` is `auto` (the
default) and the script exists; `make app-build [ENV=test]` always. Automatic because the script's presence is already
the project's opt-in (the deploy runs it) and a clean clone must serve CSS/JS after `make setup`; `APP_BUILD=off` is for a
developer who builds by hand (`make npm cmd='run watch'`). A project without the script sees no output and no change.
ENV=local reports the tracked files of the shop repository the build changed (`git status` before and after).
Caches: ENV=local uses the deploy's `.generated/build-cache/` (one developer's builds serve both). ENV=test uses its own
`.generated/test/build-cache/`, into which `seed_builds` copies the deploy cache's `builds/*.tar` it lacks (regular files,
created `O_EXCL|O_NOFOLLOW`, never through a link left there): trust flows down only, so code that ENV=test runs can never
plant an archive a deploy unpacks under the key of trusted sources.
**In a test session** (`TEST_SESSION=on`) the copy is a caller's branch, which may run only in confined containers
without a network, and `npm ci` needs one. Two steps instead (`build_test_copy`):
1. fetch (`fetch_packages`): the folders the script names literally (words of `build.sh`, resolved without following a
   link) that hold a `package-lock.json`; their `package.json` and lock file only (no `.npmrc`) are copied into
   `.generated/test/build-fetch/`; a lock file with an entry that is not a registry package (`resolved` outside
   `https://registry.npmjs.org/`, `link`, a workspace folder, a non-semver version without `resolved`) stops the command
   before any container; then `npm ci --ignore-scripts` with the registry pinned (CLI and environment over any config) on
   the bridge network, with the session's confinement (below), into `.generated/test/build-npm/`. No code of the caller
   or of a package runs there: only the image's npm, on data checked as above (as `make e2e-install` does for the specs,
   with a narrower input). A lock file fetched before with the same image is recorded in `build-npm/.setup-fetched/` and
   skipped.
2. build: `build.sh` with `--network none`, `--cap-drop ALL`, `no-new-privileges`, a read-only root with a 512 MB `/tmp`
   tmpfs, php-fpm's memory (= memory and swap) and CPUs from the session model, the session's pids limit, label
   `setup.session` and `TEST_CGROUP_PARENT`; npm `offline` on `build-npm` mounted read-only, so nothing the caller's code
   writes reaches the next fetch's network container.
Limits (documented in `doc/lt/13`): folders the script reaches by a glob are not fetched (their offline `npm ci` fails);
packages whose install scripts download (old `node-sass`) fail offline; the build has php-fpm's memory only. The fetch
container is the one network container a session's test-prepare starts; it is named in no session model, so
setup-server's budget does not count it (as `make e2e-install`'s). A session's ENV=local builds nothing (`make app-build`
refuses there). `setup-capabilities` adds `app-build-v1`.

**The project's Composer packages in a test session** (`project_composer`, called by `release_into_test`). ENV=local and a
deploy run `composer install` on the shop itself, with a network; a session's copy is a caller's branch. `vendor/` of a
project with `config/composer/` is therefore made from the trusted environment commit's `composer.json` and
`composer.lock` alone, as a deploy does (`--no-dev`, optimised autoloader), in three one-off containers of ENV=test's PHP
image with the session's confinement. First, before anything changes (`check_packages`): the shop's own `composer.json`
and `composer.lock`, when it has them, must be the project's; every locked package must be a zip or tar archive of a
40-hex commit on `api.github.com` or `codeload.github.com` (no `path`, source-only package, mirror or transport option).
1. fetch, bridge network: `composer install --no-scripts --no-plugins` in a folder holding only those two files (Git
   sources taken out, so nothing falls back to `git clone`), into `.generated/test/composer-cache/`. No code of the
   caller, no credentials. Skipped when `.setup-fetched/` records sha256(image, composer.json, composer.lock).
2. install, `--network none`, the cache mounted read-only (`COMPOSER_CACHE_READ_ONLY`; without it Composer ignores a cache
   it cannot write): into `.generated/test/composer-stage/`, still without the caller's code. No scripts;
   `composer/installers` is the only allowed plugin, because it puts `prestashop-module` and `prestashop-theme` packages
   in `modules/` and `themes/`. A package that installs anywhere else is refused.
3. merge, `--network none`, the stage read-only, the copy at `/var/www/html`: a module or theme folder the copy lacks is
   added, one it has (or a link of that name) stays; the project's composer files are written; `composer dump-autoload`
   scans the copy's own code into `vendor.setup-new`, which is renamed to `vendor/` last.
`composer.json` as Composer reads it there has no `scripts` and of `config` only the platform and autoloader keys
(`session_manifest`), so credentials, hosts and plugins named there have no effect. The cache lives in the session's
clone: a second `make test-prepare` of the session uses it, a new session fetches again. GitHub answers unauthenticated
archive requests with a redirect that does not count against its API limit (checked 2026-12-22). The fetch container
is, like the build's, not in the session's budget.

`TEST_TMPFS` (`project_test_tmpfs`, opt-in, `off` by default) puts parts of ENV=test in memory for faster e2e runs:
`cache` mounts one tmpfs volume at PrestaShop's `var/cache`, shared by php-fpm and cron; `on` (or `all`) also replaces
the database's `/var/lib/mysql` bind with a tmpfs owned by the service's user and adds a 512m `/tmp`. The caps
(`TEST_TMPFS_CACHE_SIZE`, default 512m; `TEST_TMPFS_DB_SIZE`, default twice `DATABASE_MEMORY`, at least 1g) are added
to each container's `mem_limit` (tmpfs pages are charged to the container), so a full tmpfs is a full disk, not an OOM
kill; the overlay joins before the session overlay, so a session's `session-budget.json` counts them. Every other
environment resolves the setting to `off`. A tmpfs is empty again after its container is recreated or restarted: with
`on` the test database must then be loaded again (`make test-prepare`; `make autotest-prepare` says so when it finds
no accounts), so set it before `make test-prepare`.

## 7. Release and deploy (D model)

`make release ENV=stage|prod|<extra>` builds the images here from committed setup and writes
`.generated/release/<env>/images.lock.json` (setup version, image ids, base digests; Trivy warns when
installed). A release keeps no host path except the read-only `/proc` of the metrics service and the read-only
Docker socket of its network-less collectors (named volumes, such as its HTTP log volume, pass through unchanged).
`make deploy-images` streams the images the target lacks with `docker save` into `DEPLOY_CONTEXT` and starts
the release model there. An image is the target's already when its layers and start configuration match (its ID would
not: the classic and the containerd image store name images differently). An image whose build the target holds under
another name (another project with the same PHP build: the PHP images carry no project label) is tagged there, not
sent. Before anything travels, `make deploy-images` (and `make deploy`, whose hooks run in those containers) stops when
the target's containers of the compose project `<PROJECT_NAME>-<env>` bind their project paths from outside
`DEPLOY_PATH`: another environment repository with the same `PROJECT_NAME` would replace them. Once the model runs,
it removes the target's `setup.managed` images that no container there uses and nothing loaded or tagged for a day
(by name, never forced; none when the context is this machine's own daemon, whose images `make image-prune` keeps). A
classic-store build machine compresses the
stream with `zstd`, a containerd-store one saves compressed layers already. The model is rendered at deploy time and piped, never stored, because it
holds env secrets; it maps project paths to `DEPLOY_PATH` and contains no setup path. External images of
active services (no `build`, e.g. `getmeili/meilisearch` from a project compose file) are pulled when
missing and locked (`images` + `external` digests) so `docker save` ships them; a release with an image
that is not on the build machine stops before writing the lock.
`make deploy ref=TAG` builds the code release (git archive, composer `--no-dev`, `PS_RELEASE_PATHS`,
`config/deploy/build.sh`, all run as this machine's user; before setup's first own use of the database in a deploy
(the backup, migrations, translations) it waits up to 60 s for `SELECT 1` over TCP
(`DatabaseClient.wait_ready`, `READY`), because a database deploy-images just restarted passes its socket healthcheck
before it listens on TCP; with `HOME`/Composer caches in `/tmp` and on the Docker network
`RELEASE_BUILD_NETWORK` (`host` by default, `bridge` or `none` keep the project's build code off the host's network).
That code may plant links, special files or odd names in the release copy, so setup's own writes there
(`config/composer` files, `.setup-build.sh`, `.setup-release`) go through `write_release_file` (a new file created
`O_EXCL|O_NOFOLLOW` relative to the release opened `O_DIRECTORY|O_NOFOLLOW`, renamed over the entry: a planted link or
hard link is replaced, never opened), a release counts as built only with a plain `.setup-release` (`release_built`),
the protected directories copied from it are resolved (`release_directory_present`, `os.path.realpath`) before the
code is copied: a link inside the release, such as `cache -> var/cache`, is followed, one leading out is refused. The
manifest is a JSON list (`manifests/<sha12>.json`, walked without following links; an older `.txt` newline list is
never trusted: rebuilt from the kept release, else nothing is removed), pruning keeps the newest `KEEP_RELEASES`
distinct completed releases, and removals take only `safe_names`.
**Removal threat model.** On this machine (`LocalTarget`) and over ssh, removals assume trusted releases and targets.
An untrusted (agent) release is deployed only with release isolation (below), where the same helper runs in the
sandbox container and a hostile tree reaches nothing but its own mounts. `remove_inside.py` (local,
and on a server with `python3` 3.3+ via `-c`; Python 3.5 syntax) works on bytes only (names, the new release's files
and the protected patterns travel as the hex of their bytes, so the server's locale never matters): each name's
directory is resolved with `os.path.realpath` (its last part stays, so a stale link is removed itself), and the name
is kept on purpose when that entry lies outside the resolved root, is a file the new release ships or a directory one
lies in, or lies under a protected path (`legacy -> actual` never removes the new `actual/old.php`). Otherwise a file
or link is unlinked, a missing one counts as done, and anything else (a directory there, any `OSError`) stays pending.
Over ssh the server is asked once for `python3` 3.3+; without one nothing is removed and every name stays pending.
The reply is one framed block (start line, JSON length, JSON, end line) on fd 3, with the server's own output on
stderr; output around it is ignored and only names that were sent are taken. What the removal step could not do
stays pending in the history: a deploy is `"removals": "pending"` until its removal step is done (the next deploy
removes against every release still on the target, `removal_sources`), and `pending_removals` names the files it
could not remove yet.
**Release isolation** (`release_sandbox`, `RELEASE_ISOLATION=container`, the project's setting or the job's
environment, which can only switch it on). Threat model: the attacker controls the contents of the release copy
(through its build container, which mounts only it) and of the target code tree (through the running application,
whose containers mount only it and its protected directories), never a directory above them nor any other path of
this machine: those are setup's and setup-server's and no container of the project mounts them. Setup enforces that
before an isolated deploy, before anything is built or copied (`check_trusted`): every directory from `/` down to the
build root, the release copies' directory and the code tree's parent is a real directory (`lstat`, never a link) of
root or the setup account that neither group nor others can write, and no container mounts one of them, existing or
not yet (setup creates some): neither as the release model declares it nor as any container of this machine's Docker
actually has it, in whatever state (`docker ps -a`, `docker inspect`); a named volume counts by its local driver's bind
device, and a volume driver setup cannot see into is refused. It refuses otherwise, and checks again once the sandbox
has created the code tree and its parent, before anything is copied. Every operation of `make deploy` on the release copy or on the target's
code tree runs in a throwaway container of the `setup-release-sandbox:<Dockerfile hash>` image
(`docker/docker/release-sandbox`: Alpine by digest with `python3`, `rsync`, GNU `tar`; built here on first use) that
mounts only the release directory (read only unless setup writes into it), the target code directory and setup's
`sandbox_ops.py` and `remove_inside.py` (read only), with `--network none`, `--read-only` (a small `noexec` tmpfs at
`/tmp`), `--cap-drop ALL`, `no-new-privileges`, pid and memory limits and an unprivileged user (this machine's account
for the release, `APP_UID:APP_GID` for the target). Every mount root is pinned (`pinned`): the release below the
project directory and the code tree below `DEPLOY_PATH` are opened part by part without following links (a link is
refused; the code tree is created so when missing), and the container compares the inode it got mounted with the
checked one before it reads or writes anything (`SETUP_EXPECT_RELEASE`/`_TARGET`; the release build's container does
the same with `stat`, exit 70), so a directory swapped for a link between the check and Docker's mount is refused. In
the sandbox: exporting the `git archive` into the release, writing `.setup-build.sh`, `.setup-release` and the
`config/composer` files, the manifest (printed as JSON and checked here: a list of plain relative names, at most
500 000 and 64 MiB; others are left out, so never removed), the code and protected-directory copies, the release's and
the target's module directories, PrestaShop's module versions (regular files only, never through a link, 1 MiB each,
checked here) and the removals. Copies are published, never written in place: rsync stages what differs from the
target (`--compare-dest`, with the release's modes and times on the staged files) in a fresh directory beside the code
tree, in its parent, which no container of the project mounts, so the application never sees setup's files in
progress; each staged entry is then renamed into the code tree from held directory descriptors, every directory there
opened without following a link (`--ignore-existing` publishes by hard link, which never replaces what is there), so a
published file is a new inode and an existing one is never written, chmod-ed or touched; only directories get their
mode and times, through their descriptors. This machine's Python reads only
trusted things (history, attempt files, setup's own env repository) and that checked output. Isolation needs a target
on this machine (no `DEPLOY_SSH`; untrusted deploys to another server stay refused), a release build off the host
network (`RELEASE_BUILD_NETWORK` defaults to `bridge`, `host` is refused) and a link-safe `shutil.rmtree`; all are
checked before anything changes. A job that asked for a hardened deploy passes `DEPLOY_REQUIRE_ISOLATION=1`: make
deploy then isolates whatever the project's files say, or refuses. Without isolation every step works on this
machine as before. Still on this machine, each safe without the sandbox: pruning old release copies and
removing the build hook's temporary file (relative to a held descriptor of their trusted parent, `remove_tree`;
`shutil.rmtree` never follows a link), `release_built` (`lstat` of `.setup-release`, never followed) and the
`composer.json` presence check (it only decides whether Composer runs, in its own container).
`test-backup-kind-v1` lets a session explicitly request `backup_kind=db` with `backup=FILE`.
Only that option removes the registry filter. Table classification, anonymisation and after-import hooks still run.
`make -f docker/project.mk setup-capabilities` lists abilities (`deploy-attempt-v1`, `deploy-health-v1`,
`deploy-status-v1`, `release-build-network-v1`, `test-from-backup-v1`: `test-prepare backup=` (a server backup, `TEST_ANONYMIZE`), `media-set-v1`: `media-set` from a data set, `media-set-v2`: `media-set` without a data set of that name (the named paths alone), `test-session-v1`: `test-prepare dump=`, `e2e-install`, the e2e
selection, JSON report, storage states and `url=`, `TEST_TLS` and `TEST_HOST_ROUTE`, which setup-server's test sessions use;
`test-session-v2`: the specs' dependencies outside them (`.generated/e2e`, read-only), bounded non-root Playwright
containers, no published port and an internal network with `TEST_HOST_ROUTE=off`, `--OPTION=VALUE` arguments;
`session-autotest-v1`: in a session `make autotest-prepare`, `make e2e projects= report=add|new framework_content=` and
`make test kind=` (§8 "A test session's autotest"), and the early missing-image stop); with `PROJECT_DOCKER_DIRECTORY=… ENV=…` it reads the settings that
environment's make deploy reads (`env/<env>.env` when present, else its example, and setup-server's target file) and
adds `release-hardened-v1` when setup isolates that deploy on request: a target on this machine, no host network for
the build and Docker here. The capability means: within the threat model above, which make deploy checks and refuses
to leave, a deploy with `DEPLOY_REQUIRE_ISOLATION=1` changes no file of this machine outside the release copy and the
code tree; the build hook gets
`SETUP_BUILD_CACHE`, `.generated/build-cache/` kept between releases, with npm's cache in it; ENV=local's builds share it,
ENV=test only copies archives out of it, §6), backs up the target DB by registry,
rsyncs without `--delete`, then sends the release's own files the protected paths leave out (a protected
directory gets only those the target lacks, a `PS_RELEASE_PATHS` entry inside one, e.g. `img/admin`, all of
them; `make setup` fills the same directories locally with `tar --skip-old-files`), removes only files the
previous release shipped and never a protected path,
runs the project's after-rsync scripts in the target's php-fpm (`sh -e`; failure stops the deploy and records
it as `failed` with the script's label, so later removals and `rollback=1` follow the code the target really holds),
runs setup migrations when the project has them, translation migrations, the schema report, the pending script
migrations (`script_migrations`), and last the project's after-deploy scripts. A rollback deploy applies no setup,
translation or script migration: the code is older, and a separate shop repository's environment checkout still holds
what `make script-rollback` / `db-rollback deployed=` just undid. Setup clears no application cache, reloads no php-fpm, upgrades no module and raises no CSS/JS
version on a deploy: what the deployed code needs is the project's after-rsync / after-deploy scripts, which decide from
what they get (below). `clear_cache` and `reload_php` remain for `make translations-migrate` on a server only.
**Deploy scripts** (`project_scripts`): `config/deploy/<phase>/common/*.sh` then `<phase>/<ENV>/*.sh`, phase `build`
(release image, and ENV=local/test via `project_build`; groups also `local`, `test`), `after-rsync`, `after-deploy`;
Names `NNN-name.sh`, groups `common` or an environment of the phase: anything else, and a non-empty
`config/deploy/scripts/` (the retired asked-for scripts), is refused by `check_all` before a deploy changes anything.
**Script migrations** (`script_migrations`): `scripts/migrations/<YYYYMMDDHHMMSS>-<name>.sh` of the environment
repository, each run once per environment in name order (`sh -e` in php-fpm from the code root, through
`project_scripts.wrapper`: the deploy scripts' values plus `DEPLOY_SCRIPT_MIGRATION`), recorded in
`setup_script_migrations` of the main database (name, checksum, applied_at; setup's like `setup_migrations`: out of the
snapshot, the registry and the backup UI, dropped with the tables by `db-load`). A failing one is not recorded and
stops the run (a deploy records `script-migrations/<file>`); a changed applied one is only reported. A deploy runs them
after the schema report and records them in the history entry (`script_migrations`, `DEPLOY_SCRIPT_MIGRATIONS` for the
after-deploy scripts); `after_load` runs them after `db-import` / `db-load` once php-fpm runs, `test-prepare` after it
starts ENV=test. `<name>.rollback.sh` is the way back: `make script-rollback [steps|to|deployed]`, newest first,
every one checked first; `make pipeline-rollback` runs it (`deployed=`, which also checks the setup migrations'
rollback parts) before `db-rollback`. A files target has no database to record them in: left out there.
After the copy a script runs through `wrapper` on `sh -s` stdin (container: `exec -T php-fpm sh -s`; files target:
`Target.script`): the script and the changed-path list go into temporary files (never a command-line argument), and
`script_environment` exports `DEPLOY_ENV`, `DEPLOY_COMMIT`, `DEPLOY_PREVIOUS_COMMIT` (the history's last entry, empty on
the first deploy), `DEPLOY_PREVIOUS_FAILED`, `DEPLOY_ROLLBACK`, on PrestaShop `DEPLOY_PS_VERSION` /
`DEPLOY_PREVIOUS_PS_VERSION` (entries record `ps_version`), `DEPLOY_CHANGED_FILES` only when `changed_code` could
compare, after-deploy also `DEPLOY_MIGRATIONS` / `DEPLOY_TRANSLATIONS` (`applied_values`: this deploy's, or on a
`to=` rollback the ones `make db-rollback` undid, `migrations_after`), and the **project variables**: `make deploy
vars="NAME=value NAME"` (`parse_variables`; a bare name takes the environment's value), each checked by
`check_variable` (`[A-Z][A-Z0-9_]*`, not setup's own nor `DEPLOY_`/`SETUP_`/`BITBUCKET_`/`GITHUB_`, one line, at most
1024 characters) and recorded in the history entry (`variables`). Build scripts get `DEPLOY_ENV` and `DEPLOY_COMMIT`
only (a built release is reused). The single hooks of earlier setups (`build.sh`, `after-rsync.sh`,
`after-rsync-files.sh`) run first in their phase exactly as before (plain `sh` for build.sh, `sh -e -c` in php-fpm, the
stage name `after-rsync`).
Every application-specific step follows `PROFILE`: protected paths are `PRESTASHOP_WRITABLE` (with
`.htaccess`, `robots.txt`, `sitemap*.xml`, and the module/theme-module translations, mail subjects
(`mails/<iso>/lang.php`, also a theme's) and `translations/export/` the back office writes, and the language packs in `translations/<locale>/` that pack installs and translation modules write
on the server; the mail templates in `mails/` stay code) only for PrestaShop, plus tool folders and
`DEPLOY_PROTECTED_PATHS` for all; target-only module protection and `module-pull` are PrestaShop-only.
`rollback=1` redeploys the previous completed release (failed ones and redeploys of the current commit are skipped);
`to=COMMIT` the latest completed deploy of that commit (`deployed_entry`; not the live one), its release built again
when pruned. `db-rollback deployed=COMMIT` undoes the setup migrations the later deploys recorded
(`migrations_after`, by name, those still applied, every rollback part checked first). `make pipeline-rollback`
(`pipeline_deploy(kind='rollback')`) runs, before its checkout and from the live tree that holds those migrations:
`make db-backup`, `make db-rollback deployed=…`, then `make deploy rollback=1 to=…` (its after-deploy scripts run with
`DEPLOY_ROLLBACK=1`).
`files-backup` (`project_files`) copies the code tree paths of `backup_file_patterns` (files the server writes and git
ignores: for PrestaShop always the module, theme-module and language pack translations and the mail subjects, then
`BACKUP_FILE_PATHS` (only its entries warn when they match nothing),
validated as `DEPLOY_PROTECTED_PATHS` by `code_tree_patterns`) from the target, read only: rsync with an anchored
include chain into a mirror `.generated/backups/.files-<env>/`, then an atomic `files-<env>-<UTC>Z.tar.gz` (members named
from the code root). The setup-server worker runs it nightly and rotates the series. `media-set` (`project_media`) copies the same way a data set's media: the image ids, categories, manufacturers and locales read from the set's own files, plus `DEPLOY_PROTECTED_PATHS` and `MEDIA_SET_PATHS`, less `MEDIA_SET_EXCLUDE` (a code tree path, or a name at any depth), code and configuration always excluded, bounded by `MEDIA_SET_MB`; without a data set of the set's name (`database/data/<set>/` absent or `DATABASE_AS_CODE=off`: a project whose test database is a server backup, e.g. set `stage`) those paths alone, refused when there are none; `test-prepare media=` extracts it into ENV=test's copy (with `set=`, `dump=` or `backup=`). A missing image in a left-out folder (an exclusion ending in `/`) is answered by the webserver with the original "no picture" image when `PRODUCT_IMAGE_FALLBACK=on` (`init.sh` writes the vhost rules). `project_translations` brings the module translations developers make as migrations in the environment repository
(`translations/migrations/<14 digits>-<name>.json`: `legacy` $_MODULE files and $_LANGMAIL mail subject files by code-tree path, `database` translation
table rows by locale and domain[@theme]). A PrestaShop deploy, after the setup migrations, applies each pending one once,
in name order, writing its translations over the target's and recording it in `setup_migrations` as
`translations:<file>` (no table of its own; `db-rollback` skips them). Nothing else is touched or deleted. Drafts
(`translations-migration`, ENV=local) hold what the local shop changed since the base `.generated/translations/base.json`,
which loads (`db-import`, `db-load`, `db-pull import=1`) and `files-pull extract=1` retake, so server and client texts never
reach a migration. `translations-migrate` applies pending ones alone (locally, they also join the base).
`files-pull` (ENV=local) downloads
the newest one through the db-pull channel (`database_pull`: connection, `info|fresh PROJECT ENV files`, `get`), reads the
archive to its end before keeping it, and with `extract=1` writes only regular files this checkout's backup paths
name into the local code tree (links, `..` and paths outside it are skipped; nothing is deleted).
**Files-only target** (`DEPLOY_MODE=files` in setup-server's target file, `project_target.files_only`): a server without
Docker takes the code only. `make release` still builds the images here (the release build runs in the release PHP
image) and `make deploy` builds and copies the release exactly as above (protected paths, protected release files,
manifests, removals, history, rollback; the code tree is created first, `mkdir -p`, as no deploy-images prepares it).
Its code tree is `DEPLOY_PATH` itself, the shop's code root (`code_path`; `release_settings` refuses an unsafe one via
`files_code_root`), nothing else of setup's is put there; a first deploy lists what it replaces (`Target.changes`, an
rsync dry run) and deletes nothing.
It skips everything that needs a container or the database there: `check_project_root`, the backup (refused before
anything changes), `sync_environment`, the php-fpm hook, setup and translation migrations, the
schema report, `publish_release_info` and the traffic-classes check. `finish_files_deploy` runs
the after-rsync scripts (an earlier setup's `config/deploy/after-rsync-files.sh` first) on the target (`Target.script`:
`sh -e -s` in the code tree, the script on stdin, over ssh `cd PATH && sh -e -s`; failure records the script), then the
after-deploy scripts the same way. `make deploy-images` and `make tool-access` have nothing to do there, `make cron-reload` says so,
the after-deploy scripts
run there last, `make deploy-health` asks `https://DOMAIN` whatever `DEPLOY_SSH`, release isolation refuses the mode (the scripts run
outside a sandbox), and the Deployment variables are the project's two lists only (setup's secrets and
`APP_ENVIRONMENT` are container settings). `make pipeline-deploy` runs `make release` only for IMAGES, and skips
`BACKUP=yes` and `CRON` with a note. `make files-backup` needs no container and works unchanged. Absent or `docker`:
everything as before.
The release's files reach the **Deploy target** (`project_target.deploy_target`): this machine, or `DEPLOY_SSH=user@host`
over ssh. Code push, removals, target-only module listing (directories only), `module-pull`, `files-backup`, environment-file sync,
runtime directories and the port check all go through it; every ssh connection, rsync's included, runs with
`BatchMode=yes` and `ConnectTimeout=15`, host keys checked as ssh is configured. The containers' Docker daemon is
the separate `DEPLOY_CONTEXT`.
Developers reach a target only through the setup-server worker (`server_access`, `make ssh`): the same key and
`BACKUP_SSH` as `make db-pull` (`database_pull.connection`), whose forced command on the worker goes on with the
worker's own deploy access at the level the key was granted per project environment (`phpfpm-readonly` < `phpfpm` <
`docker` < `full`; setup-server's `bin/add-backup-key --grant`). Setup only builds the gate's request (`access`,
`shell`, `exec … -- CMD`, `host`, `docker VERB …`, one shell-quoted string the gate splits again), picks the server
project name from `access` and asks ssh for a TTY only when both ends are terminals; every check is the gate's.
Locally `make up` prepares the same runtime directories first (`project_environment.runtime_directories`): a bind
source a newer setup adds (`data/<env>/metrics`) would otherwise be created by Docker as root, which the services
running as the project account cannot write. An empty root-owned one Docker made earlier is replaced (the account
owns the parent) and the services bound to it are recreated, because a running container keeps the old directory.

`make pipeline-deploy` (`project_pipeline`) is the CI deploy step of both providers; projects keep only
`bitbucket-pipelines.yml` or `.github/workflows/deploy.yml` (`templates/pipelines/`; `create-project --ci`
writes one and sets `CI_PROVIDER`). The provider comes from the job's environment (`Provider`):
GitHub Actions when `GITHUB_ACTIONS=true` (environment name from `DEPLOY_ENVIRONMENT`, which the workflow
passes because GitHub has no such variable; commit `GITHUB_SHA`), Bitbucket when any `BITBUCKET_*` is
set (`BITBUCKET_DEPLOYMENT_ENVIRONMENT`, `BITBUCKET_COMMIT`). GitHub does not export secrets: the
workflow passes `toJSON(secrets)` / `toJSON(vars)` in `DEPLOY_SECRETS_JSON` / `DEPLOY_VARIABLES_JSON`,
and `expand_json` sets every valid name the process lacks (never `GITHUB_*`, `RUNNER_*`, `ACTIONS_*`;
the job's env wins, a secret wins over a variable); the JSON itself is dropped from the child steps.
It runs in the build root's environment checkout:
ENV from the deployment environment (staging/production); `REF` (aliases `APP_REF`, `SHOP_REF`), `IMAGES`
(`yes`/`no`/`auto`), `CRON` (`auto` by default), `BACKUP`, `ROLLBACK` (kept for old pipelines; the templates use
`make pipeline-rollback`). Every other variable the deployed commit's own pipeline file declares
(`project_scripts.declared_variables`: `- name:` entries of bitbucket-pipelines.yml `variables:` lists, GitHub
`workflow_dispatch` inputs upper-cased; read line by line, no YAML library) and the step's environment sets is a project
variable (`project_variables`, checked after the checkout, before images or code change): make deploy gets
`vars=<names>` and the values stay in its environment. `CACHE`, `MEDIA_VERSION` and `SCRIPTS` of earlier setups that the
project does not declare are ignored with a note (`RETIRED_SWITCHES`; Server OPS still sends `CACHE=yes`). Layout decides the ref: one repository (no
`app/public/.git`) checks out the deployed commit (REF, the pipeline commit, or the history's rollback target) and
follows the history afterwards; a separate code repository keeps the environment checkout on the pipeline commit and
deploys REF of `app/public`, which is only fetched; an empty REF there is the tip of `origin/<DEPLOY_BRANCH>`
(`branch_tip`; default the branch `origin/HEAD` names), logged with its commit. Order: refusals before any change (exit 64; required Deployment
variables included) → fetch → checkout → `env/<env>.env` from the example + the build root's `target.env`
(the deploy target setup-server registers: `DEPLOY_CONTEXT/SSH/PATH`, `APP_UID/GID`, `DEPLOY_MODE`; an example naming
them is refused; without `target.env` the example's own target, + the runner's ids on the same host)
→ the same checks with the deployed commit's files (a too old setup on a setup-server worker: `setup_self_update`
checks out the newest release tag of the same MAJOR that is new enough and the step restarts on it; never one that
does not contain the current commit or lacks a capability its `docker/project.mk` `SETUP_CAPABILITIES` advertises,
unless `SETUP_ALLOW_DOWNGRADE=1`; `python3 docker/setup_self_update.py check <ref> [--allow-downgrade]` answers the same
question with its exit status, 0/1/2, for setup-server's own update) →
`make release` + `make deploy-images` (`transfer=0` on the same host) → `make deploy` → `make cron-reload`.
The `auto` switches are decided before the checkout from `git diff live target` in the environment checkout
(`images_needed`: no `images.lock.json`, its `setup` unlike `git describe` of setup, or `IMAGE_PATHS` +
`env/<env>.env.example` touched; a rollback stays code-only; `cron_needed`: `config/cron/` touched) and
logged with the reason. `make cron-reload` (`project_deploy.reload_cron`) runs `CRON_RELOAD` with `sh -e -c` in
the cron container: `cronCompose()` into `/tmp/crontab.next` (not compose.php as a script, whose start-up step
closes running jobs as interrupted), `supercronic -test`, swap, `SIGUSR2`. A command, not a runtime file,
because stage/prod images carry the runtime they were built with. supercronic reads the crontab only at
start, and compose recreates no container whose mounted file alone changed. A refused crontab fails the
step after the deploy and undoes nothing. `project_release.sync_environment` copies the environment
checkout's bind-mount sources (not code, data or `.generated/`) to `DEPLOY_PATH` in deploy-images and deploy
whenever `DEPLOY_PATH` is not the project root. A failure restores
the previous checkout and env file unless the containers already restarted on new images. Child steps
get `SETUP_DIRECTORY` of this setup and no `MAKEFLAGS`/`DOCKER_HOST`.
The `auto` switches compare with every live base (`live_bases`): the checkout and, when it differs, the
environment's last completed history commit (one repository layout; a build root that deploys stage and prod, or one
a killed run left), yes when any comparison needs it, so never fewer rebuilds than the checkout alone. A run keeps
`.generated/release/<env>/pipeline-run.json` (the commit before it, the target, whether images restarted, the history
length) while it works, replaced atomically and removed only by the run that wrote it; a run that finds one does first
what the killed run's end would have done (`Step.repair`), and refuses (leaving it) a marker it cannot read.
Every writer of an environment's history holds its stable `flock` `.generated/release/<env>/deploy.lock`
(`project_attempts.environment_lock`, never removed): every `make pipeline-deploy` run for its whole length (waiting
for another), `make deploy` and `make deploy-health`. A run passes the lock's descriptor to its make steps
(`pass_fds`; GNU make hands it on to its recipes), so a killed run's step keeps the lock until it exits; the steps see
`SETUP_DEPLOY_LOCK` and do not wait, and the lock is released by closing, never unlocked. `make deploy` records its
entry right after the rsync as `"failed": "incomplete"` and replaces it when it completes, or names the step that
failed after the copy (`protected-files`, `manifest`, `removals`, `after-rsync`, `modules`, `migrations`,
`translations`, `schema`, or a deploy script's label such as `after-deploy/common/010-x.sh`): the history always names the code the target holds; every history write
is atomic. Release pruning keeps the newest `KEEP_RELEASES` completed releases (the rollback target among them) and the
one the target holds, however many failed since.
A monorepo build root (`Step.monorepo`: `app/Makefile` under the build root, which is the git top level) keeps
setup-server's `target.env`/`target.<env>.env` untracked beside `app/`; `Step.refuse_tracked_target` (before the first
checkout, and in every `checkout`) refuses a commit whose tree has one at its root (64, `target_tracked`), because
git overwrites an excluded file on checkout.
Deploy attempts (`project_attempts`, opt-in; AI OS's development delivery contract): `DEPLOY_ATTEMPT` (8-64 of
`[A-Za-z0-9-]`, read after GitHub's JSON variables are expanded) is checked, accepted and run under that lock. A known id (an attempt file or a history entry) is refused (64,
`attempt_exists`) unless `ROLLBACK=yes` follows its own failed entry or the step restarted on a newer setup (its last
event `setup`). `DEPLOY_EXPECTED_LIVE` (40 hex or `none`) must equal the history's live commit (`live_changed`). The
attempt file `attempts/<id>.json` holds `outcome`/`reason` (updated) and `events` (appended only), each write a
temporary file renamed into place: the pipeline's `accepted`, `settings` (empty optional names), `images`, `rollback`,
`repair`; `make deploy attempt=` adds `attempt` to its history entries and, for a deploy, `backup` (file name, bytes),
`code`, `hook` (seconds), `migrations`, `after-deploy`. A refused new attempt gets a file with outcome `refused`.
`make deploy-health` (`project_deploy_health`, before `Project`: a workflow step without secrets runs it) asks
`DEPLOY_HEALTH_PATHS` + the caller's `DEPLOY_HEALTH_EXTRA` (≤30, validated) with `http.client` (no redirects; 10 s
for the whole request, a watchdog shuts the socket down at that deadline, or at the release wait's when earlier; one retry after a timeout, connection error or 5xx; 200-399 pass): this host's `PUBLISH_ADDRESS:LOCALHOST_PORT` with
`Host` and `X-Forwarded-Proto: https`, another server's `https://DOMAIN` (pinned to `DEPLOY_HEALTH_ADDRESS` when set).
`DEPLOY_HEALTH_RELEASE_PATH` must report the deployed commit as JSON `release` within 30 s. It marks the last history
entry `health` and, failed, `failed: "health"` (so `rollback_entry` skips it), and the attempt's `health` /
`health_after_rollback` event and outcome; it keeps status, time and tries, never a body. `HEALTH=auto` (the
pipeline's default) runs it when the deployed commit configures a check; on prod a failed check or after-rsync hook
or any step after the copy then rolls back (`make deploy rollback=1`, `auto_rollback`) and checks again: the attempt
is `rolled_back` only when that check passes, else (a failed, refused or killed check) `rollback_failed`. A follow-up
rollback (`ROLLBACK=yes` of the same attempt) keeps `failed_after_code` until a check of it passes, in the step
(`HEALTH`) or in the workflow's `make deploy-health rollback=1`; that check refused (nothing to check) is
`rollback_failed`. A passing check clears an earlier `failed: "health"` of the same release. `make deploy-status` prints
`dde-deploy-status/v1` (`status_document`: attempt, live, the last 20 entries with backup file names, the Deployment
variable names, the newest `worker-<env>-*Z.sql.gz`, the layout; at most 64 KiB as printed: the oldest history entries,
then the attempt's older events go, `events_omitted` counting them, its file keeping all) or one `field`; read only.
setup-server's tool access (`project_tool_access`): `tool-access/<env>/{users.htpasswd,allowed-ips}` beside
`target.env` go to `data/<env>/tool-access/` on the target (rsync, renamed into place, 0644 for nginx's workers) in
deploy-images before compose up and in `make tool-access`; nginx-proxy mounts it read-only and `access.sh` adds the
addresses to every tool list but the site's and points the password tools at the user file, or, for a tool with its
own `<TOOL>_HTPASSWD`, appends the file's users to that one (the tool's own line of a name comes first, and nginx checks
only a name's first line). nginx reads a user file per request; `make tool-access` (and deploy-images after up, since compose keeps an
unchanged proxy) re-runs `access.sh` and `nginx -s reload` in the running proxy, so setup-server's grants hold at once.
The Deployment variables list (`project_env_files.deployment_variables`, beside `PROCESS_SECRETS`) is setup's secrets for the env
(DB passwords, PS keys of `PS_VERSION`; monitor password and metrics/monitor tokens optional) +
`DEPLOY_REQUIRED_VARIABLES` + `DEPLOY_OPTIONAL_VARIABLES` + `APP_ENVIRONMENT` names the env files do not
mention; a name an env file sets is not a Deployment variable, a blank one (other than `PROCESS_SECRETS`)
is refused because it would hide the process value. The same list feeds the stage/prod secret store
(`project_secret_store`): a generated `secrets` service holds the names as `${NAME-}` references in a
sleeping, network-less container, and a stage/prod command outside a pipeline (`CI` not `true`) takes a
name its environment lacks from that container (`docker inspect`, through `DEPLOY_CONTEXT`), so
server-side backups and manual commands need no copy of the secrets. `make deploy-variables` (`project_ci` picks the
provider: `CI_PROVIDER`, else a single `DEPLOY_*_REPOSITORY`, else the origin host, else Bitbucket).
`project_bitbucket` compares the same list with the Bitbucket environment (names and secured flag) and
creates/replaces from a private dotenv file; urllib only (no subprocess, so no value or token on a
command line), no redirects, next links only within the API, token and values files owned by the user
with mode 0600. `project_github` does the same against a GitHub environment: plain names are
environment variables, the rest environment secrets; listing and variable writes use the REST API
(page numbers, not Link headers), secrets go through `gh secret set --env` (gh seals the value with the
environment's public key; libsodium is not in the standard library) with the value on stdin and the
token in `GH_TOKEN`; without `gh` nothing is written.

## 8. Tests

`tests/run` (CI calls it too; it exits with the suite's status) runs the A level (temporary projects, real git, a fake DB: the
`tests/fake_database.FakeDatabase` assigned as `project.database`, which records and never parses SQL; the
pipeline step for both providers against git fixtures and a fake `make`, `deploy-variables` against fake
Bitbucket and GitHub APIs and a fake `gh`). `tests/run --database mysql:8.4` (or `mariadb:11.4`, `mysql:5.7`)
and `tests/run --release` run the database and release B levels as CI does: they pull or build the images and set
the variables. B tests run only with their variable: `SETUP_MYSQL_IMAGE`, `SETUP_MARIADB_IMAGE`, `PHP_TEST_IMAGE`,
`SETUP_DIND_IMAGE`, `SETUP_PSALM_TEST_IMAGE`, `SETUP_SEMGREP_TEST_IMAGE`, `SETUP_PHP_LINT_TEST_IMAGE` with
`SETUP_PHP_LINT_COMPAT_TEST_IMAGE`, `SETUP_PHPSTAN_PS_TEST_IMAGE`, `SETUP_MYSQL_SCHEMA_INTEGRATION=1`, … (see each test's skip reason).
`SETUP_OLD_BASH_IMAGE=mysql:5.7` runs the DB first-start hooks under bash 4.2: shell hooks that run
inside third-party images must not rely on bash ≥ 4.4 (e.g. `"${array[@]}"` of an empty array under `set -u`).
The metrics exposition is checked with `promtool` (`SETUP_PROMTOOL_IMAGE=prom/prometheus:latest` when it
is not installed); `SETUP_GRAFANA_SOURCE=<server_stats_viewer checkout>` checks the recorded names are current.

Releases: every push to master whose CI ("Setup compatibility") passed is released by `.github/workflows/release.yml`
when it is still master's newest commit: `tools/release.py` turns `## Unreleased` of `doc/RELEASES.md` into the next
version (`(minor)`/`(major)` on the heading, else a patch), writes `VERSION`, and the job commits "Release X.Y.Z",
tags `vX.Y.Z` and pushes both. The newest release tag is therefore master, which is what prod builds need
(`project_release` takes setup only at an exact release tag for ENV=prod) and what setup-server's update takes.

All jobs in `Setup compatibility` and `Release` run on the repository's self-hosted worker with labels
`[self-hosted, linux, setup.build]`, including the complete PHP/database/release test matrices. One worker
executes one job at a time, so the PHP image matrix's shared test-image tag is not used concurrently.
CI runs on pushes to repository branches (and version tags), supplying checks for same-repository PRs;
external fork PRs do not trigger these workflows. Reviewed fork changes must first reach a trusted
repository branch. Only a successful master push can publish a release or update channel. The release
checkout keeps its scoped credentials for publication; test checkouts use `persist-credentials: false`.

### Outside-service simulator (`project_mock`, `docker/docker/mock/`)

Its image is ENV=local's like every image ENV=test starts (`IMAGE_ENV=local`, started with `--no-build`): ENV=local
renders the `mock` service only in the `build_only` profile (`docker/mock/build-only.yml`) so `make build` builds it
(`project_images.build_images`) under the same fingerprint and nothing starts it there; `start_project` refuses to
start ENV=local/test while an image setup builds is missing on this machine (`project_images.require_images`).

Always in ENV=test (`MOCKS=off` leaves it out: no container, CA or `AUTOTEST_MOCK_*`); it serves the whole ENV=test
(PHP, cron, after-load, tests) with two layers of stub sets: the shared test framework's `mocks/<service>/` that
the project names in `tests/project.json` `"mocks"` (`project_manifest`; `app/tests/test-framework`, a session's
`E2E_FRAMEWORK_DIRECTORY`; an unknown name is an error, nothing unnamed is loaded), then every set of the project's
`MOCKS_DIRECTORY` (default `tests/mocks`, env repo root, so a session takes it from the trusted commit). setup ships no
stub set. The same name in both: merged, the project winning — its hosts added, every shared stub `priority + 1000`
(own priority 1..999, default 5) so a project stub always beats a shared stub for the same request, its `__files`
replacing same-named ones. Checked before any Compose call: set names `[a-z0-9-]`, no links, `hosts.txt` in every set
directory, hostnames only (no IP, no local suffix), no host claimed by two services, at least one host and one stub
per service, JSON mappings without `proxyBaseUrl`/webhooks, unique ids, no links, bounded sizes, no
`__files` shared by two services. They are merged into `.generated/test/mock/` (`mappings/<service>/<shared|project>/…`,
rewritten in place: a running container keeps its bind mount). A throwaway CA signs one
leaf for `mock` and every host and its key is deleted at once; `.generated/test/mock-ca/` (certificate, PHP bundle =
CA + this machine's system bundle, `php/zz-mock-ca.ini`) is mounted read-only into php-fpm, cron and Playwright,
`.generated/test/mock-tls/mock.p12` into `mock` only. `make test-prepare` rotates the CA; the leaf is renewed when
the host list changes or the CA nears expiry. The generated overlay `.generated/test-mock.yml` (beside the other
generated overlays, so a session accepts it) adds the hosts as network aliases of `mock`, the fingerprints of its
definitions and CA (a change recreates the containers), PHP's trust (`PHP_INI_SCAN_DIR` + `:/opt/setup/mock-ca/php`,
`SSL_CERT_FILE`, `CURL_CA_BUNDLE`) and Playwright's `AUTOTEST_MOCK_ADMIN` (`mock:8080`) / `AUTOTEST_MOCK_CA` /
`AUTOTEST_MOCK_HOSTS` / `AUTOTEST_MOCK_SERVICES` (the sets loaded; a framework mock spec runs only for those). `AUTOTEST_MOCK_ADDRESSES` (the framework pins every mocked host to it) is attested at run time:
`autotest-prepare` takes the mock container's address from its stack check into `autotest.env` (and the attestation
`autotest-e2e` compares holds it), a session's `session-env.cjs` resolves `mock` and requires every mocked host to
resolve to exactly that private address.
Without setup's e2e runner overlay, `docker/mock/isolation.yml` makes the project network internal the same way.
`mock` runs as `HOST_UID`, read-only root, no capability (`net.ipv4.ip_unprivileged_port_start=0` binds 443),
`MOCK_MEMORY`/`MOCK_CPUS` (ENV=test 512m / 0.5; the JVM's heap is 60 % of the limit, `JAVA_OPTS=-XX:MaxRAMPercentage=60`, so a
full request journal of 10000 entries fits), pids 256; a session's overlay confines it like every service, and `autotest-prepare`'s
stack check requires its container when the model has it. After `make e2e` (the session's run too) the admin API's
unmatched requests are read inside the container (`exec … curl`) into `.generated/test/results/mock-unmatched.json`;
the run's exit stays the tests'.

**Check kinds** (`make test kind=<kind>`, `docker/project_test_kinds.py`): one entry point for every kind of the
shared test framework's spec (section 6). setup supplies the containers and the wiring, the framework decides what is
checked (`runner/tf check <kind>`, `checks/<kind>/`, its report adapters). The selection arguments (`area= module=
asana= changed= suite= case=`) mean the same for every kind that takes them (`APPLIES`); a kind refuses one it cannot
honour, so a selection never widens silently. Around each kind `KindReport` runs `tf report init` (or, with
`report=add`, the kind's next pass), adds the kind's native result through its adapter (`junit`, `phpstan`, `psalm`,
`playwright-inbox`, `cases`), ends the kind and closes the report. An import failure fails an otherwise
successful command. To exercise the real report CLI across revisions without a shop, run
`SETUP_TEST_FRAMEWORK_ROOT=/path/to/checkout tests/run test_framework_contract` from setup.
The CI sources job always tests revision and shard boundaries without a second checkout. To run the
five integration tests in that job as well, set the repository variable `SETUP_TEST_FRAMEWORK_ROOT`
to a trusted, read-only framework checkout on the runner. A configured but missing checkout fails the job.
A developer append archives an interrupted inbox before recording a fresh plan. Retry missing and
failed cases explicitly. After fixing static findings, save the previous report and start a fresh full scan. A project directory lock covers staging through report import. Developer E2E selection
passes exact locations from `tf tags --project . select --json`, including qualified `suite#case` IDs.
Older v3 pins resolve `case=` through `tf resolve`. A fresh, complete passing attempt
can be appended to a report whose cumulative gate is still red. Read both outcomes.
Use fresh native results per attempt. Full PHPStan and Psalm runs import the project baseline when
present. A filtered Psalm run needs the original analysis status in `taint-exit` to distinguish findings
from a failed Make recipe. A missing status after a failed recipe requires rebuilding the analysis image. Managed runs
forbid focused tests. The host excludes Python bytecode from the staged framework. Explicit `cpus=1..64`
overrides PLAYWRIGHT_CPUS for a single run. In a prepared PrestaShop session the host compares active
carrier references per shop and checkout settings before and after each suite with the read-only test account.
The read-only gate supports both MariaDB and MySQL clients and validates the configured table prefix.
The kit reads the shared and local mock host map from `AUTOTEST_MOCK_SERVICE_HOSTS` for per-service locks.
A failed comparison emits `TEST STATE NOT RESTORED` for the session queue and names the changed
settings and carrier references with their shop, never a value; `0`, an empty value and NULL of a setting are equal. Kinds on ENV=test (phpunit, smarty,
integrity, migrations, exposed-files' HEAD half) use the prepared stack and never start or rebuild it; the static
kinds need no stack. `secrets` (gitleaks over the whole Git history of the shop and environment repositories, always
`--redact`, no `module=`/`changed=`) and `duplicates` (jscpd against the base revision, `changed=` required) read the
Git history, so a test session refuses them; gitleaks runs as the pinned host binary or the pinned image
(`GITLEAKS_VERSION`, no network, repositories read-only), jscpd as the pinned host binary (`JSCPD_VERSION`); reports
in `.generated/gitleaks/` and `.generated/jscpd/`. setup's PHPUnit phar is pinned (release + SHA-256, `PHPUNIT_PINS`) and built into a
`setup-phpunit:<release>` image (`docker/phpunit/Dockerfile`, `ADD --checksum`), never downloaded at run time.

**The shared test framework** (`test-framework-v3`): setup's e2e runner runs `app/tests/test-framework` and nothing
else (project.py sets `PROJECT_E2E_FRAMEWORK_DIRECTORY`; a session's required `E2E_FRAMEWORK_DIRECTORY`).
`docker/playwright/test-framework.yml` mounts it read-only at `/e2e/framework` whenever setup's runner is selected;
`url=` runs add the same mount. Without its runner contract `runner/contract.json` (`tf-runner/1`) a run is refused
before Docker (`project_e2e.require_framework`, `autotest-prepare`) and again in the container; `make autotest-check`
fails. The packages the contract requires come from the project's `tests/playwright/package-lock.json` (`make
e2e-install`, `make autotest-prepare`). `run-e2e.sh` reads the contract with node
(`tf-contract.cjs`: known version and capability, relative paths inside the framework, plain spec names, a pattern
without control characters; anything else is exit 2), copies `<work>/playwright` and `<work>/test-framework` side by
side, and takes the config (the project's `e2e.projectConfig`, else `e2e.config`), `e2e.cwd`, `e2e.runTarget`, the
unit gates (`e2e.unitGates.external` / `.isolated`, `<name>.unit.spec.ts` filters with the gate's `--grep`) and the
reporter (`e2e.reporter`, `TF_REPORT_LIVE=0`: the image has no python3) from it. A failing gate stops the run, except when every
failure names only spec files of the work copy's shared suites (`core/`, `theme/`, `modules/`, `archetypes/`) or the
project's `specs/` (`gate-offenders.cjs` reads the gate's own Playwright JSON report in `$TMPDIR`: the `+ "<file>"` lines
of its `toEqual([])` diffs, resolved against the kit, the unit tests' root and the work copy, regular `*.spec.*` files
only, at most 20): those specs are removed from the work copy (never from the read-only trees), the gate runs once
more and must pass, and the rest of the run goes on. Each one is named in the output with its rule and written to the
unified reporter's inbox as `excluded-<n>.json`, a `playwright-test` record with outcome `excluded` and the reason (a
stage/live run has no unified report: the output only). A kit helper, the shop config, a spec helper, a failure that
names no file (the confinement gate), an error outside a test or a gate that still fails stops the run as before; the
run's exit stays the suite's. A clean pass of a mode's gates is kept in `$DATA/.gate-cache/<key>` (`gate-cache.cjs`:
SHA-256 over the mode, node, the Playwright package on PATH, the work copy's `playwright/` and `test-framework/`, its
`project.json` / `facts.json` / `resolved.json`, the packages' `.package-lock.json` and the whole environment but the
per-container names, the contract's gate lines included); a later run with the same key prints `[gate-cache] hit
<sha8>` and skips them. A failure or a pass that left specs out is never kept; `AUTOTEST_GATE_CACHE=off` (`make e2e
env=...`) or `TF_SKIP_GATE_CACHE=1` runs them unconditionally. A developer's run has its own run id in the environment,
so only a test session's later runs (Server OPS keeps `.gate-cache` when it empties the results) hit. A developer's run (`--run-id`) gets
the unified run report from the host (`project_e2e.RunReport`: the framework's `runner/tf report init` / `add
--format playwright-inbox` / `close` around the container run, never changing its exit code). The framework's inputs
(`test-framework-v2` and later): every run of it stages the project's manifest
(`tests/project.json` as `project_manifest` reads and validates it, the file that chose ENV=test's stub sets and
seeds; a session's is the trusted tree's) in `.generated/e2e/manifest/` (`project_e2e.stage_manifest`, replaced
atomically, removed when the project has none; `PROJECT_E2E_MANIFEST_DIRECTORY`), mounted read-only at `/e2e/manifest`
by `test-framework.yml` and by `url=` runs; `run-e2e.sh` refuses a run without the mount and copies the file (regular
files only) to `<work>/project.json`, where the kit reads it (`<SHOP_CONFIG_DIR>/../project.json`: the declared seeds'
isolation sentinels, `effectiveVersions`). `autotest-prepare` runs the framework's `tf facts` before its database
writes, read-only (the SELECT-only `autotest_gate` account in the database container and `PHP_VERSION` in php-fpm,
through the verified Docker endpoint and the containers its checks found, given as `--db-command` / `--php-command`);
the output stays in `.generated/test/facts.json` (where `tf resolve` reads it) and a 0600 copy goes to the data
directory; a developer's run copies that to `<work>/facts.json` and sets `TF_FACTS` (a caller's value is dropped). A
session gets them only after its own `make autotest-prepare` (below), a stage/live run none. Its last step warms the shop (`/` and the
BO login, 2xx/3xx without PHP/PrestaShop fatal errors in the body or exit 4); the answer's body is kept in a 0600
temporary file, and a refused warm-up (non-2xx/3xx or `shop_error.py --check-body` match) first prints
what the shop said (`docker/autotest/shop_error.py`): the body's exception message (a Symfony error page's, else from
PHP's error marker) and the last ERROR/CRITICAL/ALERT/EMERGENCY lines of the shop's `var/logs` (the 2 newest logs
changed since the warm-up began, read by php-fpm), trimmed, with the run's passwords and anything credential-shaped
`[redacted]`. When the test database holds more than one active non-guest customer with an address,
`010-e2e-session-accounts.sql`, `autotest-prepare` and `session-env.cjs` prepare up to 8 (`@example.test`, sharing
`FO_PASSWORD`, with mandatory GDPR approvals) and pass them in `AUTOTEST_SHOPPER_POOL`; the same for active SuperAdmin
employees (`employee<id>@example.test`, sharing `BO_PASSWORD`, given the primary's language and landing tab, no Google
Authenticator token) in `AUTOTEST_BO_POOL`, so each Playwright worker signs in to the back office as an employee of its
own (per-employee grid filters, `ps_admin_filter`). In both pools the primary account (`FO_USER`, `BO_USER`) is first
and unchanged, and an account that already has another `@example.test` address (a seeded test account of a project or
the framework) keeps its own address and password. `test-framework-v3` (the only capability of this setup's runner): before
the container of a developer's run (`--run-id`), `project_e2e.resolve_shared_suites` runs the framework's `runner/tf
resolve` on the host with those facts and writes `data/playwright/resolved.json` (0600, replaced atomically; a failing
`tf resolve` stops the run before Docker); `run-e2e.sh` copies it to `<work>/resolved.json` and sets `TF_RESOLVED`, from
which the kit collects runnable and blocked shared files under their resolved projects (a caller's value is dropped; a session's run has one only
after `make autotest-prepare`, a stage/live run none). An ENV=test image build
stage (profile `build_only`: `php-fpm-base`, `php-fpm-core`, `mock`) is exempt from the test container-name rule
(`validate_test_model`): it is built, never started.

**Report inputs** (`session-report-v2`). For a fresh report, setup records the clean shop, environment,
framework and setup revisions. A local `test-init` or `test-sync` clears the old shop stamp before copying
and saves `.generated/test/shop-commit` only if the source stays clean on the same commit through the copy.
The isolated tree excludes Git metadata. In prepared sessions OPS supplies the exported commits in `TF_REPORT_COMMITS`,
including project specs and the selected framework content. Patched or unknown inputs cannot prove a mutation.
Only setup versions advertising this capability accept an `archetypes/` overlay from OPS.
When sharding a unified report the framework must advertise `report.shards`. Setup hashes the selection,
project and available revisions. A single part can succeed while the report still lists missing parts.
An append compares all available revisions before opening the previous report. A mismatch requires a new report.
For case selection current pins advertise `tags.case`. On older v3 pins setup reads exact source locations from
a temporary `tf resolve` output and intersects them with other filters. Ambiguous IDs stop the run.
An explicit inapplicable check is neutral. A report failure makes the command fail.

**A test session's autotest** (`session-autotest-v1`, `project_autotest`): in a session (`TEST_SESSION=on`) the caller's
specs, their configuration and shop code are data directories; nothing of them runs on this machine, only in the
session's confined containers. On that model:
- `make autotest-prepare` asks the runner first (`make autotest-context ENV=test`, KEY=VALUE lines): `require_images`
  (a missing image of the current fingerprint stops it, naming `make build ENV=test`), the stack's `PROJECT_NAME` (a
  session's own), its specs and trusted framework (`E2E_FRAMEWORK_DIRECTORY`), where its results go and the project
  `tf` reads. A session's results (`autotest.env`, `facts.json`, `stack.attest`) go to `.generated/test/autotest/` (0700,
  `STATE`), which no container mounts writable; they are removed first, so a prepare that stops leaves none. `tf facts`
  reads a view of the project (`STATE/project/`: the trusted `env/` and `tests/project.json`, the session's
  `tests/playwright` and its shop code `TEST_APP_SOURCE` as `public`), never ENV=test's copy, which the shop's code
  writes. No npm step (the session's `make e2e-install`). The two accounts keep the data set's documented password
  (`SESSION_PASSWORD` = `database_dataset.DEV_PASSWORD`, as `after-import/test/010-e2e-session-accounts.sql` gives them) and
  the marker gets 010's shape (`Autotest` + 16 of `a-p`): the database stays as `session-env.cjs` reads it, so a run
  without the results (a later prepare that stopped removed them) still signs in. With `TEST_HOST_ROUTE=off` the warm-up
  runs inside the network: `curl` in php-fpm, the shop's name pinned to nginx-proxy's attested address.
- The stack check (`stack_check`) allows one container that is not the stack's: the session's egress proxy of Server OPS
  (`session_egress`: label `setup.egress=ts-…`, its own network of its own name, and on `<project>-test-network`; any
  other network of it must be internal and of the same compose project). In a session the overlay makes every network
  internal, the edge network too, and Server OPS joins the proxy to each internal one, so it sits on the project and the
  edge network; a developer's edge network (not internal) or another project's network is refused. The attestation
  leaves it out (it starts after the prepare).
- `make e2e` in a prepared session (`prepared`: every result a regular file): the containers are compared with
  `stack.attest` first (`docker/autotest/autotest-attest`, the same `stack_check`; a difference refuses with "containers
  changed since make autotest-prepare", setup-server prepares again and retries), the trusted framework's `tf resolve`
  runs on the view with the session's facts into `STATE/resolved.json`, and `STATE` is mounted read-only at
  `/e2e/prepared`; `run-e2e.sh --server-ops-session` then takes the accounts from its `autotest.env` (instead of
  `session-env.cjs`) and the facts and resolution as a developer's run does. Without a prepare a session's run is as
  before. `projects=` adds one `--project` per validated name (any ENV=test run). `shard=i/N` adds Playwright's
  `--shard=i/N` (1 <= i <= N <= 64; any run, `url=` too): one run per shard, one unified report over them with
  `report=new` on the first and `report=add` on the others (each shard's plan holds only its own tests); `json=1`'s
  `report.json` and the HTML report stay the shard's own. `report=add|new` (a session's run, or
  `make autotest-e2e`): `RunReport` around the run in `data/playwright/report` (`AUTOTEST_SESSION_REPORT=1`: the
  reporter's inbox there, not `tf-report/`; Playwright's HTML report of `json=1` moves to `html-report/`, as its reporter
  empties its directory). `framework_content=<dir>` (any ENV=test run of setup's runner): only `modules/`, `core/`,
  `theme/`, `mocks/`, `archetypes/` at its top and only directories and regular files below (bounded), else refused; the run's
  framework becomes `.generated/e2e/framework-view/`, a copy of the trusted framework's regular files (without
  `node_modules`, `.git`) with those directories replaced, so `PROJECT_E2E_FRAMEWORK_DIRECTORY`, `tf resolve` and `tf
  report` use the trusted runner, kit and `tf`; the mock service keeps the stub sets `test-prepare` loaded.
- Host steps in a directory a session's container wrote (`data/playwright` before and after the run, a kind's report
  directory and outputs): `safe_output` refuses while a Playwright container of the stack runs, refuses a linked
  directory between the project and it, and removes every symlink and special file below it (`sanitize`, never
  followed); ENV=test's copy is read through `tools_directory` / `O_NOFOLLOW` only (PHPUnit's `.setup-tools`, its JUnit
  logs).
- `make test kind=` in a session: `kind=e2e` and `report_dir=` refused, no sync; the host-side checks read
  `TEST_APP_SOURCE` (`leaks` through a hard-linked throwaway Git index, `.generated/test/kinds/leaks/shop`, git without
  hooks or user/system configuration; never `TF_LEAKS_DENY`), `exposed-files` has no HEAD half, `integrity` reads the
  session's database container as `autotest_gate`, `changed=` is refused (no Git history); phpstan, psalm and php-lint
  run in the confined ENV=test (`tool_project`), where `SETUP_QA_CONFIG_ACCESS` mounts `config/<tool>/` read-only and
  `PROJECT_QA_DIRECTORY` keeps psalm's and php-lint's reports in `.generated/test/qa/`; deps-audit's and unit-ts's
  one-off containers get the session's confinement (capabilities dropped, read-only root, limits, `setup.session` label,
  `TEST_CGROUP_PARENT`), composer runs `--no-plugins`.
`start_project` checks the images before the PHP preflight, `test-prepare` before anything (and again after test-init on
the first prepare).

## 9. Rules — do not break these

1. Never write to a project's `public/` (the shop repository) except the documented `app-prepare` paths
   (`PS_RELEASE_PATHS`, the `config/composer` files and `vendor/`, and what the project's own `config/deploy/build.sh`
   builds, §6).
2. Never touch a project database implicitly: `setup`, `up`, `bootstrap` and tests leave it alone; data
   changes only through explicit db-* commands, and destructive ones need `replace=1` / a backup.
3. Secrets stay in private env files, the process environment, or private (0600) generated files that local
   tools need (the IDE Compose file under `.generated/`); never in committed files, server-side files or
   command lines. Server deploys pipe the model and never store it.
4. A new setting goes into `project-settings.yaml`; a new image input changes only that image's fingerprint.
5. Optional project directories are never created empty; missing optional mounts are dropped.
6. Stage/prod refuse to start without limits, allowlists for tools, and (for releases) `APP_UID`.
7. Tests run only against ENV=test; deploys never delete files the code does not track, nor protected paths.
8. Every setup step that reads or changes application-specific things follows `PROFILE`; an empty
   (generic) profile never reads or touches PrestaShop things (`ps_module`, PS paths).
   Checked per step (`project_prestashop.is_prestashop`): keys, PHP start/`check`/`doctor` adapter,
   `PS_RELEASE*`/`PS_ADMIN_DIR` (refused), `app-prepare`, safe after-import SQL, `${DB_PREFIX}`/`${PS_SSL}`
   and the registry/recipe `{p}` (refused), shop policy after a load, PS 1.6 data-set key, cache-clear,
   test-copy cache folders, `modules/*` PHPUnit suites and IDE excludes. `tests/test_generic_profile.py`
   runs a generic project through setup, db-import, test-prepare and ide-init and records every Docker call.
9. Forwarded client headers are trusted only from a proxy that really sits in front: never from clients
   that reach a non-loopback `PUBLISH_ADDRESS` directly, never from the whole private ranges; upstreams get
   only nginx-proxy's resolved client address.
