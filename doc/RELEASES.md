# Shared setup releases

`VERSION` identifies the setup release; `make setup-info` reports version, Git revision and local
modifications. Developer machines run the latest `master` of one shared checkout; the build server
builds stage/prod releases from a release tag. Projects do not pin versions.

Every merge to `master` is released by itself once its CI passed (`.github/workflows/release.yml`,
`tools/release.py`): the `## Unreleased` section below becomes the next version, `VERSION` follows, and the commit
"Release X.Y.Z" is tagged `vX.Y.Z`. So the newest release tag is always `master`. A change adds its entry under
`## Unreleased`; the heading says how far the version moves: `## Unreleased` a patch (fixes, documentation),
`## Unreleased (minor)` something new with nothing to change in projects, `## Unreleased (major)` projects must
change (say how). An empty section still releases a patch.

## Unreleased (minor)

- **`make psalm` no longer crashes on a module that uses SOAP.** Psalm stopped with `Could not get class storage for
  soapfault` and gave no findings; the default `psalm.xml` now enables the `soap` extension. A project with its own
  `config/psalm/psalm.xml` keeps its file: when it crashes this way, add
  `<enableExtensions><extension name="soap"/></enableExtensions>` after `</extraFiles>`.

- **Fewer false failures in `ENV=test`.** `nginx-proxy` closed a browser's connection after 1000 requests, and the
  requests in flight failed (`net::ERR_FAILED`, a missing script); `ENV=test` now allows 100000, other environments keep
  1000. `opcache.enable_file_override` is `0` again: with it PHP took a deleted file for an existing one. `make e2e`'s
  checkout guard names the settings and carriers that changed (without values) and takes `0`, an empty value and NULL
  as one "off". A project's own `config/nginx-proxy/test/server.d/keepalive.conf` may be removed.

- **No more occasional 502 on a request after a pause, in every environment.** `nginx-proxy` kept idle connections to
  Apache for 60 s while Apache closes them after 5 s; a POST sent at that moment got 502. The proxy now closes them
  after 4 s. Nothing to change in projects; a project that lowers Apache's `KeepAliveTimeout` keeps it above 4.

- **`make db-backup` works with a MariaDB image that has only `mysqldump` (10.3 and older).** Its `mysqldump` does not
  know `--set-gtid-purged`, so every dump stopped with `unknown variable 'set-gtid-purged=OFF'`. The option is passed
  only when the client lists it; MySQL 5.7 and 8 are dumped as before. Nothing to change in projects.

- **A project with its own Composer packages (`config/composer/`) can have a test session.** `make test-prepare` with
  `TEST_SESSION=on` refused it, as `composer install` needs a network. Now setup fetches the archives the trusted
  `composer.lock` names (GitHub archives of exact commits only) without scripts, plugins or any code of the session,
  installs them without a network and gives the test copy their `vendor/`. The shop's own modules and themes are never
  replaced. The command stops when the shop's `composer.json` or `composer.lock` differs from the project's, or a package
  comes from elsewhere. Nothing changes for other projects, ENV=local or deploys.

- **The PHP 8.2 image builds again.** `php:8.2-fpm` is based on Debian 13, which no longer has `libpcre3-dev` (PCRE1), so
  the php-fpm image of a PHP 8.2 project stopped at `apt-get install`. The package is not installed any more: PHP uses its
  own PCRE2, and the other PHP 8.x images do not install it either. Nothing to change in projects.

- **`make test-prepare` no longer stops on a table the registry does not classify.** A test copy from a server
  backup (`backup=`, Server OPS `--db=backup:`) or a dump (`dump=`) names such tables with schema-resolve's
  suggestion and loads them; a new module on the shop no longer blocks every test session until the registry is
  completed. With `TEST_ANONYMIZE=contacts|full` such a table is emptied where `empty` is suggested (cache, logs,
  leftovers) and otherwise anonymised as `faker`; before, the anonymiser left it untouched. The commit hook,
  `make db-import`, `schema-resolve` and data-set builds still stop on it: the registry is completed where the
  system is developed.

- **`PRODUCT_IMAGE_FALLBACK=on` also answers a missing image in a folder the media set leaves out.** Each
  `MEDIA_SET_EXCLUDE` entry ending in `/` (`*` within one name) gets the shop's original "no picture" image
  (`img/p/en.jpg`, or the language `PRODUCT_IMAGE_FALLBACK` picks) straight from Apache, else 404, instead of a
  PrestaShop 404 page per image (5 to 8 s each on LONAS). The rules match the URL in the vhost, so a folder missing
  from the copy is covered too. Rebuild the webserver image; projects with their own rule for this can drop it.

- Run PHP lint, PHPStan, Psalm, Semgrep and PHP CS Fixer with image defaults when a project omits some or all
  configuration files. TEST mounts project settings read-only, including PHPStan's alternate PrestaShop
  check. Rebuild the affected tool images to pick up the fix. Existing project overrides take precedence.

- `make test-prepare backup=FILE backup_kind=db` loads all tables of a full backup into the isolated
  test database. `db-short` and the default retain the registry filter. Both keep `TEST_ANONYMIZE`
  and after-import hooks. The capability is `test-backup-kind-v1`.

- Require matching recorded revisions before appending to a report. Older v3 framework pins retain exact
  `case=` selection through the resolver. A non-unique short ID needs its suite prefix.
- Advertise `session-report-v2` for revision-aware OPS reports and archetype overlays. Unified E2E shards now
  require framework support for completion tracking. Update the framework pin before running a sharded report.

- Include archetypes in session overlays. Preserve custom table prefixes and support MariaDB clients.
- Isolate results per attempt, check native output and the report verdict, and import full-scope static
  baselines. Rebuild the Psalm image to record its analysis exit for filtered findings.

- Forward the requested CPU limit, lock the project before staging and keep Python bytecode out of the
  pre-run cache inputs. Verify carrier and checkout state around prepared session runs. Pass developer filters as separate Playwright arguments, reject focused tests
  and report failed result imports. Tag filters require a framework with `tf tags select --json`.

- **Pre-run unit-gate cache (`gate-cache.cjs`, `run-e2e.sh`) ignores per-run sizing/run-id environment variables and logs what changed on a miss.** Changing `AUTOTEST_WORKERS`, `AUTOTEST_SHARD`, `PLAYWRIGHT_MEMORY`, `PLAYWRIGHT_CPUS` or run-id variables no longer invalidates the cache, and a cache miss after an earlier entry prints `[gate-cache] miss <new> (prev <old>: changed ...)` naming the exact input or variable that differed.

## 10.6.0

- **Opt-in `TEST_TMPFS` for `ENV=test` (`off` by default).** `cache` keeps PrestaShop's `var/cache` in a tmpfs volume
  shared by php-fpm and cron; `on` / `all` also keeps the test database's data and `/tmp` in memory. The caps
  (`TEST_TMPFS_CACHE_SIZE` 512m, `TEST_TMPFS_DB_SIZE` twice `DATABASE_MEMORY`, at least 1g) are added to the containers'
  memory limits. `local`, `stage` and `prod` always resolve it to `off`. A recreated or restarted database container
  starts empty: set it before `make test-prepare`.
- **Pre-run unit gates are cached per input (`run-e2e.sh`, `gate-cache.cjs`).** A clean pass is kept in
  `$DATA/.gate-cache/<sha256>` (mode, node, Playwright, the work copy, packages and environment); a later run with the
  same inputs prints `[gate-cache] hit <sha8>` and skips the gates (a test session's later runs: 20-45 s each). Failures
  and passes that left specs out are never kept; `AUTOTEST_GATE_CACHE=off` (`make e2e env=...`) or `TF_SKIP_GATE_CACHE=1`
  runs them.
- **Per-worker back-office employee pool (`AUTOTEST_BO_POOL`).** `010-e2e-session-accounts.sql`, `make autotest-prepare`
  and `session-env.cjs` prepare up to 8 active SuperAdmins (`employee<id>@example.test`, sharing `BO_PASSWORD`, the
  primary's language and landing tab, no Google Authenticator token; `BO_USER` first and unchanged) and expose
  `AUTOTEST_BO_POOL` when more than one exists; `run-e2e.sh` passes it to the framework. Both pools now leave an account
  that already has another `@example.test` address (a seeded test customer or employee) with its own address and
  password.
- **`ENV=test` defaults to full caching and high-throughput web/DB tuning for fast e2e runs.** `ENV=test` runs a frozen
  copy of the shop, so `CACHE_MODE=auto` now resolves to `on` there (`PHP_OPCACHE=on`,
  `PHP_OPCACHE_VALIDATE_TIMESTAMPS=off`, `PHP_APCU=on`, `PS_SMARTY_CACHE=on`, `PS_SMARTY_COMPILE=never`,
  `PS_ASSET_CACHE=on`, `opcache.enable_file_override=1`, `realpath_cache_size=16M`) while keeping `XDEBUG_MODE=off` and
  allowing an explicit `CACHE_MODE=off` in `env/test.env`. `ENV=test` sizes PHP-FPM at `96m` per child (10 pre-forked
  workers at `1536m`, 5 at `1g`, with `start/min/max_spare = max_children` when unoverridden so bursts pay zero fork
  latency). Apache disables `mod_deflate` and `proxy_fcgi:trace2` in `ENV=test` and drops `proxy-initial-not-pooled`;
  `nginx-proxy` enables `http2 on;` and `proxy_buffering on;` and turns off `gzip` in `ENV=test`; MySQL and MariaDB
  apply `ENV=test`-only `zz-test.cnf` (`innodb_doublewrite = OFF`, `innodb_flush_log_at_trx_commit = 0`,
  `tmp_table_size = 128M`, `max_heap_table_size = 128M`) without touching `local`, `stage`, or `prod`.
- **Per-worker e2e shopper pool (`AUTOTEST_SHOPPER_POOL`).** `010-e2e-session-accounts.sql`, `make autotest-prepare`,
  and `session-env.cjs` now prepare up to 8 active non-guest shoppers with an address (`customer<id>@example.test`,
  sharing `FO_PASSWORD`, with mandatory GDPR approvals) and expose `AUTOTEST_SHOPPER_POOL` when more than one exists.
- **`make test kind=psalm-taint` (and `make psalm`) detects OOM kills, 0-file runs, and empty/missing reports.** Psalm
  restarts PHP in a child process, so an out-of-memory SIGKILL (status 9 or 137) now prints an explicit OOM message with
  available container memory. Both the `taint` target and `kind=psalm-taint` now fail instead of reporting green when
  Psalm analyses 0 files (`No files analyzed`), writes no valid JSON list to `taint-report.json`, or exits non-zero with
  no reported issues under `module=`/`changed=`.
- **`make test kind=phpstan` default config bootstraps PrestaShop and keeps JSON stdout clean.** The default
  `phpstan.neon` now includes `bootstrapFiles` (`/var/www/html/config/defines.inc.php`, `/var/www/html/config/autoload.php`),
  and `php-phpstan/entrypoint.sh` writes its `[init] Generated phpstan.neon...` line to stderr so JSON output is never
  corrupted.
- **`make autotest-prepare` warm-up catches PHP/PrestaShop fatal errors in 2xx bodies.** Even when PHP emits an error
  after headers were sent (HTTP 200), `shop_error.py --check-body` detects PHP Fatal/Parse/Uncaught errors, Symfony
  exception pages, and `[PrestaShopException]`/`request.CRITICAL`, prints the redacted snippet and `var/logs` lines,
  and exits 4.
- **`setup_self_update.check_target` explicitly checks `VERSION` downgrades.** Moving to a commit whose `VERSION` is
  lower than the current `VERSION` is refused even on a descendant commit unless forced (`SETUP_ALLOW_DOWNGRADE=1` /
  `--allow-downgrade`).

## 10.5.0

- **`make test kind=phpstan` (and `make phpstan`) analyses the whole shop again, without false constant errors.**
  The `tmpfs` over the shop's `var/cache` took the mode of the shop's own directory (775, root), so a module that
  boots the kernel while it is analysed (autoupgrade, blockwishlist upgrades) could not create `var/cache/prod`, and
  PHPStan stopped with an internal error and an incomplete result. It is `mode=1777` now. The entrypoint also
  turns every constant the shop's `config/*.php` defines into a dynamic constant with a placeholder
  (`prestashop-constants.php`): a plain literal keeps its value, a run-time one (`_DB_PREFIX_`, `_MYSQL_ENGINE_`,
  the theme and URI ones) gets a string, int or bool. On Anodas that removed 3,336 `Constant ... not found` errors.
  Projects change nothing; a PHPStan baseline made before may now hold entries that no longer match.
- **The derived InnoDB buffer pool never outgrows the database container.** It was 0.6 x `DATABASE_MEMORY`, but MySQL
  rounds a pool UP to a multiple of chunk x instances and runs one of 1 GB or more as 8 instances: 2g gave 1228M, which
  became 2G in a 2 GiB container, and mysqld was killed during an import (`ERROR 2013` at about half the dump). It is now
  the largest size MySQL keeps as it is, at most 0.7 of the container: below 1 GB a multiple of 128M, from 1 GB a multiple
  of 1 GB (2g -> 1024M, 3g -> 2048M, 8g -> 5120M). An explicit `DATABASE_BUFFER_POOL` is used as given.
- **`make test kind=secrets` and `kind=duplicates`.** Two new check kinds of the shared test framework (its
  `docs/08-check-kinds.md`). `secrets` runs gitleaks (`GITLEAKS_VERSION=8.30.1`: the host binary, else the pinned
  image) over the whole Git history of the shop and the environment repository, always redacted, with the project's
  `config/gitleaks/gitleaks.toml` (else setup's), the admin theme, native modules and fixtures left out, and
  fingerprints with a reason as the baseline in the environment repository (`config/gitleaks/shop.gitleaksignore`,
  `app.gitleaksignore`; never a `.gitleaksignore` in the shop, whose tree goes to LIVE: one at a repository root
  fails); it needs a full clone and takes no `module=` or
  `changed=` (about 2-18 minutes: for nightly or manual runs). `duplicates` runs jscpd (`JSCPD_VERSION=5.4.3`) over the
  shop's own code (`config/jscpd/scope.txt`) against the base revision and fails only on a new clone; it needs
  `changed=<base>` and refuses a run without it. Both are refused in a test session (no Git history). Who runs them in
  CI (per PR, nightly) is not decided here.

- **pre-commit checks what a commit adds for secrets and JavaScript errors.** Every pre-commit setup writes (the
  environment repository's, and a shop repository's own) runs `docker/staged_checks.py`: gitleaks on the staged diff
  (stops on a secret, printed redacted) and, in the shop, oxlint on the staged JavaScript of `config/oxlint/scope.txt`
  (the shop's own places: never the PrestaShop core, its native modules and themes, vendor or built files), which stops
  only for an error on a line the commit adds or changes. Measured on Anodas and Think2: about 1-1.6 s a commit. Both
  are pinned host binaries in `.tools/` of the setup checkout, which `make setup` and `make git-hooks` fetch
  (`docker/hook_tools.py`, sha256-checked, with jscpd for `make test kind=duplicates`; `kind=secrets` and
  `kind=duplicates` look there first); a missing one is skipped with a warning.
  Defaults in `docker/config/gitleaks/` and `docker/config/oxlint/`, a project's own in `config/gitleaks/` and
  `config/oxlint/`. A pre-commit is now written even without a schema check; run `make git-hooks` in a working clone.

- **A large rerun is no longer refused by `make e2e`.** Server OPS's `rerun_not_run` passes a grep of every test a
  stopped run left (up to 60000 characters), but `make e2e` took a grep or grep_invert of at most 1000 and stopped
  ("grep: at most 1000 characters"), so a rerun of a large timed-out run ended `error` before Playwright. The limit is
  now 60000, still one argument far below Linux's 128 KiB.

## 10.4.0

- **ENV=test gives the shop 330 s behind nginx-proxy.** `WEBSERVICE_TIMEOUT` (nginx-proxy's connect/send/read timeout,
  90 s) cut a module's cron/queue URL that the server's cron calls directly: prgenericsync's update URL polls its queue
  for up to 285 s and got a 504 at 90 s in a test session. The setting moved from `docker/.env` into the resolved policy:
  empty means 90 s, ENV=test 330 s; a project value (1–3600, `env/common.env` or `env/<env>.env`) still wins. Apache's
  `Timeout`/`ProxyTimeout` of 300 s are unchanged, so 300 s is the real ceiling. The value is nginx-proxy's start
  argument: a running stack (a Server OPS session) gets it when it is created again.
- **`MEDIA_SET_EXCLUDE`: what `make media-set` leaves out of its paths.** An entry with a `/` is a code tree path
  (`img/cms/Blog/` a directory, `img/*.png` the files of one), one without a name at any depth (`*.mp4`); the same
  characters as `MEDIA_SET_PATHS`. So a shop whose `img/cms/` holds gigabytes of videos and blog pictures keeps the rest
  of it (new server content included) under `MEDIA_SET_MB` without listing files one by one. The rules come before the
  paths, the mirror drops what is now excluded, the set's `.json` lists them as `excluded`, and an over-the-cap set says
  to name fewer paths or exclude more. Empty (default): nothing changes.
- **A developer's `make autotest-e2e` is no longer refused as a stale run.** The run grant
  (`tests/playwright/.autotest-run/<run id>`) had to be at most 120 s old when the container read it, and on a loaded
  machine `tf resolve` alone took about 66 s, so runs were refused at 136–138 s. `make e2e` now writes the grant's time
  again right before `docker compose run`, so the 120 s count from the container's start. Only an existing, well-formed
  grant of that run (not a link) is refreshed; it is still written only by `autotest-e2e`, one-time, read-only in the
  container and removed at the end. The kit's unit gates get 120 s per test (Chromium starts past 30 s under load).
- **The hygiene gate's report no longer leaks into the nested runs of its unit tests.** The gate wrote its JSON through
  `PLAYWRIGHT_JSON_OUTPUT_FILE`, which the kit's own unit tests passed on to the Playwright runs they start, so their
  reports overwrote the gate's and every run stopped at the gate. The gate now writes with its own reporter
  (`docker/runtime/e2e/gate-report.cjs`, `TF_GATE_JSON`) and runs without that variable.
- **Rate-limit counters are cleared in ENV=test.** Playwright workers reach the shop from one address, so a module's
  per-IP counter left by an earlier run refused the next one. `make autotest-prepare` and every ENV=test `make e2e` of a
  PrestaShop project remove `var/cache/<env>/ratelimit/` inside php-fpm (that exact name only, no links followed) and say
  what they cleared; a failure is reported and the run goes on. STAGE/LIVE are never cleared; counters kept in the
  database are not touched (the cases keep within their budget, `shares: ratelimit:<…>`).
- **`make schema-resolve` and `make db-import` settle many unknown tables at once.** Besides `i`/`e`/`d`/`s` for one
  table: `n` includes a table without data (its suggested group, `empty skip`); capital `I`, `N`, `S` apply to this and
  every remaining table; a star (`i*`, `n*`, `e*`, `s*`, `d*`) applies to every remaining table of the same module (the
  name after the table prefix up to the first `_`, e.g. every `dhl_` table), `d*` after a typed `yes`; `l` lists the
  remaining tables with their suggestions and `?` the answers. The prompt shows `[3/312]`. An unknown answer is asked
  again instead of skipping the table silently.
- **php-cs, php-doctrine-migrations and Mailpit run as the host user.** They started as root and wrote into the
  project tree: `make phpcs cmd=fix` the shop's code and its cache, `make doctrine` the generated migrations and its
  cache, Mailpit its database in `data/mailpit/` (ENV=test: `.generated/test/data/mailpit/`, which a Server OPS session's
  destroy could then not remove). `tests/test_service_users.py` (was `test_qa_service_users.py`) now checks every
  compose service with a writable project mount and every `docker run` setup starts, not a list. A non-empty
  `data/mailpit/`, `data/php-cs/` or `data/doctrine-migrations/` an earlier root container left must be removed or
  given to the host user once (`sudo chown -R "$(id -u):$(id -g)" data/mailpit`); an empty one setup replaces itself.
- **`make e2e shard=i/N`**: Playwright's `--shard=i/N` (1 <= i <= N <= 64, validated before Docker), so a suite that
  does not fit one run's limit runs as N runs. `report=new` on the first shard and `report=add` on the others keep one
  unified report; `json=1` stays per run.
- **One spec that breaks the kit's hygiene rules no longer stops the whole run.** `run-e2e.sh` stopped every run
  ("refusing: the framework's hygiene or confinement does not hold") when the framework's hygiene gate found one bad
  spec (a `route.continue()`, a value import from `@playwright/test`, a bare `fetch`), even one the run had not
  selected. When the gate's failures name only spec files of the shared suites or the project's `specs/`, those files
  are left out of the work copy, the gate runs again and the rest runs; each is named in the output and added to the
  unified report as `excluded` with its rule. Anything else the gates refuse (kit files, the shop config, the
  confinement tests) still stops the run.
- **setup is never moved back by a deploy's self-update.** `setup_self_update` took the newest fitting release tag
  without asking whether it contained the commit checked out, so a checkout ahead of the tags could drop to an older
  one and lose a capability Server OPS relied on (a drift back to v10.3.0 lost `session-autotest-v1`). It now refuses a
  tag that does not contain the current commit or lacks a capability `make setup-capabilities` offers, naming both,
  unless `SETUP_ALLOW_DOWNGRADE=1`. `python3 docker/setup_self_update.py check <ref> [--allow-downgrade]` asks the same
  before any other update (exit 0 allowed, 1 refused, 2 not checkable).
- **A refused warm-up says why.** `make autotest-prepare`'s last step sent the shop's answer to `/dev/null`, so "warm-up
  of … answered '500'" named no cause and a session was built again blind. The body is now kept (a 0600 temporary
  file) and, before the refusal, the shop's exception message and the ERROR/CRITICAL lines its `var/logs` got during the
  warm-up are printed, trimmed and without passwords or credential-shaped values. Exit 4 as before.
- **PHPStan runs as the host user, like Psalm.** `php-phpstan` and `php-phpstan-ps` wrote their result cache and reports
  into the project's `data/phpstan/` as root, so the checkout's owner could not remove them: a Server OPS test session
  that had run `kind=phpstan` could not be destroyed (`rm: cannot remove ... Permission denied` every minute).
- **A Server OPS session's runs work again after its egress proxy started.** Server OPS joins the proxy to every
  internal network of the session's compose project, and in a session that is the edge network too (the overlay makes
  every network internal), so the stack check refused it ("container … is not part of compose project …"), the
  re-prepare refused as well ("not proven to have no way out") and removed the prepare's results. The check now allows
  the proxy (`setup.egress`, its own network, the project network) on further networks only when they are internal and
  of the same compose project; a developer's edge network (not internal) and another project's network are still
  refused, and the attestation still leaves the proxy out. A session's `make autotest-prepare` keeps the data set's
  password on the two accounts and writes a marker of `after-import/test` 010's shape: a run without its results (a later
  prepare stopped) read the database through `session-env.cjs` and stopped with "the FO test customer carries no tie
  marker". session-env's messages name setup's `010`/`020` SQL instead of the old `025`/`030`.

- **`session-autotest-v1`: a Server OPS test session runs what a developer's `make autotest-prepare` + `make autotest-e2e`
  + `make test kind=` run, without anything of the caller's on the host.** `make autotest-prepare` works in a session
  (`TEST_SESSION=on`): the session's specs, trusted framework and stack name (`make autotest-context`), `tf facts` on the
  session's shop code, no npm step, its results in the host-only `.generated/test/autotest/`; with `TEST_HOST_ROUTE=off`
  (a session, or a server's ENV=test) it warms the shop up inside the network (curl in php-fpm to nginx-proxy's attested
  address) instead of failing with "the shop is not serving". `make e2e` takes `projects="…"` (Playwright projects),
  `report=add|new` (the unified `tf report` in `data/playwright/report`; Playwright's HTML report moves to
  `html-report/` then) and `framework_content=<dir>` (the framework's `modules/`, `core/`, `theme/`, `mocks/` of another
  commit, data only, in a copy of the trusted framework whose runner, kit and `tf` stay trusted); after
  `make autotest-prepare` a session's run checks the containers it proved ("containers changed since make
  autotest-prepare"), resolves the shared suites with the trusted `tf resolve` and mounts the prepared accounts, facts and
  resolution read-only at `/e2e/prepared`. `make test kind=` works in a session: host-side checks read the session's code,
  phpstan/psalm/php-lint run in the confined ENV=test, leaks never gets the private deny list. Before the host reads or
  writes a directory a session's container wrote, its links and special files are removed. `make up`, `make test-prepare`
  and `make autotest-prepare` stop at once naming `make build ENV=<env>` when an image of the current fingerprint is
  missing. Without the new arguments and without `make autotest-prepare` a session's `make e2e` is today's. ENV=test's
  psalm and php-lint reports move to `.generated/test/qa/` and its QA tools read `config/<tool>/` only. Nothing to change
  in projects (doc/lt/08-kodo-kokybe.md).

- **`PRODUCT_IMAGE_FALLBACK` answers a missing image whose id folders do not exist either.** Such a request maps to the
  deepest folder that exists (`img/p/1/4` with the rest as path info), which the shop's own `img/.htaccess` denies
  (it serves image files only), so the shop answered 403 before the fallback rule ran: a shop copy without `img/p`
  showed no product image at all. The fallback now grants image paths under `img/p` as that `.htaccess` grants image
  files; anything else there stays denied.

## 10.3.0

- **`PRODUCT_IMAGE_FALLBACK` (PrestaShop profile; `auto` = `on` local/test, `off` stage/prod): a copy without the
  product images.** Apache answers a product image the copy lacks (`img/p`) with the shop's own "no picture" image of
  that type (`img/p/en-default-<type>.jpg`; an original with `img/p/en.jpg`) straight away, and a type without one with
  a plain 404, instead of PrestaShop's `.htaccess` handing every missing image to `index.php` (a page build and a 404
  each). An existing image, also one uploaded in the copy, is served as it is. So a media set can leave `img/p/` out
  (`MEDIA_SET_PATHS="img/p/*.jpg …"`, the "no picture" images only): a shop's product images do not fit a media set
  (hundreds of GB) and the test sessions without them were slow. Nothing to change in projects; a project keeps
  `img/p/` in its media set until it chooses otherwise (doc/lt/08-kodo-kokybe.md).

## 10.2.0

- **Static analysis covers everything except the PrestaShop core.** The defaults seeded into a project's `config/`
  now take every module, third-party and native `ps_*` ones too, plus `override/` (and themes where the tool reads
  them), leaving out only the core and `vendor/`, `node_modules/`, `_dev/`, `tests/`, `translations/`:
  `config/psalm/psalm.xml` (`projectFiles` `modules`), `config/php-lint/scope.txt` and `config/semgrep/scope.txt`
  (`modules`), and `config/phpstan/phpstan.neon` (paths `modules` and `override`, the core only scanned; it used to
  analyse the whole application, core included). Before, psalm, php-lint and semgrep defaulted to the shop's own
  `modules/pr*`, so security flaws in third-party modules went unreported. A project whose `config/` was seeded
  earlier keeps its files: widen them the same way (doc/lt/08-kodo-kokybe.md).
- **Psalm and PHPStan containers take `PSALM_MEMORY`/`PSALM_CPUS` (default `6g`, `2`) and `PHPSTAN_MEMORY`/
  `PHPSTAN_CPUS` (`4g`, `2`)** like every other service, instead of a fixed `4g`: Psalm's taint run over every module
  needs more. PHPStan's container gets a throwaway `var/cache` (tmpfs): analysing every module includes
  `autoupgrade`, which boots the kernel and stopped the read-only analysis with "Result is incomplete".

## 10.1.0

- **`make test kind=<kind>`: one entry point for every check kind of the shared test framework** (its spec, section 6;
  its `docs/08-check-kinds.md`): e2e, unit-ts, phpunit, phpstan, psalm-taint, deps-audit, exposed-files, leaks,
  smarty, php-compat, migrations, integrity (`docker/project_test_kinds.py`). The selection arguments `area=`,
  `module=`, `asana=`, `changed=`, `suite=`, `case=` mean the same for every kind that takes them; a kind refuses one
  it cannot honour. Every kind's result is added to the unified run report (`data/playwright/report` of ENV=test, the
  one make autotest-e2e writes; `report=add` adds to it, `report_dir=` writes elsewhere). The QA tool a kind needs
  (php-phpstan, php-psalm, php-lint) is enabled for that run when `SERVICES` leaves it out. The leak check's private
  cross-client list comes from the file `TF_LEAKS_DENY` names at run time; it is never committed.
- **PHPUnit without a run-time download.** setup's own PHPUnit (when neither a module nor the shop brings one) is pinned
  to a release and its SHA-256 per PHP line (`project_testing.PHPUNIT_PINS`) and fetched when its image is built
  (`docker/phpunit/Dockerfile`, `ADD --checksum`); a run copies it into the ENV=test copy and checks the hash again.
  The old download (phar.phpunit.de refused Python's user agent with 403) is gone. `make phpunit` writes one JUnit
  file per suite for `make test kind=phpunit`.
- Nothing to change in projects. To use the kinds a project updates `tests/test-framework` (phase 8 or later) and keeps
  its allow lists in `config/security/` (`exposed-allow.txt`, `leaks-allow.txt`, `audit-allow.txt`).

## 10.0.2

- **ENV=test's simulator has room for a whole run.** `MOCK_MEMORY` defaults to 512m in ENV=test (was 384m) and the
  WireMock JVM may use 60 % of it for its heap (`JAVA_OPTS=-XX:MaxRAMPercentage=60`; the JVM's default was a quarter).
  A long e2e run filled the request journal (10000 entries with their bodies) and ran the heap out: the admin calls
  slowed to seconds, then OutOfMemoryError; on a test server the container was killed and lost the run's stubs. A
  ENV=test's phpMyAdmin gets 128m (was 256m, it uses about 14 MB), so three workers still fit a 7.7 GiB Docker Desktop
  VM. A server sets its own `MOCK_MEMORY` / `MAILPIT_MEMORY` (and every `<SERVICE>_MEMORY` / `_CPUS`) in `env/test.env`.
  Nothing to change in projects; `make test-prepare` recreates the container.

## 10.0.1

- **`make media-set` reads `MEDIA_SET_PATHS` and `MEDIA_SET_MB` again.** Both were missing from setup's settings
  registry (`docker/project-settings.yaml`), so a project's own paths (e.g. `img/p/ img/c/`) and its cap were never
  read: a media set without a data set held only `DEPLOY_PROTECTED_PATHS`, without the product images, and the cap stayed
  1024 MB. Nothing to change in projects; make the media set again.

## 10.0.0

- **The shared suites run as the framework resolves them (`test-framework-v3`, replacing `test-framework-v2`).** Before
  the container of a developer's run (`make autotest-e2e`), setup runs the framework's `runner/tf resolve` on the host
  with the facts `make autotest-prepare` measured, writes `.generated/test/data/playwright/resolved.json` (0600) and
  hands it to the kit as `TF_RESOLVED` (`<work>/resolved.json`); the kit runs exactly the shared suites resolved `run`
  and reports every other shared case with its status. A failing `tf resolve` stops the run before Docker. A session
  and a stage/live run get no resolution; a `TF_RESOLVED` from the caller is never used. setup offers
  `test-framework-v3` only, so a framework whose contract asks for `test-framework-v2` is refused (exit 2).
  **Projects**: update `tests/test-framework` to a framework that needs `test-framework-v3`.
- **e2e only through the shared test framework (`test-framework-v1`); the old `tests/playwright/framework` is no longer
  run.** setup's e2e runner (a project without its own `config/playwright/`) runs the test-framework repository at
  `app/tests/test-framework` and nothing else: without its runner contract `runner/contract.json` (`tf-runner/1`)
  `make e2e` / `make autotest-prepare` / `make autotest-e2e` stop before Docker, and `run-e2e.sh` stops too ("this
  project has no tests/test-framework (git submodule update --init tests/test-framework); setup runs e2e only through
  the shared test framework"); `make autotest-check` fails with playwright in `SERVICES`. The framework is mounted
  read-only at `/e2e/framework` (`url=` runs too); the work copy holds `<work>/playwright` and `<work>/test-framework`
  side by side, and `run-e2e.sh` takes the config (the project's `tests/playwright/tf.config.ts`, else the kit's), the
  working directory, the unit gates of each mode, run-target and the unified reporter from the contract (another
  version or capability: exit 2). `SHOP_CONFIG_DIR` is `<work>/playwright` in every mode, STAGE/LIVE runs included; only
  `tests/playwright/shop.ts` is read (no `<shop>/<shop>.ts`). The packages the contract requires (`dotenv`, `mysql2`)
  still come from `tests/playwright/package-lock.json`. A developer's `make autotest-e2e` writes the unified run report
  in `data/playwright/report` instead of `results/{results.json,junit.xml,html}`: `tf report init` on the host before the
  run, the reporter's inbox and the end after it, then `close` (python3 on the host; a report failure never changes the
  run's exit code); a session keeps its caller's reporters and adds the unified one (its inbox in
  `/e2e/data/tf-report`). The project's `E2E_STAGE_HOSTS` now reaches the Playwright container in every mode (the
  framework's kit reads it too), not only in `url=` runs; `AUTOTEST_MAIL_CHECK_URL` and `AUTOTEST_MAIL_CHECK_KEY` pass to
  the framework when set (`env=` of `make e2e` accepts `{` `}` now). The developer-credential check covers
  `tests/playwright` and `tests/test-framework` (any `.env`, `fixtures/.auth`), and the PHPUnit copy of `tests/` leaves
  out `test-framework/` as it does `playwright/`. **Server OPS**: a test session must pass `E2E_FRAMEWORK_DIRECTORY`
  (the trusted commit's `app/tests/test-framework`), validated and mounted read-only like the other session
  directories. **Projects**, before updating: add the submodule (`git submodule add <test-framework repository>
  tests/test-framework`), remove `tests/playwright/framework`, add `tests/playwright/tf.config.ts` (the project's
  Playwright config on top of the kit's) and point the specs' imports at the framework through a `tsconfig.json` path
  `"@tf/*": ["../test-framework/*"]` in `tests/playwright/`; a project still on `tests/playwright/<shop>/<shop>.ts`
  moves it to `tests/playwright/shop.ts`.
- **The shared stub sets and module seeds come from the test framework, as `tests/project.json` names them.** setup
  keeps the mechanism only; `docker/mocks/` is gone. ENV=test's simulator loads two layers per service: the
  test-framework sets the project names in `tests/project.json` `"mocks"` (`app/tests/test-framework/mocks/<set>/`, a
  session's `E2E_FRAMEWORK_DIRECTORY`), then every set of the project's `MOCKS_DIRECTORY` (priority band, host union and
  `__files` rules as before, at most 50 sets); a name the framework does not have, a bad name or a manifest whose
  `"schema"` is not `1` stops the start. `make mock-status ENV=test` names the layers and the origin of each set
  (`shared`, `project`, `shared+project`). In ENV=test the after-import SQL runs the shared seeds of the modules in
  `tests/project.json` `"seeds"` (`modules/<module>/seed/*.sql`, in that order) after `integrations/` and before the
  project's `test/` scripts; the load log names each file's origin (`SQL (setup|test-framework <module>|project): …`).
  `make autotest-check` validates the manifest, adds each declared seed's `seed/sentinels.json` to the project's
  sentinels, simulates only the isolation SQL (setup's profile, `integrations/`, the shared seeds, the project's
  scripts numbered below `060`) and refuses a fixture seed (`060` and above) that writes a sentinel, `shop_url`,
  `module_shop` or a module's `active` state. **Projects**: add `tests/project.json` (`{"schema": 1, "mocks": [...],
  "seeds": [...]}`) naming every shared stub set and module seed they use (without it nothing shared is loaded), delete
  their copies of moved stubs and seeds, and drop from their own `test/` scripts what would undo a shared seed (it runs
  before them).
- **The test framework's kit reads the project's manifest and facts (`test-framework-v2`, replacing `test-framework-v1`).**
  Every run of setup's e2e runner (`make autotest-e2e`, a session's `make e2e`, `url=` runs) stages the project's
  `tests/project.json` - the same file, validated the same way, that chose ENV=test's stub sets and seeds; a session's
  comes from the trusted tree - in `.generated/e2e/manifest/` and mounts it read-only at `/e2e/manifest`; `run-e2e.sh`
  copies it to `<work>/project.json`, next to `<work>/playwright`, where the kit reads it
  (`<SHOP_CONFIG_DIR>/../project.json`: the declared seeds' isolation sentinels, `effectiveVersions`). No manifest: the
  directory stays empty and the kit takes nothing shared; an invalid manifest or a link stops the run before Docker, and
  a run without the mount stops in the container. `make autotest-prepare` runs the framework's `tf facts` before its
  database writes, read-only (the SELECT-only `autotest_gate` account in the database container, `PHP_VERSION` in
  php-fpm, through the verified Docker endpoint); its output stays in `.generated/test/facts.json` (`tf resolve` reads
  it there), and a developer's run hands a copy to the kit as `TF_FACTS`, from which the selector and page registries
  choose version variants. A failing `tf facts` stops `make autotest-prepare`. A session and a stage/live run get no
  facts (a key or page with variants then stops with "no facts"); a `TF_FACTS` from the caller is never used. setup
  offers `test-framework-v2` only, so a framework whose contract asks for `test-framework-v1` is refused (exit 2).
  **Projects**: update `tests/test-framework` to a framework that needs `test-framework-v2` (it has `runner/tf facts`),
  then run `make autotest-prepare` again.
- **The test framework's core seed runs like a module seed.** `tests/project.json` `"seeds"` may name `core`: the
  framework's `core/seed/*.sql` (PrestaShop core settings every project's ENV=test needs, e.g.
  `PS_SMARTY_FORCE_COMPILE` = `0`) runs with the module seeds' mechanism, first among the shared seeds (after
  `integrations/`, before the modules' seeds and the project's `test/` scripts); the load log names it
  (`SQL (test-framework core): …`), `make autotest-check` simulates it and adds its `seed/sentinels.json` when it has
  one. Every other name is still a module (`modules/<module>/seed/`).
- **A re-run goes into the existing run report: `make autotest-e2e report=add`.** The run (for example the failed
  cases again, `args='--grep "CHK-1\b"'`) is added to the unified run report in `data/playwright/report` instead of
  starting a new one: no `tf report init`, `tf report add --kind e2e --begin` before the container run (the kind's next
  pass), then the inbox, the end and `close` as before. The framework keeps each re-run case's id and its earlier result
  in the case's history, so the report holds the full run and its re-runs. It stops before Docker without a report to
  add to, outside a developer's run of setup's runner, with `url=`, and with a framework whose runner contract has no
  `report.rerun` (it would overwrite the earlier results). Without `report=add` nothing changes.
- **e2e workers are setup's, and the Playwright container is sized for them.** Every e2e run gets `--workers` from the
  run's `AUTOTEST_WORKERS` (`make autotest-e2e workers=N`, `make e2e run_env="AUTOTEST_WORKERS=N"`), else the project's
  `AUTOTEST_WORKERS_DEFAULT`, else the environment's default: ENV=test 3 (measured 2026-12-06 on 82 e2e cases in a
  7.7 GiB Docker Desktop VM), otherwise 1. A developer's run no longer takes the framework's own default (4), and the
  specs' own `--workers` / `-j` in `args=` is refused: use `workers=N`. `PLAYWRIGHT_MEMORY` / `PLAYWRIGHT_CPUS` default
  to 1152 MB + 448 MB per worker and one CPU per worker plus one (3 workers: 2496m, 4 CPUs; 1 worker: 1600m, 2 CPUs,
  instead of 2g / 2 for any number; measured: at most 1326 MiB with one worker, 2131 MiB with three); explicit values still win, and the engine memory warning adds up the sized
  limit. **Projects**: a run that passed `args='--workers=N'` passes `workers=N` now.
- **ENV=test runs its own after-import scripts after `integrations/`.** `database/after-import/test/` follows the
  integrations' clean-up, so a test script can point an integration that `integrations/` switched off at the simulator.
- **Mailpit's API for tests (`AUTOTEST_MAIL_API`).** `make autotest-prepare` and a session's `session-env.cjs` give the
  Playwright container `mailpit:8025` with Mailpit's attested private address, so a test can read the e-mails the shop
  sent.
- **ENV=test runs only the project tests that may run there.** A project test that declares environments (`@env:…`) but
  not `@env:test` is left out of an ENV=test run; framework tests declare none and run.
- **A refresh of the ENV=test copy keeps its own `.htaccess`** (written for the ENV=test domains); the working tree's one
  locked the test shop out (403).
- **`make build ENV=test` builds again.** The ENV=test isolation check refused the PHP base image's build stage
  ("Test service php-fpm-base: container_name must use the test project prefix"): `php-fpm-base` (profile
  `build_only`, built, never started) keeps its name shared across projects. An image build stage is now exempt from the
  container-name rule; every service that runs keeps it.
- **OPcache is sized once for every PHP version (`PHP_OPCACHE_MEMORY`, default 512m).** Each PHP image's `php.ini` had its
  own size (5.6–7.4 and 8.2: 256 MB, 20000 files; 8.0, 8.1, 8.3–8.5: 128 MB, 30000 files; all 16 MB of interned
  strings), and a large PrestaShop 9 shop (47k PHP files) filled 128 MB and its 16 MB string buffer: 85.7 % hits, the
  rest compiled on every request. The size now comes only from `runtime/php-policy/90-cache.ini`:
  `opcache.memory_consumption` = `PHP_OPCACHE_MEMORY` (whole MB, `64m` to `4g`; empty: `512m`, at most half of
  `PHP_MEMORY`), `opcache.interned_strings_buffer` = an eighth of it (64 MB), `opcache.max_accelerated_files` =
  `100000` (130987 slots), `opcache.max_wasted_percentage` = `10`; the per-version `php.ini` files set none of them,
  verified on PHP 5.6 to 8.5. With OPcache on, its memory is reserved from `PHP_MEMORY` when the FPM children are
  derived: `(PHP_MEMORY − max(128 MB, PHP_OPCACHE_MEMORY)) // PHP_FPM_PROCESS_MEMORY` (at least 2), so
  `PHP_MEMORY=1g` gives 4 children with OPcache and 7 without, `4g` with OPcache 28 (was 31). `PHP_OPCACHE_MEMORY`
  must be smaller than `PHP_MEMORY` when OPcache is on. `make restart` applies it, even before the images are rebuilt.
  The live probe reports `opcache.memory_consumption` against `PHP_OPCACHE_MEMORY`. The metrics Overview's PHP
  workers card warns when OPcache is full (under 5 % free or an `oom` restart: raise `PHP_OPCACHE_MEMORY`), has no room
  for more scripts, or hits under 90 % after a million loads. **Projects**: nothing to change; a
  server with OPcache on gets fewer FPM children for the same `PHP_MEMORY` (raise `PHP_MEMORY` or set
  `PHP_FPM_MAX_CHILDREN` to keep the count). Setup's PHP 5.6 image has no OPcache (as before), so there it changes nothing.
- **ENV=test runs without Xdebug and with room for parallel e2e workers.** An empty `XDEBUG_MODE` is `off` on ENV=test
  now (local keeps `debug`): its e2e and PHPUnit runs need no debugger (coverage will come from PCOV, opt-in). To
  debug a failing case set `XDEBUG_MODE=debug` in `env/test.env`, then `make restart ENV=test` and
  `make autotest-prepare`; no image is rebuilt. ENV=test's `PHP_MEMORY` default is `1536m` (was `1g`): with OPcache's
  512 MB the FPM pool keeps 8 children (was 4), 11 without OPcache, for 3-4 Playwright workers and their AJAX.
  Measured on a PrestaShop 9 shop (82 e2e cases, `PHP_OPCACHE=on`): OPcache held at most 244 MB of its 512 MB (interned
  strings 42 of 64 MB) with 99.8 % hits, an FPM child kept 19-33 MB of its own. **Projects**: nothing to change; an
  explicit `PHP_MEMORY` or `XDEBUG_MODE` in `env/test.env` still wins.
- **A warning when the containers may not fit the Docker engine's memory.** Each limit holds one container, but Docker
  Desktop runs them all in one VM: when their real use passed its memory (3.66 GiB against 6.3 GiB of ENV=test limits
  with Playwright), the VM's kernel killed mysqld (1228M buffer pool) and Chrome during e2e runs, with
  `OOMKilled=false` and nothing in the host's kernel log, and cases failed at random (`ECONNREFUSED …:3306`, `Page
  crashed`). On local/test `make up`, `make test-prepare` and `make e2e` (with Playwright) now add up the limits of the
  containers that start and compare them with `docker info` MemTotal less 512 MB; above it they print the sizes, how
  much the engine needs and which limits to lower (`DATABASE_MEMORY`, `PLAYWRIGHT_MEMORY`, `PHP_MEMORY`). The documents
  show how to read the VM's own kernel log (`docker run --rm --privileged alpine dmesg`).

## 9.1.0

- **PHP syntax and compatibility (`php-lint`, `make php-lint [php=x.y]`, `make php-lint-baseline`).** `php -l` with
  the PHP the code must run on (the project's `PHP_VERSION`, or `php=8.4` before a PHP upgrade) and PHPCompatibility
  10 (PHP_CodeSniffer 4, pinned by version and sha256) with the same `testVersion`: syntax errors, compile-time
  deprecations, and PHP features removed (error) or deprecated (warning) in that version. Scope in
  `config/php-lint/scope.txt` (default `override/`, `modules/pr*`, `themes/*` without `vendor/`, `node_modules/`,
  `_dev/`, `tests/`), accepted findings per PHP version with reasons in `config/php-lint/baseline.json`; reports in
  `.generated/php-lint/`; a new error or a missing reason fails (`doc/lt/08-kodo-kokybe.md`, D1).
- **PHPStan against another PrestaShop release (`make phpstan ps=<version>`).** The project's own `phpstan.neon`
  with that release as the core: a PHPStan image per release holds it in `/var/www/html` (`prestashop/prestashop:
  <version>` for 1.7+, the release zip for 1.6) and the shop's `modules/`, `override/` and `themes/` are mounted over
  it read-only, so calls into core classes and methods the release removed or changed are found before an upgrade.
  Reports in `data/phpstan/prestashop-<version>/`; baseline entries the release no longer matches do not fail the
  run. `make phpstan` is unchanged (`doc/lt/08-kodo-kokybe.md`, D).
- **Psalm taint analysis (`php-psalm`, `make psalm`, `make psalm-baseline`).** A new QA tool beside PHPStan: Psalm 6
  follows request input (`Tools::getValue`, `$_GET`, ...) to SQL (`Db::execute`/`executeS`/`getRow`/`getValue`/
  `query`/`insert`/`update`/`delete`, `DbQuery::where`/`orderBy`/...), HTML output (XSS), headers and redirects
  (`Tools::redirect`), files/SSRF and shell, with `pSQL`/`bqSQL`, `(int)` casts and `Validate::isUnsignedId` as
  escapers. Enable it with `SERVICES=… php-psalm` and a `config/psalm/` directory in the environment repository: the
  first run writes the default `psalm.xml` (`override/` and `modules/pr*`, the core only read) and an empty
  `baseline.xml`; reports go to `.generated/psalm/taint-report.{json,txt}`. Every accepted issue in the baseline
  needs a `<!-- reason: … -->`; `make psalm-baseline` keeps the reasons it had and marks new entries `TODO`, and
  `make psalm` fails on a new flow or a missing reason. Smarty templates, second-order input and core methods without a
  stub are outside the model (`doc/lt/08-kodo-kokybe.md`, D2). Nothing changes for a project that does not enable it.
- **Semgrep PrestaShop rules (`semgrep`, `make semgrep`, `make semgrep-baseline`).** The official Semgrep image,
  offline, with setup's rules: SQL from request data or concatenated without `pSQL`/`(int)` (also `ORDER BY`/`LIMIT`/
  `IN` where `pSQL` protects nothing), open redirects, `unserialize`, file paths and SSRF from request data, token
  comparisons without `hash_equals`, request-chosen `process*` methods (CSRF over GET), and Smarty `nofilter`,
  unescaped back-office output and HTML escaping inside JavaScript. Scope in `config/semgrep/scope.txt` (default
  `override/`, `modules/pr*`, theme templates; `vendor/` and the like left out before the walk), project rules in
  `config/semgrep/*.yml`, accepted findings with reasons in `config/semgrep/baseline.yml`; reports in
  `.generated/semgrep/` (`doc/lt/08-kodo-kokybe.md`, D3).
- **sqlmap against ENV=test only (`sqlmap`, `make security-sqlmap [targets=FILE] [dry=1]`).** Requests listed in
  `config/security/sqlmap-targets.txt` (paths, parameters, POST bodies) go to the isolated ENV=test shop's own
  `DOMAIN` on its network; ENV=stage/prod/extra and any other host are refused before anything runs, options are fixed
  (level 2, risk 1, BEUST, 3 s time-based, rate-limited, no OS/file/dump/crawl), and a finding exits non-zero; report in
  `.generated/test/data/sqlmap/` (`doc/lt/08-kodo-kokybe.md`, D4).

## 9.0.0

- **Only the current project layout.** The old shared limit names (`PHP_CONTAINER_MEMORY`, `DB_CONTAINER_MEMORY`,
  `WEB_CONTAINER_MEMORY`, `CONTAINER_CPUS`) are no longer read: a project that still sets them uses
  `<SERVICE>_MEMORY` / `<SERVICE>_CPUS` instead (stage/prod refuse to start without the four core ones). The checks
  for a root-level `.env` / `compose.yaml` and for a `compose/base.yaml` that includes setup's core services are gone,
  with the old-version migration notes in the guide and in this file.
- **English outside the Lithuanian guide; MIT licence.** `README.md` and the LIVE probe's README are in English;
  `doc/lt/` stays the Lithuanian guide. The repository is MIT-licensed (`LICENSE`).

## 8.0.0

- **`make e2e url=` reads its stage hosts from `E2E_STAGE_HOSTS`.** The runner treated one hosting provider's host
  pattern as a stage target besides `stage.*`; that pattern is gone. A project whose stage address is not `stage.*`
  sets `E2E_STAGE_HOSTS` (space-separated shell patterns, e.g. `*.hosting.example`) in `env/common.env`; otherwise the
  run takes it for LIVE (`@live`/`@deploy` tests, read-only). Examples, comments and tests name no real projects, shops,
  hosts or module vendors any more.
- **A media set without a data set (`media-set-v2`).** `make media-set ENV=stage set=stage` works for a project with
  no `database/data/<set>/` (or `DATABASE_AS_CODE=off`), e.g. one whose test database is always the newest server
  backup: the set then holds the paths alone, `MEDIA_SET_PATHS` (e.g. `"img/p/ img/c/ img/m/ img/su/ img/st/ img/cms/
  img/l/ img/os/"`) and `DEPLOY_PROTECTED_PATHS`, with the same exclusions (no PHP, code, configuration, links), the
  same `MEDIA_SET_MB` cap and the same archive and `.json` (new `data_set`: true or false; `paths` lists every named
  path). A files target (`DEPLOY_MODE=files`) is read over `DEPLOY_SSH` from its code root, as `files-backup`. With a
  data set nothing changes; with neither a data set nor a path it is refused, naming both. `make test-prepare
  backup=FILE media=FILE.tar.gz` extracts it into ENV=test's copy, as with `set=`. Server OPS builds a backup
  session's `stage`/`prod` media set this way when setup offers `media-set-v2`.

## 7.0.2

- **nginx-proxy starts with long host names.** A test session's `<PROJECT_NAME>-<12 hex>.test.local` and its tools'
  subdomains (or a long `PROJECT_NAME`, a project's own server names) overflowed nginx's default
  `server_names_hash_bucket_size` on some hosts: "could not build server_names_hash", and the proxy restarted forever
  (the shop's host then does not resolve in the stack). Every ENV's proxy now sets `server_names_hash_bucket_size 128`
  and `server_names_hash_max_size 1024`.

## 7.0.1

- **A session run names why the shop is unreachable.** setup's e2e runner in a Server OPS session read the session's
  environment (session-env) and, on any failure, said "the session's test database is not as 025/030 leave it" - also
  when the database was fine and only the shop's host did not resolve (`getaddrinfo EAI_AGAIN <DOMAIN>`: nginx-proxy,
  whose network alias it is, not on the network at that moment). session-env now retries that lookup for up to 30 s
  (`AUTOTEST_SESSION_DNS_WAIT`), then says the host, the DNS error and nginx-proxy; run-e2e points at session-env's own
  line instead of blaming the database.

## 7.0.0

**A files target's DEPLOY_PATH is the shop's code root.** For `DEPLOY_MODE=files` setup now uses `DEPLOY_PATH` itself for
the code (deploy rsync, removals against the manifests, protected files, the scripts over SSH, `files-backup`,
`media-set`, translations, `module-pull`) instead of `DEPLOY_PATH/app/<env>/public`, and creates nothing else there; Docker
targets are unchanged. **An already-deployed files target must be re-pointed before its next deploy**, or the code would
land in its parent: set its `DEPLOY_PATH` to the old code directory (setup-server: `bin/add-project --target
ENV=files:ssh://USER@HOST/<old DEPLOY_PATH>/app/<env>/public`); no file moves, the history and manifests stay valid. An
unsafe `DEPLOY_PATH` is refused (relative or with `..`, `/`, system and shared directories such as `/home`, `/var/www`,
`/srv`, a home directory itself, and for `files:local` the build root, a directory holding it or the environment
repository). A first deploy to a non-empty code root lists the existing files it replaces (content differs) and the ones
it adds; it still deletes nothing (no `--delete`; removals only against an earlier release's manifest).
`DEPLOY_PROTECTED_PATHS` must cover everything the target has outside Git that a deploy must not overwrite.

## 6.0.0

**Projects must change before taking this version:** a deploy no longer clears the application cache, reloads
php-fpm (OPcache), upgrades PrestaShop modules or raises CSS/JS versions. Add your own scripts first, or new code may not
be served (an old Symfony container, OPcache with `validate_timestamps=0` on prod): at least
`config/deploy/after-deploy/common/010-cache.sh` (the cache) and `020-opcache.sh` (`kill -USR2 1` in php-fpm, guarded by
`/proc/1/comm` being `php-fpm*` so a files target never signals the host's PID 1). Module upgrades are not a deploy
step any more: run them when a module is updated. `doc/lt/09-aplinkos.md` (Deploy scriptai) has an example of each. A project with `config/deploy/scripts/` must move those scripts into a phase directory (refused
otherwise). `DEPLOY_CACHE_CLEAR_PATHS`, `DEPLOY_MEDIA_PATHS` and `DEPLOY_PHP_RELOAD` are gone.
A project that copied the framework autotest runner (BETA's files) deletes its copies: `bin/autotest-prepare`,
`bin/autotest-e2e`, `bin/autotest-lib.sh`, `config/playwright/{run-e2e.sh,e2e-lib.sh,e2e-probe.cjs,session-env.cjs}`,
`compose/test.yaml` when it only isolates the stack, the tests of those scripts in `tests/autotest/` and
`PLAYWRIGHT_COMMAND`; it sets `E2E_SHOP` when the framework's shop key is not `PROJECT_NAME`. A `config/playwright/`
that keeps any file still replaces setup's runner as a whole.
Projects also delete `tests/autotest/` (its checks are `make autotest-check`) and the generic ENV=test SQL they copied
(`database/after-import/test/025-e2e-session-accounts.sql`, `030-e2e-session.sql`): setup runs it now from the
PrestaShop profile's `after-import/test/`.

- **New projects default to PrestaShop 9.2.1.** `create-project` offers the newest PrestaShop release (9.2.1 of
  2026-11-09; was 9.0.2), so a new project gets PHP 8.5 by the 9.2 line. Existing projects keep their `PS_VERSION`.
- **ENV=test from a server backup (`test-from-backup-v1`).** `make test-prepare backup=FILE.sql.gz` loads a server DB
  backup into ENV=test like `dump=`, the registry's skip tables' data left out, and records what was loaded
  (`.generated/test/database-source.json`: file, its time, when, anonymisation) - no data set needs to live in Git.
  `TEST_ANONYMIZE` (env/common.env) decides: `off` (default: as the server has it; isolation, the outside-service mock
  and Mailpit keep it from reaching anyone, the project's after-import/integrations SQL clears keys), `contacts`
  (e-mails, phones, passwords, and the registry's empty tables emptied) or `full` (the data set's faker rules). The two
  e2e test accounts get `@example.test` addresses whatever the setting: `make autotest-prepare` writes them in its
  transaction (no longer refuses a real address), and the profile's `after-import/test` session SQL does the same with
  the dev password. The faker's `ip_address` now stays an IP (it matched the `*_address` rule), and in-place rewrites
  are clipped to their column's length.
- **`make autotest-check`.** Offline (no Docker, database or network) proof of what a project owns for setup's e2e
  runner: its settings (`shop.ts` exports `E2E_SHOP`, `boPath` = `PS_ADMIN_DIR/`, no runner copies, no
  `PLAYWRIGHT_COMMAND`, no committed `AUTOTEST_*` run values), `config/autotest/egress-allow.txt`, the module review
  against the data set, and the after-import SQL by its result on SQLite tables pre-filled from the sentinels.
  `make test-prepare` runs it first and stops on a problem. A project with its own `config/playwright/` runner or
  without `tests/playwright/shop.ts` is left alone. `boPath` is compared with `PS_ADMIN_DIR` wherever `shop.ts` writes it (also inline).
- **ENV=test session SQL from setup.** The PrestaShop profile's `after-import/test/` runs in ENV=test only: the shop
  open, geolocation off, the FO test customer's tie marker and mandatory `gdpr` approvals, the BO test employee's
  `gauthenticator` token cleared (each guarded by the table or column existing), the read-only `autotest_gate` user.

- **The simulator's image is built with ENV=local's images.** `make build` / `make setup` (ENV=local, whose images
  ENV=test reuses) now also build the `mock` image, in the `build_only` profile there so ENV=local never starts it;
  before, nothing built it and `make test-prepare` failed at `up --no-build` (`No such image: mock-local-…`). Starting
  ENV=local or ENV=test now stops first when an image built by setup is missing on this machine and says `make build`.
- **The outside-service simulator in ENV=test (`mock-v1`).** Code that talks to the outside (a payment gateway, a
  courier's label or tracking API) can now be tested unchanged, by PHP, cron, after-load and tests alike. Every
  ENV=test now runs the `mock` service (`MOCKS=off` leaves it out) with every stub set (`<service>/hosts.txt`,
  `mappings/*.json`, `__files/`) of setup's `docker/mocks/` (shared; first: `everypay`, paymentmodule's sandbox flows) and
  of the project's `MOCKS_DIRECTORY` (default `tests/mocks`; the same name in both is merged, the project's hosts added,
  its stubs always winning — setup's get +1000 priority — and its bodies replacing same-named ones); the sets are checked (hostnames only, no proxying, no webhooks,
  bounded) and served by the new `mock` service
  (WireMock 3.13.2, pinned by digest) in the internal test network, every host a network alias: HTTPS 443, HTTP and
  the admin API on 8080. Every `make test-prepare` makes a throwaway CA (its key deleted after signing) that only
  ENV=test's PHP trusts (php-fpm, cron); Playwright gets `AUTOTEST_MOCK_ADMIN` (`mock:8080`), `AUTOTEST_MOCK_CA`,
  `AUTOTEST_MOCK_HOSTS`, `AUTOTEST_MOCK_SERVICES` (the sets loaded) and `AUTOTEST_MOCK_ADDRESSES` (the mock container's attested address: `make autotest-prepare`'s
  stack check, or a session's `session-env.cjs` proving every mocked host resolves to it), the contract of the
  framework's `mocks/README.md`. With the simulator the project network is internal even without setup's e2e runner. After
  `make e2e` the unmatched requests go to `.generated/test/results/mock-unmatched.json` with a one-line summary.
  `make mock-status ENV=test`, `make mock-reset ENV=test`; `MOCK_MEMORY` / `MOCK_CPUS` (384m / 0.5).
- **One shop per env repo in the e2e runner; the project's own specs.** `tests/playwright/shop.ts` is the shop overlay
  (was `tests/playwright/<shop>/<shop>.ts`, still read when `shop.ts` is absent; `E2E_SHOP` stays the framework's
  `data/shops` key) and `tests/playwright/specs/**/*.spec.ts` the project's own specs (importing the framework's
  fixtures from `../framework`): they run in ENV=test together with the framework's suite, from the same read-only work
  copy and with the same selection — `run-e2e.sh` sets the framework's `PROJECT_TEST_DIR` (its `project` Playwright
  project; it then skips its own `tests/shops/<shop>/` copies) and points the framework's `SHOP_CONFIG_DIR` at the
  work copy of `tests/playwright/` (the framework reads `shop.ts` there; the older layout keeps `<shop>/`). Without project specs nothing changes; STAGE/LIVE
  runs (`url=`) do not take them.
- **The framework e2e runner in setup (`autotest-v1`).** What every project with the shared Playwright framework
  copied now comes with setup: `make autotest-prepare` (after `make test-prepare`: the ENV=test stack proven to have no
  way out, fresh BO/FO accounts and a tie marker in the test database only, the runner's npm packages) and
  `make autotest-e2e [args=…]` (the run, the stack checked right before and after: RUN INVALID when it changed), both
  from `docker/autotest/`; `make autotest-egress-probe` proves a running stack read-only. `docker/runtime/e2e/` is
  mounted as `/e2e/config` when the project has no `config/playwright/` with files of its own (a test session: when
  the session's configuration directory is empty), and `PLAYWRIGHT_COMMAND` then defaults to
  `sh /e2e/config/run-e2e.sh --server-ops-session`. In ENV=test with `playwright` in `SERVICES`,
  `docker/docker/playwright/autotest.yml` makes the project network internal (nginx-proxy alone also joins an edge
  network) and passes `E2E_SHOP` (default `PROJECT_NAME`; a-z, 0-9, `_`), `AUTOTEST_SESSION` (from `TEST_SESSION`),
  Server OPS' `AUTOTEST_WORKERS` / `AUTOTEST_EGRESS_*` and `AUTOTEST_BO_PATH` (`PS_ADMIN_DIR`); a project's
  `compose/test.yaml` still merges on top. `make e2e url=` passes `E2E_SHOP` too. The offline tests of the scripts
  (fakes for docker, curl, make, node, playwright) are `tests/autotest/test-scripts.sh`, run by `tests/test_autotest.py`.

- **The build step in ENV=local and ENV=test (`app-build-v1`).** A project's `config/deploy/build.sh` (front-end
  assets: `npm ci && npm run build` in `_dev` folders, with `SETUP_BUILD_CACHE`) ran only in a deploy's release copy, so
  a shop could not stop tracking its build output: ENV=local and ENV=test would have had no CSS/JS. Now the same script
  runs, in the same container contract as the release build (the environment's PHP image, this machine's account,
  `HOME=/tmp`, `SETUP_BUILD_CACHE`, npm's cache in it), at the end of `make setup` / `make app-prepare` on `app/public`
  (with the deploy's cache `.generated/build-cache/`) and in `make test-prepare` on ENV=test's copy before it starts
  (with its own `.generated/test/build-cache/`, which gets copies of the deploy cache's archives, never the other way).
  Unchanged sources unpack from the cache as in a deploy. `make app-build [ENV=test]` runs it alone. `APP_BUILD=off`
  (new setting, default `auto`) keeps setup, app-prepare and test-prepare from running it; `make app-build` always
  does. ENV=local names the tracked files of the shop repository a build changed. In a test session
  (`TEST_SESSION=on`) the caller's code never runs with a network: setup first runs `npm ci --ignore-scripts` on copies
  of the `package.json` and `package-lock.json` of the folders `build.sh` names (no `.npmrc`; a lock file with any
  package not from `https://registry.npmjs.org/` is refused), then `build.sh` in a container with `--network none`, the
  session's confinement and npm offline on that cache, read-only. A session's ENV=local builds nothing. Nothing changes
  for a project without `config/deploy/build.sh`.
- **The deployed code is the project's (`deploy-scripts-v2`).** A project's deploy steps live in
  `config/deploy/<phase>/common/*.sh`, then `config/deploy/<phase>/<ENV>/*.sh`, each group in file name order
  (`NNN-name.sh`), like the after-import SQL: `build/` (the release build, and ENV=local/test, which may have `local/`
  and `test/` groups), `after-rsync/` (php-fpm on the target, before setup's migrations) and `after-deploy/` (last,
  after the migrations, translation migrations and the schema report; also on a rollback). Setup keeps what every
  project shares: images (`IMAGES`), cron (`CRON`), the database backup (`BACKUP`), the copy, setup and translation
  migrations; the application cache, the php-fpm reload and CSS/JS versions are the project's scripts, and module
  upgrades are no deploy step.
  Every script runs with `sh -e` from the code root (a files target: on the server itself); a failing one stops the
  deploy and names itself in the history; a wrong group or file name is refused before anything changes. Build scripts
  get `DEPLOY_ENV` and `DEPLOY_COMMIT`; after the copy the scripts also get `DEPLOY_PREVIOUS_COMMIT`,
  `DEPLOY_PREVIOUS_FAILED`, `DEPLOY_ROLLBACK`, `DEPLOY_PS_VERSION` / `DEPLOY_PREVIOUS_PS_VERSION` (PrestaShop; the
  history records `ps_version`), `DEPLOY_CHANGED_FILES` (a file listing the code paths changed since the previous
  deploy, set only when Git can tell), and the after-deploy scripts `DEPLOY_MIGRATIONS` / `DEPLOY_TRANSLATIONS`. The
  single `build.sh`, `after-rsync.sh` and `after-rsync-files.sh` keep working as before (first in their phase, with a
  note to move them).
- **Project pipeline variables.** Every variable a project's own `bitbucket-pipelines.yml` declares in a `variables:`
  list (GitHub: `workflow_dispatch` inputs) besides setup's own (`REF`, `IMAGES`, `CRON`, `BACKUP`, `ROLLBACK`,
  `HEALTH`) goes, when set, to `make deploy vars=…` and unchanged to its after-rsync and after-deploy scripts, e.g.
  `MEDIA_VERSION=yes` for a CSS/JS script; `make deploy ENV=stage ref=v1 vars="MEDIA_VERSION=yes"` by hand. Names
  `[A-Z][A-Z0-9_]*` (not `DEPLOY_`, `SETUP_`, `BITBUCKET_`, `GITHUB_`), one-line values up to 1024 characters; the
  history records them. Deployment variables are never passed on. `CACHE`, `MEDIA_VERSION` and `SCRIPTS` a project does
  not declare are ignored with a note (Server OPS still sends `CACHE=yes`).
- **Rollback pipelines (`rollback-pipeline-v1`).** `make pipeline-rollback` (templates: `rollback-stage`,
  `rollback-production`; GitHub: `operation: rollback`) returns to a completed deploy: `REF` names its code (empty: the
  deploy before the last). Before its checkout it backs the database up (`make db-backup`) and undoes the setup
  script and setup migrations the later deploys applied (`make script-rollback` / `db-rollback deployed=COMMIT`, new: every rollback part is checked before
  anything changes), then `make deploy rollback=1 to=COMMIT` (new `to=`: a named completed deploy, its release built
  again when pruned); its after-deploy scripts get `DEPLOY_ROLLBACK=1` and the undone names in `DEPLOY_MIGRATIONS`.
  Translation migrations are not undone.
- **One-time scripts (`script-migrations-v1`).** `scripts/migrations/<YYYYMMDDHHMMSS>-<name>.sh` of the environment
  repository run once per environment, like the SQL and translation migrations (e.g. installing a module the code just
  brought): in php-fpm with `sh -e` from the code root and the deploy scripts' values, recorded in the main database's
  `setup_script_migrations` (new setup table: out of the snapshot and the registry). A deploy runs them after the
  migrations and the schema report, before the after-deploy scripts (`DEPLOY_SCRIPT_MIGRATIONS`, history
  `script_migrations`; a failing one is recorded as `script-migrations/<file>`); `db-import`, `db-load` and
  `test-prepare` run the pending ones once php-fpm runs. `<name>.rollback.sh` undoes one: `make script-rollback
  [steps=N|to=NAME|deployed=COMMIT]`, and `make pipeline-rollback` runs it before `db-rollback` (refused before any
  change when one lacks its rollback script). New commands `make script-migration name=NAME`, `make script-migrate`.
  A rollback deploy now applies no setup, translation or script migration (with a separate shop repository it re-applied
  what `db-rollback deployed=` had just undone).
- **`REF` may stay empty with a separate shop repository**: the pipeline deploys the tip of the shop's deploy branch
  (`DEPLOY_BRANCH`, new setting, default the branch `origin/HEAD` names) and logs its commit.
- **Templates without comments.** `templates/pipelines/bitbucket-pipelines.yml` and `github-deploy.yml` and the shared
  `Makefile` carry no comments (the Bitbucket `description:` fields stay: the Run pipeline dialog shows them). The deploy
  pipelines have only `REF`, `IMAGES`, `CRON` and `BACKUP` (an old `ROLLBACK=yes` still works); a project adds its own.

## 5.16.0

- **PrestaShop 9.2.** `create-project` and the compatibility check know the 9.2 line (9.2.0 of 2026-09-30, 9.2.1 of
  2026-11-09): PHP 8.1–8.5 (PrestaShop's system requirements, which list "9.1~9.2" together, and the installer's
  `install_version.php` of 9.2.0 and 9.2.1), so a new 9.2 project gets PHP 8.5, the version PrestaShop recommends.
  MySQL 5.7, 8.0, 8.4 and MariaDB 10.4–11.4 as for 9.1: PrestaShop states only "MySQL 5.7 minimum or MariaDB 10.2
  minimum" for 9.x, nothing new for 9.2. `PS_RELEASE=on` takes the release from the official
  `prestashop/prestashop:9.2.x` image, as for every version since 1.7. Nothing changes for existing projects.

## 5.15.0

- **Playwright reads the shop's code (`e2e-shop-source-v1`).** In ENV=test the Playwright container gets the shop's
  code read-only at `/e2e/shop` and `AUTOTEST_SHOP_SOURCE=/e2e/shop`, for specs that read it (a module's version, a
  template, a translation file). A test session mounts the code it was given (its Git files only, not ENV=test's copy
  with its generated secrets); a developer's ENV=test mounts `app/public`. `make e2e url=` (stage/live) mounts none.

## 5.14.0

- **A data set's media (`media-set-v1`).** `make media-set ENV=prod [set=dev] [file=media.tar.gz]` copies from the
  Deploy target, read only (rsync, as `files-backup`), the files a data set's pages show and Git does not hold: for
  PrestaShop the images of the set's `ps_image` rows (`img/p/1/2/3/123*`), its categories' and manufacturers' images,
  its languages' flags and `translations/<locale>/`; for every project `DEPLOY_PROTECTED_PATHS` and `MEDIA_SET_PATHS`
  (new, the project's own). PHP and other code or configuration (`*.php`, `.htaccess`, `.env*`, keys, `config/`,
  `app/config/`, `var/`), links and anything else stay out; nothing is invented for a missing file. At most
  `MEDIA_SET_MB` (1024) MB, else nothing is written. A mirror beside the archive keeps the next run incremental;
  `<file>.json` says what it holds (counts, size, time, source). `make test-prepare set=dev media=FILE` extracts it
  into ENV=test's copy (Server OPS does so for a session). Legacy PrestaShop 1.6 image names
  (`img/p/<product>-<image>*`) are not covered.

## 5.13.0

- **Playwright reads the shop's code (`e2e-shop-source-v1`).** In ENV=test the Playwright container gets the shop's
  code read-only at `/e2e/shop` and `AUTOTEST_SHOP_SOURCE=/e2e/shop`, for specs that read it (a module's version, a
  template, a translation file). A test session mounts the code it was given (its Git files only, not ENV=test's copy
  with its generated secrets); a developer's ENV=test mounts `app/public`. `make e2e url=` (stage/live) mounts none.

- **After-load PHP scripts (`test-session-v7`).** A data set leaves derived tables empty (search index, layered
  navigation, …) and after-import is SQL only. A project may now commit PHP scripts in `config/after-load/common/*.php`
  and `config/after-load/<ENV>/*.php`: setup runs them in its php-fpm container (cwd `/var/www/html`, so a script can
  include `config/config.inc.php` for the shop context; mounted read-only at `/opt/setup/project/after-load/`), in name
  order, common first: at the end of `make test-prepare` (ENV=test started), after a load when php-fpm runs, and with
  `make db-after-load`. Their output is the command's; a failing script stops it with its name. Symlinks are refused.

## 5.12.0

- **A run's own limits and settings (`test-session-v6`).** `make e2e memory=3072m` gives this run's Playwright
  container that memory limit instead of `PLAYWRIGHT_MEMORY` (in ENV=test it renders into the model, so a test
  session's confinement follows it; with `url=` it is the container's `--memory`). `make e2e run_env="AUTOTEST_WORKERS=4
  AUTOTEST_EGRESS_PROXY=http://egress:3128 AUTOTEST_EGRESS_ALLOW=fonts.googleapis.com:443"` passes those variables to
  the container: `AUTOTEST_` names only, plain values (letters, digits, `. _ : / , * @ + -`); nothing else of its
  environment can be set. Server OPS uses them for a run's workers and a session's egress proxy. Nothing changes
  without them.

## 5.11.0

- **A test session's PrestaShop shop gets its release layer (`test-session-v5`).** A session copies only the shop code
  it was given (Git), so a shop whose core comes from the official release (`PS_RELEASE=on`, the `PS_RELEASE_PATHS`
  ignored in its `.gitignore`) had no `vendor/`, `config/defines.inc.php` and the rest, and `make test-prepare` stopped
  at `Restore config/defines.inc.php before setting PS_DEBUG_MODE`. With `TEST_SESSION=on`, `make test-prepare` now
  copies the `PS_RELEASE_PATHS` of `PS_VERSION` (and the release's missing files of the protected directories) into
  ENV=test's copy, as `make app-prepare` does for ENV=local, after every copy and before ENV=test starts. The release
  is the one baked into the session's php-fpm image by `make build` (the official `prestashop/prestashop:<version>`
  image, or the GitHub zip with `PS_RELEASE_SHA256` for 1.6), from the trusted settings; the copy runs in a one-off
  ENV=test container (the session's confinement, no network) and replaces whatever the caller's code had at those
  paths, so client content cannot put anything else there. A project with `config/composer/composer.json` is refused
  plainly: Composer needs the network a session's containers lack. Nothing changes without `TEST_SESSION=on`.

## 5.10.0

- **Test sessions on a production host, round 4 (`test-session-v4`).** Only `TEST_SESSION=on` changes, but for the
  read-only mounts and the generated secrets of every ENV=test.
  - Every session network has `com.docker.network.bridge.gateway_mode_ipv4/ipv6: isolated` (Docker Engine 28.2+):
    no address on the host, so no host service listening on `0.0.0.0` is reachable; the validator requires it.
  - `TEST_SESSION_ID` labels every service and network `setup.session=<id>`; `TEST_CGROUP_PARENT` puts every container
    in that slice; every service gets a CPU limit (0.5 when it has none); capabilities come back only to a service that
    starts as root (one with its own `user` gets none); `pid`, `ipc`, `uts`, `userns_mode`, `cgroup` and
    `network_mode` may not join another namespace (`container:`, `service:`, `host`).
  - Compose files, `env_file`s, build contexts, Dockerfiles and additional contexts are checked against the
    client-writable directories before anything reads them (the model rendered with `--no-env-resolution`).
  - `.generated/test/session-budget.json`: memory and CPUs of the final model, one-off runners included.
  - ENV=test mounts the cron, backup and Doctrine configuration read-only (a developer's ENV=test with them was refused
    too); `php-doctrine-migrations` has the profile `doctrine` and a CPU limit; `make test-init` writes the generated
    secrets ENV=test needs (PrestaShop's `PS_COOKIE_KEY` and the others).
  - `make e2e-install container=NAME`: its one-off container is named and labelled `setup.owner=NAME`; `make e2e url=`
    labels its container the same way.
  - `setup-capabilities` adds `test-session-v4`.

## 5.9.0

- **Test-session mode (`test-session-v3`, `TEST_SESSION=on`).** For setup-server's sessions on a host that also serves
  production; nothing changes for a project or an ENV=test without it.
  - The caller's specs, their configuration and the shop code come from absolute data directories outside the project
    (`E2E_TESTS_DIRECTORY`, `E2E_CONFIG_DIRECTORY`, `TEST_APP_SOURCE`); ENV=test copies the shop code from there and
    mounts the specs read-only. No compose file may come from them or from `.generated/test`.
  - ENV=test is confined from its rendered model (`.generated/test/session.yml`, loaded last): every network internal; no
    service publishes a port or keeps `extra_hosts` (`host.docker.internal:host-gateway`); `cap_drop: ALL` with only
    `CHOWN DAC_OVERRIDE FOWNER FSETID KILL NET_BIND_SERVICE SETGID SETUID` back (none for Playwright),
    `no-new-privileges`, `pids_limit`, memory equal to memory-and-swap; Playwright with a read-only root and a 256 MB
    `/tmp`. The `metrics` service is left out (it reads the Docker socket). `validate_test_model` refuses a session
    model that does not comply (ports, routed networks, privileged, host namespaces, devices, other capabilities, the
    Docker socket, host directories, a build or `env_file` from the client's content).
  - `make e2e-install` runs `npm ci` in a one-off `docker run` of the Playwright image (bounded, no capabilities,
    read-only root), not a Compose run: no Compose project or network is left behind. Without `package.json` it
    removes the previous install (an empty dependency state).
  - `make e2e url=` (stage/live) runs Playwright with a read-only root and a sized `/tmp` too.
  - `setup-capabilities` adds `test-session-v3`.

## 5.8.0

- **Test sessions that run nothing of a caller's on the host (`test-session-v2`).** For setup-server's hardened test
  sessions; a developer's ENV=test and `make e2e` work as before.
  - `make e2e-install` installs from `package.json`, `package-lock.json` and `.npmrc` (all three are the cache key; a
    symlink is refused) into `.generated/e2e/`, outside the specs, which every run mounts read-only as
    `/e2e/tests/node_modules`: nothing in `tests/playwright/node_modules` is ever loaded.
  - Every Playwright container (ENV=test and `url=`) runs as the calling account with `PLAYWRIGHT_MEMORY` (default 2g,
    no extra swap), `PLAYWRIGHT_CPUS` (2), at most 1024 processes, no capabilities and `no-new-privileges`.
  - ENV=test with `TEST_HOST_ROUTE=off` publishes no port (whatever `PUBLISH_ADDRESS` says) and its project network is
    `internal` (`docker/docker/test-session.yml`, loaded last).
  - `make e2e` and `make test-prepare` pass each value as one `--OPTION=VALUE` argument (`grep=-foo` is a pattern, not
    an option) and take a value only from make's command line, never from the environment (an exported `url` no longer
    points `make e2e` at a real address).
  - `setup-capabilities` adds `test-session-v2`.

## 5.7.0

- **ENV=test on a server, e2e for agents (`test-session-v1`).** What setup-server's test sessions and runs need; nothing
  changes for a project that passes none of it.
  - `make test-prepare dump=FILE` imports a `.sql`/`.sql.gz` dump into ENV=test instead of loading the data set
    (tables classified without questions, then the `common/` and `test/` after-import SQL).
  - `TEST_TLS=self-signed` (env/test.env): an openssl self-signed certificate instead of mkcert, so nothing is installed
    as root. `TEST_HOST_ROUTE=off`: no /etc/hosts entry and no host Nginx route; the site is reached inside the project
    network only, as Playwright reaches it. A test.env that exists already gets the generated values it lacks.
  - `make e2e-install`: `npm ci --ignore-scripts` of `tests/playwright` (may be a submodule) from its
    `package-lock.json`, in a one-off Playwright container, again only when the lock file changed; the project's own
    `@playwright/test`/`playwright`/`playwright-core` are removed so the image's is used. Runs keep read-only mounts.
  - `make e2e grep= grep_invert= files= json=1 storage_states= container=`: the selection is appended to
    `PLAYWRIGHT_COMMAND`; `json=1` writes `data/playwright/report.json` next to the HTML report; storage states are mounted
    read-only as `/e2e/auth/<role>.json`.
  - `make e2e url=https://… [data=DIR]` (from ENV=local): the same image, specs and configuration against a real
    address (STAGE/LIVE), on Docker's default bridge network, as the calling account.
  - `setup-capabilities` adds `test-session-v1`.

## 5.6.0

- **Files-only deploy target (`DEPLOY_MODE=files`).** A server without Docker (a client's stage or LIVE) can take the
  code only. setup-server registers it (`bin/add-project --target files:ssh://USER@HOST/PATH` or `files:local:/PATH`):
  its `target.env` holds `DEPLOY_MODE=files`, `DEPLOY_PATH` and `DEPLOY_SSH` (none for `files:local`), no
  `DEPLOY_CONTEXT`, `APP_UID` or `APP_GID`. `make deploy` builds the release here as before (`make release` still builds
  the release PHP image it runs in) and copies it with the same protected paths, manifests, removals, history and
  rollback; it then leaves out everything that needs a container or a database there: environment files, the
  `after-rsync.sh` hook in php-fpm, module upgrades, setup and translation migrations, the schema report, the php-fpm
  reload, the release information for metrics. `config/deploy/after-rsync-files.sh`, if the project has it, runs on the
  target itself (`sh -e` in the code tree, over ssh; its failure stops the deploy as the container hook's does), and
  the cache clear (when `cache=auto` finds it needed) too: PrestaShop's cache directories, or `CACHE_CLEAR_COMMAND`.
  `make deploy-health` asks `https://DOMAIN`. `make db-backup`, `make deploy backup=1` (and every database command)
  refuse with "files deploy target: no database managed here"; `make pipeline-deploy` skips `BACKUP=yes` and `CRON`
  with a note and runs no `make deploy-images`; `make files-backup` works as before. Such an environment needs no
  container limits, tool allowlists, database passwords or PrestaShop keys, has no secret store, and its Deployment
  variables are the project's `DEPLOY_REQUIRED_VARIABLES` and `DEPLOY_OPTIONAL_VARIABLES` only; release isolation
  refuses it. Without `DEPLOY_MODE` (or with `docker`) nothing changes.

## 5.5.2

- **Neutral example names.** Documentation, comments, templates and tests name example projects, shops, workspaces
  and environments with neutral names (`alpha`, `beta`, `gamma`, `example-team`, the extra environment `demo`)
  instead of real ones; the history below is rewritten the same way. Nothing to change in projects.

## 5.5.1

Internal changes only (tests, tooling, documentation); nothing to change in projects.

## 5.5.0

- **Release isolation for untrusted code (`release-hardened-v1`).** With `RELEASE_ISOLATION=container` (a project
  setting, or the job's environment) everything `make deploy` does with the release copy or the target's code tree
  runs in a throwaway `setup-release-sandbox` container: only those two directories and setup's helpers mounted, no
  network, a read-only root, no capabilities, an unprivileged user. The release build's network defaults to `bridge`
  there (`host` refused), and it needs a target on this machine. `make -f docker/project.mk setup-capabilities
  PROJECT_DOCKER_DIRECTORY=… ENV=…` adds `release-hardened-v1` when setup isolates that environment's deploy on request
  (the settings make deploy reads: a target on this machine, no host network for the build, Docker here); the workflow
  then passes `DEPLOY_REQUIRE_ISOLATION=1`, and make deploy isolates or refuses. Mount roots are checked without
  links and their inode re-checked inside each container (the release build's too); copies are staged beside the
  code tree (out of the application's reach) and published as new inodes renamed into place from held descriptors,
  never written in place; PrestaShop module versions are read in the sandbox. Threat model, enforced before an
  isolated deploy: the attacker controls only the contents of the release and of the code tree; every directory above
  them (also those setup creates, checked again once created) is a real directory of root or the setup account, not
  group- or world-writable, and mounted into no container, neither as the model declares it nor as any existing
  container (any state) or named volume (local bind device) has it; other volume drivers are refused. Old release copies and the build hook's temporary file are removed
  relative to a held descriptor of their parent.
  Projects that set nothing deploy as before. New B level `tests/run --sandbox` (CI runs it).

## 5.4.2

Internal changes only (tests, tooling, documentation); nothing to change in projects.

## 5.4.1

- **A deploy's backup waits for the restarted database.** Right after `make deploy-images` restarts it, MySQL's
  healthcheck (its socket) can answer seconds before it listens on TCP, so `make deploy backup=1` failed with
  `ERROR 2003 … '127.0.0.1:3306' (111)`. `make deploy` now waits, once and at most 60 s, until the database answers
  `SELECT 1` over TCP before its first own use of it (the backup, PrestaShop's module upgrades, setup's migrations,
  translations). A database already up answers at once; a deploy that uses none asks nothing.

## 5.4.0

- **Deploy attempts, health check and status (opt-in).** `make pipeline-deploy` takes `DEPLOY_ATTEMPT` (refused
  before any change when the environment knows it), `DEPLOY_EXPECTED_LIVE` (refused when the live commit differs) and
  `HEALTH=auto|yes|no`. With an attempt it keeps `.generated/release/<env>/attempts/<id>.json`: the outcome and an
  event per stage, `make deploy` included. New `make deploy-health` checks the deployed release over HTTP
  (`DEPLOY_HEALTH_PATHS`, `DEPLOY_HEALTH_RELEASE_PATH`, `DEPLOY_HEALTH_ADDRESS`, the caller's `DEPLOY_HEALTH_EXTRA`) and
  marks a failed one `failed: "health"`; the pipeline runs it when the project configures it, and on prod rolls back
  and checks again. New `make deploy-status` prints the `dde-deploy-status/v1` JSON document. A project that sets
  none of this deploys as before.
- **Live commit per environment.** `IMAGES=auto` and `CRON=auto` also compare with the environment's last completed
  deploy when the build root's checkout differs (stage and prod from one build root), and a run killed midway is
  repaired by the next one before it starts.
- **One deploy at a time per environment, and a history that names the code on the target.** Every
  `make pipeline-deploy` run, `make deploy` and `make deploy-health` holds `.generated/release/<env>/deploy.lock`; a
  second run waits. `make deploy` records its entry right after the copy (`"failed": "incomplete"` until it completes,
  else the step that failed after the copy), so a deploy that fails in migrations, the cache clear or the reload no
  longer leaves the history behind the target. History writes are atomic. A killed run's make step keeps the lock
  until it ends. Old releases are pruned so that the newest completed ones (the rollback target) stay, however many
  deploys failed since.
- **Release builds and removals no longer follow what a build step plants.** Setup writes `.setup-build.sh`,
  `.setup-release` and the `config/composer` files as new files renamed over the entry (a planted link or hard link is
  replaced, never written through), counts a release built only by a plain `.setup-release`, refuses a protected
  directory the build made a link, keeps release manifests as JSON (an older newline list is never trusted for
  removals) and keeps the newest distinct completed releases. Removals (`remove_inside.py`, for trusted content;
  isolation from a hostile tree is future work behind `release-hardened-v1`) compare bytes only, so the server's
  locale never matters; a stale name is kept when, resolved, it lies outside the code root, is the new release's or
  protected (`legacy -> actual`), while `public -> actual` and 0300 directories keep working. Over ssh they need the
  server's `python3` 3.3+ (else nothing is removed and all stays pending) and its reply comes as a framed block; a
  removal that failed stays pending in the history until a later deploy does it.
  New `make -f docker/project.mk setup-capabilities` lists `deploy-attempt-v1`, `deploy-health-v1`,
  `deploy-status-v1` and `release-build-network-v1`; `release-hardened-v1` is not offered yet.
- **The release build's network is a project setting.** `RELEASE_BUILD_NETWORK=host|bridge|none` (default `host`, as
  before): `bridge` or `none` run Composer scripts and `config/deploy/build.sh` of `make deploy`'s release build
  without the build machine's network, for code an agent branch may change.
- **Monorepo build roots keep their deploy target.** When the build root is itself the clone (setup-server's
  `--monorepo`), `make pipeline-deploy` refuses a commit that tracks `target.env` or `target.<env>.env` at the
  repository root before checking it out, so git never overwrites the server's deploy target.

## 5.3.3

- **Run CI on the local worker.** All compatibility, release-publication and deployment jobs use the
  repository's `setup.build` self-hosted runner. Pushes to repository branches supply PR checks; fork PRs
  do not trigger these workflows automatically. CI checkouts do not retain their GitHub credentials.

## 5.3.2

- **Local GitHub runner deployment.** After publishing a CI-approved release, `Release` runs a dependent
  job on the repository's `setup.build` self-hosted runner. It starts the existing local updater and checks
  that both clean working copies match their approved channels and contain the tested change. The timer
  remains an independent fallback; pull-request checks continue to run on GitHub-hosted machines.

## 5.3.1

- **CI-approved local updates.** Release publication now atomically advances `deploy/local` together with
  master and its release tag. setup-server's optional local updater follows this channel, preserving clean
  master checkouts and running local health checks; failed or pending CI never publishes an update.
- **Host metrics tests keep PHP-FPM isolated.** Their default endpoint uses a reserved, non-listening
  loopback socket rather than a Docker hostname or an inherited service. Local DNS timeouts no longer
  delay these tests; PHP-specific tests still provide their own FastCGI fixture. The host cron UI fixture
  also uses a loopback proxy, so a DNS lookup cannot outlast the short job whose live output it checks.

## 5.3.0

- **Mail subjects are content, translated by migrations.** `mails/<iso>/lang.php` (and a theme's
  `themes/<theme>/mails/<iso>/lang.php`), the `$_LANGMAIL` file the back office writes when a mail subject is
  translated, joins the module translations: a PrestaShop deploy never writes or deletes it, files backups copy it, and
  translation migrations draft and apply it like a `$_MODULE` file (`"legacy": {"mails/lt/lang.php": {…}}`), only where
  the language's `mails/<iso>/` exists. The mail templates beside it stay code. A shop repository that tracks one
  untracks it (`git rm --cached mails/*/lang.php`, once the server deploys with setup) and ignores `/mails/*/lang.php`
  and `/themes/*/mails/*/lang.php` in group 3. Files backups warn about unmatched `BACKUP_FILE_PATHS` entries only, no
  longer about the profile's paths a shop does not have.
- **The shop .gitignore rules are written down.** `doc/lt/06-aplikacija.md` "Parduotuvės .gitignore" and ADR 2 say
  how a PrestaShop shop's .gitignore is written (one, at the root, explicit paths in five groups), what is code and
  what is server content, and how to change it safely while a server still deploys by `git checkout`.

## 5.2.0

- **A deploy clears the application cache only when it changes what the cache holds.** `make deploy cache=auto`
  (the default, and the pipelines' new `CACHE` variable; `yes` always, `no` never) clears it after a rollback, a first
  deploy or a failed previous one, applied translation migrations, another `PS_VERSION`, or shop commits since the
  last deploy that touch `*.yml`, `*.yaml`, `*.xlf` or `*.twig`, add or remove an `override/` file (a changed one
  needs no clear), or match the new `DEPLOY_CACHE_CLEAR_PATHS`; the step log says why. A PrestaShop deploy cleared
  `var/cache` every time before, so the first requests after each deploy rebuilt it. Module upgrades are no reason:
  the team runs them and deploys with `cache=yes` when needed. A generic project without `DEPLOY_CACHE_CLEAR_PATHS`
  clears every time, as before. A pipeline copied from the templates gets the variable by adding it there.

## 5.1.0

- **A release's build steps run as this machine's user.** `composer install`, the `PS_RELEASE_PATHS` copies and
  `config/deploy/build.sh` ran in the release image as `APP_UID`, the hosting account on the server, while the release
  copy they write belongs to the build machine's account: on a build server deploying to another server's account
  they failed with permission denied. The copy is the build machine's (the target's files belong to the account the
  deploy writes them as), so they run as its user now.
- **`config/deploy/build.sh` gets a cache kept between releases.** `SETUP_BUILD_CACHE` (`/setup-build-cache`,
  `.generated/build-cache/` of the environment repository) holds npm's cache, so `npm ci` downloads only what it lacks,
  and the builds a project stores there: a build whose sources did not change can unpack its output instead of
  running again (`doc/lt/13-php-ir-build-irankiai.md`).

## 5.0.0

- **A PrestaShop shop keeps one .gitignore, at its root.** A module author's own .gitignore silently hid shop files the
  shop's .gitignore means to track (module `vendor/` parts, tests, mail templates, images). `make setup` and
  `make git-hooks` now give a PrestaShop shop a pre-commit check: its own repository (`app/public/.git`) gets a
  pre-commit of its own, a shop folder of the environment repository a part of that one's. A commit that would hold
  another .gitignore (tracked, or new and not ignored; `vendor/` packages keep theirs) stops with the list and what to
  do. **Shops with such files must change:** merge their rules into the root .gitignore, anchored at the shop root,
  drop the ones it covers and the ones that hide code, and `git rm` the files (`git commit --no-verify` skips the
  check once).

## 4.0.0

- **Language packs are server content.** `translations/<locale>/` (e.g. `translations/lt-LT/`) is written on the server:
  installing or updating a pack in the back office replaces its `*.xlf`, and translation modules add to them
  (`ets_translate` wrote 143 files in each of delta's `et-EE` and `lv-LV` on LIVE). A deploy that ships them as code
  replaced those with the repository's copy. They are now a protected path of the PrestaShop profile, as the module
  translations are; `mails/` stays code. **Projects that track language packs in the shop repository must change:**
  `git rm -r --cached translations/*-*/` and ignore `/translations/*-*/` (the files stay on every server, a deploy never
  deletes a protected path); until then a deploy leaves them as they are on the target and no longer updates them.
- **Files backups always copy a PrestaShop project's translations.** `make files-backup` (and setup-server's nightly
  run) takes `modules/*/translations/`, `themes/*/modules/*/translations/` and `translations/*-*/` without any setting;
  `BACKUP_FILE_PATHS` adds a project's own paths to them, and `make files-pull extract=1` writes the same paths.

## 3.10.0

- **The release's files reach the protected paths.** A deploy never wrote `img/`, `cache/` and the other protected
  paths, so a new server got neither the release's guards there (`cache/.htaccess` denying the compiled templates,
  the `index.php` files) nor a `PS_RELEASE_PATHS` entry inside one (`img/admin`, `img/flags`, `img/jquery-ui`);
  locally nothing filled a missing guard either, and shops tracked them in git for it. `make setup` now copies the
  release files a protected directory lacks and never replaces one; a deploy sends the same files the target lacks
  and the release paths inside protected paths in full, without `--delete`. A shop repository can ignore these
  directories whole.

## 3.9.0

- **A second project with the same image build reaches a server without sending it.** `make deploy-images` sent an
  image whenever the target had nothing under its name, so each new project on a server shipped its whole PHP image
  (about 2.4 GB for PrestaShop) although an identical one ran there for another project. It now looks for the image's
  layers and start configuration among all the target's images and, when they are there, only tags them with the new
  name. The PHP images no longer carry the `setup.project` label, which made otherwise identical builds differ (nothing
  read it): the next `make release` rebuilds them from the build cache, with the same layers.
- **A deploy stops when the server's containers of its name belong to another project.** Containers, network and
  compose project are named after `PROJECT_NAME` and the environment, so an environment repository copied as the start
  of a new project and deployed to the same server without a new `PROJECT_NAME` replaced the first project's
  containers, and `make deploy` ran its hooks and migrations in them. `make deploy-images` and `make deploy` now
  compare the paths those containers mount with `DEPLOY_PATH` and stop before changing anything when they lie
  elsewhere; the message says how to rename the project or stop the old containers of a project that moved.
- **`make deploy-images` clears the server's unused setup images.** Servers had no image prune, so every setup update
  left each project's previous builds behind (about 2.4 GB for a PrestaShop PHP image). Once the containers run, the
  setup images that no container on the server uses and that nothing has sent or tagged for a day are removed, by
  name and never forced; other images stay, and so does everything when the target is the build machine's own Docker.

## 3.8.0

- **A tool's own password and setup-server's tool access both log in.** A tool with its own `<TOOL>_HTPASSWD` (a
  project passing its dashboard login to `CRON_HTPASSWD`, say) used to ignore setup-server's users altogether; its
  user file now holds both, the tool's own first, so a name in both keeps the tool's own password. `make tool-access`
  and every deploy write it again, so a grant or a revocation in setup-server reaches such a tool at once too.

## 3.7.1

- **The cron service no longer collects zombies.** supercronic ran as the container's PID 1 and reaps no orphan, so a
  child a job left behind (PHP starting `git`) stayed a zombie until the container stopped: a server's alpha cron held
  3100 after ten days. The service runs with Docker's init (`init: true`), which reaps them; the next
  `make deploy-images` recreates the cron container.

## 3.7.0

- **`make deploy-images` sends only the images the target lacks.** Each image is compared with the target's by its
  layers and start configuration (an image ID differs between the classic and the containerd image store); the ones
  that match stay, so a setup update or an image-related change ships the rebuilt PHP image, not the database and tool
  images again. When the build machine keeps the classic store, whose `docker save` carries uncompressed layers, the
  stream goes through `zstd` (if installed); `docker load` reads it as it is.
- **A `PS_RELEASE=on` PHP image is about 0.5 GB smaller.** The PrestaShop release is unpacked in its own build stage and
  copied in as one layer; moving it inside the image's stage stored it twice. The files and their owners are the same.

## 3.6.0

- **setup-server can decide who opens a server's tools, at once.** A build root may hold `tool-access/<env>/`
  beside `target.env`: `users.htpasswd` guards every password tool (pma, mailpit, cron, backup, metrics, `PROXY_TOOLS`)
  that has no `<TOOL>_HTPASSWD` of its own, `allowed-ips` joins every tool's IP list (never the site's) and satisfies
  the stage/prod allowlist guard. `make deploy-images` and the new `make tool-access ENV=…` copy them to the target's
  `data/<env>/tool-access/`, mounted read-only into nginx-proxy; `make tool-access` also renders the rules again and
  reloads nginx-proxy, so a grant or a revocation holds without a deploy. Without the directory nothing changes.

## 3.5.0

- **Module translations travel as migrations; 3.3.0's `translations-export` / `translations-apply` are gone.** The
  3.3.0 approach compared whole files and domains, so an export carried the client's texts along and a stale local copy
  could overwrite newer client edits. Now `make translations-migration name=…` drafts
  `translations/migrations/<time>-<name>.json` with only what changed in the local shop since the base
  (`.generated/translations/base.json`, retaken by `db-pull import=1`, `db-import`, `db-load` and `files-pull extract=1`),
  and every PrestaShop deploy applies each pending migration once, writing only its translations, recorded in
  `setup_migrations` as `translations:<file>` (the 3.3.0 table `setup_translations` is no longer used; drop it if a
  deploy made it). `make translations-migrate [ENV=…] [dry=1]` applies them alone, locally a teammate's too. No project
  used 3.3.0's `translations/legacy|database/`.

## 3.4.1

- **`make shop-audit` is gone again.** It stays a standalone script outside setup (the `beta` shop's environment repository,
  `bin/shop-audit`), which needs no setup and runs in any PrestaShop project. Nothing used the command.

## 3.4.0

- **`make shop-audit [live=DIR]`: does the shop repository hold its code?** A read-only check for PrestaShop projects.
  It sorts every file of the shop checkout into release (`PS_RELEASE_PATHS`), generated, content (the protected
  paths and `DEPLOY_PROTECTED_PATHS`), tool state or code, and reports code the shop `.gitignore` hides (broad rules
  such as `log/`, `*.png` or `.htaccess` hide module code), tracked files in release paths (make setup refuses them)
  or protected paths, a missing `config/defines.inc.php` or `vendor/` source, and with `live=` code that only a
  server copy (e.g. from FTP) has. Guide: 06-aplikacija, "Ar parduotuvės repozitorija turi visą kodą". Nothing to
  change in projects.

## 3.3.0

- **Module translations from the environment repository, without losing the client's edits.** Since 3.0.0 a deploy
  leaves module translations to the back office; a developer's ones now travel in the environment repository's
  `translations/` (`legacy/` as PrestaShop's `$_MODULE` files, `database/<locale>/<domain>.json` as `ps_translation`
  rows). Every PrestaShop deploy, after the module upgrades, writes each one the repository brings new or changed since a
  deploy last wrote it (over the target's text); one it has not changed stays as the client edited it. Nothing is
  deleted. `make translations-export module=… [domain=…] [lang=…]` writes the local shop's ones into the repository,
  `make translations-apply ENV=prod [dry=1]` previews or runs the step alone. Setup's bookkeeping table
  `setup_translations` needs no registry class. Nothing to change in projects: without `translations/` nothing happens.
  Before the first deploy with it, `dry=1` lists every client edit the repository would overwrite.

## 3.2.0

- **`make files-pull [from=prod] [fresh=1] [extract=1]`: those files on a developer machine.** The same server, key and
  grants as `make db-pull` (`db` downloads, `fresh` has the worker read the target now); the archive lands in
  `.generated/backups` (0600), and `extract=1` writes the files this checkout's `BACKUP_FILE_PATHS` names into the local
  code tree (nothing else is touched or deleted). Needs a setup-server with files pulls (`bin/update`).

## 3.1.0

- **`make files-backup ENV=stage|prod`: a copy of the files the server writes and git ignores.** The new setting
  `BACKUP_FILE_PATHS` (same syntax as `DEPLOY_PROTECTED_PATHS`, e.g. `"modules/*/translations/ themes/*/lang/"`) lists
  them; the command copies only those paths from the Deploy target (read only, rsync into a mirror beside the backups) into
  `.generated/backups/files-<env>-<UTC time>Z.tar.gz`. The setup-server worker makes one every night and shows them in its
  web UI. Nothing to change in projects; set `BACKUP_FILE_PATHS` in `env/common.env` to use it.

## 3.0.1

- **`make setup` finishes on a fresh clone with an empty database.** On an empty database the PHP start failed:
  the cache/mail policy failed on the missing `configuration` table and php-fpm restarted in a loop, so `make setup`
  never reached `make db-load`. The policy now waits for shop tables; `make db-load` and `make db-import` apply it
  after loading data, as before. Nothing to change in projects.
- **A fresh project starts with the values `make setup` just wrote.** bootstrap fills the domain, ports and database
  names into a new `env/local.env`, but the later steps (build, app-prepare, up) kept the settings read before it,
  so the first start of a new project used `example.local`. Projects with a filled `local.env` were not affected.

## 3.0.0

- **A PrestaShop deploy no longer writes or deletes module translations.** `modules/*/translations/`,
  `themes/*/modules/*/translations/` and `translations/export/` join the profile's protected paths: the back office
  writes them on the server, so they are content, like `img/`. Language packs in `translations/<locale>/` and
  `mails/` stay code. **Projects that track module translations in the shop repository must change:** those files
  no longer reach the server with a deploy. Make sure the server has the versions you want, then untrack them
  (`git rm -r --cached modules/*/translations`) and ignore `/modules/*/translations/` in the shop's `.gitignore`;
  translations are edited in the back office from then on. A file an earlier release shipped there is not removed
  either, so untracking deletes nothing on the server.

## 2.15.1

- **`make db-pull` follows per-project backup grants.** setup-server now grants backups per project environment
  (`db`, or `fresh` to ask for a new one) instead of every project; its refusals ("may not download backups of …",
  "may not ask for a fresh backup of …") reach you as they are, and the guide says where the grants are given.
  Nothing to change in projects.

## 2.15.0

The `templates/grouped` scaffold and its `prepare_project.py` command are gone; `create-project` (templates/minimal)
is the only scaffold. Nothing to change in a project: setup never read those files at run time. `make ssh` opens a
terminal on a stage/prod server through the setup-server worker. `STAGE_ENVIRONMENTS` adds server environments that
behave like stage (e.g. a temporary `demo`).

- **No more `templates/grouped`.** It still described an old layout (`qa/`, `compose/qa.yaml`, root `.env` rules in
  `.gitignore`, a `date.timezone` line), and the guide told you to copy QA and Doctrine files from it. The guide now
  shows those files itself: Playwright, PHPStan and PHP-CS-Fixer use the default mounts `config/playwright/`,
  `tests/playwright/`, `config/phpstan/` (baseline `PHPSTAN_BASELINE_FILE=/tmp/phpstan/config/baseline.neon`) and
  `config/php-cs/` without a Compose file (`doc/lt/08-kodo-kokybe.md`); Doctrine keeps `compose/doctrine.yaml` and
  `database/doctrine/` with their contents in `doc/lt/07-duomenu-baze.md`. A project that copied `qa/` and
  `compose/qa.yaml` keeps working through `PROJECT_COMPOSE_FILES`.
- **`make ssh`: a terminal or a command on a stage/prod server through the setup-server worker.** The developer's
  key stays on the worker (the same one as `make db-pull`), which goes on with its own deploy access at the level its
  administrator granted for the project environment (`bin/add-backup-key --grant PROJECT:ENV=LEVEL`):
  `phpfpm-readonly` or `phpfpm` (the php-fpm container; `root=1`, `readonly=1`, `cmd="…"`), `docker` (`docker="ps -a"`,
  logs, exec, restart of the project's containers) or `full` (`host=1`, the server itself in `DEPLOY_PATH`).
  `make ssh access=1` lists what the key may reach. Needs a setup-server with the access gate; nothing to change in
  the project (`doc/lt/09-aplinkos.md`, „Prisijungimas prie serverio per worker'į“).
- **Extra stage environments.** `STAGE_ENVIRONMENTS="demo"` in `env/common.env` gives a project more server
  environments beside stage and prod, e.g. a temporary one for a large piece of work: each is a stage in every rule
  (limits, allowlists, `APP_UID`, the secret store, mail, after-import SQL, releases from an untagged setup), with
  its own `env/demo.env`, containers (`<PROJECT_NAME>-demo-…`), `data/demo/`, backups (`worker-demo-…`) and a deployment
  (Bitbucket) or GitHub environment named `demo`. `ENV=` now accepts the names the list holds and refuses others with a
  message naming the setting; `make db-pull from=demo` and `make ssh from=demo` reach them through setup-server. The
  pipeline templates end with an example step (Bitbucket custom pipeline `deploy-demo`). Nothing to change in a project
  that has none; see `doc/lt/09-aplinkos.md`, "Papildomos aplinkos".

## 2.14.1

The metrics dashboard's Logs tab shows its tables without scroll bars. `make build` and `make deploy-images` (a
pipeline deploy with `IMAGES=auto` does it, because setup moved); nothing to change in the project.

- **Logs tab without scroll bars.** Three tables of log files side by side were narrower than their rows, and each
  got a scroll bar. Two per row now (one below 1000 px), and on a phone a file name breaks at its hyphens.

## 2.14.0

The metrics dashboard of `SERVICES=metrics` projects fits its text on every screen, sorts its tables, tells a chart's
values under the pointer and counts PHP workers against `pm.max_children`; the I/O wait and Cron cards get their
lines on large servers. `make build` and `make deploy-images` (a pipeline deploy with `IMAGES=auto` does it, because
setup moved); nothing to change in the project.

- **The metrics dashboard fits its text.** Names were cut inside a word (`cronta|b`, `metrics-dock|er`, a job id
  across two lines), a unit left its number (`3.689 |s`, `OPcache 100.0 |%`, `2 |151`), a deploy of a commit put its
  40-character hash over the next card, and below 420 px the menu, the cards and the tables ran past the page. Names
  and figures now stay on one line, a time breaks only between its date and its time, a URL after a slash, a cron
  job's name and an image between words; a table wider than the page scrolls inside its panel; the Release card
  shows the short commit. Nothing to change: the metrics service picks it up when its containers are recreated.
- **Dashboard tables sort and charts tell their values.** A click on a heading sorts any table (kept across the
  minute's refresh), the row under the pointer lights up, an Overview chart shows the time and value under the
  pointer. Traffic lists show a long agent or URL on two lines (the whole text under the pointer) and the slowest
  URLs' average, longest time and requests one under another; Cron leaves out the job id (and the file while every
  job is in one) and shows a job whose last run failed in red; Logs has a table per service.
- **The I/O wait and Cron cards have their lines.** The history kept only families of up to 16 samples: a 16-core
  server (17 CPU samples) or more than 16 cron jobs left both cards without a line, and more than 16 containers the
  Containers card. It now keeps a large CPU family's `cpu="all"` and the cron and container states whole; the lines
  fill in over the 24 hours after the deploy.
- **PHP workers against `pm.max_children`.** The metrics service gets `PHP_FPM_MAX_CHILDREN` and serves
  `setup_php_fpm_max_children{pool="www"}`; the card shows active of max (`0 / 15`, the started workers in the note)
  and warns at 80 % of the maximum instead of the workers started at the moment. `make deploy-images` (the service's
  environment changes).

## 2.13.0

The metrics dashboard of `SERVICES=metrics` projects names its cron jobs, tells scripts from people in the traffic
and shows what release runs where. `make build` and `make deploy-images` (a pipeline deploy with `IMAGES=auto` does
it, because setup moved); a project changes nothing unless it wants classes of its own.

- **Scripts and API clients are a traffic class of their own (`api`).** curl, Wget, python-requests and other HTTP
  libraries and command-line tools, and requests without a user agent, counted as people before: on alpha prod 24 912
  of 24 929 requests were "human", almost all of them API calls. The Traffic tab has a "Scripts & API" card,
  `setup_http_class_requests` an `api` label. **"human" drops on the day this deploys**: the requests are spread over
  the new classes, the traffic itself did not fall. Regular and suspicious IPs now count people and attacks only.
  The cached traffic hours are built again from the day files on the first traffic round, so the last 7 days use the
  new classes too.
- **Traffic classes of the project: `config/metrics/traffic.php`.** A PHP file in the project's configuration
  (`app/config/metrics/`, beside `config/cron`) adds up to 10 classes, recognised by path, URL, user agent, method,
  IP or CIDR range, status or host (or a function), and extends, replaces or turns off `api`; `bots` adds crawlers
  like `METRICS_BOTS`. They are checked after attacks and before setup's bot, asset, api and human. Each class gets
  a card on the Traffic tab, a line in `/feed` and a `setup_http_class_requests` label. `make up` checks the file
  (`config/metrics/traffic.php is not valid: …`); an invalid file on a server leaves the built-in classes in effect
  and the dashboard says why. Helpers are closures: named functions, classes and `exit` are refused. Changing it
  needs neither images nor a restart: `make deploy` copies it and the next analysis reads it; the closed hours of the
  last 7 days follow within minutes (the next traffic round builds them again, the pages show the previous classes
  until then). The format is in `doc/ARCHITECTURE.md` and `doc/lt/05-servisai.md`.
- **Cron jobs have names.** The Cron tab, the Overview card of failing jobs and `setup_cron_job_info{name=…}` name a
  job by its program and targets (`php console app:sync`, `curl shop.example/cron`, `make run-tasks-daily · nightly`);
  option values, queries (of URLs and paths), `key=value` values, tokens and the word after `token`, `password`,
  `key` or `Bearer` are never shown.
- **What runs here.** `make deploy` and `make deploy-images` write `data/<env>/release/current.json` on the target;
  the Overview has a Release card (ref, commit, setup version, deploy time) and `/feed` a Release section, and
  `/metrics` serves `setup_release_info`, `setup_release_deployed_timestamp_seconds` and
  `setup_release_images_timestamp_seconds`. Locally the card says there is no release. A failed write of the file is
  a warning: the deploy itself is done. A server shows the release
  group down until the first `make deploy-images` with this version writes the file.
- The dashboard's callout of a group's problems reads "Problems, and what they need" (a warning can come with
  complete figures).

## 2.12.3

- **The metrics sampler no longer keeps a round's state.** Since 2.12.0 each loop of the metrics service was one
  long-running process, and the caches meant for one sample lived on: a database login that failed once (for example
  before `make db-monitor-user` created the account during the same deploy) kept the database group down until the
  container restarted; the Containers group and tab stayed at the Docker collector's first snapshot (its age check
  never ran again); the database server's status figures stayed at their first values. Every sample, probe and traffic
  round now runs in a process of its own. `make build` and `make deploy-images`; a server that shows
  `the DB monitor account … cannot log in` although the account works recovers with the new images.

## 2.12.2

The dashboard of `SERVICES=metrics` projects says why a group was not collected and what it needs. Nothing to change
in the project; the metrics service picks it up when its containers are recreated (a pipeline deploy with
`IMAGES=auto` does it, because setup moved).

- **The dashboard says what is missing.** A group the sampler could not collect showed a general hint ("No data:
  the DB monitor account gives no statistics (make db-monitor-user)") whatever the cause. The snapshot now keeps
  each group's reasons (`problems`), the Overview lists them above its cards and each tab shows its group's: e.g.
  `DATABASE_MONITOR_PASSWORD is not set: …` or `the DB monitor account <user> cannot log in (access denied): make
  db-monitor-user ENV=prod creates it …`. Nothing to do; the next sample after the update fills them.

## 2.12.1

Fixes of the 2.12.0 monitoring. Projects with metrics: `make build` and `make deploy-images` (a pipeline deploy with
`IMAGES=auto` does it, because setup moved); the PHP group's status listener needs the rebuilt php-fpm image, the
rest comes with the recreated metrics containers. Nothing to change in the project.

- **`make up` prepares the data directories a newer setup adds.** After the update to 2.12.0, `make up` with
  `SERVICES=metrics` let Docker create `data/<env>/metrics` as root; the metrics service (the project account) could
  not write its snapshot, so `/metrics` reported every group down. `make up` now creates missing runtime directories
  as the project account, replaces an empty root-owned one Docker made earlier and recreates the services bound to
  it. Nothing to do: the next `make up` fixes a project that has the root-owned directory. Servers were not affected
  (`make deploy-images` already prepared the directories).
- **The PHP group answers while every php-fpm worker is busy** (PHP 8.0+, after `make build`). The pool status
  and OPcache requests were served by a worker of the pool they measure, so at saturation they waited in its queue:
  `setup_metrics_group_up{group="php"}` went to 0 exactly when `setup_php_fpm_listen_queue` mattered, and each sample
  took 20 s longer. php-fpm now serves them on a status listener of its own (`pm.status_listen = 9001`,
  `zz-setup-status.conf`); the metrics service tries 9001, then 9000 (PHP before 8.0, or an image not built yet). An
  idle shop no longer shows one busy worker either (the status request itself was counted).
- **The log collector bounds today's files and keeps deleting when a compression fails.** Only past days were
  deleted for `LOGS_MAX_MB`, so a crash-looping service or a warning on every request could fill the disk within a
  day. One file now takes a quarter of `LOGS_MAX_MB` a day, all of a day's files `LOGS_MAX_MB`; past that the file
  gets a note line and the rest stays in docker logs only; the HTTP group is then down for the rest of the day
  rather than counting fewer requests or errors (a flood would otherwise look like a drop), and a day that takes all
  of `LOGS_MAX_MB` makes the maintenance delete the earlier days. A compression that failed (full disk, a directory it
  cannot write) stopped the retention and size deletions of the same pass and was retried on every loop, which
  slowed the reading of the containers until lines were lost to Docker's rotation; it is now reported, retried in a
  minute, and the deletions run.
- **The traffic analysis no longer caches hours the log collector has not read yet.** On a first deploy (no
  collector state yet) and while the collector back-filled what docker logs held, the traffic loop cached the past
  hours as empty: the Traffic tab's 24 h and 7 d windows and `/feed` showed 0 for them for up to 8 days. The collector
  now saves `caught_up`, until when every line Docker held is written, and only hours before that are cached. Hours
  already cached empty go when they are 8 days old; delete `data/<env>/metrics/traffic/` for them to be read again.
- **The HTTP group is down when the log collector stopped or hangs.** It only checked that the logs volume was
  there, so a hung `metrics-logs` kept `setup_metrics_group_up{group="http"}` at 1 with zero requests and zero 5xx,
  and 5xx alerts went silent. The group now needs a collector state saved within 2 minutes.
- **Dashboard: the Database, Containers and Cron tabs refresh their body only, and times follow `TZ`.** Their
  minute refresh got the whole page back and put it inside the page, so a second top bar and nav appeared after a
  minute. The snapshot stamps, the cron run times, the container start times and `/feed` used the image's php.ini
  zone instead of `TZ` (an hour off in Europe/Vilnius with a Europe/Paris image; UTC without one).

## 2.12.0

Monitoring for `SERVICES=metrics` projects, replacing the server's `monitoring.sh` and `scan_access_file.sh`. Every
project: `make build` (new log lines in nginx-proxy, Apache and php-fpm). Projects with metrics: the per-server
steps of the first item (DNS, DirectAdmin subdomain with TLS, the Prometheus target), then `make build` and
`make deploy-images`; the metric names stay, so the Grafana dashboards and alerts keep working.

- **Breaking for `SERVICES=metrics`: the metrics move from `<domain>/metrics` to their own tool site
  `metrics.<domain>`** (like `cron.` and `backup.`). The main site no longer has a `/metrics` path: from the first
  deploy with this setup, a request there reaches the application like any other page. Prometheus reads
  `https://metrics.<domain>/metrics` with the same names, the same `METRICS_ALLOWED_IPS` and the same optional
  `METRICS_TOKEN`. Scrapes no longer pass through the site's server, so they are out of its access log by
  construction. New optional **`METRICS_HTPASSWD`** (Basic-auth, a Deployment variable like the other tools'
  passwords) guards every `metrics.<domain>` page except `/metrics`, which keeps its bearer token; for now the only
  other page is a short index, the dashboard comes later. `make deploy-variables` lists it, and `make pipeline-deploy`
  names it among the empty optional variables until it is set.
  Before deploying a project that runs `metrics` with this setup, on its server:
  1. DNS record `metrics.<domain>` (VPN target: the name pointing at the VPN address on the Prometheus server, e.g. `/etc/hosts`);
  2. DirectAdmin: subdomain `metrics.<domain>` proxied to nginx-proxy like the main domain, with a TLS certificate;
  3. Prometheus: target `metrics.<domain>`, `metrics_path: /metrics` (job name unchanged, so the dashboards keep working).
  Locally the host Nginx helper changed: run `./install-host` in the setup checkout once (sudo), as `make bootstrap`
  asks; it then adds the `/etc/hosts` entry and the host Nginx name (the mkcert certificate already covers
  `*.<domain>`).

- **Requests on stdout, errors on stderr, timings on the request lines.** `docker logs` now keep the two streams
  apart for the three web services, the base for keeping logs past a container's life (next releases).
  - nginx-proxy writes every access line as `combined` followed by `rt=` (the request's time), `urt=` (Apache and
    PHP's time, `-` when nothing was proxied) and `host=`. Parsers of `combined` read the lines as before.
  - Apache wrote its site access and error logs to files inside the container, which grew without a limit and were
    lost with the container. Errors now go to stderr (with metrics also to the HTTP log volume, as before) and
    Apache keeps no access log: nginx-proxy logs every request, with the client's address.
  - php-fpm writes one line per request to stdout instead of stderr: the client, the URL the visitor asked for
    (not `index.php`), the status, `ms=` (time), `kb=` (PHP's peak memory) and `cpu=`. PHP's messages stay on
    stderr. php-fpm started without setup's `start.sh` keeps writing them to stderr.
  `make build` rebuilds the three images; nothing to set.

- **Container logs are kept for 14 days, one file per service, stream and day** (`SERVICES=metrics`). docker logs
  lose a container's lines whenever it is recreated (every `make deploy-images`). A new collector container,
  `<project>-<env>-metrics-logs`, follows every project container's stdout and stderr and writes the lines to the
  volume `<project>-<env>-logs`: `php-fpm/access-2026-10-15.log`, `php-fpm/error-…`, `nginx-proxy/access-…`,
  `database/error-…`, `cron/output-…`. A finished day is gzipped; `LOGS_RETENTION_DAYS` (default 14) and
  `LOGS_MAX_MB` (default 2048, oldest first, never today) bound it. It continues where it stopped after its own
  restart and for recreated containers. Like the Docker collector it holds the Docker socket, so it has no network
  and no capabilities and sends GET requests for the project's own containers only.
  New **`make logs day=2026-10-14|today|yesterday [service=php-fpm]`** prints a day from there.
  `make build` and `make deploy-images` start it; history begins then (plus what docker logs still hold).

- **The metrics HTTP group reads the log collector's files; the log copies are gone.** `http_*` and `http_error_type`
  (same names and labels) now come from `nginx-proxy/access-<day>.log` and the `webserver/` and `php-fpm/` error
  files. nginx-proxy no longer writes a second access log, Apache no longer pipes its errors through `rotatelogs`
  and php-fpm no longer sends PHP's messages to Apache (`fastcgi.logging`). The proxy's log holds its tool sites
  too; their lines (`metrics.`, `cron.`, … and `PROXY_TOOLS` names) are left out of the figures.
  PHP now writes its own messages to stderr with their time (`error_log = /proc/self/fd/2` in setup's PHP policy;
  a project's `config/php` can still set another `error_log`), so PHP errors are counted where they happen.
  `METRICS_HTTP_LOG_MB` is gone (an env file that still sets it is ignored); the old copies in the
  `<project>-<env>-http-logs` volume are removed at the proxy's next start, and the volume keeps only its TCP snapshot.

- **`/metrics` serves a snapshot the metrics service takes every minute.** Collection moved from the scrape into a
  sampler in the metrics container: a few seconds after each minute it collects every group into
  `data/<env>/metrics/snapshot.json` (and a 48-hour history of the small groups for the coming dashboard);
  `/metrics` serves the latest one plus `setup_metrics_snapshot_timestamp_seconds`. More scrapes no longer mean more
  load or shifted windows. A snapshot older than three minutes is served as every `setup_metrics_group_up` 0.
  The `METRICS_URLS` probes run in their own loop every 5 minutes with a 30 s limit (was 20 s on every scrape): a
  page over it reports `website_response_time` 30 and `website_response_status` 0, and never delays the other
  groups. New `setup_website_probe_timestamp_seconds`.
  **The HTTP window now defaults to 1 minute** (`METRICS_HTTP_WINDOW_MINUTES`, was 5), matching a 1-minute
  Prometheus `scrape_interval`; set it to your interval if Prometheus scrapes less often, or `sum_over_time` alerts
  count each request several times. `make build` and `make deploy-images`; `data/<env>/metrics` is created by them.

- **Dashboard at `metrics.<domain>/`** (`SERVICES=metrics`): the page that listed `/metrics` is now an Overview of
  cards (load, I/O wait, memory, disk, 5xx per minute, database, containers, cron, page checks), each coloured by
  setup's fixed limits and with a 24-hour line from the sampler's history; it refreshes every minute. It reads only
  the sampler's snapshot, so opening it costs the server nothing. Same access as before: the allowlist and the
  optional `METRICS_HTPASSWD`. Limits: `doc/lt/05-servisai.md`.
  Its **Logs** tab lists the kept log files by service and day, shows the end of one (gzipped days too) filtered by
  level (errors, warnings, 5xx, 4xx) and text, and downloads it as it is.
  Its **Traffic** tab replaces `scan_access_file.sh`: for the last 15 minutes, hour, 24 hours, 7 days or a day, each
  request is an attack (SQL injection as the script found it, path traversal, probes such as `/.env` or `/wp-login`,
  XSS), a bot (the script's list, about 30 more crawlers and the project's `METRICS_BOTS`), a static file or a
  person; with the bots and suspicious and regular IPs as the script counted them, attacks by type with their lines,
  top IPs, agents and URLs, 4xx and 5xx by URL, the slowest URLs and the p95 response time. Closed hours are analysed
  once and cached in `data/<env>/metrics/traffic` (8 days).
  **Database**, **Containers** and **Cron** tabs show the figures `/metrics` already served (slow and table-scan
  statements, table locks and I/O, buffer pool; each container's state, health, restarts and OOM kills; each cron job's
  last run, exit code and duration) as tables, and say why when a group has none.

- **Traffic figures in `/metrics`** (new names only, label sets bounded): `setup_http_class_requests{class}`,
  `setup_http_bot_requests{bot}` (top 20), `setup_http_attack_requests{type}`, `setup_http_url_requests{url}` and
  `setup_http_url_5xx_requests{url}` (top 10), `setup_http_slow_requests` (over `METRICS_SLOW_REQUEST_SECONDS`,
  default 2) and `setup_http_response_time_p50_seconds` / `_p95_seconds`, all over the HTTP window. The dashboard's
  Overview shows the p95 card from them.

- **`metrics.<domain>/feed`**: a text report for people and LLMs with the old monitoring script's results.txt
  sections and headers, filled from the latest snapshot, then the last 24 hours' traffic analysis (classes, bots,
  attacks with their lines, top IPs, agents and URLs, 4xx/5xx, the slowest URLs). Guarded like `/metrics`: the
  allowlist and `METRICS_TOKEN`, no `METRICS_HTPASSWD`. Not byte-for-byte the old commands' output; server_stats_viewer
  does not read it.

- **PHP-FPM and OPcache figures** (`SERVICES=metrics`): workers active and idle, the listen queue, how often every
  worker was busy (`setup_php_fpm_max_children_reached_total`), OPcache's hit rate, memory, scripts and restarts by
  reason, and a "PHP workers" card on the Overview. php-fpm joins the metrics network; the metrics service asks it over
  FastCGI for `pm.status_path` (visitors cannot reach it: Apache passes php-fpm only `.php` files). New optional
  **`PHP_FPM_SLOWLOG_SECONDS`**: requests slower than that write their PHP stack trace to php-fpm's docker logs;
  only then does php-fpm get `SYS_PTRACE`, which the slowlog needs. `make build` (the pool settings are in the image).

- **Each container's CPU, memory and I/O**: the Docker collector (still GET only, no network) also reads each
  running container's stats. New `setup_container_cpu_percent`, `_cpu_seconds_total`, `setup_container_memory_bytes`,
  `_memory_limit_bytes`, `_memory_limit_ratio` (use against `<SERVICE>_MEMORY`; 1 means at the limit, OOM next) and
  `setup_container_io_read_bytes_total` / `_write_bytes_total`; the Containers tab shows which service uses what.

- **Redis and memcached figures** when the project runs them with metrics: memory used against its limit, hit rate,
  hits and misses, evictions (a rising `setup_redis_evicted_keys_total` / `setup_memcached_evictions_total` means the
  limit is too small), keys or items and connections. The cache joins the metrics network; without it the group is not
  served at all.

## 2.11.1

Nothing changes for projects. A pipeline-deploy test whose fixture clone fails now and then on CI (exit status
128, passing on rerun) now shows git's own message in the log, so the cause can be found the next time it happens.

## 2.11.0

Nothing changes for projects: no setting, command, image or file format. This release is for setup's own
maintenance.

- **`tests/run` runs setup's tests the way CI does** and exits with the suite's status, naming the failing tests
  (whole log in `.test-work/last-run.log`). `tests/run --database mysql:8.4` (or `mariadb:11.4`, `mysql:5.7`)
  and `tests/run --release` run the database and release integration tests: they pull or build the images and
  set every variable. CI calls it too, and now also runs the tests that need setup's own database image on
  every server of its matrix, plus a new `release` job. Three of those tests had never run in CI and failed
  there (the release test assumed `alpine:latest` was present; the import and project-init tests used
  `mysqladmin`/`mysql`, which MariaDB 11 no longer ships); they are fixed.
- **Internal restructuring, same behaviour.** The deploy-variables providers share their checks from
  `project_ci`; `Project.active_model()` replaces eight copies of the Compose model read; the image build
  order (base, core, the rest) is written once (`project_images.build_images`); `make db-pull import=1`
  numbers and runs its import step itself; `make phpstan`/`phpcs`/`e2e` go through
  `project_commands.run_qa`, with its first tests.
- A root `CLAUDE.md` points agents to `doc/ARCHITECTURE.md`, `GLOSSARY.md`, `doc/adr/` and `tests/run`.

## 2.10.0

- **`make pipeline-deploy` decides `IMAGES=auto` itself, and reloads cron (`CRON=auto`).** A project no longer
  needs its own script for when images are due: with `IMAGES=auto` the step rebuilds them when the build root
  has none yet, when setup moved since they were built, or when the deployed commits touch `Dockerfile`,
  `docker/`, `compose/`, `config/` (not `config/cron/`) or the env files; a rollback stays code-only. `IMAGES`
  still defaults to `no`; the pipeline templates now default to `auto`.
  New `CRON` (default `auto`): when the deployed commits touch `config/cron/`, the step runs the new
  **`make cron-reload ENV=…`** after the deploy. supercronic read the crontab only at start, and neither
  `make deploy` nor `make deploy-images` recreated the cron container for a changed mounted file, so a job
  added in git did not run until a restart. `make cron-reload` rebuilds the crontab, checks it with
  `supercronic -test` and sends `SIGUSR2`; running jobs go on, a refused crontab keeps the running schedule and
  fails the step. Both decisions are logged with their reason (`==> CRON=auto: yes (changed since …)`). Add the
  `CRON` variable to a copied pipeline file to choose it by hand (templates/pipelines).
- **PHP 8.5 images build again with the cache extensions**: memcached 3.4.0 and redis 6.3.0 (3.3.0 and 6.2.0
  include `php_smart_string.h`, which PHP 8.5 removed). A PHP 8.5 project's images are rebuilt once.
- **CI is green again** (red since 2026-09-12, test fixtures only): the PHP image builder builds the CORE image
  too, the runtime hook test gives a stock PHP image the writable drop-in directories, the Doctrine test starts
  only its database and drops the core networks, data volume and user it replaces, the metrics test keeps its
  Docker socket under the 107-byte limit, the MariaDB schema test accepts `text DEFAULT NULL`, and the probe test
  no longer reads a 404 page that repeats the URL as the probe answering.
- **Leftovers removed.** Every project rebuilds its PHP, nginx-proxy and PrestaShop database images once, because
  their Dockerfiles or build args changed (no change inside the images apart from PHP 5.6 below).
  - **`MEMCACHED_MEMORY` is a container limit only.** A plain number (the cache size in MB of the never-released
    first memcached version) is refused; the cache size is `MEMCACHED_CACHE_MB`. `MEMCACHED_CONTAINER_MEMORY` is
    gone.
  - **PHP 5.6 local images no longer print `Failed loading xdebug.so`** on every start; Xdebug was never
    installed there.
  - **`make db-dataset` no longer passes `replace=`/`backup=`**, which only `db-load` reads.
  - **Unused build args and arguments are gone:** `APCU_VERSION` on PHP 5.6–7.4, nginx-proxy's `ENV`, php-phpstan's
    `COMPOSER_VERSION`; so are commented-out Dockerfile lines and the empty PrestaShop `my.<env>.cnf` files.
  - **Unused files are gone:** the PhpStorm screenshots in `assets/` (their guide went in 2.0.0) and an unused test
    fixture.
  - **Unused code is gone:** `dump_schemas`, `dump_tables`, `supported_php`, the Bitbucket-only
    `deploy_variables` wrapper and the `BITBUCKET_*` aliases.
- **Shared helpers instead of copies.**
  - SQL quoting (`database_client.literal`/`identifier`): the table registry's column lookup now escapes
    backslashes too.
  - The PrestaShop check (`is_prestashop`), the checkout's origin and CI repository (`project_remote`), the
    `.generated/` Compose overlays (`project_ide.write_overlay`) and the project root
    (`project_env_files.project_root`).
- **Database errors say why.** A failed migration, rollback, import, backup or schema read now names the
  database's own error line (for example `ERROR 1064 (42000) at line 2: …`), a stopped database service, or a
  container started for another `DATABASE_NAME`; before, a failed migration said only that it failed. Compose
  output still never appears, because it may hold secrets. Behind it, every database call goes through one
  Database client (`doc/ARCHITECTURE.md` §5).
- **One lock for a whole load.** `db-import`, `db-load`, `test-prepare` and `db-fixtures-load` hold the import
  lock from the first check to the end of the migrations and shop policy, so a second load can no longer run
  between a data set's drop and its data, or during the first one's migrations; it stops with "already
  running", as before. `db-load` no longer writes a combined copy of the data set to `.generated/`.
- **Env files are read one way.** A line inside a quoted multi-line value (a key in PEM form holding
  `DATABASE_PASSWORD=...`) no longer counts as a setting, so it cannot hide the pipeline's real value. A line
  setup cannot read stops with its line number. Locally, `DATABASE_ROOT_PASSWORD=""` now gets a generated
  password instead of stopping the runner.
- **ssh deploys fail fast.** Every ssh connection of `make deploy`, `deploy-images` and `module-pull` (rsync's
  included) runs with `BatchMode=yes` and `ConnectTimeout=15`: a password prompt or an unreachable server stops
  the step at once instead of holding a pipeline. Host keys are still checked as ssh is configured. A server's
  `modules/` is read as directories only, so PrestaShop's `modules/index.php` no longer warns "module index.php
  exists only on the target".

## 2.9.0

### Cron UI: a running job and its output, live

- **The board and the history show a run while it runs**: a pulsing lamp and "running · elapsed · watch" on the
  board, a row on top of the history. `cron-run.sh` marks the run in `data/cron/running/<job>-<pid>.json` and
  removes the mark once the run is recorded.
- **"watch" follows the output as the job writes it** (`/tail` gives the whole lines added since the last look,
  every 2 s; the view keeps to the bottom while you are there) and shows the exit code when the run ends.
  "Run now" opens it as soon as the run has started instead of waiting for the end.
- **A run cut by a container stop or restart** (a deploy, `make restart`) used to leave its output and no
  record; the next cron start records it as **interrupted** (no exit code, duration up to the last output).
  Metrics count it as failed: `setup_cron_job_last_exit_code` `-1`.

### make db-pull: full, fresh, progress bars and a server asked for once

- **`full=1`** downloads the newest full backup (every table's data; setup-server's weekly series), **`fresh=1`**
  has the server make a new one now (with `full=1` a new full one; keys added with `add-backup-key --allow-fresh`),
  both with `import=1` and `backup=1` as before. setup-server answers `info` (name and size) and `fresh`; an older
  one still hands out the newest registry backup and says it is too old for the rest.
- **Each step shows a progress bar on a terminal**: the backup on the server (fresh), the download, and with
  `import=1` the unpacking and the import; a log gets one line per step. `pv` is no longer used by `db-import`.
- **A dump is read once**: the download checks the gzip stream and reads the dump on the way (size, schemas,
  tables), and `db-import` shares one reading between its checks instead of reading a `.sql.gz` three times
  before unpacking it.
- **The backup server is asked for once per machine**: the first `make db-pull` in a terminal asks for
  `user@host` and the key and keeps them in setup's `docker/.env.backup` (0600, ignored by Git) for every project;
  `configure=1` asks again, a project's `BACKUP_SSH` / `BACKUP_SSH_KEY` still win. The project's directory on the
  server is `BACKUP_SERVER_PROJECT`, else the environment repository's git name, else `PROJECT_NAME`; when the
  server knows neither, the command asks and keeps the answer in `env/local.env`.

## 2.8.1

### A registry backup with an extra schema's skip table works again

- **`make db-backup` (and setup-server's nightly backup) failed** with "Configured database differs from the
  running container" whenever the table registry skipped a table of a `DATABASE_EXTRA_SCHEMAS` schema (alpha.local:
  `alpha_git.git_files` and the other synced tables): the structure pass of that schema gave the dump client the
  extra schema's name where it checks the main database. The dump client now takes `--schema NAME` after the
  checked main database name.

### Git hooks run the project's bin/pre-commit and bin/pre-push

- **`make setup` (local) and the new `make git-hooks` write `.git/hooks/pre-commit` and `pre-push`** that run the
  project's own `bin/pre-commit` / `bin/pre-push` (arguments and stdin passed on, their status decides), after
  setup's schema check in `pre-commit`. A clone carries no hooks, so a check a project keeps in git used to reach
  only the clones where somebody linked it by hand. The hook finds the script when it runs (no reinstall when it
  changes); a hook with nothing to run is not written; someone else's hook, a symlink or a `core.hooksPath`
  manager is left alone and reported. The schema hook of earlier versions is replaced in place.

## 2.8.0

### nginx-proxy finds recreated containers (nginx 1.30.5)

- **A recreated webserver, pma or mailpit no longer answers 502 until nginx-proxy restarts.** nginx resolved
  those names once, at start, so after a deploy or `make up` recreated the container with a new address every
  request went to the old one. The site's upstream now re-resolves through Docker's DNS (`server webserver
  resolve`, every 10 s; it needs nginx 1.27.3+, hence `NGINX_VERSION=1.30.5`), and pma and mailpit are resolved
  per request like the cron UI. The container name carries the version: `<project>-<env>-nginx-proxy-1.30.5`.
  A project's own `config/nginx-proxy` site that proxies to another container does the same (doc/lt/05).

### DATABASE_TEST_SCHEMAS

- **Schemas an application's own tests create and drop** get the application user's privileges without becoming
  project schemas: `DATABASE_TEST_SCHEMAS="alpha*_test"` (names end in `_test`, `*` is a wildcard) is granted on a
  first database start and by `make db-restrict-grants` (after a `--test` marker in its arguments), but never
  created, and the snapshot, backups, imports, the table registry and migrations ignore it. Listing such schemas in
  `DATABASE_EXTRA_SCHEMAS` put every test table into the snapshot. Local and test only: the runner refuses it on
  stage/prod.

### PrestaShop .htaccess

- **Setup writes the shop's `.htaccess`** with PrestaShop's `Tools::generateHtaccess()` in the running php-fpm:
  at `make up`/`setup`/`restart` when it is missing (shop repositories usually leave it out, and friendly URLs
  answer 404 without it), and again after `make db-import`/`db-load` outside prod, whose after-import gave the
  shops their local domains. What is outside PrestaShop's markers stays; a failure only warns.

### Migration rollback, per-database migration directories, DATABASE_MIGRATIONS=off

- **A dropped table, column or key is drafted as a guarded statement** like any other change (it was a
  `-- TODO:`); a rename is a drop and a new one, and a later migration moves data when it must. Changed
  keys and table options stay `-- TODO:`.
- **Rollback**: a draft now has a `-- Rollback:` part below the way forward, written by setup (drop what was
  added, restore a changed column, recreate a removed table or column as structure only; changed keys and
  table options stay `-- TODO:`). `make db-rollback [steps=N|to=NAME] [dry=1]` runs it for the latest applied
  migrations, newest first, and removes them from `setup_migrations`; it checks every one before changing
  anything. `make db-migrate dry=1` prints the SQL without running it. The applied checksum covers the way
  forward only, so completing a rollback later is no change. `make deploy rollback=1` names the migrations
  the rolled-back release applied and the `make db-rollback` command for them.
- **`make migration-draft [name=…]`** exports the schema and drafts the migrations from the last commit to the
  local DB (one per changed database) without a commit, whatever is staged; `make schema-export` alone drafts
  nothing.
- **A dropped table takes its registry line with it**: `make schema-export`, `make migration-draft` and the commit
  hook remove the project line that names exactly a table gone from the snapshot (wildcards and the profile stay).
- **Per-database migration directories**, like the snapshot: flat with one database, `migrations/<DATABASE_NAME>/`
  and `migrations/<schema>/` with extra schemas. The hook drafts one migration per changed database, a commit
  needs one for each, and an extra schema's runs in that schema (setup adds `USE`); it is recorded as
  `<schema>/<file>`, a main database's by its file name, so old flat migrations stay valid.
- **After a pull**: the commit hook stops before exporting while committed migrations are not applied to the
  local database (run `make db-migrate`), so an older DB no longer overwrites a newer snapshot or drafts a
  migration back; a passing commit records its new migrations as applied here (the DB already has them).
- **`DATABASE_MIGRATIONS=off`** leaves migrations to the project (e.g. Doctrine): no drafts, no migration
  required by the hook, nothing applied after a load or deploy; the snapshot, registry and hook stay.

### Extra schemas in the snapshot, migrations and after-import

- **The schema snapshot covers `DATABASE_EXTRA_SCHEMAS`, every schema in its own directory**:
  `database/schema/<DATABASE_NAME>/table-*.sql` and `database/schema/<schema>/table-*.sql` (an extra schema's table
  is `schema.table` in the manifest, like in the registry); a project with one database stays flat. Only
  `make schema-export` chooses the layout and moves the files when it changes (the hook shows `moved:`, no
  migration); the hook, migrations, `db-load` and the report after a load or deploy read the files through the
  manifest, so a server's `DATABASE_NAME` may differ. Run `make schema-export` once and
  commit the new subdirectories: a schema's first snapshot is its baseline (like the main database's first), so
  the commit needs no migration; its later changes do.
- **Guarded migration drafts name the schema**: `CREATE TABLE IF NOT EXISTS \`schema\`.\`table\``, `ALTER TABLE
  \`schema\`.\`table\``, and the `information_schema` checks ask for `TABLE_SCHEMA = 'schema'`; the main database's
  drafts are unchanged.
- **After-import scripts of an extra schema** live in `database/after-import/<group>/<schema>/*.sql` and run in
  that schema (setup prepends `USE`), after the group's main-database scripts. A subdirectory with SQL that is not
  an extra schema stops the import.
- The data set, `make db-load` and the Doctrine diff stay on the main database: they leave the extra schemas'
  snapshot files out.
- **Fixed: a committed snapshot was normalised twice** (`;;` at the end), so a commit stopped for another reason
  drafted an empty migration for every table.

### Search and price-filter indexes stay out of LIVE copies

- **`{p}search_index`, `{p}search_word`, `{p}layered_price_index` are `skip` in the PrestaShop profile** (were
  `import`): rebuildable indexes and usually the biggest tables, so backups and server copies keep only their
  structure. After loading such a copy, rebuild the search index (Shop Parameters → Search) and the faceted
  search price index. A project that wants them keeps an `import` line in its own registry.

### The backup UI lets a project override setup's PrestaShop defaults

- **Standard PrestaShop tables are listed** in the backup UI with the source `setup` (filter „Setup defaults“);
  before they were hidden and a save was refused. Saving one with other values writes the project's own line,
  which wins over the profile default (e.g. `ps_search_index` Live copy `import`); the default's own values write
  nothing, and Reset removes the project line. The profile stays the starting rule for every shop.
- **The stats show the live copy size** beside the database size: data + index of the `import` tables (a table
  without a rule counts by its suggestion); the tooltip gives their data alone, close to a dump's size.

### make up waits for the shop checkout

- **An empty or missing `app/public` no longer stops `make up`** in a PrestaShop project: the preflight and the
  PHP container's start step print `No shop code in … yet` and skip every PrestaShop step (config generation,
  `PS_DEBUG_MODE`, policy, cache clear, `make doctor`'s DB probe). Nothing is written there, so `git clone`
  into the directory still works. A checkout with files but without `config/defines.inc.php` still fails
  when `PS_DEBUG_MODE` is set. Env checks (`PS_VERSION`, keys, compatibility) run as before.

### The registry skip rule applies to exports, not imports

- **`make db-import` loads everything the dump holds.** The registry's live rule `skip` no longer leaves data
  out of an import; `skip=1` still does (structure kept). `full=1` on `db-import` is gone.
- **`make db-backup` follows the registry in every environment** (before: stage/prod only): the structure of
  every table, the data of `import` tables. `full=1` dumps every table's data. The backup `db-import` /
  `db-load backup=1` takes before changing the database stays complete.
- **Migrating:** a project that relied on imports skipping cache tables passes `skip=1`; scripts that passed
  `full=1` to `db-import` drop it.

### Several hostnames in DOMAIN

- **`DOMAIN` may list hostnames and `DOMAIN_<NAME>` variables** separated by spaces, e.g.
  `DOMAIN_LT=demo.lt`, `DOMAIN_LV=demo.lv`, `DOMAIN="DOMAIN_LT DOMAIN_LV"` (names, not `${…}`). The first
  hostname stays `DOMAIN` for everything that used it (service host names, Apache, templates, after-import
  `${DOMAIN}`, the default shop's safe default); all of them reach nginx-proxy's site `server_name` (with
  `www.`), the project network aliases, the default `METRICS_URLS` and, locally, `/etc/hosts`, the host Nginx
  route and the mkcert certificate. Setup writes none of them into the database; after-import SQL may use
  `${DOMAIN_<NAME>}`. A single hostname works as before.
- **Migrating:** nothing for one hostname. With a list: rerun `setup/install-host` once per machine
  (`host_proxy.py` changed), then `make bootstrap`; rebuild nginx-proxy (`make build`, `make release`).

### A failed backup says why

- **The backup error names the dump client's last error line** (`Database backup failed: mysqldump: …`), not only
  "check service/permissions": the statement or table that failed, never row data.

### A failed start no longer leaves a container off its networks

- **`make deploy-images` checks the published ports first** (on its own Docker or over `DEPLOY_SSH`): a port held
  by another process (a host web server, another stack) stops the deploy before anything starts. Started anyway,
  Docker left the container on some of its networks only.
- **It recreates this project's containers that miss one of their networks** (left by such a start; nginx-proxy
  answered `host not found in upstream "webserver"` and later deploys only restarted it, its config unchanged).

### Passwords for the tools on top of their IP allowlist

- **`PMA_HTPASSWD`, `MAILPIT_HTPASSWD`, `CRON_HTPASSWD`, `BACKUP_HTPASSWD`** (htpasswd lines `user:hash`, separated by
  whitespace) add Basic-auth to that tool besides its IP allowlist: a client needs an allowed address and a
  password. Empty keeps the allowlist alone. They are setup's optional Deployment variables when the tool is
  in `SERVICES`. `metrics` and `dbmonitor` keep their bearer token instead, the site its own guard.
- **`PROXY_TOOLS`** names a project's own nginx-proxy sites (`config/nginx-proxy/`); each gets
  `/etc/nginx/setup-access/<name>.conf` from `<NAME>_ALLOWED_IPS` and `<NAME>_HTPASSWD`, closed on stage/prod
  without a list, like setup's tools.

### No pre-deploy backup unless asked for

- **`make deploy` backs up the target database only with `backup=1`**; `BACKUP` in `make pipeline-deploy` and
  the Bitbucket / GitHub templates defaults to `no` (`yes` gives `backup=1`). Choose it for a deploy that changes
  data; the nightly backups of a setup-server worker cover the rest. `backup=0` is no longer needed.

## 2.7.1

### A first deploy starts with writable code and data directories

- **`make deploy-images` creates the containers' code and data directories on `DEPLOY_PATH`** (every bind
  mount inside the code directory or the data directory) as the deploying account before `compose up`. Before,
  Docker created the missing ones as root on a first deploy, while the containers run as `APP_UID`: php-fpm's
  startup hooks could not write the code directory, MySQL could not write its data, and both restarted until
  compose gave up ("container …-php-fpm is unhealthy"). A directory left root-owned by such a deploy stops
  the next one with the `chown` command that fixes it.

### Profiled services start on the target

- **The release model no longer carries `profiles`.** It already holds only the selected services, but
  `compose up` on the target runs without `COMPOSE_PROFILES`, so `SERVICES=cron` and `backup` and a
  project's `COMPOSE_PROFILES` services (graphify) were built and then silently left out of the release.

## 2.7.0

### The backup service can be released

- **The profiles' table registry defaults travel in the PHP image** (`/opt/setup/database-profile`, like the
  runtime). A stage/prod release with `SERVICES=backup` stopped with "backup mounts a setup file
  (…/database-profile); the target has no setup checkout". Local development still mounts the checkout.

### A deploy brings setup up to the version its project needs

- **On a setup-server worker** (`SETUP_SERVER_ROOT` from the runner, the shared checkout of its own account),
  `make pipeline-deploy` no longer stops when the deployed commit needs a newer setup (`SETUP_MIN_VERSION`):
  it returns the build root, checks out the newest release tag of the same MAJOR version that is new enough,
  and starts the step again on it. A new MAJOR version, local changes in the checkout or no fitting tag stop
  the deploy with the reason; a developer's machine is never updated this way.

### The environment files reach DEPLOY_PATH

- **`make deploy-images` and `make deploy` copy the environment repository's mounted files** (`config/`, the
  schema directory, ...: every bind mount from the environment checkout except the code, the data and
  `.generated/`) to `DEPLOY_PATH` when it is not this checkout's project root - another directory or a server
  (`rsync --delete`, over `DEPLOY_SSH` when set). Before, only the code went there, so a target other than the
  build root ran without the project's config. `.generated/` (backups, build state) never leaves.
- Nothing changes for a build root that is its own target (the setup-server default).

## 2.6.0

### The server owns the deploy target (target.env)

- **`target.env` in the build root** (beside `app/`), written by setup-server's `bin/add-project`, names
  where the server deploys: `DEPLOY_CONTEXT`, `DEPLOY_SSH`, `DEPLOY_PATH`, `APP_UID`, `APP_GID`.
  `make pipeline-deploy` appends it to `env/<env>.env`; stage/prod commands (the secret store lookup too)
  read it. `target.<env>.env` beside it sends one environment elsewhere (stage and prod on different
  servers from one build root).
- **The project's `env/<env>.env.example` must not name them** when `target.env` exists: the deploy is
  refused before anything changes. Without `target.env` and without `DEPLOY_PATH` in the example the step
  stops with `No deploy target`.
- **Migrating:** register the target (`sudo bin/add-project …` on the setup-server, setup-server README),
  then remove `DEPLOY_*` and `APP_UID`/`APP_GID` from `env/stage.env.example` / `env/prod.env.example`.

## 2.5.0

### Stage/prod keep their Deployment variables (secrets service)

- **A `secrets` service in every stage/prod model** (`<PROJECT_NAME>-<ENV>-secrets`) lists the
  environment's Deployment variables as references, so each deploy gives it the pipeline's values. It
  only sleeps: no network, no mounts, read-only, 16 MB.
- **Outside a pipeline** (`CI` not `true`) a stage/prod command takes a name its environment lacks from
  that container (through `DEPLOY_CONTEXT` when set): the setup-server nightly backup, "backup now" and
  manual `make` commands on the server need no copy of the secrets. In a pipeline the store is not read.
- **Migrating:** nothing to set; the store appears with the next deploy.

### Metrics and DB monitor tokens are optional

- **The IP allowlist alone guards `/metrics` and the DB monitor:** with `METRICS_TOKEN` or
  `DBMONITOR_TOKEN` empty the endpoint answers every address on `METRICS_ALLOWED_IPS` /
  `DBMONITOR_ALLOWED_IPS` (or `ALLOWED_IPS`) without a bearer token. Stage/prod still refuse to start
  either service without an allowlist.
- **A token that is set works as before** (`401` without it); one shorter than 24 characters answers `503`,
  and stage/prod refuse a short `METRICS_TOKEN`.
- **Deployment variables:** `METRICS_TOKEN` is listed as optional, so `make pipeline-deploy` no longer
  stops without it.

### Database as code is on by default

- **No setting needed:** the schema lives in `app/database/schema` (the registry, migrations and data
  sets beside it), as `SCHEMA_DIRECTORY` was set in the `beta` shop. `make setup` installs the schema commit
  hook, `db-import` stops on an unclassified table and loads apply pending migrations in every project.
- **`DATABASE_AS_CODE=off`** in `env/common.env` turns all of it off (schema commands then stop with an
  error, `make setup` installs no hook, an already installed hook lets commits through with a note).
- **`SCHEMA_DIRECTORY`** now only overrides the default path.
- **`core.hooksPath` naming the repository's own `.git/hooks`** no longer counts as a hook manager:
  the schema hook is installed there as without the setting.
- **Migrating:** a project that has not recorded its schema yet has its commits stopped by the hook
  after the next `make setup` until it runs `make schema-export` and `make schema-resolve` (or sets
  `DATABASE_AS_CODE=off`).

### Newest server backup with make db-pull

- **`make db-pull [from=prod|stage]`** downloads the newest backup the setup-server keeps of the project
  (nightly, backup now or pre-deploy, whichever is newest) over SSH into `.generated/backups` (0600) and
  prints the import command; `import=1` also loads it like `make db-import` (`backup=1` first backs up the
  local DB). A file already downloaded is not fetched again; a cut download is not kept. LIVE is never
  reached.
- Settings: `BACKUP_SSH` (the setup-server account on the VPN, e.g. `setup@10.8.0.14`, in `common.env`),
  `BACKUP_SERVER_PROJECT` (the project's directory on the server; default `PROJECT_NAME`), `BACKUP_SSH_KEY`
  (another private key, in `local.env`).
- The server side is setup-server's `bin/add-backup-key`: the developer's public key works only from the
  VPN network and only for this download (`from=`, `restrict`, a forced command), and every request is
  logged. The backup holds real customer data; the command says so.

### The table registry covers the extra schemas

- A table of `DATABASE_EXTRA_SCHEMAS` is named `schema.table` in `database/table-registry.txt` (`*` works
  in both parts, e.g. `alpha_git.*`). A line with a dot is about the extra schemas only, one without about
  the main database only, so `*_log` does not reach `alpha_git.commit_log`.
- Every table of every schema must be classified: the commit hook, `make db-import` (and
  `make schema-resolve`) stop on an unclassified one; the backup check and `/metrics` list them as
  `schema.table`.
- `skip` applies to the extra schemas too: `db-import` leaves out their data, and a stage/prod backup
  dumps their structure only, under their own `USE` (restored without dropping the table on the server).
- The schema snapshot, migrations, data set and `db-load` stay on the main database (note 3542 kept
  for those). The backup UI shows one tab per schema.

### Table registry in the browser (`backup` service)

- **`SERVICES="backup"`** serves `https://backup.<DOMAIN>/`, like the cron UI: every table of the project
  database with its rows, size, registry rule and where the rule comes from (project line, profile default,
  none), tables without a line first, with schema-resolve's suggestion; a click on a column header sorts by it. Standard PrestaShop tables that setup's
  profile classifies are not listed and cannot be overridden there (they change in setup, for every project). A plain explanation at
  the top says what each field is for (Group, Dev copy, Live copy) and what every value means; each field has its own column. Local/test set a table's rule, mark
  it `drop`, remove a project line, or accept every suggestion at once; the UI writes
  `app/database/table-registry.txt` (new lines first, so they win over wildcards; `{p}` for PrestaShop
  tables), which the developer commits. Stage/prod only show it, behind `BACKUP_ALLOWED_IPS` / `ALLOWED_IPS`.
  Needs database as code. The `backup.` host name needs `setup/install-host` once, then `make bootstrap`.
- The registry stays mandatory: a table without a line still stops commits, `db-import` and `db-dataset`.
- **Every backup checks the registry** (`make db-backup`, the pre-deploy backup): tables without a line are
  printed and kept in `data/<env>/table-registry/status.json` (names only); a failed check never fails the
  backup. With `metrics`, the new `registry` group exposes `setup_database_unregistered_tables`,
  `setup_database_unregistered_table_info{table}` and `setup_database_registry_check_timestamp_seconds`.

### Env files written in sections

- `create-project`, `make init`, `make bootstrap` and `make test-init` put a key they add under its
  section header (`# Project`, `# Versions`, `# PrestaShop`, `# Services`, `# Address`, `# Access`,
  `# Database`, `# PrestaShop keys`, `# Database as code`, `# Runtime`, `# Tools`), sections in that
  order, instead of appending one long list. Existing lines are still replaced in place; keys setup does
  not know go last. The grouped templates use the same sections. The catalogue is `docker/env_layout.py`.

### PHP 7.2 image builds again

- `php:7.2-fpm` is Debian buster, whose mirrors moved to `archive.debian.org`; the 7.2 Dockerfile now
  switches its sources like 7.0 and 7.1 do.

## 2.4.0

### GitHub Actions as a second CI provider

A project on GitHub deploys the same way as one on Bitbucket: the same `make pipeline-deploy` step, the
same inputs, checks, restore and history. Bitbucket projects need no change.

- **`make pipeline-deploy` runs from a GitHub Actions job** with `environment: staging|production`
  (`GITHUB_ACTIONS=true`; commit `GITHUB_SHA`). GitHub has no variable with the job's environment name,
  so the workflow passes it in `DEPLOY_ENVIRONMENT`. GitHub does not export secrets either: the workflow
  passes `DEPLOY_SECRETS_JSON: ${{ toJSON(secrets) }}` and `DEPLOY_VARIABLES_JSON: ${{ toJSON(vars) }}`,
  and the step sets each name the job's own environment lacks (never `GITHUB_*`, `RUNNER_*`,
  `ACTIONS_*`; a secret wins over a variable of the same name, with a warning). No value is printed and
  the JSON does not reach the `make` steps. Trade-off: the step sees every secret the job can read
  (environment, repository, organisation), as a Bitbucket deploy step sees every variable; the workflow
  only runs by hand (`workflow_dispatch`) with `permissions: contents: read`.
- **`templates/pipelines/github-deploy.yml`**, to be used as `.github/workflows/deploy.yml`: Run
  workflow with `environment` (staging/production), `ref`, `images`, `rollback`, `backup`;
  `runs-on: [self-hosted, linux, setup.build]`; one deploy per environment at a time.
- **`make deploy-variables` checks and fills GitHub environment secrets and variables** when
  `CI_PROVIDER=github` (else a single `DEPLOY_GITHUB_REPOSITORY` / `DEPLOY_BITBUCKET_REPOSITORY`, else
  the origin remote decides). `DEPLOY_PLAIN_VARIABLES` become environment variables, the rest secrets.
  Token: `token=PATH`, `GH_TOKEN` or `GITHUB_TOKEN`, fine-grained with the repository permission
  Environments (Read-only to check, Read and write to apply). Secrets are written with the GitHub CLI
  (`gh secret set --env`, value on stdin), which seals them with the environment's public key; without
  `gh` nothing is written. New settings `CI_PROVIDER`, `DEPLOY_GITHUB_REPOSITORY`.
- **`create-project --ci bitbucket|github`** (also asked; default `bitbucket`) writes
  `bitbucket-pipelines.yml` or `.github/workflows/deploy.yml`, sets `CI_PROVIDER` and prints what the
  provider still needs before the first deploy. Until now a new project got no CI file.

No image changes.

**Moving a project to GitHub Actions** (environment repository):

1. Add `.github/workflows/deploy.yml` from `templates/pipelines/github-deploy.yml`; `CI_PROVIDER=github`
   in `env/common.env` (and `DEPLOY_GITHUB_REPOSITORY` when `origin` is not on github.com).
2. Create the environments `staging` and `production` (Settings → Environments) and fill them:
   `make deploy-variables ENV=prod token=… from=FILE` (needs `gh`).
3. Register a self-hosted runner with the label `setup.build` on the build server and update its setup
   checkout to this release. The build root is `vars.BUILD_ROOT`, else
   `$SETUP_SERVER_ROOT/projects/<repository name in lower case>` (setup-server's layout).

### Cron UI

- The cron UI is a departures board: jobs ordered by their next run (amber flaps with the date and
  "in 12 min"), the last twelve runs as signal lamps, the environment as a station sign. Prod has a red
  sign and rule, and "Run now" asks to confirm there. `CRON_SCHEDULE=off` crosses the board with hazard
  tape. History shows the success rate, average and longest run and a duration bar per run, and after
  "Run now" refreshes itself until the run is recorded; output opens in a numbered terminal pane.
  Self-contained (no fonts, scripts or styles from elsewhere). Routes, access and messages are unchanged.

### LIVE environment probe

- **`tools/live-probe/setup-probe.php`**: one read-only PHP 5.6-8.5 file uploaded to a LIVE server
  for a short time (or run over SSH: `php setup-probe.php --format=md --root=…`). It reports the
  `env/common.env` / `env/prod.env` values, `config/php` and `config/mysql` drop-ins, the project
  Dockerfile extensions, after-import and table-registry drafts and the risks, as `?format=json|env|md`;
  the Markdown report ends with instructions for an LLM. Token (`hash_equals`, no default),
  `REMOTE_ADDR` allowlist and a hard expiry of at most 7 days; SELECT/SHOW only, no shop boot, no
  personal data, secret values never printed; `?action=delete` removes it. Guide (LT):
  `tools/live-probe/README.md`. Its embedded setup tables (`sp_setup_data()`) follow
  `compatibility.json`, `php.ini`, the PHP Dockerfiles and the PrestaShop registry; `tests/test_live_probe.py` fails when they drift.

No image changes; no project needs to change.

### Fixes

- **Schema pre-commit hook in a linked `git worktree`.** The hook is shared by every worktree of the
  repository, but it exported the schema into the main checkout and judged the worktree's commit with
  a mixed-up Git index (every table "not staged", "stage the table registry"). It now keeps the main
  checkout's settings and running DB but exports into, drafts the migration in and compares with the
  committing worktree's schema directory and index (same relative path, same `--git-common-dir`), and
  names that directory in its messages. `schema-check` does the same when a hook manager runs it in a
  worktree; `schema-export` and the post-load schema report keep working on the checkout whose
  settings they load. Commits in the main checkout are unchanged. No project needs to change.

## 2.3.0

### Bitbucket deploy step in setup

Projects stop copying the Bitbucket Pipelines deploy logic: setup runs the step and keeps its lists.
No project has to change; those with a `deploy/pipeline.sh` can switch (below).

- **`make pipeline-deploy [ENV=stage|prod]`** runs a Bitbucket deployment step in the build root
  (`make -C "$BUILD_ROOT/app" pipeline-deploy`): refuses outside a Staging/Production step, checks the
  required Deployment variables before any change, checks out the deployed commit (one repository) or
  the pipeline commit beside the code repository in `app/public` (the `beta` shop's layout), writes
  `env/<env>.env` from its example (plus the runner's `APP_UID`/`APP_GID` for `DEPLOY_CONTEXT=default`),
  runs `IMAGES=yes` → `make release` + `make deploy-images`, then `make deploy` or `ROLLBACK=yes` →
  `make deploy rollback=1`, `BACKUP=no` → `backup=0`, and returns the checkout to the live commit on a
  failure (except after the containers restarted on new images; then it prints the way back). The ref
  variable is `REF`; `APP_REF` and `SHOP_REF` keep working.
- **Deployment variables come from setup's list**: its own secrets for the environment
  (`DATABASE_PASSWORD`, `DATABASE_ROOT_PASSWORD`, `METRICS_TOKEN` with metrics, the PrestaShop keys of
  `PS_VERSION`; `DATABASE_MONITOR_PASSWORD`/`DBMONITOR_TOKEN` optional), the new settings
  `DEPLOY_REQUIRED_VARIABLES` and `DEPLOY_OPTIONAL_VARIABLES`, and every `APP_ENVIRONMENT` name the env
  files leave to the process. A name an env file leaves blank (other than setup's secrets) is refused:
  it would hide the Deployment variable.
- **`make deploy-variables [ENV=…] [names=1] [from=FILE [replace=1]] [token=PATH]`** compares that list
  with the repository's Bitbucket environment (names and the secured flag only) and creates or replaces
  variables from a private dotenv file. `DEPLOY_PLAIN_VARIABLES` are stored not Secured;
  `DEPLOY_BITBUCKET_REPOSITORY` names the repository when `origin` is not on bitbucket.org.
- **`SETUP_MIN_VERSION`** in `env/common.env`: every runner command stops on an older setup.
- `templates/pipelines/bitbucket-pipelines.yml`: the example pipeline.

No image changes.

**Switching a project** (environment repository):

1. `bitbucket-pipelines.yml`: each deploy step's script becomes
   ```yaml
   script:
     - BUILD_ROOT=${BUILD_ROOT:-${SETUP_SERVER_ROOT:-/srv/setup-server}/projects/$BITBUCKET_REPO_SLUG}
     - make -C "$BUILD_ROOT/app" pipeline-deploy
   ```
   (`unset DOCKER_HOST` is no longer needed for it); rename the `APP_REF`/`SHOP_REF` variable to `REF`
   (optional: the old names still work).
2. `env/common.env`: `DEPLOY_REQUIRED_VARIABLES` / `DEPLOY_OPTIONAL_VARIABLES` /
   `DEPLOY_PLAIN_VARIABLES` with the project's own names, `SETUP_MIN_VERSION` with this release's
   version. Check with `make deploy-variables ENV=prod names=1` that the list matches the Deployment
   variables (an `APP_ENVIRONMENT` name the application defaults itself belongs in `env/common.env`
   with its value).
3. Delete `deploy/pipeline.sh`, `deploy/test-pipeline.sh`, `deploy/deployment-variables.sh`,
   `deploy/test-deployment-variables.sh` and the "From Deployment variables" comment list of
   `env/<env>.env.example`; point the project's documentation to setup `doc/lt/09-aplinkos.md`.
4. Update the build server's setup checkout before the first run (the `pipeline-deploy` target must exist).

### Cron schedule switch

- **`CRON_SCHEDULE=off`** keeps the cron service and its UI but runs nothing on schedule, on any ENV
  (default `on`; other values stop the runner). supercronic does not start; the crontab is still
  checked with `supercronic -test` at start and on UI edits. The UI lists the jobs, shows the schedule
  off instead of the next run, and "Run now" still runs through `cron-run.sh` and records the run.
  With `metrics`, `setup_cron_schedule_enabled` is `0` and no expected run is served, so the
  missing-run alert stays quiet. Apply with `make restart service=cron`. No project needs to change.

## 2.2.0

Application settings reach the containers by name. No project needs to change.

- **`APP_ENVIRONMENT`** in `env/common.env`: space-separated names (never values) of the
  application's own settings. Setup passes each as `NAME: ${NAME-}` to php-fpm and, when enabled,
  cron, on every ENV; values come from the env files or, for names they do not mention, the process
  environment (Bitbucket Deployment variables). The generated overlay holds references only and no
  image is rebuilt. Invalid names and names setup owns (its settings, `DATABASE_*`, `MYSQL_*`, `PS_*`,
  `PHP_*`, `CRON_*`, `ENV`, `PROFILE`, …) stop the runner with the names. A project that still lists
  the variables in its compose files keeps its definitions; the per-service lists can be removed.
- **cron** gets the database connection php-fpm gets (`DATABASE_HOST/PORT/NAME/USER/PASSWORD`) and
  `DOMAIN`, `PROJECT_NAME`, `SETUP_ENV` (so `config/php/*.template` drop-ins may use them). Setup's
  values replace a different cron `DATABASE_*` in `compose/base.yaml`; set one in
  `compose/common.yaml` if cron really needs another database.

No image changes.

## 2.1.0

Servers run without DirectAdmin and generic (non-PrestaShop) projects deploy; both monitoring
endpoints feed the existing Grafana dashboards. No v2.0.0 project needs to change.

- **Generic projects** (empty `PROFILE`) release and deploy: no PrestaShop steps, `.htaccess` deploys as
  code, `DEPLOY_PROTECTED_PATHS`, hooks `config/deploy/build.sh` and `config/deploy/after-rsync.sh`,
  external images (e.g. Meilisearch) in the image lock. Every setup step respects `PROFILE`.
- **Extra database schemas** with `DATABASE_EXTRA_SCHEMAS`: grants, backup, import and grant restriction
  cover all of them; `_` in database names is escaped in every grant.
- **`PUBLISH_ADDRESS`** publishes nginx-proxy on a chosen address (e.g. a VPN interface; default
  127.0.0.1). Forwarded client addresses are trusted only from the real proxy; `TRUSTED_PROXIES` with a
  directly published address needs `TRUSTED_PROXIES_DIRECT=on`. **Check DirectAdmin targets after
  upgrading** (client IPs in allowlists).
- **Target `/metrics`** (`SERVICES=metrics`, token + allowlist): system, website, HTTP, security,
  database, host, containers and cron groups under the names the existing Grafana dashboards use.
- **Deploys** reload php-fpm at the end (`DEPLOY_PHP_RELOAD=off` to skip); rollback skips failed releases.
- **Secrets** from the process environment (pipeline Deployment variables) reach Compose when env
  files leave them blank.
- Stage/prod start without provisioned certificates (nginx-proxy creates a self-signed pair for the
  internal hop); the MySQL first-start hook runs on bash 4.2 (MySQL 5.7 images).

Images change (php-fpm, nginx-proxy, Apache, metrics): run `make build` / `make release` after upgrading.

## 2.0.0

One way to run projects from local development to LIVE. Projects use `env/` + `compose/` only.

### What it brings

- **Services** are switched on with `SERVICES="pma mailpit …"` (per env file), not by including setup
  Compose files. An unknown name is an error. The four core services come from the runner too
  (`DATABASE_ENGINE=mysql|mariadb`); `compose/base.yaml` is optional and holds only project additions.
- **Settings**: per-service limits `<SERVICE>_MEMORY/_CPUS`, one `TZ` (default `Europe/Vilnius`), `XDEBUG_MODE`, `ALLOWED_IPS` /
  `<NAME>_ALLOWED_IPS`, `DATABASE_ROOT_PASSWORD` (separate from the application password),
  `PS_VERSION`, PrestaShop keys (`PS_COOKIE_KEY`, …) in the private env file, `PS_RELEASE(_PATHS)`.
- **Stage/prod** refuse to start without the four core limits and without an allowlist for tools.
- **Database**: schema snapshot + table registry + guarded migrations in `database/`; imports skip
  `skip` tables and run safe after-import defaults outside prod; `MAIL_MODE` resolves to Mailpit locally.
- **New commands**: `setup/install-host`, `make setup`, `make image-prune`, `make schema-resolve`,
  `make db-migrate`, `make db-dataset`, `make db-load`, `make test-prepare`, `make phpunit`,
  `make test-sync`, `make release`, `make deploy-images`, `make deploy`, `make module-pull`,
  `make db-monitor-user`, `make db-restrict-grants`; `create-project` asks questions.

### Kept on purpose

- The PrestaShop configuration file is generated at PHP start (only when missing; afterwards only changed
  connection values are written), not in `app-prepare`: stage/prod targets have no `app-prepare` step and
  receive the keys only as container environment. An unchanged env leaves `public/` untouched on restart.
- `make doctrine*` stays for applications that already run Doctrine migrations; guarded SQL migrations
  (`database/migrations`) are the default for shop schema changes.
- `db-fixtures-*` load extra SQL on top of a data set; `make db-load` applies the same fixtures itself.
- `test-init` and `db-prepare` are the single steps `make test-prepare` runs, kept callable alone.
- Mailpit and Memcached are configured through env values (`MEMCACHED_MEMORY`, `MEMCACHED_CACHE_MB`) or a
  `compose/<env>.yaml` `environment:` entry; they read no configuration files, so they have no drop-in
  directory. PMA reads `config/pma/*.php`.
